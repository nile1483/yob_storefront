# Copyright (c) 2026, YOB and Shayona
"""Document events that keep the stored reminder schedule fresh.

WHY THESE EXIST
---------------
`custom_reminder_next_on` and `custom_reminder_status` are stored so the
scheduler can find candidates with one indexed query and so staff can filter a
list by them. Both are derived, and both change in response to things that run
no other YOB code:

* an operator enabling reminders, choosing a policy or setting the due date --
  an ordinary update-after-submit on the Payment Request;
* a pause, a stop date, or a policy swapped for a different cadence;
* the obligation becoming fully collected or cancelled, which completes the
  reminder lifecycle without anybody having touched a reminder field.

A stale stored value can only ever cause an obligation to be RECONSIDERED by
the sweep, never a message to be sent: `reminder_service.send` re-derives
eligibility from the authoritative collection calculation before anything
leaves. These handlers exist so the Desk shows an operator the truth, not
because dispatch depends on them.

Every handler writes two derived fields and nothing else. None sends a message,
creates an accounting document, or touches payment authorization.
"""

import frappe

from yob_storefront.services import reminder_service as rs


def refresh_reminder_schedule(doc, method=None):
    """Recompute the stored reminder status and next date for this request.

    Guarded, and deliberately so. This runs on every Payment Request write on a
    site that may never have enabled the feature, so it must be cheap and it
    must never be the reason a save fails: an obligation is a financial
    document, and a derived convenience field is not worth refusing one over.
    The failure is logged rather than swallowed silently.
    """

    if doc.doctype != "Payment Request" or not doc.name:
        return

    try:
        rs.refresh_schedule(doc)
    except Exception:
        frappe.log_error(frappe.get_traceback(),
                         f"YOB Reminder Schedule Refresh: {doc.name}")


def refresh_for_reference(doc, method=None):
    """A cancelled Sales Order or Sales Invoice completes its requests' reminders.

    Cancelling the reference makes every Payment Request against it
    uncollectible, so their reminder lifecycle is finished -- and nothing on the
    requests themselves was touched, which is why this hook is needed at all.
    """

    names = frappe.get_all(
        "Payment Request",
        filters={"reference_doctype": doc.doctype, "reference_name": doc.name},
        pluck="name",
    )

    for name in names:
        try:
            rs.refresh_schedule(name)
        except Exception:
            frappe.log_error(frappe.get_traceback(),
                             f"YOB Reminder Schedule Refresh: {name}")
