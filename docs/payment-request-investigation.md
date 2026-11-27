# Payment Request as the Common Public-Payment Object — Investigation

**Investigation only. No code was changed, nothing was committed, no site was
migrated, production was not touched.**

Authority: committed source at `yob_storefront 3a769e7` · `yob_auth a5528ea` ·
`yob_core 4c85391`, with ERPNext **16.52.1**, Frappe **16.53.0**, Payments
`version-16`, India Compliance 16.11.0 as installed on this bench. Live
read-only evidence from `test.localhost` and `yob.localhost`, the latter holding
three real Razorpay Test Mode payments.

---

## A. Current Cart → Payment architecture

Exact order of events. Every step is a source reference, not a recollection.

| # | Step | Where |
| --- | --- | --- |
| 1 | Buyer's **Draft Cart** exists, with items, `contact_person`, `billing_address` (+ `shipping_address` when `is_shippable`) | `api/checkout.py:50-105` |
| 2 | `proceed_to_payment` locks the Cart row `FOR UPDATE`, **then** reloads it | `api/checkout.py:69-71` |
| 3 | Authoritative reprice, and the Cart **is saved** | `api/checkout.py:113-114` |
| 4 | `issue_checkout_credential` — still under the lock | `payment_request_service.py:390` |
| 5 | Fingerprint of the canonical Cart snapshot; candidate lookup by `custom_cart` | `payment_request_service.py:408-409`, `455-500` |
| 6 | **A Draft Sales Order is created** inside `trusted_execution()` | `payment_request_service.py:558` → `order_service.create_sales_order_from_cart` |
| 7 | Document-specific read `DocShare` on that order for the processor | `payment_request_service.py:595-644` |
| 8 | The **Payment Request is inserted**, referencing that Sales Order | `payment_request_service.py:573-591` |
| 9 | Response carries `payment_url = "/payment/<token>"` — **a relative path, no host** | `api/checkout.py:125` |

### What the Payment Request holds at issuance

```
reference_doctype          "Sales Order"      <- from birth, since Phase 32C
reference_name             this attempt's Draft SO
party_type / party         "Customer" / cart.customer
grand_total / currency     equal to the Cart, asserted before insert
docstatus                  0  (Draft — never submitted)
status                     "Draft" (set by ERPNext's own validate())
outstanding_amount         0.00 — NEVER POPULATED (see V)
custom_cart                the Cart  (provenance + candidate grouping key)
custom_source_fingerprint  sha256 of the canonical Cart snapshot
custom_checkout_token      secrets.token_urlsafe(32)  (256 bits, UNIQUE index)
custom_checkout_expiry     now + 1 hour  (CHECKOUT_TOKEN_TTL)
custom_committed_at        NULL until the Cart is closed
custom_provider_claim_at   NULL until a provider create is claimed
payment_url                NULL  (native field, never set by YOB)
```

**Why the reference is a Sales Order and not the Cart:** ERPNext 16.52.1
enforces `ALLOWED_DOCTYPES_FOR_PAYMENT_REQUEST` in `validate_reference_document()`
on every insert (`payment_request.py:24-32, 144-153`), and `Cart` is not in that
list. Its members are **Sales Order, Purchase Order, Sales Invoice, Purchase
Invoice, POS Invoice, Fees**.

**Why trusted execution is needed at issuance:** 16.52.1's
`Payment Request.validate()` calls `ref_doc.check_permission("read")`, and a
storefront buyer deliberately holds no Sales Order read. Hence the processor
identity plus the per-document DocShare.

### Public surface

Three `allow_guest=True` endpoints, and only three (`api/payment.py:1-26`):

| Endpoint | Authorised by |
| --- | --- |
| `get_checkout_data(token)` GET | the 256-bit checkout token |
| `process_payment(token, payment_method)` POST | the same token |
| `verify_payment(order_id, payment_id, signature)` POST | **Razorpay HMAC**, not a token; finds the PR by `custom_razorpay_order_id` |

`resolve_checkout_token` (`payment_request_service.py:66-139`) is the single
token primitive: rejects blank before querying, requires **exactly one** match
(logs and fails closed on duplicates), enforces `custom_checkout_expiry`,
requires `reference_doctype`/`reference_name`, and refuses `status in ("Paid",
"Cancelled")` or `docstatus == 2`.

### Page rendering, by phase

`get_checkout_data` branches on **`custom_committed_at`**, not on the reference
(`api/payment.py:163-170`):

* **not committed** → `_cart_checkout` → `validate_payment_request_source_current`
  (compare-only; reprices the Cart in memory under `trusted_execution()`, never
  saves) → `build_cart_response(cart)` + `amount`/`currency` **from the Payment
  Request** + eligible methods.
* **committed** → `_sales_order_checkout` → `validate_sales_order_source` →
  `payment_view.payment_summary(pr)` → the Sales Order projection.

### Payment-method lookup

`get_eligible_payment_methods(customer, company, amount)`
(`payment_method_service.py:43-91`) — one authority, used by the authenticated
list, the public page and the authoritative re-check in `process_payment`.
Assignment targets are a Select of **Company / Customer Group / Customer**; an
assignment with none set is unrestricted; falsy min/max means "no bound".

### Razorpay initiation

`process_payment` → eligibility re-check → advisory staleness → gateway resolved
**by `Payment Method.payment_gateway`**, never by `method_code` → `preflight()`
(non-network) → `ensure_payment_request_committed` → **`frappe.db.commit()`
(durability boundary)** → `gateway.prepare_payment(Obligation(pr, so))` →
durable creation claim in `custom_provider_claim_at` → Payments controller
`create_order` → `custom_razorpay_order_id` stored.

### Pay Later

`process_pay_later` (`api/payment.py:495-522`). The local commitment **is** the
whole transaction. The Payment Request is deliberately **not** marked Paid, not
cancelled, and **its checkout credential is left live** so a later "Pay Now"
against the same order still works. It answers `payment_status: "Unpaid"`.

### What marks the obligation settled

`verify_payment` → `payment_service.process_success_payment` (`:226-395`):
HMAC verify → PR by provider order id → idempotency guard → `validate_sales_order_source`
→ fetch the provider order and payment → assert `order.status == "paid"`,
`payment.status == "captured"`, payment belongs to the order, currency matches,
and **both amounts equal `pr.grand_total * 100`** → write a `Razorpay Payment
Log` → then one narrow `db.set_value`:

```
transaction_date = today,  mode_of_payment = "Razorpay",
custom_razorpay_payment_id / _signature / _status / _response,
status = "Paid",
custom_checkout_token = NULL,  custom_checkout_expiry = NULL
```

### Terminal state of each document

| Document | After a successful payment |
| --- | --- |
| **Cart** | `status = "Ordered"`, `sales_order`, `ordered_on`, `checkout_by` (set at commitment, `commitment_service.py:289-293`) |
| **Sales Order** | **still Draft, docstatus 0, never submitted** (verified live: 5/5 orders on `yob.localhost`) |
| **Payment Request** | **still Draft (docstatus 0)** with `status = "Paid"`, provider ids, `outstanding_amount` still `0.00`, token revoked |
| **Payment Entry** | **none — zero exist on either site** |

---

## B. Does a Sales Order already exist when the buyer reaches `/payment/<token>`?

**Yes. A Draft Sales Order (docstatus 0) always exists before the buyer ever
opens the link**, and has since Phase 32C.

It is created at **Proceed**, inside `_create_payment_request`
(`payment_request_service.py:525-592`, order build at `:558`), because the
Payment Request cannot be inserted without an allowed reference. Commitment
later creates **nothing**: it loads that same order and explicitly refuses to
rebuild it —

> "The Sales Order is NOT created here any more. … Loading it rather than
> rebuilding is the whole point: a second build could price differently and
> would silently become a second order for one obligation."
> — `commitment_service.py:266-277`

What commitment does add is `Cart.status = "Ordered"` and
`custom_committed_at`. So the two phases are:

```
Proceed      -> Draft SO + PR + token           (custom_committed_at IS NULL)
process_payment -> Cart closed, custom_committed_at stamped
```

Live confirmation: `ACC-PRQ-2026-00009` on `yob.localhost` references
`SAL-ORD-2026-00006` (Draft) with `custom_cart = CART-2026-11-0001` and
`custom_committed_at = 2026-11-05 16:34`.

---

## C. Native ERPNext Payment Request behaviour (16.52.1, as installed)

### What it may reference

`Sales Order`, `Purchase Order`, `Sales Invoice`, `Purchase Invoice`,
`POS Invoice`, `Fees` — `payment_request.py:24-32`. Enforced on every insert.

### Amount, outstanding, currency

| | |
| --- | --- |
| **Payable amount of the reference** | `get_amount(ref_doc, payment_account)` — Sales Order: `(rounded_total or grand_total) − advance_paid`; **Sales Invoice: `outstanding_amount`** (`:881-925`) |
| **Over-request guard at creation** | `validate_payment_request_amount` — `sum(outstanding of other SUBMITTED PRs) + this.grand_total > ref_amount` ⇒ throw (`:179-206`). **Skipped entirely when `ref_doc.order_type == "Shopping Cart"`** |
| **New PR amount, native flow** | `get_amount(ref_doc) − get_existing_payment_request_amount(ref_doc)` ⇒ a second PR is created for the **remainder** (`:703-722`) |
| **`outstanding_amount`** | set **in `before_submit` only**, to `grand_total` (`:240-258`). Form field is `depends_on: doc.docstatus === 1` |
| **Currency** | from the reference; must match the gateway account's account currency (`:208-213`) |
| **Party** | `party_type` default Customer, `party` from `ref_doc.customer` (`:775`) |

### Status lifecycle

Vocabulary: `Draft, Requested, Initiated, Partially Paid, Payment Ordered, Paid,
Failed, Cancelled`.

```
insert        -> "Draft"                        (validate(), :112-115)
before_submit -> "Requested" (Inward)           :263-265
Payment Entry -> "Partially Paid" / "Paid"      :1030-1092  <- THE authority
on_cancel     -> "Cancelled"                    :314-317
on_discard    -> "Cancelled"                    :109-110
set_failed    -> "Failed"                       :520
```

**The authoritative paid-state mechanism** is
`update_payment_requests_as_per_pe_references`, called from
`Payment Entry.on_submit`/`on_cancel` (`payment_entry.py:332-335`) and from
`accounts/utils.py:1096-1100`:

```python
new_outstanding = pr.outstanding_amount - ref.allocated_amount   # or + on cancel
if new_outstanding == pr.grand_total:   status = "Requested"
elif new_outstanding == 0:              status = "Paid"
elif new_outstanding > 0:               status = "Partially Paid"
if not cancel and new_outstanding < 0:  throw("allocated amount is greater
                                              than the outstanding amount")
```

So: **paid-ness is a function of Payment Entry allocations recorded on
`Payment Entry Reference.payment_request`.** The link field exists natively
(`payment_entry_reference.json` → `payment_request`, `payment_request_outstanding`).

### Partial payment, multiplicity, cancellation

* **Partial payment is native** — `Partially Paid` + a decreasing
  `outstanding_amount`.
* **Several Payment Entries may satisfy one Payment Request** — the updater
  comments "to handle same payment request for the multiple allocations" and
  accumulates per reference row. One PE may also split one PR across several
  reference rows (`_allocate_payment_request_to_pe_references`, `:562-619`).
* **Several Payment Requests may exist for one document** — that is the designed
  flow; the creation guard keeps their total within the payable amount, and
  `cancel_old_payment_requests` (`:943-966`) cancels submitted `Draft`/`Requested`
  PRs for Shopping-Cart-origin orders when no Integration Request is Authorized/
  Completed.
* **Cancellation** — `on_cancel` runs `check_if_payment_entry_exists()` first:
  a PR whose status is `Paid` and which has a Payment Entry against the same
  reference **cannot be cancelled** (`:526-535`).
* **`set_as_paid()`** (`:373-382`) → `create_payment_entry()` → a real, submitted
  Payment Entry, with `make_sales_invoice` optionally raising the invoice.

### Native Desk creation from Sales Order / Sales Invoice

`erpnext.accounts.doctype.payment_request.payment_request.make_payment_request`
(whitelisted, `:619`), called from the shared transaction controller
(`public/js/controllers/transaction.js:485-534`) and reachable from both the
**Sales Order** and **Sales Invoice** forms. It checks
`has_permission("Payment Request", "create")` **and** read on the reference,
reuses an existing **draft** PR for that reference if one exists (`:723-734`),
and honours `Accounts Settings.create_pr_in_draft_status` / the `submit_doc`
argument.

**YOB does not need to replace this.** It is permission-guarded, it computes the
remaining amount natively, and it already supports both source documents.

---

## D. Why the backend Payment Request link uses the Frappe host

Fully traced, and it is **native ERPNext/Payments behaviour, not YOB's**:

| Question | Answer |
| --- | --- |
| Which field | `Payment Request.payment_url`, a **stored** `Data` field, `read_only: 1`, not hidden |
| Which method | `set_payment_request_url()` → `get_payment_url()` (`payment_request.py:337-371`) |
| When | **`before_submit` only**, and only when `payment_account` **and** `payment_gateway` are set, `payment_request_type == "Inward"` and `payment_channel != "Phone"` (`:266-275`) |
| Who builds the string | the **gateway controller**. Razorpay: `return get_url(f"./razorpay_checkout?token={integration_request.name}")` (`razorpay_settings.py:327-333`) |
| Which host | `frappe.utils.get_url()` → `conf.host_name or conf.hostname` → else the **current request's host** (`allow_header_override`) → else `protocol + frappe.local.site` → else `Website Settings.subdomain` → else `http://127.0.0.1` (`frappe/utils/data.py:1964-2006`) |
| Stored or computed | **stored**, once, at submit time |

So the link is `<Desk host>/razorpay_checkout?token=<Integration Request>` —
Frappe Payments' **server-rendered** checkout page, which
`docs/context.md` already records as intentionally unused by YOB.

**Why it cannot be copied from the form today:** on this bench
`conf.host_name` is `None`, `Website Settings.subdomain` is empty, and on every
YOB Payment Request `payment_url` is **NULL** (verified live, 10/10 rows) because
YOB never submits the document, never sets `payment_gateway` and never sets
`payment_account`. The field renders empty. The form offers only *Resend Payment
Email* (submitted, Inward) and *Create Payment Entry* (**Outward only**) —
`payment_request.js:34-80`. There is **no copy button and no hidden copyable
field**.

**YOB's own link** is never stored at all: `proceed_to_payment` returns the
relative string `/payment/<token>` and the SPA resolves it against its own
origin (`api/checkout.py:125`). Nothing in the backend knows the public host.

---

## E. Current YOB token assumptions — every "this came from a Cart"

Audited by reading each consumer. The token layer is **already generic**; the
Cart assumptions are concentrated in exactly one branch.

| Component | Cart-dependent? | Detail |
| --- | --- | --- |
| `custom_checkout_token` / `_expiry` | **No** | plain fields on the PR, unique index, 1 h TTL |
| `resolve_checkout_token` | **No** | token → PR, expiry, `reference_doctype`/`reference_name` present, not Paid/Cancelled/cancelled. Never mentions Cart |
| `get_checkout_data` dispatch | **Partly** | branches on `custom_committed_at`; **a PR with neither `custom_committed_at` nor `custom_cart` falls into the Cart branch** |
| `_cart_checkout` → `validate_payment_request_source_current` | **YES — hard** | requires `custom_cart` to exist (`:186-191`), requires a fingerprint match, reprices the Cart |
| `_sales_order_checkout` → `validate_sales_order_source` | **No Cart** | but requires `pr.reference_doctype == "Sales Order"` and `same_money(pr.grand_total, so.grand_total)` — i.e. **the PR must equal the order's full total** |
| `payment_view.payment_summary` | **No** | already a dispatcher with a Cart summary and a Sales Order summary |
| `_source_context` | **No Cart** | customer from `pr.party`; company from the SO (or legacy Cart) |
| Payment-method eligibility | **No** | takes `(customer, company, amount)` |
| `ensure_payment_request_committed` | **YES — hard** | `if pr.reference_doctype != "Sales Order" or not pr.custom_cart: …` (`commitment_service.py:110`) |
| `issue_checkout_credential` / `_usable_candidates` | **YES — by design** | selects by `custom_cart`; a committed attempt is never a candidate |
| Razorpay driver | **No Cart at all** | reads `obligation.payment_request` only; `amount_minor`, `currency`, `reference` all from the PR; never reads `obligation.sales_order` (verified by grep) |
| `process_success_payment` | **No Cart** | provider order id → PR → `validate_sales_order_source` |
| `process_pay_later` | **No Cart** | but is called only after `ensure_payment_request_committed`, which demands one |
| DocShare | Cart-independent | granted on the attempt's SO because `PaymentRequest.validate()` reads the reference |

**Verdict:** a manually created Payment Request **cannot** use `/payment/<token>`
today — but only because of three specific gates: it has no token, it would be
routed to `_cart_checkout` (which demands `custom_cart`), and
`ensure_payment_request_committed` demands a Cart. Everything downstream of
those — eligibility, Razorpay, verification, settlement — is already
Cart-agnostic.

---

## F. Sales Order support — feasibility

**Feasible, and the smallest of the three cases.** The committed-phase code path
is already a Sales-Order payment page.

What already works unchanged: token resolution, `validate_sales_order_source`,
`payment_view._sales_order_summary`, `_source_context` (company from the SO),
eligibility, the Razorpay driver, verification and settlement.

What blocks it:

1. **No token.** Backend PRs get none (see K).
2. **Routing.** `get_checkout_data` sends anything without `custom_committed_at`
   to the Cart branch. A backend PR has no Cart, so it answers
   `cart_not_found` (404). Needs an explicit third case, keyed on provenance
   rather than on the absence of a Cart.
3. **`ensure_payment_request_committed` demands a Cart.** For a backend PR there
   is nothing to commit — the order already exists and is the merchant's, not an
   attempt snapshot. It must be skipped, not satisfied.
4. **`same_money(pr.grand_total, so.grand_total)`** in
   `validate_sales_order_source` forbids a **partial** request against an order.
   That rule is correct for a cart attempt (obligation ≡ snapshot) and wrong for
   a backend deposit request. It must become source-aware, not relaxed globally.
5. **Draft vs submitted.** A backend Sales Order is normally **submitted**; YOB's
   attempt orders are Draft. The projection already publishes `docstatus`, so
   this is a display concern — except for accounting (see AC).
6. **DocShare.** Needed only because the processor reads the reference during
   `PaymentRequest.validate()` (i.e. at *insert*). For a PR created by an admin
   in Desk, the admin's own permissions satisfy that check and **no DocShare is
   required at creation**. A share is still needed if a *public* request path
   ever loads the order under the processor identity.

---

## G. Sales Invoice support — feasibility

**Feasible, and in accounting terms it is the *strongest* of the three** — but it
needs the most new projection code.

Natively favourable:

* `Sales Invoice` is in `ALLOWED_DOCTYPES_FOR_PAYMENT_REQUEST`.
* `get_amount()` for an invoice returns **`outstanding_amount`** — ERPNext's own
  definition of what is still payable.
* An invoice is **submitted**, so — unlike YOB's Draft Sales Order — a real
  **Payment Entry can be allocated against it** (`payment_entry.py:750-753`
  throws for any reference with `docstatus != 1`). Invoice-origin payments can
  therefore be made fully accounting-correct with native machinery.
* `create_payment_entry()` already handles `Sales Invoice` (`party_account =
  ref_doc.debit_to`).

What must be built:

1. A `_sales_invoice_summary` projection (invoice number, posting/due date,
   lines, total, paid, outstanding, requested) — `payment_view.py` has no
   invoice branch; `SUPPORTED_SOURCES = ("Cart", "Sales Order")`.
2. `_source_context` must learn `Sales Invoice` for `company`.
3. `validate_sales_invoice_source`, the invoice analogue of
   `validate_sales_order_source`: exists, not cancelled, party matches, currency
   matches, **and an outstanding-aware amount rule instead of equality**.
4. The outstanding-drift rule (see AB) — an invoice's outstanding can change
   after the link is issued, which a Sales Order attempt can never do.
5. `is_return` / credit-note invoices must be refused as payment sources.

No Sales Invoices exist on either dev site (verified: count 0), so none of this
has live evidence yet — it is a reading of the installed code.

---

## H. Recommended public-page data model

One envelope, one discriminator, **three explicit projections**. Never
`doc.as_dict()`.

```
GET /api/method/yob_storefront.api.payment.get_checkout_data?token=…

{
  "source_kind": "cart" | "sales_order" | "sales_invoice",
  "reference":   { "doctype": …, "name": …, "date": …, "due_date": … },
  "customer_name": "Display Name only",
  "currency": "INR",
  "items": [ { item_code, item_name, quantity, uom, rate, amount } ],
  "totals":  { "net_total", "tax_total", "grand_total" },
  "money":   { "document_total", "document_outstanding",
               "requested_amount", "paid_against_request",
               "payable_now" },
  "state":   { "status", "payable": bool, "reason": "…" },
  "payment_methods": [ … ]        // present only when payable
}
```

`money` is the heart of it, and §16/AB fixes its arithmetic.

### Sensitive fields that must never leak to a token holder

Already partly leaking today (`payment_view._cart_summary` publishes
`customer`, `company`, `billing_address`, `shipping_address`,
`contact_person` — all **docnames**):

| Never expose | Why |
| --- | --- |
| Internal docnames of Customer / Company / Address / Contact | they are enumerable identifiers for other APIs; a display name is enough |
| Cost, margin, valuation, `base_*` company-currency fields | commercial data |
| `custom_source_fingerprint`, `custom_checkout_token`, `custom_provider_claim_at` | internal control state; the fingerprint is a hash of priced state |
| Full `custom_razorpay_response`, signatures, `gateway_response` | raw provider payloads |
| Other Payment Requests, other invoices, `advance_paid`, customer ledger | the token authorises **one** obligation |
| Item-level tax account heads, `item_tax_template` | chart-of-accounts leakage |
| `email_to`, `contact_email`, `contact_mobile`, full address lines | PII the payer may not be entitled to; print only what a receipt needs |

Recommendation: publish **`customer_name`, not `customer`**; publish an address
only as a formatted block when it is genuinely needed (it currently is not), and
never its docname.

---

## I. Recommended canonical storefront URL configuration

### What exists today

| Candidate | Live value | Verdict |
| --- | --- | --- |
| `YOB Store Settings.store_domain` | `storefront.local` — **scheme-less host** | Read **only** as an echo in `cms.get_config` (`api/cms.py:43`). Cannot express scheme or port; it is a published API field, so re-defining its meaning is a contract change |
| `YOB Application.domains` | `storefront.local` | **Security** allow-list for `X-YOB-Original-Host`; host-only, multi-valued, no scheme |
| `YOB Application.allowed_origins` | 3 dev origins incl. `http://localhost:4200` | **Security** allow-list; scheme-explicit but deliberately plural and includes dev origins — picking "the first one" would email a customer a `localhost` link |
| `frappe.conf.host_name` | `None` | the **Desk** host; this is the bug |
| Angular `environment.api.methodBasePath` | `/api/method/` (relative) | the SPA has **no** absolute URL to offer |

### Recommendation — **Option C**

Add one explicit field, e.g. `YOB Store Settings.public_base_url`, holding a
**complete absolute origin**: `https://order.shayona360.com`.

Why not the others:

* **A** (`store_domain`) — scheme-less, and already published with a different
  meaning. Deriving `https://` from it is the same class of guess that
  `is_origin_allowed` refuses by design.
* **B** (`YOB Application.domains` + https) — conflates **authorisation** with
  **link generation**. `domains` answers "may a request from this host use the
  application"; a canonical URL answers "where do I send a customer". They are
  legitimately different: several hosts may be allowed while exactly one belongs
  in an email. Phase 32I's conclusion that a scheme must never be inferred
  applies verbatim.
* **D** — nothing cleaner exists; the SPA is relative and Frappe's own
  `host_name` is the wrong host by construction.

Validation rules for the new field: required scheme (`http`/`https`), no path,
no query, no fragment, no trailing slash, refuse `//host`, and warn (not refuse)
on `http` outside localhost. Link building must be a **single** helper —
`public_payment_url(token)` — and must **never** consult the current request, so
a Desk-created link is identical to a storefront-created one.

Keep the two concerns separate and documented: `domains`/`allowed_origins`
remain security; `public_base_url` is the only thing that appears in a customer
link. A site-config override (`yob_public_base_url`) is worth having for
staging clones.

---

## J. Recommended Payment Request Desk UX

**One server-rendered HTML field**, not a stored URL and not a pile of
read-only copies.

```
YOB Payment
  [ HTML ]  custom_yob_payment_panel
```

* **Why HTML, not a Data field:** the link is `public_base_url + "/payment/" +
  token`. Storing the full URL duplicates `public_base_url` into every row and
  goes stale the day the domain changes. Store **only the token**; render the URL.
* **Why not a calculated `Data` field:** Frappe has no virtual Data field that
  updates on domain change without a patch; an HTML field is computed per view.
* **Buttons:** `Copy Link` and `Open Payment Page` inside the HTML panel; a
  `Generate YOB Payment Link` form button only while none exists and the request
  is payable (see K).
* **Only while payable:** show the link when `payable_now > 0`; otherwise show
  the status summary and no link.
* The same panel carries the **Payment Status** block (see Z) — one section,
  one server call, one source of truth.

**On Sales Order and Sales Invoice:** add a small *connections*-style indicator
listing that document's Payment Requests with status and amount, each linking to
the Payment Request. Do **not** render the public link on the transaction form:
one document may carry several requests, and showing "the" link there invites
sending the wrong one.

Implementation shape: one whitelisted, permission-guarded Desk method (the
established `yob_storefront/desk/` pattern, as used by
`desk/storefront_users.py`), returning the panel data; `doctype_js` for the
rendering. No new source of accounting truth.

---

## K. Token-generation strategy for backend Payment Requests

### Recommendation — **explicit action + lazy idempotent creation (B + D)**

A permission-guarded **`Generate YOB Payment Link`** action on the Payment
Request, which creates the token if absent and returns it; the Desk panel calls
the same method, so the first copy also mints it.

| Option | Verdict |
| --- | --- |
| A — hook every PR creation | **Refuse.** Data Import, bulk imports, API-created PRs, subscriptions and every historical row would silently become publicly payable. A token is a bearer credential; minting one must be a deliberate act |
| C — on submit | Better than A, still implicit: submission is an accounting act, not a decision to publish a public link |
| **B + D** | **Recommended.** Explicit, auditable, idempotent, zero side effects on native flows |
| E | — |

Rules:

* **Preconditions:** `payment_request_type == "Inward"`, `docstatus == 1`
  (submitted — so `outstanding_amount` is real), `status not in (Paid,
  Cancelled, Failed)`, reference exists and is not cancelled, `payable_now > 0`.
* **Idempotent:** an existing live token is returned, never replaced. A
  **rotation** is a separate, explicit action and must be logged.
* **Expiry:** the 1-hour cart TTL is wrong for an emailed invoice link. Use a
  configurable, longer default (7–30 days) **for backend-origin requests only**,
  and keep 1 hour for cart attempts. Expiry must be refreshable by the admin
  without changing the obligation (today's `_rotate_credential` already does
  exactly this).
* **Cancelled/Paid requests:** revoke the token (set NULL), exactly as
  settlement already does.
* **Duplicate risk:** none beyond today — `custom_checkout_token` carries a
  UNIQUE index and `resolve_checkout_token` fails closed on multiplicity.
* **Backfill:** **none.** Do not mint tokens for historical Payment Requests.
  Existing unpaid backend requests stay native until an administrator clicks
  Generate.

---

## L. Payment lifecycle / partial-payment rules

`/payment/<token>` should become a **persistent status page**; payment actions
appear only when payment is genuinely allowed.

| Condition | Page | Actions | Rule owner |
| --- | --- | --- | --- |
| Unpaid, payable | full projection | methods shown | ERPNext amount + YOB eligibility |
| **Partially paid** | projection + `paid`/`remaining` | methods for the **remaining** amount | **ERPNext** (`outstanding_amount`) |
| Fully paid | receipt view (AD) | none | ERPNext |
| Cancelled PR | "this request was cancelled" | none | ERPNext |
| Token expired | "link expired, ask for a new one" | none | **YOB** |
| Reference cancelled | "no longer payable" | none | ERPNext (`docstatus == 2`) |
| Invoice outstanding reached 0 elsewhere | "already settled" | none | **ERPNext** (`get_amount`) |
| Sales Order closed / over-billed | "no longer payable" | none | ERPNext (`per_billed`, `status`) |
| PR amount ≠ current outstanding | projection, **payable clamped** | methods for the clamped amount | see AB |
| Provider attempt in flight | "payment in progress" | retry allowed, one claim | **YOB** (`custom_provider_claim_at`) |

**Today's behaviour differs in two ways worth noting.** `CLOSED_STATUSES` is only
`("Paid", "Cancelled")`, so a **`Partially Paid` or `Failed`** Payment Request
still resolves and would offer the **full** amount again; and a closed token
answers `checkout_token_invalid` (404/422) rather than a status page.

---

## M. Pay Later by source type

### Current behaviour, documented first

`process_pay_later` performs **no payment**. The Payment Request keeps
`status = "Draft"`, `custom_checkout_token` stays live, no Payment Entry, no
provider record; the Cart closes and the Draft Sales Order stands. The response
says `payment_status: "Unpaid"`. It is an **order-placement acknowledgement with
deferred payment** — nothing financial happens.

### Recommendation

| Source | Pay Later | Reasoning |
| --- | --- | --- |
| **Cart / storefront checkout** | **Keep** | this is its meaning: place the order now, pay later. Behaviour unchanged |
| **Backend Sales Order** | **Hide by default**, merchant-configurable | the order already exists; "Pay Later" would acknowledge nothing new. A merchant who wants it should opt in per Payment Method Assignment |
| **Backend Sales Invoice** | **Hide — strongly** | an invoice already *is* the deferred-payment instrument with its own due date. Offering "Pay Later" on an invoice link implies a credit decision the storefront has not made, and changes no document |

Implementation note: this is already expressible without new concepts —
eligibility is decided by `Payment Method Assignment`, so the cleanest rule is a
**source-kind filter applied in `get_eligible_payment_methods`** (one extra
argument), not a special case inside `process_pay_later`. Do not duplicate
eligibility logic.

---

## N. Razorpay compatibility

**The driver needs no change.** Verified by reading it: it reads
`obligation.payment_request` only, and **never** `obligation.sales_order`
(checked by grep across `razorpay_gateway.py`).

| Concern | Today | Generic PR |
| --- | --- | --- |
| amount | `Obligation.amount_minor` from `pr.grand_total`, Decimal-safe | unchanged — but must become **`payable_now`**, not `grand_total`, for partial requests |
| currency | `pr.currency` | unchanged |
| customer | `pr.party` | unchanged |
| reference / idempotency | `receipt_for_payment_request(pr.name)` + durable claim in `custom_provider_claim_at` | unchanged |
| callback | `verify_payment` finds the PR by `custom_razorpay_order_id` | unchanged |
| webhook | not implemented (documented gap) | unchanged |
| settlement | `validate_sales_order_source(pr)` — **Sales-Order-only** | **must dispatch** on `reference_doctype` |

So exactly two changes: the amount source becomes the computed payable amount,
and settlement's source validation becomes a dispatcher. One real consequence:
**one Payment Request can hold only one `custom_razorpay_order_id`**, so partial
payments against a single request need either per-attempt provider records or a
rule that a request is paid in one go. The simplest safe answer is the latter
(see §25/AA).

---

## O. Security / permission impact

| Area | Assessment |
| --- | --- |
| **Token entropy** | `secrets.token_urlsafe(32)` = 256 bits. Unchanged and sufficient |
| **Guessing** | infeasible; `resolve_checkout_token` is a single indexed equality lookup with one answer for every failure mode |
| **Lifetime** | 1 h today. A longer backend TTL is a real (accepted) widening — bound it, make it configurable, and keep rotation available |
| **Replay** | settlement revokes the token and the idempotency guard distinguishes "same payment re-verified" from "second payment" |
| **Paid/cancelled replay** | refused today via `CLOSED_STATUSES`; a status page must not reintroduce payability |
| **Reference leakage** | the real risk of this feature. Mitigation is the explicit projection in H, never `as_dict()` |
| **Cross-tenant** | the token binds **one** PR; the party comes from `pr.party`. Never accept a customer, invoice or amount from the request |
| **Amount tampering** | amount is server-derived; Razorpay's response is checked against it to the paise |
| **Backend PRs without Cart ownership** | this is the new surface. The guard is that only an administrator with `Payment Request: create` + reference read can mint a token (K), and the token authorises payment **only** |
| **DocShare for generic PRs** | **not needed at creation** — the admin's own permission satisfies `validate()`. Needed only if a public path loads the reference under the processor identity. Do not grant it speculatively |
| **New processor DocPerms** | **probably none for Sales Invoice**, because no repricing happens: there is no Cart to recalculate, so `get_item_details` is never reached. If any read is required, add it per-document via DocShare, never as a role grant |

**Explicitly reject:** granting Guest, the buyer role, or the processor blanket
`read` on Sales Order, Sales Invoice, Payment Request or Customer. Trusted
server-side projection is the whole design.

---

## P. Backward compatibility

| Existing data | Treatment |
| --- | --- |
| Cart-generated PRs, unpaid, live token | unchanged. The Cart branch must keep its exact semantics |
| Cart-generated PRs, paid | unchanged; token already NULL |
| Legacy `reference_doctype = "Cart"` rows (2 live: `test` ACC-PRQ-2026-00001, `yob` 00001–00004) | still handled by `payment_view`'s Cart branch. Keep |
| Pre-32C paid rows with no `custom_cart`/`custom_committed_at` (`yob` 00005, 00007) | history only; token NULL. Must not be minted a new token |
| Backend-created SO/SI PRs | **remain native** until an administrator clicks Generate Link |
| Paid / cancelled historical PRs | never auto-tokenised |

No patch, no backfill, no migration of existing rows is recommended. The feature
is additive and opt-in per document.

---

## Q. Files that would need to change

| File | Change |
| --- | --- |
| `yob_storefront/install.py` | new custom fields: the HTML panel; possibly `custom_public_token_expiry_days`. No new store of accounting state |
| `yob_storefront/yob_storefront/doctype/yob_store_settings/*` | `public_base_url` + its validation |
| `yob_storefront/utils/` (new `public_url.py`) | the single `public_payment_url(token)` helper |
| `services/payment_request_service.py` | source-aware `validate_*`; a generic `issue_public_credential(pr)`; keep `issue_checkout_credential` for carts untouched |
| `services/payment_view.py` | `_sales_invoice_summary`; harden all three projections per H; extend `SUPPORTED_SOURCES` |
| `services/payment_source.py` | unchanged (Cart fingerprints only) |
| `api/payment.py` | three-way dispatch in `get_checkout_data`; skip commitment for non-Cart PRs; payable-amount derivation |
| `services/commitment_service.py` | early-return for non-Cart PRs (no Cart to commit) |
| `services/payment_service.py` | settlement dispatch by `reference_doctype`; **Payment Entry creation decision** (AC) |
| `services/payment_method_service.py` | optional `source_kind` argument for Pay Later filtering |
| `integrations/gateways/razorpay_gateway.py` | **no change** (amount already comes from the PR) |
| `yob_storefront/desk/payment_request.py` (new) | permission-guarded panel + Generate/Copy/Open |
| `yob_storefront/public/js/payment_request.js` (new) + `hooks.py` | the Desk panel |
| Angular `domains/payment/*` | render three source kinds, the money block, and the post-payment status page |
| `frontend-api-handoff/openapi.json` + `ERROR-CODES.md` | published contract; `test_response_contract` enforces this |

---

## R. Tests that would be required

Grouped the way this repository already groups them.

**Public projection** — one test per source kind that the response contains
exactly the published keys; a **leak test** asserting no docname, `base_*`,
fingerprint, token, signature or provider payload appears in any projection
(the pattern of `test_response_contract`).

**Token** — generic issuance is idempotent; no token without the explicit
action; preconditions enforced; rotation changes only the credential; a
cancelled/paid PR's token is revoked; blank/duplicate/expired handling for
backend PRs (mirroring the existing token tests).

**Routing** — a PR with no Cart and no `custom_committed_at` reaches the SO
branch (today it answers `cart_not_found`); a Cart PR still reaches the Cart
branch; a Sales Invoice PR reaches the invoice branch; a foreign reference is
refused.

**Money** — the AB formula: full request, partial request, outstanding reduced
elsewhere, outstanding reached zero, over-request refused, currency mismatch,
and **the over-collection case: two live links for one invoice must not both
collect the full outstanding**.

**Lifecycle** — every row of the L table, each asserting *no payment action* is
offered when not payable.

**Pay Later** — available for Cart, hidden for invoice-origin, and that nothing
financial changes in either case.

**Razorpay** — a Sales-Invoice-origin PR produces a provider order with the
right amount; settlement dispatches on the reference; the existing claim and
recovery tests must still pass unchanged.

**Cart regression (must not weaken)** — the whole existing suite: unchanged-cart
idempotency, changed-cart replacement, expiry rotation, provider retry,
DocShare, three-way amount parity, `test_proceed_to_payment_buyer` (18),
`test_payment_lifecycle`, `test_payment_cutover`, `test_commitment`,
`test_gateway_preflight`, `test_public_payment_authorization`.

**Permissions** — Guest gains nothing; the buyer gains nothing; the processor
gains no new DocPerm; the Desk methods refuse a non-administrator (the
`StorefrontUserPermissionCase` pattern).

**Accounting (if AC is adopted)** — a Payment Entry is created, allocated to the
right PR, sets `outstanding_amount`/`status`, and cancels cleanly.

---

## S. Side effects and risks

1. **The public page becomes an information surface.** Today a token shows a
   cart; tomorrow it shows an invoice with totals and outstanding. The
   projection is the only control — this is the highest-value review point.
2. **Longer-lived tokens** widen the replay window. Bound and rotate.
3. **Two docstatus regimes.** Cart PRs are Draft; backend PRs should be
   submitted. Any shared code must not assume either.
4. **Outstanding drift** (invoices only) is a genuinely new failure mode that
   the Cart flow never had, because a Cart attempt's order cannot be paid
   elsewhere.
5. **Partial payment vs one provider order per PR** — `custom_razorpay_order_id`
   is single-valued.
6. **`order_type` escape hatch.** ERPNext skips its over-request guard when
   `ref_doc.order_type == "Shopping Cart"`. YOB's orders are `order_type =
   "Sales"` (verified live), so the guard applies today. Anyone "helpfully"
   setting Shopping Cart would silently disable it.
7. **Draft PRs are invisible to ERPNext's own guards.** Both
   `validate_payment_request_amount` and `SO.set_advance_payment_status` count
   only `docstatus == 1` requests, so YOB's draft requests neither constrain nor
   inform native accounting.
8. **If accounting is added**, submitting Sales Orders/creating Payment Entries
   changes stock, GL and reporting behaviour — a separate, approved phase.
9. **Scope creep into a parallel payment system.** The guard is: ERPNext owns
   amounts, outstanding and paid-state; YOB owns the token, the projection, the
   page and method eligibility.

---

## T. Final recommended design

**Payment Request is the canonical public-payment obligation. YOB adds a
credential and a projection; ERPNext keeps the money.**

```
          ┌─ Cart / storefront checkout ──► Draft SO ─┐
source ───┼─ backend Sales Order (submitted) ─────────┼──► Payment Request
          └─ backend Sales Invoice (submitted) ───────┘      (ERPNext-native:
                                                              amount, outstanding,
                                                              status, Payment Entry)
                                   │
                    YOB adds:      ├─ custom_checkout_token  (opaque, 256-bit)
                                   └─ custom_checkout_expiry
                                   │
   public_base_url + "/payment/" + token
                                   │
                                   ▼
            resolve_checkout_token  (one primitive, unchanged)
                                   │
                dispatch on reference_doctype + provenance
                                   │
          ┌────────────────────────┼────────────────────────┐
     cart projection        SO projection           SI projection
          └────────────────────────┼────────────────────────┘
                                   ▼
                     money block + payable_now (AB)
                                   ▼
               eligible methods (one authority, source-filtered)
                                   ▼
                  Razorpay (unchanged) | Pay Later (cart only)
                                   ▼
          settlement dispatched by source; page becomes a status page
```

Five invariants:

1. **ERPNext is the financial authority.** `get_amount()`,
   `outstanding_amount`, PR `status` and Payment Entry allocation are never
   re-implemented. YOB computes no second notion of "paid".
2. **The token authorises exactly one Payment Request**, and nothing else.
3. **Guest, buyer and processor gain no DocType permission.** Everything public
   is a trusted server-side projection.
4. **The cart path is untouched.** Its Draft-SO snapshot, fingerprint,
   supersession and parity guarantees stay exactly as they are; generic support
   is a *sibling* branch, not a generalisation of the cart branch.
5. **The canonical public URL is configuration, never the request host.**

---

## U. Suggested implementation phases

| Phase | Content | Risk |
| --- | --- | --- |
| **1** | `public_base_url` + validation + `public_payment_url()` helper. Desk panel showing the link for **existing cart-origin** PRs. No new payment source | low — one new field, read-only UI |
| **2** | Payment Request status + payment-summary panel (Z, AA). Pure read model over native fields | low |
| **3** | Explicit `Generate YOB Payment Link` + generic token issuance, **Sales Order origin only**, full amount only. Three-way routing in `get_checkout_data`; projection hardening (H) | medium |
| **4** | Persistent status page: paid / partially paid / cancelled / expired views, no payment action when not payable (AD) | medium |
| **5** | **Sales Invoice origin** + the AB payable-now formula + partial requests | medium-high — the outstanding-drift case lives here |
| **6** | **Accounting decision (AC):** Payment Entry on settlement. Requires an approved decision about submitting Sales Orders | high — real GL impact, separate approval |
| **7** | Refund/reversal display (AE), webhook ingestion, payment history table | medium |

Phases 1–2 are useful on their own and change no payment behaviour.

---
---

# Part 2 — Status visibility, audit and accounting

---

## V. Current Payment Request status behaviour

### Native fields that exist

| Field | Type | Populated by | Visible on the form? |
| --- | --- | --- | --- |
| `status` | Select (9 values) | `validate` → Draft; `before_submit` → Requested/Initiated; **Payment Entry allocation** → Partially Paid/Paid; `on_cancel`/`on_discard` → Cancelled; `set_failed` → Failed | **NO — `"hidden": 1` in `payment_request.json`** |
| `outstanding_amount` | Currency | **`before_submit` only**, then maintained by Payment Entry allocation | only when `docstatus === 1` (`depends_on`) |
| `grand_total` | Currency | at creation | yes |
| `transaction_date` | Date | YOB writes `today()` at settlement | yes |
| `mode_of_payment` | Link | YOB writes `"Razorpay"` at settlement | yes |
| `payment_url` | Data | native, `before_submit` only | yes, but always empty here |
| `failed_reason` | Data | `set_failed` | via the red intro banner |

### How ERPNext calculates it

Authoritatively, from **Payment Entry allocations**:
`Payment Entry.on_submit/on_cancel` → `update_payment_requests_as_per_pe_references`
(`payment_request.py:1030-1092`), keyed on `Payment Entry Reference.payment_request`.
`outstanding == grand_total` → Requested · `== 0` → **Paid** · `> 0` →
**Partially Paid**; an allocation exceeding the PR's outstanding is refused.

### What YOB actually does — and where it leaves state stale

| | Razorpay success | Pay Later |
| --- | --- | --- |
| **Payment Request** | `status = "Paid"` (YOB-written), `mode_of_payment = "Razorpay"`, `transaction_date`, 5 provider fields, token revoked. **`docstatus` stays 0. `outstanding_amount` stays 0.00 — never written, so it is meaningless, not "fully paid".** | **nothing at all.** `status` stays `"Draft"`, token stays live |
| **Sales Order** | **unchanged — still Draft.** Not submitted, `advance_paid` 0, `per_billed` 0, `advance_payment_status` "Not Requested" | unchanged — still Draft |
| **Cart** | `Ordered` + `sales_order` + `ordered_on` + `checkout_by` (at commitment, before the provider call) | identical |
| **Payment Entry** | **none** | none |
| **Provider record** | `Razorpay Payment Log` row with provider ids, amount, method, currency, signature, full `gateway_response`, `payment_request`, `reference_doctype/name` | none |
| **Integration Request** | created by the Payments controller during `create_order` | none |

**Live proof** (`yob.localhost`, three real Test Mode payments):

```
ACC-PRQ-2026-00005  docstatus 0  status Paid   grand_total 8910.00   outstanding 0.00
                    mode Razorpay  order_TPHDU0cw1oFANc / pay_TPHEAzKeJsH4Gz
ACC-PRQ-2026-00007  docstatus 0  status Paid   grand_total 1350.00   outstanding 0.00
ACC-PRQ-2026-00008  docstatus 0  status Paid   grand_total 19354.36  outstanding 0.00
ACC-PRQ-2026-00006  docstatus 0  status Draft  grand_total 1350.00   <- abandoned: order id, no payment id, token live
ACC-PRQ-2026-00009  docstatus 0  status Draft  grand_total 1593.00   <- Pay Later / unpaid, token live

Payment Entry count ............ 0
Sales Invoice count ............ 0
Sales Orders ................... 5, every one docstatus 0 (Draft), advance_paid 0
```

So: **`status` is the only field YOB updates, Razorpay and Pay Later behave
completely differently, and every ERPNext-native indicator of payment
(`outstanding_amount`, `advance_paid`, `advance_payment_status`, Payment Entry)
is left untouched.**

One incidental defect found while reading: `payment_service.save_razorpay_payment_log`
sets `log.status = "Received"` and settlement then sets `log.status = "Completed"`
— but **`Razorpay Payment Log` has no `status` field** (its fields are
`payment_status`, `payment_method`, `payment_amount`, …). Both writes are
silently discarded; the log's own lifecycle is not recorded. Harmless today,
misleading to a reader.

---

## W. Why paid/unpaid state is currently unclear in Desk

Four independent causes, all verified:

1. **`status` is a hidden field.** `payment_request.json` marks it
   `"hidden": 1, "read_only": 1, "in_standard_filter": 1`. It can be filtered
   on in the list view but **never appears on the form**.
2. **The form badge shows `docstatus`, not `status`.** The DocType declares no
   `states`, so Frappe's document indicator falls back to Draft / Submitted /
   Cancelled. Because YOB never submits, **every** Payment Request — paid or not
   — displays as **Draft**.
3. **`outstanding_amount` is hidden on drafts** (`depends_on:
   doc.docstatus === 1`) *and* unpopulated, so the one field that would answer
   "how much is left" is invisible and would read `0.00` anyway.
4. **There is no YOB panel.** No custom field, HTML block or button surfaces the
   token, the link, the provider ids or a derived status.

The **list view** is the only place today where the state is visible:
`payment_request_list.js` colours `doc.status` (Paid blue, Partially Paid
orange, Draft red). So an administrator sees "Paid" in a list and "Draft" on the
form — which is exactly the reported confusion.

---

## X. Razorpay payment audit trail

### Expected chain, and what actually exists

```
Payment Request              EXISTS  (status Paid, provider ids, mode_of_payment)
  → YOB token                EXISTS  (revoked at settlement — by design)
  → Razorpay order           EXISTS  custom_razorpay_order_id + Integration Request
  → Razorpay payment         EXISTS  custom_razorpay_payment_id
  → signature verification   EXISTS  but only as EVIDENCE OF HAVING RUN:
                                     custom_razorpay_signature + the fact that
                                     settlement is unreachable past a bad HMAC
  → webhook                  MISSING entirely (browser callback only)
  → Payment Entry            MISSING — none exists
  → Sales Invoice            MISSING — none created, make_sales_invoice unused
  → Sales Order              EXISTS but DRAFT; untouched by the payment
```

### What is recorded, and where

| Item | Location | Authority |
| --- | --- | --- |
| Requested amount | `PR.grand_total` | ERPNext field, YOB-written |
| Amount actually paid | `Razorpay Payment Log.payment_amount` (provider's paise ÷ 100) | **provider metadata** |
| Currency | `PR.currency`, log `currency` | both |
| Payment date | `PR.transaction_date` (date only) and the log's `creation` timestamp | the **time** exists only as `creation` |
| Customer | `PR.party`, log `customer` | ERPNext |
| Payer / user | **not recorded.** `Cart.checkout_by` holds whoever committed the cart; a public payer is `Guest` | — |
| Payment method | `PR.mode_of_payment = "Razorpay"`; log `payment_method` holds the **instrument** (card/upi/netbanking) | provider metadata |
| Gateway | `Payment Method.payment_gateway` → `Payment Gateway` | ERPNext |
| Razorpay order id | `PR.custom_razorpay_order_id` | provider |
| Razorpay payment id | `PR.custom_razorpay_payment_id` | provider |
| Signature | `PR.custom_razorpay_signature`, log `razorpay_signature` | provider |
| Raw response | `PR.custom_razorpay_response`, log `gateway_response` | provider |
| Payment Entry | **does not exist** | — |
| Refunds | **not modelled at all** | — |

**The missing link is the accounting document.** Everything up to and including
the provider payment is recorded and verifiable; nothing downstream of it is.
In accounting terms a YOB storefront payment currently leaves **no trace in the
general ledger, no receivable reduction and no receipt** — only provider
metadata and a YOB status label. The code says so itself:

> "Inspection of the pre-2B code found NO Payment Entry creation and NO Sales
> Order submission anywhere in the app … Adding payment accounting here would be
> inventing behaviour, not preserving it, so it is deliberately not added and is
> reported as a gap instead." — `payment_service.py:240-246`

**This must not be hidden behind the `Paid` label.** `status = "Paid"` currently
means *"a Razorpay payment for this exact amount was captured and
HMAC-verified"*. It does **not** mean the money is recognised in the books.

---

## Y. Pay Later status and accounting semantics

**Current behaviour, stated plainly: Pay Later is not a payment and changes no
financial state.**

```
Cart          -> Ordered, linked to the Draft Sales Order
Sales Order   -> created at Proceed, still DRAFT
Payment Request -> status "Draft", token still LIVE, no provider record
Payment Entry -> none
Response      -> { payment_method: "paylater", payment_status: "Unpaid" }
```

It is **"order committed, payment obligation acknowledged, financially
unpaid"** — and the source is explicit that this is deliberate:

> "The Payment Request stays OUTSTANDING -- deliberately not marked Paid, not
> cancelled, and its checkout credential is left usable. Choosing 'pay later' is
> a statement about timing, not a payment." — `api/payment.py:500-506`

Recommended display name for this state: **"Awaiting Payment"** (see Z), never
"Paid" and never "Processing". It must never create a Payment Entry, and the
link must stay usable so the buyer can pay later — which is exactly what it does
today.

Per source type: keep for Cart; hide for backend Sales Order (opt-in); hide for
Sales Invoice (see M).

---

## Z. Recommended backend Payment Request status UI

**One derived, calculated display status — not a stored field.**

Storing a second status would create precisely the conflicting source of truth
this repository avoids elsewhere. The native `status` already exists; it is
merely hidden and, for cart-origin rows, incompletely maintained.

### Derived status, with explicit precedence

Evaluate in order; first match wins:

| # | Display | Condition (all from authoritative fields) |
| --- | --- | --- |
| 1 | **Cancelled** | `PR.docstatus == 2` or `PR.status == "Cancelled"` |
| 2 | **Reference Cancelled** | reference `docstatus == 2` |
| 3 | **Failed** | `PR.status == "Failed"` (show `failed_reason`) |
| 4 | **Paid** | `payable_now == 0` **and** `paid_against_request >= grand_total` |
| 5 | **Partially Paid** | `0 < paid_against_request < grand_total` |
| 6 | **Processing** | a provider attempt is claimed but unsettled — `custom_provider_claim_at` set, `custom_razorpay_order_id` set, no `custom_razorpay_payment_id` |
| 7 | **Awaiting Payment (Pay Later)** | cart-origin, committed, no provider attempt |
| 8 | **Expired** | `custom_checkout_expiry < now` and nothing paid |
| 9 | **Unpaid** | otherwise |

Source fields: `PR.docstatus`, `PR.status`, `PR.grand_total`,
`PR.outstanding_amount`, the reference's `docstatus` and payable amount, the
Payment Entry allocations, and the three YOB provider/credential fields.
**Calculated on read**, in one server method, cached nowhere.

### The panel

```
Payment Status
  Status                Paid
  Requested             ₹10,000.00
  Paid                  ₹10,000.00
  Balance               ₹0.00
  Paid On               24-Nov-2026 14:35
  Method                Razorpay  (card)
  Transaction           pay_xxxxxxxxx
  Payment Entry         ACC-PAY-2026-00012        <- link, when one exists
  Accounting            ⚠ no Payment Entry recorded   <- when one does not
```

Unpaid variant adds the **Public Payment Link** with *Copy Link* and *Open
Payment Page*; partial variant shows Paid / Remaining.

**Implement as:** a server-rendered **HTML field** fed by one whitelisted,
permission-guarded Desk method, plus links to the authoritative documents. No
new stored accounting fields. The `Accounting` row is deliberate: while the gap
in AC exists, the panel must **say so** rather than imply a ledger entry.

One further low-cost improvement: give the DocType `states` (or a custom
indicator) so the **form badge** reflects `status` instead of docstatus. That
alone removes most of the confusion in W.

---

## AA. Recommended payment-history UI

Natively supported, and already derivable — nothing new needs storing.

**Source of truth:** `Payment Entry Reference` rows where
`payment_request = <this PR>`, joined to their submitted `Payment Entry`
(`reference_doctype`, `allocated_amount`, `mode_of_payment`, `reference_no`,
`posting_date`). ERPNext explicitly supports several allocations per request.

**Provider side:** `Razorpay Payment Log` rows where `payment_request = <this
PR>` give the provider transactions. Today these are the *only* rows that exist
for a storefront payment.

Recommended table (read-only, computed):

| Date | Amount | Method | Transaction | Payment Entry |
| --- | ---: | --- | --- | --- |
| 24-Nov-2026 14:35 | ₹4,000.00 | Razorpay (upi) | `pay_abc…` | `ACC-PAY-2026-00012` |
| 26-Nov-2026 10:02 | ₹6,000.00 | Bank Transfer | `NEFT/123` | `ACC-PAY-2026-00019` |

Caveat to record honestly: **today every row would come from the provider log
with an empty Payment Entry column**, because no Payment Entry exists. The table
is therefore most useful *after* AC is resolved — and before that it is still
valuable precisely because it makes the gap visible.

---

## AB. Partial-payment and outstanding calculation

### What ERPNext intends

* **At creation:** a PR may not be created for more than the reference's payable
  amount, counting other **submitted** PRs — `validate_payment_request_amount`.
  A second PR is created for the **remainder**, not the full amount.
* **At payment:** an allocation may not exceed the PR's own
  `outstanding_amount` — `update_payment_requests_as_per_pe_references` throws
  *"The allocated amount is greater than the outstanding amount of Payment
  Request {0}"*.
* **Reference outstanding** is maintained by the Payment Entry itself
  (`SI.outstanding_amount`, `SO.advance_paid`).

So ERPNext guards **both** ends. The proposed `min(...)` rule is *not* ERPNext's
primary mechanism — but it is the right **display and gate** rule for a public
link, because a link is issued once and read later, and an invoice's outstanding
can move in between.

### Recommended authoritative formula

```
requested_amount      = PR.grand_total                       (immutable)
paid_against_request  = PR.grand_total - PR.outstanding_amount   (submitted PRs)
                      | 0 for a cart-origin draft PR with no allocations
request_unpaid        = requested_amount - paid_against_request

document_total        = SI.grand_total | SO.(rounded_total or grand_total)
document_outstanding  = get_amount(ref_doc)        <- ERPNext's own function
                        SI: outstanding_amount
                        SO: (rounded_total or grand_total) - advance_paid

payable_now           = max(0, min(request_unpaid, document_outstanding))
```

**`payable_now` is the only amount that may ever be sent to a provider**, and
`get_amount()` must be called rather than reimplemented.

Worked example from the brief:

| | |
| --- | --- |
| Invoice total | ₹100,000 |
| Current outstanding | ₹40,000 |
| This Payment Request | ₹20,000 |
| Paid against this request | ₹0 |
| **Payable through this link** | **₹20,000** (`min(20,000, 40,000)`) |

If ₹10,000 is then paid elsewhere, outstanding becomes ₹30,000 and the link
still collects ₹20,000 — correct, because the request is still within what the
invoice owes. If outstanding falls to **₹10,000**, the clamp makes the link
collect **₹10,000, not ₹20,000** — which is the over-collection the brief asks
us to prevent. When outstanding reaches 0 the link becomes a status page.

**The cart case keeps its stricter rule.** For a cart-origin attempt the
obligation must equal its snapshot exactly (`same_money(pr.grand_total,
so.grand_total)`), and that equality is load-bearing for supersession and parity.
The clamp applies to backend-origin requests; it must not loosen the cart path.

**Consequence to accept explicitly:** two live links for one invoice can each be
clamped but, if paid in quick succession, could together exceed the outstanding
unless the clamp is re-evaluated **inside the settlement transaction under a
lock** on the reference document. That is the mechanism to use — the same
pattern the Cart flow already uses (`FOR UPDATE` then revalidate), not an
advisory pre-check.

---

## AC. Payment Entry / accounting implications

### The structural blocker, stated precisely

`PaymentEntry.validate_reference_documents` (`payment_entry.py:750-753`):

```python
if ref_doc.docstatus != 1:
    frappe.throw(_("{0} {1} must be submitted"))
```

**A Payment Entry cannot be allocated against a Draft Sales Order.** YOB's
attempt orders are Draft by design, so the absence of a Payment Entry in the
storefront flow is not an oversight that can be patched by "also create one" —
it follows from the Draft-SO model.

### The options, with their consequences

| Option | What it means | Consequence |
| --- | --- | --- |
| **1. Keep as-is** | provider-verified `Paid`, no ledger entry | books do not show the receipt; reconciliation is manual. **Must be stated on the form (Z) and in the docs** |
| **2. Submit the Sales Order on payment, then create the Payment Entry** | the natural ERPNext flow | real GL + stock/commitment effects, order status changes, cancellation becomes harder. **Needs an approved business decision** |
| **3. Create a Sales Invoice on payment, then the Payment Entry** | `PaymentRequest.make_sales_invoice` already does this natively | correct accounting and a real receivable, but a storefront payment then raises a tax invoice immediately — a business/compliance decision (India Compliance, e-invoicing) |
| **4. Unallocated Payment Entry (advance)** | a PE with no reference row, as an advance against the party | records the cash without touching the order. Weaker linkage, but it needs no submitted reference and is the least invasive way to get the money into the ledger |

**Recommendation:** treat this as its own approved phase (U, phase 6), not part
of the public-link work, and in the meantime make the gap **visible** in the
Desk panel. For **Sales-Invoice-origin** requests, use the native path from day
one — `set_as_paid()` → `create_payment_entry()` works correctly there because
the invoice is already submitted, which makes invoice-origin payments
accounting-complete without any new YOB accounting code.

That asymmetry is worth stating plainly: **the new backend-invoice use case can
be fully correct accounting-wise; the existing storefront cart flow cannot,
until the Draft-Sales-Order decision is revisited.**

---

## AD. Public page behaviour after payment

**Today:** the token is destroyed at settlement (`custom_checkout_token = NULL`)
*and* `resolve_checkout_token` treats `Paid` as closed, so the URL answers
`checkout_token_invalid` — a 404/422 error page, not a receipt.

**Recommended:** make `/payment/<token>` a **persistent status page** and keep
the token resolvable after payment, while making it unusable for *paying*.

| State | Page | Payment actions |
| --- | --- | --- |
| Unpaid | full projection + money block | yes, for `payable_now` |
| Partially paid | projection + "₹10,000 remaining" | yes, for `payable_now` only |
| Fully paid | **receipt**: reference number, amount paid, paid-on date, method, transaction reference | **none** |
| Cancelled | "this payment request was cancelled" | none |
| Expired, nothing paid | "this link has expired — please request a new one" | none |
| Reference cancelled | "this document is no longer payable" | none |

Safe to expose to the token holder after payment: the reference **number**,
amount paid, currency, paid-on date, payment method family (`Razorpay`), and a
**truncated** provider reference (e.g. `pay_…vFDc`). Not safe: the full raw
gateway response, the signature, internal docnames, or any other document.

Implementation consequence: revoking the token must be replaced by a **state
distinction** — resolvable-for-display vs usable-for-payment — because today
revocation is what provides the replay protection. The cleanest form is to keep
the token but gate payment on `payable_now > 0` evaluated under a lock, with the
`CLOSED_STATUSES` check moving from the resolver into the *payment* path only.
That is a security-relevant change and needs its own negative tests
(paid-link replay, cancelled-link replay).

---

## AE. Refund and reversal implications

**ERPNext models the reversal of a receipt; it does not model a provider refund.**

* **Payment Entry cancellation** is the native reversal: `on_cancel` runs
  `update_payment_requests_as_per_pe_references(..., cancel=True)`, which **adds
  the allocated amount back** to `PR.outstanding_amount` and recomputes the
  status — so a cancelled receipt correctly moves a request from **Paid** back to
  **Partially Paid** or **Requested**. The native model therefore already
  prevents a permanent false `Paid`, *provided the payment was recorded as a
  Payment Entry in the first place*.
* **Credit Note / return invoice** is the native way to reverse the *sale*.
* **No native refund object** exists in ERPNext or Payments for a gateway
  refund, and the installed Razorpay controller implements no refund call.
  Chargebacks and disputes are not modelled anywhere.

**Consequence for the current YOB implementation:** because YOB's `Paid` is a
field it wrote itself and no Payment Entry exists, **nothing can ever move it
back**. A refunded Razorpay payment would leave a Payment Request permanently
displaying `Paid`. That is a direct argument for deriving the display status
(Z) from payable amounts rather than from the stored label, and for resolving AC.

Minimum requirement for the recommended design: the derived status must be a
**function of current amounts**, so that any reversal — PE cancellation, credit
note, or a future refund record — re-opens the balance automatically rather than
needing a manual status edit.

---

## AF. The authoritative source of truth for "Paid"

**ERPNext's answer:** a **submitted Payment Entry** whose
`Payment Entry Reference` row carries `payment_request = <PR>` and an
`allocated_amount`, which drives `PR.outstanding_amount` → `PR.status`
(`payment_request.py:1030-1092`). The reference document's own
`outstanding_amount` / `advance_paid` is maintained by the same Payment Entry.
Nothing else in ERPNext sets `Paid` except `set_as_paid()` for the Phone
channel, which also zeroes `outstanding_amount`.

**YOB's answer today:** `PR.status = "Paid"`, written directly by
`payment_service.process_success_payment` after HMAC verification and a
paise-exact amount check against the provider.

**These are not the same claim.** The honest reading of the current state:

| Question | Authority today |
| --- | --- |
| Was a real payment captured for this exact amount? | **Yes, authoritative** — Razorpay order + payment + verified signature + amount equality, with `Razorpay Payment Log` evidence |
| Is the money recognised in the accounts? | **Unknown / No** — no Payment Entry, no GL entry, no receivable movement |
| Could it be reversed and re-opened? | **No mechanism** today |

**Recommendation:** keep ERPNext as the single authority and let YOB's status be
*derived*, never *declared*:

```
paid?  <=  payable_now == 0  AND  paid_against_request >= requested_amount
```

where both operands come from ERPNext fields. Until AC is resolved, label the
provider-verified-but-unposted state distinctly on the form — e.g.
**"Paid (provider verified — not posted to accounts)"** — rather than letting a
bare `Paid` imply a ledger entry that does not exist.

---

## The ten questions, answered directly

1. **How does an administrator know a Payment Request is paid?**
   Today: only from the **list view** indicator (`payment_request_list.js`
   colours `status`), because `status` is a hidden field on the form and the
   form badge shows `docstatus`, which is always *Draft*. Recommended: the
   derived-status panel in Z.

2. **What exact record proves it was paid?**
   Today: `Payment Request.custom_razorpay_payment_id` +
   `custom_razorpay_signature` + `custom_razorpay_response`, and the matching
   `Razorpay Payment Log` row. These prove a **captured, signature-verified
   provider payment**. ERPNext's own proof — a submitted Payment Entry — does
   not exist.

3. **Where can the administrator see the payment method?**
   `Payment Request.mode_of_payment` (`"Razorpay"`), and the **instrument**
   (card / upi / netbanking) in `Razorpay Payment Log.payment_method`. Not
   surfaced together anywhere today.

4. **Where can they see the transaction ID?**
   `custom_razorpay_order_id` and `custom_razorpay_payment_id` on the Payment
   Request (both visible, not read-only), and on the log row. Live example:
   `order_TwTD9PTWtwaGry` / `pay_TwTELteJuavFDc`.

5. **Is a Payment Entry created? If not, why not?**
   **No — zero Payment Entries exist on either site after three real payments.**
   Because the storefront pays against a **Draft** Sales Order, and
   `PaymentEntry.validate_reference_documents` refuses any reference with
   `docstatus != 1`. It is a structural consequence of the Draft-SO design, and
   the code documents it as a deliberate, reported gap.

6. **What does Pay Later mean financially?**
   **Nothing.** The order is committed (Cart → Ordered, Draft SO stands), the
   Payment Request stays `Draft` with a live link, no provider record and no
   Payment Entry. It means *"obligation acknowledged, payment deferred"*.

7. **What happens after a partial payment?**
   Natively: `outstanding_amount` decreases and the status becomes
   **Partially Paid**; more Payment Entries may follow. In YOB today: nothing —
   `outstanding_amount` is never populated, the status has only two YOB-written
   values, and `Partially Paid` is **not** in `CLOSED_STATUSES`, so such a
   request would still offer its **full** amount again.

8. **Can the same URL safely stay active until the obligation is fully satisfied?**
   Yes — provided `payable_now` is recomputed **inside the payment transaction
   under a lock on the reference document**, the provider is only ever sent
   `payable_now`, and the token's TTL is bounded. One caveat: a single Payment
   Request holds one `custom_razorpay_order_id`, so multiple provider payments
   against one request need per-attempt provider records.

9. **What should the public URL show after full payment?**
   A **receipt status page**: reference number, amount paid, paid-on date,
   method, truncated transaction reference — and **no payment button**. Today it
   shows an error instead, because settlement destroys the token.

10. **How do we stop an old link over-collecting against an invoice whose
    outstanding has changed?**
    Clamp to `payable_now = max(0, min(request_unpaid, get_amount(ref_doc)))`,
    evaluated under a lock at payment time, never at link-issue time; refuse
    payment when it is 0 and show the status page. ERPNext's own guards back
    this up at both ends: it refuses creating requests beyond the payable amount
    and refuses allocating more than a request's outstanding.
