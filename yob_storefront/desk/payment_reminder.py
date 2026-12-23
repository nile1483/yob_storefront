# Copyright (c) 2026, YOB and Shayona
"""Desk-facing reminder actions on Payment Request.

Thin by design: every rule lives in `services.reminder_service`, so the Desk
buttons, the scheduler and the tests all decide the same way.

PERMISSIONS. These are Desk methods for staff, so they use Frappe DocType
permissions -- `write` on the Payment Request to change or send a reminder,
`read` to look at one -- and NOT storefront application access, which governs
the customer-facing API. A reminder message carries a live payment link, so
read access to the history is deliberately no wider than read access to the
obligation itself.
"""

import frappe
from frappe import _
from frappe.utils import cint

from yob_storefront.services import collection_service as cs
from yob_storefront.services import reminder_service as rs

LOG = rs.LOG


def _load(payment_request: str):
    if not payment_request:
        frappe.throw(_("A Payment Request is required."), frappe.ValidationError)

    if not frappe.db.exists("Payment Request", payment_request):
        frappe.throw(_("Payment Request {0} does not exist.").format(payment_request),
                     frappe.DoesNotExistError)

    pr = frappe.get_doc("Payment Request", payment_request)
    pr.check_permission("read")

    return pr


def _assert_may_manage(pr):
    """Sending or previewing is a write-level action on the obligation."""

    pr.check_permission("write")


@frappe.whitelist()
def get_reminder_panel(payment_request=None):
    """Everything the Payment Request reminder UI shows, computed once."""

    pr = _load(payment_request)

    state = rs.reminder_state(pr)
    next_on = rs.next_due_date(pr) if pr.get(rs.F_ENABLED) else None
    stage = rs.stage_for(pr)
    offset = rs.day_offset(pr)

    try:
        rs.assert_sendable(pr, manual=False)
        blocked = None
    except rs.Skip as skip:
        blocked = str(skip.reason)

    return {
        "payment_request": pr.name,
        "enabled": bool(pr.get(rs.F_ENABLED)),
        "reminder_status": state,
        "stored_status": pr.get(rs.F_STATUS),
        "policy": pr.get(rs.F_POLICY),
        "due_date": pr.get(rs.F_DUE),
        "day_offset": offset,
        "days_remaining": (-offset if offset is not None and offset < 0 else 0),
        "days_overdue": (offset if offset is not None and offset > 0 else 0),
        "stage_label": (stage.stage_label or f"Row {stage.idx}") if stage else None,
        "stage_interval": int(stage.interval_days) if stage else None,
        "next_reminder": next_on,
        "stored_next_reminder": pr.get(rs.F_NEXT_ON),
        "last_reminder": pr.get(rs.F_LAST_SENT),
        "reminder_count": int(pr.get(rs.F_COUNT) or 0),
        "channel": pr.get(rs.F_CHANNEL) or "Email",
        # Phase 38. The full resolved TO list, plus its first address under the
        # key the panel has always published, so an older client keeps working.
        "recipients": rs.resolve_recipients(pr)["to"],
        "recipient": rs.resolve_recipient(pr),
        "pause_until": pr.get(rs.F_PAUSE_UNTIL),
        "stop_after": pr.get(rs.F_STOP_AFTER),
        # Why a reminder would not go out right now, or None. The single most
        # useful thing to show an operator who expected one.
        "blocked_reason": blocked,
        "dispatch_enabled": rs.dispatch_enabled(),
        "dispatch_hour": rs.dispatch_hour(),
        "collection_status": cs.derived_status(pr),
        "remaining_amount": cs.remaining_amount(pr),
        "payable_now": cs.payable_now(pr),
        "currency": pr.currency,
        "can_manage": bool(pr.has_permission("write")),
        "history": history(pr.name),
    }


@frappe.whitelist()
def history(payment_request=None):
    """This obligation's reminder attempts, newest first."""

    pr = _load(payment_request) if isinstance(payment_request, str) else payment_request
    name = pr if isinstance(pr, str) else pr.name

    return frappe.get_all(
        LOG,
        filters={"payment_request": name},
        fields=["name", "status", "trigger", "channel", "scheduled_on",
                "attempted_on", "sent_on", "recipient", "subject",
                "template_source", "stage_label", "payable_amount",
                "remaining_amount", "currency", "failure_reason",
                "email_queue", "communication", "retry_count"],
        order_by="attempted_on desc",
        limit_page_length=50,
    )


@frappe.whitelist()
def get_logged_message(log=None):
    """The exact HTML snapshot of one past reminder.

    Read through the log's own permissions: the snapshot contains a payment
    link, so it is no more readable than the obligation it belongs to.
    """

    if not log or not frappe.db.exists(LOG, log):
        frappe.throw(_("That reminder record does not exist."), frappe.DoesNotExistError)

    doc = frappe.get_doc(LOG, log)
    doc.check_permission("read")
    _load(doc.payment_request)

    return {
        "name": doc.name,
        "status": doc.status,
        "trigger": doc.trigger,
        "recipient": doc.recipient,
        "subject": doc.subject,
        "message": doc.message,
        "template_source": doc.template_source,
        "attempted_on": doc.attempted_on,
        "sent_on": doc.sent_on,
        "payment_link": doc.payment_link,
        "failure_reason": doc.failure_reason,
    }


@frappe.whitelist()
def preview_reminder(payment_request=None):
    """Exactly what would be sent, without sending or touching the schedule.

    READ-ONLY in every sense. `create_link=False` means no credential is minted
    or rotated: a preview must not invalidate a link the customer may already
    be holding. When no usable link exists the response says how one will be
    resolved at send time instead of silently showing none.
    """

    pr = _load(payment_request)
    _assert_may_manage(pr)

    composed = rs.compose(pr, create_link=False)

    try:
        rs.assert_sendable(pr, manual=False)
        blocked = None
    except rs.Skip as skip:
        blocked = str(skip.reason)

    plan = composed.get("attachment") or {}

    return {
        "payment_request": pr.name,
        # Requirement 4: the COMPLETE resolved lists, so an operator sees every
        # address before pressing Send rather than only the first one.
        "recipients": composed.get("recipients") or [],
        "recipient": composed["recipient"],
        "cc": composed.get("cc") or [],
        "bcc": composed.get("bcc") or [],
        "attachment": ({"doctype": plan.get("doctype"), "name": plan.get("name"),
                        "print_format": plan.get("print_format")}
                       if plan.get("attach") else None),
        "attachment_note": plan.get("reason"),
        # Phase 37A. Present when the attachment is planned but the site cannot
        # produce a PDF, so an operator sees it BEFORE pressing Send rather
        # than finding a Failed row afterwards.
        "attachment_warning": plan.get("warning"),
        "subject": composed["subject"],
        "message": composed["body"],
        "template_source": composed["template_source"],
        "payment_url": composed["payment_url"],
        "link_note": composed["link_note"],
        "channel": composed["channel"],
        "stage_label": composed["stage_label"],
        "currency": pr.currency,
        "remaining_amount": composed["summary"]["remaining_amount"],
        "payable_now": composed["summary"]["payable_now"],
        "collection_status": composed["summary"]["collection_status"],
        "blocked_reason": blocked,
        "would_send": blocked is None,
    }


@frappe.whitelist()
def send_reminder_now(payment_request=None):
    """Send one reminder immediately, through the automatic machinery.

    Same eligibility, recipient resolution, rendering, link handling and history
    as the scheduler -- only the trigger differs, which is recorded.

    EFFECT ON THE NEXT AUTOMATIC REMINDER, stated because it is a real decision:
    a manual send counts. It sets `Last Reminder` and increments the count, so
    `next_due_date` recomputes forward from today using the current stage's
    interval. Sending manually therefore DEFERS the next automatic reminder by
    one interval rather than sitting alongside it -- which is what an operator
    who has just chased somebody by hand wants, and it keeps a manual nudge from
    being followed by an automatic one the next morning.
    """

    pr = _load(payment_request)
    _assert_may_manage(pr)

    if not rs.dispatch_enabled():
        # Deliberately refused, not silently queued. A site with dispatch off
        # has not finished being configured, and a manual send is still a real
        # email to a real customer.
        frappe.throw(
            _("Reminder dispatch is switched off for this site. Enable "
              "Automatic Payment Reminders in YOB Store Settings first."),
            frappe.ValidationError)

    log = rs.send(pr, trigger="Manual")

    if not log:
        frappe.throw(_("A reminder for today has already been recorded."),
                     frappe.ValidationError)

    return {
        "log": log.name,
        "status": log.status,
        "recipient": log.recipient,
        "subject": log.subject,
        "reason": log.failure_reason,
        "email_queue": log.email_queue,
    }


@frappe.whitelist()
def set_reminder_state(payment_request=None, action=None, pause_until=None):
    """Pause, resume or stop reminders on a submitted Payment Request.

    These are the operational controls that must keep working after submission.
    None of them cancels the obligation, voids its payment link or changes what
    is collectible -- stopping reminders stops MESSAGES, nothing else.
    """

    pr = _load(payment_request)
    _assert_may_manage(pr)

    if action == "pause":
        if not pause_until:
            frappe.throw(_("A pause needs a date to pause until."),
                         frappe.ValidationError)

        values = {rs.F_PAUSE_UNTIL: pause_until}

    elif action == "resume":
        # Resuming clears both the pause and any stop date in the past, and
        # `next_due_date` then computes FORWARD -- so a long pause never
        # releases a backlog of missed reminders.
        values = {rs.F_PAUSE_UNTIL: None, rs.F_ENABLED: 1}

    elif action == "stop":
        values = {rs.F_ENABLED: 0, rs.F_PAUSE_UNTIL: None}

    else:
        frappe.throw(_("Unknown action {0}.").format(action), frappe.ValidationError)

    frappe.db.set_value("Payment Request", pr.name, values, update_modified=False)
    frappe.clear_document_cache("Payment Request", pr.name)
    pr.reload()
    rs.refresh_schedule(pr)

    return get_reminder_panel(pr.name)


@frappe.whitelist()
def generate_custom_html(payment_request=None, overwrite=None):
    """Build the branded HTML from the personalised note (Phase 37A).

    Inert by contract: it sends nothing, mints no payment link, touches no
    counter and does not move the schedule. It writes exactly one field, and
    only after the caller has confirmed any overwrite.

    `overwrite` must be truthy to replace a non-empty Custom HTML Message. The
    Desk button asks first; this check is what makes the refusal real for any
    other caller, rather than a courtesy the UI could skip.
    """

    pr = _load(payment_request)
    _assert_may_manage(pr)

    result = rs.generate_custom_html(pr)

    if result["replaces_existing"] and not cint(overwrite):
        return {"status": "confirm_required",
                "layout": result["layout"],
                "message": _("This request already has a Custom HTML Message. "
                             "Generating will replace it.")}

    # `db_set` rather than `save()`: the field is `allow_on_submit`, and a full
    # save of an issued Payment Request is the mutation the payment phases
    # exist to prevent.
    pr.db_set(rs.F_MESSAGE, result["html"], update_modified=False)
    frappe.clear_document_cache("Payment Request", pr.name)

    return {"status": "generated", "layout": result["layout"],
            "subject_untouched": True,
            "message": _("Custom HTML Message generated from {0}.").format(
                result["layout"])}


@frappe.whitelist()
def get_reminder_policies():
    """Enabled policies, for the Desk picker."""

    return frappe.get_all(rs.POLICY, filters={"enabled": 1},
                          fields=["name", "description"], order_by="name")


# ---------------------------------------------------------------------------
# Applying a Customer's recipient defaults to existing obligations (Phase 38.1)
# ---------------------------------------------------------------------------


def _assert_may_bulk_update(customer: str) -> str:
    """Two permissions, because the action spans two DocTypes.

    READ on the Customer, record-level: nothing on the customer master is
    modified, so demanding write would require a strictly broader permission
    than the task needs -- the same reasoning `desk.storefront_users` records.
    Being record-level is what stops a User Permission restriction being
    bypassed, so an operator limited to some customers cannot reach another's
    configuration through this button.

    WRITE on Payment Request, because that is what is actually changed. This is
    the DocType-level gate; `apply_recipient_update` re-checks every individual
    obligation, since a list condition and a document check must agree.
    """

    customer = (customer or "").strip()

    if not customer:
        frappe.throw(_("Customer is required."))

    if not frappe.db.exists("Customer", customer):
        frappe.throw(
            _("Save the Customer before updating its Payment Requests."))

    frappe.has_permission("Customer", "read", doc=customer, throw=True)
    frappe.has_permission("Payment Request", "write", throw=True)

    return customer


@frappe.whitelist()
def preview_recipient_update(customer=None):
    """What the update WOULD do. Reads only; writes and sends nothing.

    This is the confirmation an operator approves: how many obligations are
    eligible, and the three lists that would be merged into them.
    """

    customer = _assert_may_bulk_update(customer)
    plan = rs.plan_recipient_update(customer)

    return {
        "customer": plan["customer"],
        "configured": plan["configured"],
        "recipients": plan["defaults"]["to"],
        "cc": plan["defaults"]["cc"],
        "bcc": plan["defaults"]["bcc"],
        "eligible": plan["eligible"],
        "to_update": len(plan["changes"]),
        "unchanged": plan["unchanged"],
    }


@frappe.whitelist()
def apply_recipient_update(customer=None):
    """Add the Customer's recipient lists to its open Payment Requests.

    Re-plans server-side rather than acting on anything the dialog sent back:
    the count an operator saw is information, never authority.
    """

    customer = _assert_may_bulk_update(customer)

    return rs.apply_recipient_update(customer)
