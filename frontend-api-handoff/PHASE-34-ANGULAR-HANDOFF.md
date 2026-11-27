# Phase 34 — Angular Handoff Specification

**Backend only was implemented. No Angular change was made in this phase.**
This document is the contract the SPA should be built against. OpenAPI
**3.15.0** carries the machine-readable version of everything below, including
the `x-deprecated-response-fields` entry for `sales_order` (§2b).

Nothing existing was removed. Every addition is a new key beside the keys the
deployed SPA already reads, so today's build keeps working untouched.

---

## 1. The payment page is now a payment **and status** page

`GET /api/method/yob_storefront.api.payment.get_checkout_data?token=…`

Unchanged keys: `source_doctype`, `source_name`, `amount`, `currency`,
`payment_request`, `payment_methods`, and — on the cart branch — the whole
existing cart payload.

### New keys

```ts
type SourceKind = 'cart' | 'sales_order' | 'sales_invoice';

interface PaymentMoney {
  currency: string;
  requested_amount: number;   // the immutable Payment Request amount
  collected_amount: number;   // sum of YOB collection records
  remaining_amount: number;   // requested - collected, never negative
  payable_now: number;        // the ONLY amount a payment may start for
}

interface PaymentState {
  collection_status:
    | 'Unpaid' | 'Partially Paid' | 'Paid' | 'Processing'
    | 'Awaiting Payment' | 'Expired' | 'Failed' | 'Cancelled';
  is_payable: boolean;
}

interface PaymentReceiptEntry {
  amount: number; currency: string; paid_on: string | null;
  source: 'Razorpay' | 'Manual';
  method: string | null;
  reference: string | null;   // TRUNCATED, e.g. "pay_…vFDc"
}
```

* `source_kind` — which projection the page received.
* `money` — `PaymentMoney`.
* `state` — `PaymentState`.
* `receipt` — `PaymentReceiptEntry[]`, present once anything has been collected.

### The one rule the SPA must follow

> **Render a payment action only when `state.is_payable` is true, and only for
> `money.payable_now`.**

`payment_methods` is already forced to `[]` when it is false, so a method loop
degrades correctly on its own — but the amount shown next to a pay button must
be `payable_now`, never `amount` and never `requested_amount`.

### States to design for

| `collection_status` | `is_payable` | Page |
| --- | --- | --- |
| `Unpaid` | true | today's payment page |
| `Partially Paid` | true | "₹X collected, ₹Y remaining", methods for `payable_now` |
| `Processing` | true | "a payment is in progress" + Try Again |
| `Awaiting Payment` | true | Pay Later was chosen; "Pay Now" |
| `Paid` | false | **receipt**: reference, amount paid, date, method, truncated reference |
| `Cancelled` | false | "this request was cancelled", no action |
| `Expired` | false | not reached — an expired token is refused at the resolver (see below) |
| `Failed` | false/true | "payment not completed" + Try Again when `is_payable` |

### Errors that still mean "no page"

`checkout_token_invalid` (unknown/blank token) and `checkout_token_expired`
(expiry passed) are unchanged. A **paid or cancelled** token no longer errors —
it renders.

---

## 2. Three source projections

Switch on `source_kind`.

### `cart` — unchanged
The existing cart payload. No change required to render it.

### `sales_order`
```
source_doctype, source_name, customer_name, company, transaction_date,
items[{item_code,item_name,quantity,uom,rate,amount}],
net_total, tax_total, document_total, order_status, docstatus
```

### `sales_invoice`
```
source_doctype, source_name, customer_name, company,
posting_date, due_date,
items[...], net_total, tax_total, document_total,
invoice_accounting_outstanding
```

**`invoice_accounting_outstanding` is NOT what the link collects.** It is
ERPNext's accounting outstanding on the invoice and must be labelled as such if
shown at all. What the link collects is `money.payable_now`. Showing them
without distinct labels is the one thing this design asks the UI not to do.

Backend projections publish **`customer_name`, not `customer`** — there is no
Customer docname in them. The cart branch still publishes its historical keys;
see §6.

---

## 2b. Which document was paid — read `reference_doctype` + `reference_name`

Both payment responses — **initiation** (`process_payment`) and **settlement**
(`verify_payment`) — carry the paid document three ways:

```ts
interface PaidReference {
  reference_doctype: 'Sales Order' | 'Sales Invoice';   // CANONICAL
  reference_name: string;                               // CANONICAL
  sales_order: string | null;                           // DEPRECATED alias
}
```

**Phase 34 Angular must read `reference_doctype` and `reference_name`.**

`sales_order` is a **compatibility alias only**, kept because the currently
deployed storefront reads it. It carries the same document *name* — which for an
invoice-origin request means **an invoice name under a field called
`sales_order`**:

```json
{ "reference_doctype": "Sales Order",   "reference_name": "SAL-ORD-2026-00001",
  "sales_order": "SAL-ORD-2026-00001" }

{ "reference_doctype": "Sales Invoice", "reference_name": "SINV-2026-00001",
  "sales_order": "SINV-2026-00001" }
```

> **Never use `sales_order` to determine the source type.** It is not a
> discriminator, and on an invoice payment it will tell you the wrong thing.
> Switch on `reference_doctype`, or on the page's `source_kind` (§2).

One deliberate asymmetry: on a **replayed** settlement (a retried callback or a
duplicate webhook) the alias keeps its pre-existing per-branch value and is
`null` for a non-Sales-Order reference, while `reference_doctype` /
`reference_name` are always populated. Widening the alias would have changed a
published value rather than added one — another reason not to read it.

No field was removed or renamed, so today's build is unaffected. `sales_order`
will be removed only in a coordinated, separately approved breaking change once
the SPA has moved off it.

---

## 3. Retry after a failed or abandoned payment

Same token, same Payment Request, same Sales Order. Call
`process_payment` again with the chosen method.

* No new Sales Order and no new Payment Request is created.
* The provider-order claim and recovery guarantees are unchanged.
* A failed or abandoned attempt contributes **nothing** to
  `money.collected_amount`.

UX: `Payment was not completed` → `Try Again`.

---

## 4. Pending Payments / Pay Now (new)

`GET /api/method/yob_storefront.api.order.get_pending_payments`
→ `data: PendingPaymentEntry[]`

```ts
interface PendingPaymentEntry {
  payment_request: string;
  reference_doctype: 'Sales Order' | 'Sales Invoice' | 'Cart';
  reference_name: string;
  date: string | null;
  currency: string;
  requested_amount: number;
  collected_amount: number;
  remaining_amount: number;
  collection_status: string;
  payable: boolean;
}
```

Authenticated, and scoped to the caller's own Customer by the server. **No token
is in this response** — a list may be cached or logged.

`POST /api/method/yob_storefront.api.order.get_payment_link`
with `{ payment_request }` → `{ payment_request, token, payment_url,
remaining_amount, currency }`.

`payment_url` is the **relative** path `/payment/<token>`, exactly like
`proceed_to_payment` returns. Route to it; do not build an absolute URL in the
SPA.

Behaviour worth knowing:

* it opens the **same** obligation — never a second Payment Request or Sales
  Order;
* an expired credential is **rotated** on that same obligation, so a Pay Later
  order from last week is payable again;
* `order_not_found` is returned identically for an unknown request and for one
  belonging to another Customer.

Suggested placement: an account/orders section, plus a badge where an order row
has an unpaid obligation.

---

## 5. Pay Later

Unchanged for the cart: it commits the order and leaves the obligation unpaid
with a usable link. Display it as **Awaiting Payment**, and make it findable
through Pending Payments.

It is **not offered** for a backend Sales Order or Sales Invoice request — the
server simply does not return it in `payment_methods`, so no client branch is
needed.

---

## 6. Known exposure the SPA will need to help close

The **cart** branch still publishes `build_cart_response(cart)`, which is the
whole Cart document plus contact and address records — including internal
docnames. That predates this phase and the deployed SPA reads those keys, so it
was deliberately left alone.

The backend projections start clean. Tightening the cart payload is a
**coordinated** change: the SPA must first move to `customer_name` and to a
formatted address block, after which the backend can stop publishing docnames.
Worth scheduling.

---

## 7. What has NOT changed

* `proceed_to_payment` — same request, same response, same relative
  `/payment/<token>`.
* Cart, pricing, catalogue, address and contact endpoints.
* Every published error code. No new code was introduced in this phase.

Razorpay initiation and `verify_payment` payloads gained two fields and lost
none — see §2b. Existing readers are unaffected.
