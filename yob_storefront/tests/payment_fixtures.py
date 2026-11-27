# Copyright (c) 2026, YOB and Shayona
"""Backend payment fixtures: a submitted Sales Order, a submitted Sales Invoice
and the Payment Requests that reference them.

Everything here is created inside the test transaction and removed by the
caller's rollback. Nothing is committed, so no module needs cleanup code.

`seed_demo_data`'s Item and Customer are reused rather than rebuilt: they
already carry the price, UOM and warehouse context ERPNext needs to submit a
transaction, and inventing a second set of them would test the fixture rather
than the feature.
"""

import frappe
from frappe.utils import add_days, today

ITEM = "YOB-BOLT-M10"
CUSTOMER = "YOB Demo Buyer"

PUBLIC_BASE_URL = "https://order.test.invalid"


def seeded() -> bool:
    return bool(frappe.db.exists("Customer", CUSTOMER) and frappe.db.exists("Item", ITEM))


def store_company() -> str:
    return frappe.get_single("YOB Store Settings").company


def set_public_base_url(value=PUBLIC_BASE_URL) -> None:
    """Configure the canonical origin for tests that build a link."""

    frappe.db.set_single_value("YOB Store Settings", "public_base_url", value)
    frappe.clear_cache(doctype="YOB Store Settings")


def make_sales_order(qty=2, customer=CUSTOMER, submit=True):
    """A merchant's own Sales Order -- NOT a storefront attempt snapshot."""

    delivery = add_days(today(), 7)

    so = frappe.get_doc({
        "doctype": "Sales Order",
        "customer": customer,
        "company": store_company(),
        "transaction_date": today(),
        "delivery_date": delivery,
        "items": [{"item_code": ITEM, "qty": qty, "delivery_date": delivery}],
    })
    so.insert(ignore_permissions=True)

    if submit:
        so.submit()

    return so


def make_sales_invoice(qty=1, customer=CUSTOMER, submit=True):
    si = frappe.get_doc({
        "doctype": "Sales Invoice",
        "customer": customer,
        "company": store_company(),
        "posting_date": today(),
        "due_date": add_days(today(), 15),
        "items": [{"item_code": ITEM, "qty": qty}],
    })
    si.insert(ignore_permissions=True)

    if submit:
        si.submit()

    return si


def make_backend_payment_request(reference, amount=None, submit=False,
                                 party=CUSTOMER):
    """An ERPNext Payment Request against a backend document.

    Built the way ERPNext's own Desk action builds one -- Inward, party from the
    reference, amount defaulting to the whole document -- but without the
    gateway account, so no native email or native `payment_url` is produced.
    `submit` is a parameter because YOB must support both docstatus regimes:
    ERPNext leaves a request Draft when `Accounts Settings.create_pr_in_draft_status`
    is on, and submits it otherwise.

    The default amount comes from ERPNext's own `get_amount()`, not from
    `grand_total`. They differ: `get_amount` prefers `rounded_total`, so a
    document whose grand total is 12.50 is payable at 12.00 and a request for
    12.50 is REFUSED by `validate_payment_request_amount`. Using ERPNext's
    function is also what makes these fixtures behave like the Desk action.
    """

    from erpnext.accounts.doctype.payment_request.payment_request import get_amount

    if amount is None:
        amount = get_amount(reference, None)

    pr = frappe.get_doc({
        "doctype": "Payment Request",
        "payment_request_type": "Inward",
        "party_type": "Customer",
        "party": party,
        "reference_doctype": reference.doctype,
        "reference_name": reference.name,
        "company": reference.company,
        "grand_total": amount,
        "currency": reference.currency,
        "mute_email": 1,
        "subject": f"Payment for {reference.name}",
    })
    pr.insert(ignore_permissions=True)

    if submit:
        pr.submit()

    return pr


def accounting_snapshot() -> dict:
    """Counts of every accounting artefact YOB must never create."""

    return {
        "Payment Entry": frappe.db.count("Payment Entry"),
        "Journal Entry": frappe.db.count("Journal Entry"),
        "GL Entry": frappe.db.count("GL Entry"),
        "Sales Invoice": frappe.db.count("Sales Invoice"),
        "Payment Ledger Entry": (
            frappe.db.count("Payment Ledger Entry")
            if frappe.db.table_exists("Payment Ledger Entry") else 0
        ),
    }
