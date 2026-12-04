# Copyright (c) 2026, YOB and Shayona
"""How much of a Payment Request has YOB collected, and what may still be paid.

THE SINGLE AUTHORITY. Every surface -- the Desk panel, the public payment page,
the pending-payments list, provider dispatch and the manual-payment dialog --
asks this module. Nothing recomputes a collected or payable amount of its own,
and nothing trusts a number that arrived from a browser.

COLLECTION IS NOT ACCOUNTING
----------------------------
"Collected" here means: YOB holds evidence that money arrived, as
`YOB Payment Record` rows. It does **not** mean the amount is posted to the
general ledger, that a Payment Entry exists, or that a Sales Invoice's
`outstanding_amount` moved. Accounting is deliberately separate, so this module
never writes to an accounting document and never reads accounting state as
PROOF of collection.

It does read accounting state for ONE purpose: a safety ceiling. If an invoice
has been settled elsewhere, the public link must not keep collecting against
it -- so the amount payable through a link is clamped by what ERPNext still
considers payable. The clamp can only ever REDUCE what may be collected; it can
never mark a Payment Request paid.

    requested   = Payment Request.grand_total              (immutable)
    collected   = sum(active YOB Payment Records)          (+ legacy evidence)
    remaining   = max(0, requested - collected)
    ceiling     = ERPNext payable amount of the reference  (backend origin only)
    payable_now = max(0, min(remaining, ceiling))
"""

import frappe
from frappe import _
from frappe.utils import flt, get_datetime, now_datetime

RECORD = "YOB Payment Record"

#: Derived collection statuses. YOB's own vocabulary, deliberately distinct from
#: `Payment Request.status` (ERPNext's) and from `docstatus`.
PAID = "Paid"
PARTIALLY_PAID = "Partially Paid"
PROCESSING = "Processing"
AWAITING_PAYMENT = "Awaiting Payment"
EXPIRED = "Expired"
CANCELLED = "Cancelled"
FAILED = "Failed"
UNPAID = "Unpaid"

#: Money is compared at Frappe's practical currency precision, as elsewhere in
#: the payment code.
TOLERANCE = 0.005

#: Reference types a backend payment link may be issued against.
BACKEND_SOURCES = ("Sales Order", "Sales Invoice")


def _pr(payment_request):
    """Accept a name or a document and return a document-like object."""

    if isinstance(payment_request, str):
        return frappe.get_doc("Payment Request", payment_request)

    return payment_request


def is_cart_origin(pr) -> bool:
    """Did this obligation come from a storefront Cart?

    `custom_cart` is the provenance marker. `reference_doctype == "Cart"` only
    occurs on rows issued before Phase 32C, when the Cart was the reference.
    """

    return bool(pr.get("custom_cart")) or pr.get("reference_doctype") == "Cart"


# =========================================================
# COLLECTED / REMAINING
# =========================================================

def active_records(payment_request) -> list:
    """Collection records that currently count, newest first."""

    name = payment_request if isinstance(payment_request, str) else payment_request.name

    return frappe.get_all(
        RECORD,
        filters={"payment_request": name, "status": "Recorded"},
        fields=["name", "amount", "currency", "paid_on", "source", "method",
                "reference", "provider_order_id", "provider_payment_id",
                "provider_log", "status", "recorded_by", "notes"],
        order_by="paid_on desc, creation desc",
        ignore_permissions=True,
    )


def all_records(payment_request) -> list:
    """Every collection record, reversed ones included, for the history view."""

    name = payment_request if isinstance(payment_request, str) else payment_request.name

    return frappe.get_all(
        RECORD,
        filters={"payment_request": name},
        fields=["name", "amount", "currency", "paid_on", "source", "method",
                "reference", "provider_order_id", "provider_payment_id",
                "provider_log", "status", "recorded_by", "notes",
                "reversed_on", "reversed_by", "reversal_reason"],
        order_by="paid_on desc, creation desc",
        ignore_permissions=True,
    )


def legacy_provider_collection(pr) -> dict | None:
    """A verified Razorpay payment that predates `YOB Payment Record`.

    Production already holds settled Payment Requests whose only evidence is
    `custom_razorpay_payment_id` plus a `Razorpay Payment Log` row. Those
    payments are real and must be counted, or a historically paid obligation
    would read as Unpaid and could be collected a second time.

    They are DERIVED ON READ and never inserted -- no backfill happens because
    somebody opened a document. The moment a real record exists for that
    provider payment this returns None, so nothing is ever counted twice.
    """

    provider_payment_id = pr.get("custom_razorpay_payment_id")

    if not provider_payment_id:
        return None

    if frappe.db.exists(RECORD, {"provider_payment_id": provider_payment_id}):
        return None

    log = frappe.db.get_value(
        "Razorpay Payment Log",
        {"razorpay_payment_id": provider_payment_id},
        ["name", "payment_amount", "payment_method", "currency"],
        as_dict=True,
    )

    # The obligation's own amount is authoritative for how much was collected:
    # settlement proves the provider amount equalled `grand_total` to the paise
    # before it ever wrote the provider id (`payment_service.process_success_payment`).
    return {
        "name": None,
        "legacy": True,
        "amount": flt(log.payment_amount) if log and log.payment_amount else flt(pr.grand_total),
        "currency": (log.currency if log else None) or pr.currency,
        "paid_on": pr.get("transaction_date"),
        "source": "Razorpay",
        "method": (log.payment_method if log else None),
        "reference": provider_payment_id,
        "provider_order_id": pr.get("custom_razorpay_order_id"),
        "provider_payment_id": provider_payment_id,
        "provider_log": log.name if log else None,
        "status": "Recorded",
        "recorded_by": None,
        "notes": _("Legacy Razorpay payment, recorded before YOB collection "
                   "records existed. Derived for display; never inserted."),
    }


def collected_amount(payment_request) -> float:
    """Total currently counted as collected against this obligation."""

    pr = _pr(payment_request)

    total = sum(flt(row.amount) for row in active_records(pr.name))

    legacy = legacy_provider_collection(pr)

    if legacy:
        total += flt(legacy["amount"])

    return flt(total, 6)


def requested_amount(payment_request) -> float:
    pr = _pr(payment_request)

    return flt(pr.grand_total, 6)


def remaining_amount(payment_request) -> float:
    """What this Payment Request still asks for. Never negative."""

    pr = _pr(payment_request)

    return max(0.0, flt(requested_amount(pr) - collected_amount(pr), 6))


def collectible_amount(payment_request) -> float:
    """Headroom for a NEW collection record. Alias of `remaining_amount`.

    Named separately because the controller's validation reads as a question
    about headroom, not about what a customer still owes.
    """

    return remaining_amount(payment_request)


# =========================================================
# ACCOUNTING SAFETY CEILING
# =========================================================

def reference_payable_ceiling(pr) -> float | None:
    """What ERPNext still considers payable on the reference, or None.

    Uses ERPNext's own `get_amount()` rather than reimplementing it: Sales Order
    -> `(rounded_total or grand_total) - advance_paid`; Sales Invoice ->
    `outstanding_amount`.

    Returns None -- meaning "no ceiling" -- for a storefront Cart-origin
    obligation. Its reference is the attempt's own immutable Draft Sales Order,
    whose total is asserted equal to the Payment Request by
    `validate_sales_order_source`, so a ceiling could only ever be the same
    number. Leaving it out keeps the cart path byte-for-byte unchanged instead
    of routing it through a new dependency on `advance_paid`.

    This value may only ever REDUCE what can be collected. It is never used to
    decide that a Payment Request has been paid.
    """

    if is_cart_origin(pr):
        return None

    if pr.reference_doctype not in BACKEND_SOURCES or not pr.reference_name:
        return None

    if not frappe.db.exists(pr.reference_doctype, pr.reference_name):
        return 0.0

    from erpnext.accounts.doctype.payment_request.payment_request import get_amount

    ref = frappe.get_doc(pr.reference_doctype, pr.reference_name)

    if ref.docstatus == 2:
        return 0.0

    # No broad catch. `get_amount` computes from fields already on the loaded
    # document and raises nothing for the two reference types allowed above -- a
    # fully billed order or a settled invoice simply answers 0, which is the
    # fail-closed result anyway. Hiding a genuine fault here would make a
    # payment page silently price itself at zero.
    return flt(get_amount(ref, pr.get("payment_account")), 6)


def payable_now(payment_request) -> float:
    """The ONLY amount that may be sent to a payment provider.

    `min(YOB remaining, ERPNext reference ceiling)`. Recomputed under a lock at
    dispatch time -- never carried over from whatever the page showed when it
    was first opened.
    """

    pr = _pr(payment_request)

    remaining = remaining_amount(pr)
    ceiling = reference_payable_ceiling(pr)

    if ceiling is None:
        return remaining

    return max(0.0, flt(min(remaining, ceiling), 6))


# =========================================================
# DERIVED STATUS
# =========================================================

def has_live_provider_attempt(pr) -> bool:
    """A provider order was created and no provider payment has settled it."""

    return bool(pr.get("custom_razorpay_order_id")) and not pr.get("custom_razorpay_payment_id")


def credential_expiry(pr):
    """The checkout credential's expiry as a `datetime`, or None.

    NORMALISED ON PURPOSE. A Datetime field is a `datetime` when Frappe loads
    the document from the database, but a **string** when the value arrives
    from the Desk form, `frappe.client.set_value` or the REST API -- the
    document carries exactly what the client sent until it is saved.

    Comparing those directly raised

        TypeError: '<' not supported between instances of 'str' and
                   'datetime.datetime'

    on every update-after-submit of a Payment Request that had a payment link,
    because the projection hook runs `derived_status()` -> `is_link_expired()`
    against the in-memory document. Changing `Stop Reminders After` on a
    submitted request was enough to hit it.

    `get_datetime` accepts both forms, so a caller can compare safely without
    knowing where its document came from.

    BLANK IS CHECKED FIRST, AND MUST BE. `frappe.utils.get_datetime(None)`
    returns **`now_datetime()`**, not None (`frappe/utils/data.py:165`). Handing
    it an unset expiry therefore answers "expires right now", which made every
    obligation that has no payment link at all read as `Expired` -- and
    `Expired` is a member of `UNCOLLECTIBLE_STATUSES`, so collection would have
    been refused on it. Caught by
    `test_payment_request_panel.PaymentPanelCase`, which asserts a draft
    obligation reads `Unpaid`.
    """

    stored = pr.get("custom_checkout_expiry")

    if not stored:
        return None

    return get_datetime(stored)


def is_link_expired(pr) -> bool:
    expiry = credential_expiry(pr)

    return bool(expiry) and expiry < now_datetime()


def reference_cancelled(pr) -> bool:
    if not pr.reference_doctype or not pr.reference_name:
        return False

    if pr.reference_doctype == "Cart":
        return False

    if not frappe.db.exists(pr.reference_doctype, pr.reference_name):
        return True

    return frappe.db.get_value(pr.reference_doctype, pr.reference_name, "docstatus") == 2


def derived_status(payment_request) -> str:
    """YOB's collection status. Calculated, never stored.

    A second stored status field would be a second source of truth, and the one
    that is easiest to leave stale. The precedence below is deliberate: money
    that has arrived outranks any intent recorded about it, so Paid and
    Partially Paid are decided before Processing or Awaiting Payment.

    This is a COLLECTION status. It says nothing about accounting posting.
    """

    pr = _pr(payment_request)

    if pr.docstatus == 2 or pr.status == "Cancelled":
        return CANCELLED

    if reference_cancelled(pr):
        return CANCELLED

    if pr.status == "Failed":
        return FAILED

    collected = collected_amount(pr)
    remaining = remaining_amount(pr)

    if collected > TOLERANCE and remaining <= TOLERANCE:
        return PAID

    if collected > TOLERANCE:
        return PARTIALLY_PAID

    if has_live_provider_attempt(pr):
        return PROCESSING

    # Pay Later: a committed cart obligation with no provider attempt. The
    # buyer placed the order and chose to pay later, so the link stays usable.
    if is_cart_origin(pr) and pr.get("custom_committed_at"):
        return AWAITING_PAYMENT

    if is_link_expired(pr):
        return EXPIRED

    return UNPAID


#: Statuses in which the PUBLIC LINK must not start another payment. `EXPIRED`
#: belongs here because the only thing a public caller holds is the credential,
#: and an expired credential authorises nothing.
NON_PAYABLE_STATUSES = (PAID, CANCELLED, EXPIRED)

#: Statuses in which the OBLIGATION itself can no longer be collected. Expiry
#: is deliberately absent: it describes the CREDENTIAL, not the money owed.
#:
#: The distinction matters for the authenticated owner. A buyer returning to
#: Pending Payments holds an identity, not a token, so an expired link must be
#: ROTATED for them rather than treated as a closed obligation -- which is what
#: `issue_checkout_credential` already does for a live cart ("expiry kills the
#: credential, not the obligation").
UNCOLLECTIBLE_STATUSES = (PAID, CANCELLED)


#: The stored, filterable projection of the collection status (Phase 36A).
#:
#: DISPLAY AND FILTERING ONLY. `derived_status()` above stays the authority, and
#: nothing in this app may branch on the stored field to decide whether money
#: may be taken, how much remains, or whether a reminder is due -- a guard test
#: asserts that. The field exists because a calculated value cannot be filtered
#: or sorted in a Frappe list view, and staff need to find unpaid obligations in
#: the standard Payment Request list.
COLLECTION_STATUS_FIELD = "custom_collection_status"

#: Every value the stored field may hold. `Expired` is deliberately ABSENT --
#: see `projected_status()`.
PROJECTED_STATUSES = (UNPAID, AWAITING_PAYMENT, PROCESSING, PARTIALLY_PAID,
                      PAID, FAILED, CANCELLED)


def projected_status(payment_request) -> str:
    """`derived_status()` reduced to what the stored field may hold.

    WHY `Expired` IS NOT STORED
    ---------------------------
    Expiry describes the CREDENTIAL, not the obligation -- the same distinction
    `UNCOLLECTIBLE_STATUSES` already makes, and the reason an authenticated
    owner gets a rotated link rather than a closed debt. Two consequences
    follow, and both are why this is a translation rather than a copy:

    * it is the one value that would change WITHOUT AN EVENT, purely because a
      clock passed a datetime, so the stored field would go stale on its own
      and need a scheduler to chase it;
    * it would answer the wrong question anyway. An expired link on an unpaid
      obligation still owes the money, and a collection list that showed it as
      anything but unpaid would hide a debt.

    So `Expired` maps to `Unpaid` -- what the obligation actually is once the
    credential is set aside. Expiry stays visible and filterable in its own
    right through `custom_checkout_expiry`, and the public payment page keeps
    its `Expired` state untouched.

    Anything outside the stored vocabulary is reported and treated as `Unpaid`
    rather than written, because an unknown value in a Select is invisible to
    every filter built on it.
    """

    status = derived_status(payment_request)

    if status == EXPIRED:
        return UNPAID

    if status not in PROJECTED_STATUSES:
        frappe.log_error(
            f"{_pr(payment_request).name} derives unstorable status {status}",
            "YOB Collection Status Projection",
        )
        return UNPAID

    return status


def refresh_collection_status(payment_request) -> str:
    """Bring the stored projection into step with the authoritative calculation.

    Written with `db.set_value(..., update_modified=False)` on purpose:

    * it is NOT a document save, so no controller, hook or validation runs and
      the function cannot recurse through the very events that call it;
    * it leaves `modified` alone, so refreshing a projection never looks like a
      user edit, never trips an optimistic-concurrency check, and never
      reorders a list sorted by modification;
    * it joins the CALLER'S transaction. Collection and settlement own their
      commit boundaries, and a projection must never commit on their behalf --
      a refresh that outlived a rolled-back collection is exactly the stale
      state this phase exists to remove.

    Idempotent, and silent when nothing changed.
    """

    pr = _pr(payment_request)
    status = projected_status(pr)

    if pr.get(COLLECTION_STATUS_FIELD) == status:
        return status

    frappe.db.set_value("Payment Request", pr.name, COLLECTION_STATUS_FIELD,
                        status, update_modified=False)

    pr.set(COLLECTION_STATUS_FIELD, status)
    frappe.clear_document_cache("Payment Request", pr.name)

    return status


def is_collectible(payment_request) -> bool:
    """Can this obligation still take money from its OWNER?

    Ignores credential expiry; see `UNCOLLECTIBLE_STATUSES`.
    """

    pr = _pr(payment_request)

    if derived_status(pr) in UNCOLLECTIBLE_STATUSES:
        return False

    return remaining_amount(pr) > TOLERANCE and payable_now(pr) > TOLERANCE


def collection_summary(payment_request) -> dict:
    """Everything a caller needs about the money, computed once."""

    pr = _pr(payment_request)

    collected = collected_amount(pr)
    requested = requested_amount(pr)
    remaining = max(0.0, flt(requested - collected, 6))
    ceiling = reference_payable_ceiling(pr)
    status = derived_status(pr)
    payable = 0.0 if status in NON_PAYABLE_STATUSES else payable_now(pr)

    return {
        "payment_request": pr.name,
        "currency": pr.currency,
        "requested_amount": requested,
        "collected_amount": collected,
        "remaining_amount": remaining,
        "reference_payable_ceiling": ceiling,
        "payable_now": payable,
        "collection_status": status,
        "is_payable": payable > TOLERANCE,
    }


# =========================================================
# RECORDING A COLLECTION
# =========================================================

def _lock_payment_request(name: str) -> None:
    """Serialise collection recording for one obligation.

    Two collections recorded concurrently would both read the same headroom and
    both pass validation. The lock is taken before the headroom is computed,
    exactly as `proceed_to_payment` locks the Cart before looking for candidate
    Payment Requests.
    """

    frappe.db.get_value("Payment Request", name, "name", for_update=True)


def record_manual_collection(payment_request, *, amount, paid_on=None,
                             method=None, reference=None, notes=None):
    """Record money an administrator collected outside the storefront.

    Server-side validation only: the amount is re-derived against the locked
    obligation, so a stale dialog cannot over-collect.

    Refused while a provider attempt is live. That is not a limitation but the
    mechanism that removes the only over-collection race in this design: a
    Razorpay order is created for the headroom that existed at dispatch, so a
    manual collection recorded in between could make the captured amount exceed
    what remains -- after the customer's money has already moved.
    """

    pr = _pr(payment_request)

    _lock_payment_request(pr.name)
    pr.reload()

    if pr.docstatus == 2:
        frappe.throw(_("Payment Request {0} is cancelled.").format(pr.name),
                     frappe.ValidationError)

    if has_live_provider_attempt(pr):
        frappe.throw(
            _("An online payment attempt is in progress for {0}. Wait for it to "
              "settle or fail before recording a manual collection.").format(pr.name),
            frappe.ValidationError,
        )

    amount = flt(amount)
    headroom = remaining_amount(pr)

    if amount <= 0:
        frappe.throw(_("Amount must be greater than zero."), frappe.ValidationError)

    if amount > headroom + TOLERANCE:
        frappe.throw(
            _("Only {0} is still collectible against {1}.").format(
                frappe.format_value(headroom, {"fieldtype": "Currency",
                                               "options": "currency"}),
                pr.name),
            frappe.ValidationError,
        )

    record = frappe.get_doc({
        "doctype": RECORD,
        "payment_request": pr.name,
        "amount": amount,
        "currency": pr.currency,
        "paid_on": paid_on or now_datetime(),
        "source": "Manual",
        "method": (method or "").strip() or None,
        "reference": (reference or "").strip() or None,
        "notes": (notes or "").strip() or None,
    })
    record.insert()

    # Same transaction as the collection it describes: if the caller
    # rolls back, so does this.
    refresh_collection_status(payment_request)

    return record


def record_provider_collection(pr, *, amount, paid_on=None, method=None,
                               provider_order_id=None, provider_payment_id=None,
                               provider_log=None):
    """Record a provider-verified payment. Idempotent on the provider payment id.

    Called only after the provider payment has been verified -- HMAC, captured
    status, currency and amount -- by `payment_service.process_success_payment`.
    This function records the result; it never decides whether a payment
    succeeded.

    IDEMPOTENCY. A repeated callback, a duplicate webhook or a browser refresh
    must never produce a second record. The existence check converges, and the
    UNIQUE index on `provider_payment_id` is the backstop that makes it true
    even under two concurrent callbacks.

    The headroom check is deliberately NOT applied here: the money has already
    moved, and refusing to record real money would be worse than recording more
    than was requested. `record_manual_collection` refuses while a provider
    attempt is live, which is what keeps that case from arising.
    """

    if not provider_payment_id:
        frappe.throw(_("A provider payment id is required to record a provider "
                       "collection."), frappe.ValidationError)

    existing = frappe.db.get_value(
        RECORD, {"provider_payment_id": provider_payment_id}, "name")

    if existing:
        return frappe.get_doc(RECORD, existing)

    record = frappe.get_doc({
        "doctype": RECORD,
        "payment_request": pr.name,
        "amount": flt(amount),
        "currency": pr.currency,
        "paid_on": paid_on or now_datetime(),
        "source": "Razorpay",
        "method": method or None,
        "reference": provider_payment_id,
        "provider_order_id": provider_order_id,
        "provider_payment_id": provider_payment_id,
        "provider_log": provider_log,
    })

    # `ignore_permissions`: the caller is the public payment path, where there is
    # no Desk user to hold a DocPerm. Authorisation happened before this point --
    # the Razorpay signature was verified and the provider order resolved this
    # exact obligation. The record's own fields are all server-derived.
    record.flags.ignore_permissions = True
    record.insert(ignore_permissions=True)

    # Same transaction as the collection it describes: if the caller
    # rolls back, so does this.
    refresh_collection_status(pr)

    return record


def reverse_collection(record_name: str, reason: str):
    """Stop a collection record counting, without destroying the evidence.

    A mis-recorded payment is reversed and re-recorded. The row survives with
    who reversed it, when and why -- which is the whole point of keeping
    collection history append-only.
    """

    reason = (reason or "").strip()

    if not reason:
        frappe.throw(_("A reversal reason is required."), frappe.ValidationError)

    record = frappe.get_doc(RECORD, record_name)

    if record.status == "Reversed":
        frappe.throw(_("This payment record is already reversed."),
                     frappe.ValidationError)

    record.status = "Reversed"
    record.reversal_reason = reason
    record.reversed_on = now_datetime()
    record.reversed_by = frappe.session.user
    record.save()

    # Same transaction as the collection it describes: if the caller
    # rolls back, so does this.
    refresh_collection_status(record.payment_request)

    return record
