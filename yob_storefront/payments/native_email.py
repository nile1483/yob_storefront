# Copyright (c) 2026, YOB and Shayona
"""Suppress ERPNext's own Payment Request email, when the merchant asks (37A).

WHY `validate` AND NOT `before_submit`
--------------------------------------
ERPNext sends the mail from INSIDE its own `before_submit`
(`erpnext/accounts/doctype/payment_request/payment_request.py`):

    def before_submit(self):
        ...
        self.set_payment_request_url()
        if not (self.mute_email or self.flags.mute_email):
            self.send_email()
            self.make_communication_entry()

So the flag has to be set before that method runs, and a `before_submit` hook
would be racing it -- Frappe's hook composition does not guarantee our handler
lands first. `validate` always runs before `before_submit` on the same save, so
hooking it removes the ordering question entirely. No core method is overridden.

The STORED field is set, not `flags.mute_email`: it is what ERPNext itself
reads, it survives the request, and staff can see on the document that the
native mail was muted rather than lost.
"""

import frappe

APPLICABLE_REFERENCES = ("Sales Order", "Sales Invoice")


def suppress_native_email(doc, method=None):
    """Mute ERPNext's submission email for applicable requests.

    Narrow on purpose. The setting only reaches an **Inward** request to a
    **Customer**, against a **Sales Order or Sales Invoice**, in the **store's
    own company** -- the population YOB issues payment links for. An Outward
    request, a supplier request, or another company's request is somebody
    else's email and is left alone.

    ONE-DIRECTIONAL. It only ever sets the flag, never clears it: a request a
    user muted by hand stays muted when the global setting is off, which is
    what "do not override an explicitly muted request" requires.

    Applied whether or not a YOB payment link exists yet, because ERPNext sends
    on submit regardless and the merchant's intent is about the email, not
    about YOB's link.
    """

    if doc.doctype != "Payment Request" or doc.docstatus != 0:
        # Only the draft window matters: the mail goes out during the submit
        # that follows, and `mute_email` is not editable after submit anyway.
        return

    if doc.mute_email:
        return

    if not _enabled():
        return

    if doc.payment_request_type != "Inward" or doc.party_type != "Customer":
        return

    if doc.reference_doctype not in APPLICABLE_REFERENCES:
        return

    if not _is_store_company(doc.company):
        return

    doc.mute_email = 1


def _enabled() -> bool:
    try:
        return bool(frappe.db.get_single_value(
            "YOB Store Settings", "disable_native_payment_request_email"))
    except Exception:
        # A site mid-migration has no such field. Never let a missing setting
        # fail somebody's Payment Request.
        return False


def _is_store_company(company) -> bool:
    """Blank store company means 'not configured', so nothing is suppressed."""

    if not company:
        return False

    store_company = frappe.db.get_single_value("YOB Store Settings", "company")

    return bool(store_company) and store_company == company
