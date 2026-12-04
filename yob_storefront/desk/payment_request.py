# Copyright (c) 2026, YOB and Shayona
"""Desk adapter for the YOB Payment panel on ERPNext's Payment Request.

WHAT THIS IS
------------
A thin, permission-guarded read/write surface for the panel. ERPNext's
`Payment Request` stays the obligation; this module adds YOB's public payment
link and YOB's collection view of it, and nothing else.

WHAT IT NEVER DOES
------------------
No accounting. Recording a collection creates a `YOB Payment Record` and
nothing more: no Payment Entry, no Journal Entry, no Sales Invoice, no
accounting advance, no GL entry, and no Sales Order submission. Collection
tracking and accounting posting are deliberately separate, and
`tests/test_accounting_boundary.py` asserts it rather than trusting it.

PERMISSIONS
-----------
Every method checks the OPERATOR, not the document's own availability:

    read actions    Payment Request `read` on this document
                    + YOB Payment Record `read`
    collect/reverse + YOB Payment Record `create` / `write`
    generate link   Payment Request `write` on this document

`frappe.has_permission(..., doc=...)` is used so a User Permission restricting
an operator to one company or customer still applies. There is no
`ignore_permissions=True` anywhere in this module: a Desk action runs as the
Desk user, and if that user may not act, the action must fail.
"""

import frappe
from frappe import _
from frappe.utils import flt, get_datetime, now_datetime

from yob_storefront.services import collection_service, payment_due_service, payment_view
from yob_storefront.services.payment_request_service import (
    backend_link_refusal,
    issue_public_credential,
)
from yob_storefront.utils.public_url import configured_public_base_url, public_payment_url

PR_DOCTYPE = "Payment Request"
RECORD_DOCTYPE = "YOB Payment Record"

#: What the panel says instead of implying an accounting gap. Accounting is
#: separate by decision, so the absence of a Payment Entry is not an error.
ACCOUNTING_NOTE = "Accounting posting: Not managed by YOB"

#: Frappe's own docstatus vocabulary, so the panel can show DOCUMENT status
#: beside COLLECTION status without the two being confused.
DOCSTATUS_LABELS = {0: "Draft", 1: "Submitted", 2: "Cancelled"}


def _load(payment_request: str):
    """Permission first, then existence.

    Reversing the order would let an operator with no Payment Request access
    probe which names exist by comparing a 404 against a 403.
    """

    frappe.has_permission(PR_DOCTYPE, "read", throw=True)

    if not payment_request or not frappe.db.exists(PR_DOCTYPE, payment_request):
        frappe.throw(_("Payment Request {0} not found.").format(payment_request),
                     frappe.DoesNotExistError)

    pr = frappe.get_doc(PR_DOCTYPE, payment_request)
    pr.check_permission("read")

    return pr


def _assert_may_collect(pr):
    pr.check_permission("read")
    frappe.has_permission(RECORD_DOCTYPE, "create", throw=True)


def _assert_may_reverse(pr):
    pr.check_permission("read")
    frappe.has_permission(RECORD_DOCTYPE, "write", throw=True)


def _assert_may_generate(pr):
    """Minting a public bearer credential modifies the obligation."""

    pr.check_permission("write")


# =========================================================
# READ
# =========================================================

@frappe.whitelist()
def get_payment_panel(payment_request=None):
    """Everything the panel renders, computed server-side.

    The browser is given no totals to add up: `collection_service` owns every
    amount, so the panel and the public page can never disagree.
    """

    pr = _load(payment_request)
    frappe.has_permission(RECORD_DOCTYPE, "read", throw=True)

    summary = collection_service.collection_summary(pr)
    kind = payment_view.source_kind(pr)
    refusal = backend_link_refusal(pr)

    token = pr.get("custom_checkout_token")
    expiry = pr.get("custom_checkout_expiry")
    link_expired = bool(expiry) and get_datetime(expiry) < now_datetime()

    try:
        base_configured = bool(configured_public_base_url())
    except frappe.ValidationError:
        frappe.clear_last_message()
        base_configured = False

    link = None

    if token and not link_expired and base_configured:
        try:
            link = public_payment_url(token)
        except frappe.ValidationError:
            # Public Base URL is not configured yet. The panel says so rather
            # than rendering half a URL somebody would copy.
            frappe.clear_last_message()
            link = None

    return {
        "payment_request": pr.name,
        "source_kind": kind,
        "reference_doctype": pr.reference_doctype,
        "reference_name": pr.reference_name,
        "customer": pr.party if pr.party_type == "Customer" else None,
        "customer_name": _customer_name(pr),
        "currency": pr.currency,
        "requested_amount": summary["requested_amount"],
        "collected_amount": summary["collected_amount"],
        "remaining_amount": summary["remaining_amount"],
        "payable_now": summary["payable_now"],
        "collection_status": summary["collection_status"],
        "document_status": DOCSTATUS_LABELS.get(pr.docstatus, "Unknown"),
        "native_status": pr.status,
        "mode_of_payment": pr.mode_of_payment,
        "accounting_note": ACCOUNTING_NOTE,
        "reference_accounting_outstanding": _reference_outstanding(pr),
        # Phase 37A requirement 9. The same calculation the list formatter
        # mirrors, served from the one authority rather than recomputed here,
        # so the form and the list can never disagree about whether an
        # obligation is overdue. None means "no due date" or "nothing to
        # chase" (settled or cancelled); the panel renders nothing for it.
        "payment_due_date": pr.get(payment_due_service.F_PAYMENT_DUE),
        "due_alert": payment_due_service.due_alert(pr),
        "payment_link": link,
        "public_base_url_configured": base_configured,
        "has_token": bool(token),
        "link_expiry": expiry,
        "link_expired": link_expired,
        "can_generate_link": not refusal,
        "generate_refusal": refusal,
        "can_collect": summary["remaining_amount"] > 0.005 and pr.docstatus != 2,
        "history": _history(pr),
        "permissions": {
            "collect": bool(frappe.has_permission(RECORD_DOCTYPE, "create")),
            "reverse": bool(frappe.has_permission(RECORD_DOCTYPE, "write")),
            "generate": bool(pr.has_permission("write")),
        },
    }


def _customer_name(pr) -> str | None:
    if pr.party_type != "Customer" or not pr.party:
        return pr.get("party_name")

    return frappe.db.get_value("Customer", pr.party, "customer_name") or pr.party


def _reference_outstanding(pr):
    """The reference document's ACCOUNTING outstanding, for a Sales Invoice.

    Shown beside -- never instead of -- YOB's remaining amount, because the two
    answer different questions and conflating them is exactly what this phase
    avoids. None when the question does not apply.
    """

    if pr.reference_doctype != "Sales Invoice" or not pr.reference_name:
        return None

    if not frappe.db.exists("Sales Invoice", pr.reference_name):
        return None

    return flt(frappe.db.get_value("Sales Invoice", pr.reference_name,
                                   "outstanding_amount"))


def _history(pr) -> list:
    """Collection history: YOB records, plus legacy provider evidence.

    A legacy Razorpay payment -- one settled before `YOB Payment Record`
    existed -- is DERIVED for display and never inserted. Opening a document
    must not create collection records.
    """

    rows = []

    for row in collection_service.all_records(pr.name):
        rows.append({
            "record": row["name"],
            "legacy": False,
            "paid_on": row["paid_on"],
            "amount": flt(row["amount"]),
            "currency": row["currency"],
            "source": row["source"],
            "method": row.get("method"),
            "reference": row.get("reference"),
            "status": row["status"],
            "provider_log": row.get("provider_log"),
            "reversal_reason": row.get("reversal_reason"),
        })

    legacy = collection_service.legacy_provider_collection(pr)

    if legacy:
        rows.append({
            "record": None,
            "legacy": True,
            "paid_on": legacy["paid_on"],
            "amount": flt(legacy["amount"]),
            "currency": legacy["currency"],
            "source": _("Legacy Razorpay Payment"),
            "method": legacy.get("method"),
            "reference": legacy.get("reference"),
            "status": "Recorded",
            "provider_log": legacy.get("provider_log"),
            "reversal_reason": None,
        })

    return rows


# =========================================================
# WRITE
# =========================================================

@frappe.whitelist()
def generate_payment_link(payment_request=None):
    """Mint the public payment link for a backend Payment Request.

    Deliberate and idempotent. Nothing calls this from a document hook, so a
    Payment Request created by Data Import, by the REST API, in bulk or by
    ERPNext's own `make_payment_request` does not become publicly payable
    until an administrator asks.
    """

    pr = _load(payment_request)
    _assert_may_generate(pr)

    # Refuse before minting, so the reason is the eligibility rule rather than
    # an exception from deep inside issuance.
    refusal = backend_link_refusal(pr)

    if refusal:
        frappe.throw(refusal, frappe.ValidationError)

    result = issue_public_credential(pr)

    return {
        "token_created": result["created"],
        "payment_link": public_payment_url(result["token"]),
    }


@frappe.whitelist()
def record_manual_payment(payment_request=None, amount=None, paid_on=None,
                          method=None, reference=None, notes=None):
    """Record money collected outside the storefront.

    Not a "mark paid" switch: an amount, a date, an instrument and a reference
    are recorded as evidence, and the status is then DERIVED from them. The
    amount is re-validated against the locked obligation, so a stale dialog
    cannot over-collect.
    """

    pr = _load(payment_request)
    _assert_may_collect(pr)

    record = collection_service.record_manual_collection(
        pr,
        amount=flt(amount),
        paid_on=paid_on or now_datetime(),
        method=method,
        reference=reference,
        notes=notes,
    )

    return {"record": record.name, "panel": get_payment_panel(pr.name)}


@frappe.whitelist()
def reverse_payment(record=None, reason=None):
    """Stop a collection record counting, keeping it for audit.

    Collection history is append-only: a mis-recorded payment is reversed with
    a reason, never edited or deleted.
    """

    if not record or not frappe.db.exists(RECORD_DOCTYPE, record):
        frappe.throw(_("Payment record {0} not found.").format(record),
                     frappe.DoesNotExistError)

    payment_request = frappe.db.get_value(RECORD_DOCTYPE, record, "payment_request")

    pr = _load(payment_request)
    _assert_may_reverse(pr)

    collection_service.reverse_collection(record, reason)

    return {"panel": get_payment_panel(pr.name)}


@frappe.whitelist()
def get_manual_payment_methods():
    """The instrument vocabulary the manual dialog offers.

    Advisory only -- the stored field is free text because a provider reports
    its own vocabulary. Served from the server so the dialog and the DocType
    cannot drift.
    """

    frappe.has_permission(RECORD_DOCTYPE, "create", throw=True)

    from yob_storefront.yob_storefront.doctype.yob_payment_record.yob_payment_record import (
        MANUAL_METHODS,
    )

    return list(MANUAL_METHODS)


@frappe.whitelist()
def get_public_base_url_status():
    """Whether a public link can be built at all, for the panel's hint."""

    frappe.has_permission(PR_DOCTYPE, "read", throw=True)

    try:
        return {"configured": bool(configured_public_base_url())}
    except frappe.ValidationError:
        frappe.clear_last_message()
        return {"configured": False}
