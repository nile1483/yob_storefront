# Copyright (c) 2026, YOB and Shayona
"""Payment Due Date and the derived Due Alert (Phase 37A, requirement 9).

TWO DATES, DELIBERATELY SEPARATE
--------------------------------
`custom_payment_due_date`   when the MONEY is due. An ordinary receivable fact.
`custom_reminder_due_date`  what the reminder POLICY measures from.

They are not the same question. A domain renewal reminder is anchored on the
expiry date; a subscription's on its renewal date; neither is the date an
invoice becomes overdue. Collapsing them would force a merchant chasing a
renewal to misstate when the money was owed, or vice versa. They are allowed to
differ, and `reminder_service.schedule_anchor()` states the precedence in one
place: the explicit reminder date wins, and the payment due date is the
fallback for an ordinary receivable that has no renewal semantics.

NOTHING DATE-DEPENDENT IS STORED
--------------------------------
`custom_payment_due_date` is a stored fact -- it does not change on its own.
The OVERDUE state is derived on every read from that date and today's date, and
is deliberately not persisted anywhere. A stored "Overdue" would go stale at
midnight with no event behind it and would need a scheduler to chase, which is
the same reasoning that kept `Expired` out of the stored collection projection
(see `docs/context.md`, "Why `Expired` is not stored").
"""

import frappe
from frappe import _
from frappe.utils import getdate, today

from yob_storefront.services import collection_service as cs

#: The stored due date.
F_PAYMENT_DUE = "custom_payment_due_date"

#: Reference types a due date can be resolved from.
RESOLVABLE_REFERENCES = ("Sales Invoice", "Sales Order")

# ---------------------------------------------------------
# Due Alert thresholds
# ---------------------------------------------------------
# Upper bound, in days overdue, of each band. `None` is "everything beyond".
# Negative days means the date is still in the future.
#
# THESE NUMBERS ARE MIRRORED IN `public/js/payment_request_list.js`, because the
# list formatter has to classify rows in the browser without a server call.
# `test_payment_due_date.ThresholdParityCase` parses that file and fails if the
# two ever disagree, so the duplication cannot drift silently.
OVERDUE_RECENT_MAX = 7      # 1..7   days overdue
OVERDUE_MEDIUM_MAX = 30     # 8..30  days overdue

#: Machine states. The colours live with the renderer, not here.
NOT_DUE = "not_due"
DUE_TODAY = "due_today"
OVERDUE_RECENT = "overdue_recent"
OVERDUE_MEDIUM = "overdue_medium"
OVERDUE_SEVERE = "overdue_severe"

#: Collection states that must never show an overdue warning. `Partially Paid`
#: is deliberately NOT here: a part-paid obligation still owes its remainder,
#: and hiding the warning would hide a live receivable.
SILENT_STATUSES = (cs.PAID, cs.CANCELLED)


def resolve_payment_due_date(pr):
    """The due date implied by the reference document, or None.

    NEVER INVENTS ONE. Returning None is a normal answer and means "this
    obligation has no due date that can be established from its reference" --
    staff may still type one. The alternative, guessing from `transaction_date`
    plus some assumed credit period, would put a fabricated date in front of a
    customer in a reminder.
    """

    doctype = pr.get("reference_doctype")
    name = pr.get("reference_name")

    if doctype not in RESOLVABLE_REFERENCES or not name:
        return None

    if not frappe.db.exists(doctype, name):
        return None

    if doctype == "Sales Invoice":
        # ERPNext's own canonical field. It is itself derived from the payment
        # schedule (the latest instalment), so reading it rather than
        # re-deriving keeps one answer instead of two.
        due = frappe.db.get_value("Sales Invoice", name, "due_date")

        return getdate(due) if due else None

    return _sales_order_due_date(name)


def _sales_order_due_date(name):
    """A Sales Order's due date, only when its schedule is unambiguous.

    A Sales Order has no `due_date` of its own; it has a `payment_schedule`
    that may hold several instalments. One date is an answer. Several DIFFERENT
    dates are not: picking the earliest would overstate how overdue the
    obligation is, and the latest would understate it. Neither is a fact, so
    the field is left blank for a human to decide.

    Rows that share one date are not ambiguous -- that is one deadline split
    across terms -- so the set of distinct dates is what is counted, not the
    number of rows.
    """

    rows = frappe.get_all("Payment Schedule",
                          filters={"parent": name, "parenttype": "Sales Order"},
                          pluck="due_date")

    distinct = {getdate(d) for d in rows if d}

    if len(distinct) == 1:
        return distinct.pop()

    return None


def apply_default_due_date(doc, method=None):
    """Seed the due date on a NEW Payment Request, and only then.

    ON INSERT ONLY, which is the whole point. This is a DEFAULT, not a rule
    the system keeps re-asserting: if it ran on every validate, a staff member
    who deliberately CLEARED the date would find it back after the next save,
    and clearing it would be impossible. "Never overwrite a manually maintained
    value" has to include the value `blank`.

    A blank field on an existing request is therefore left alone here; the
    one-time patch is what fills those in, once.
    """

    if doc.doctype != "Payment Request" or not doc.is_new():
        return

    if doc.get(F_PAYMENT_DUE):
        return

    resolved = resolve_payment_due_date(doc)

    if resolved:
        doc.set(F_PAYMENT_DUE, resolved)


def due_alert(pr, on_date=None):
    """The derived Due Alert, or None when there is nothing to say.

    Returns ``{"state", "label", "days_overdue", "due_date"}``. `days_overdue`
    is positive when overdue, 0 on the due date, and negative while the date is
    still ahead.

    DATE-ONLY COMPARISON. Both sides go through `getdate()`, so a `Date` field,
    a `datetime` and a string all compare as calendar dates. Comparing a
    datetime against a date is what produced the Phase 37A production
    `TypeError`, and overdue-ness is a question about days, not instants.
    """

    pr = cs._pr(pr)
    due = pr.get(F_PAYMENT_DUE)

    if not due:
        return None

    # A settled or abandoned obligation owes nothing, so an overdue warning on
    # it would be noise at best and a false dunning signal at worst.
    if _is_silent(pr):
        return None

    due = getdate(due)
    days_overdue = (getdate(on_date or today()) - due).days

    if days_overdue < 0:
        state, label = NOT_DUE, _("Not Due")
    elif days_overdue == 0:
        state, label = DUE_TODAY, _("Due Today")
    else:
        label = _("Overdue {0} days").format(days_overdue) if days_overdue != 1 \
            else _("Overdue 1 day")

        if days_overdue <= OVERDUE_RECENT_MAX:
            state = OVERDUE_RECENT
        elif days_overdue <= OVERDUE_MEDIUM_MAX:
            state = OVERDUE_MEDIUM
        else:
            state = OVERDUE_SEVERE

    return {"state": state, "label": label,
            "days_overdue": days_overdue, "due_date": due}


def _is_silent(pr) -> bool:
    """Is this obligation one that must show no overdue warning?

    Asks `collection_service`, never the stored projection -- the same rule the
    rest of the app follows. A cancelled DOCUMENT counts too: ERPNext owns that
    lifecycle and a cancelled request is not a receivable.
    """

    if pr.get("docstatus") == 2:
        return True

    return cs.derived_status(pr) in SILENT_STATUSES
