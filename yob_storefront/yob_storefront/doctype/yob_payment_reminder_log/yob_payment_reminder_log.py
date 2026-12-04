# Copyright (c) 2026, YOB and Shayona
"""An immutable record of one reminder attempt.

WHY IT IS IMMUTABLE
-------------------
The whole point of the history is answering "what exactly did we send that
customer?" months later. A log that recomputed its message from the current
template would answer "what would we send now", which is a different and much
less useful question -- and would quietly rewrite the past every time somebody
edited a template.

So `message`, `subject` and the amounts are SNAPSHOTS, written once by
`reminder_service` and never touched again. Every field is `read_only`, and the
controller refuses a post-insert change to the snapshot even from code.

No role is granted `delete` on this DocType, which is what makes the history
append-only. That is Frappe's own permission check doing the work; a controller
guard on top of it would be a second mechanism saying the same thing, and the
weaker of the two.

`status` is deliberately modest. `Queued` means Frappe's Email Queue accepted
it; `Sent` is written only when the queue entry itself reports having sent. It
is never a claim that the message was delivered or read, because nothing in
this system is told either of those things.
"""

import frappe
from frappe import _
from frappe.model.document import Document

#: Fields that are the historical snapshot. They may be set at insert and never
#: changed afterwards.
FROZEN = ("payment_request", "customer", "trigger", "channel", "scheduled_on",
          "attempted_on", "recipient", "subject", "message", "template_source",
          "requested_amount", "collected_amount", "remaining_amount",
          "payable_amount", "currency", "due_date", "policy", "stage_label",
          "payment_link", "cc", "bcc", "attachment", "attachment_print_format")

#: The only fields a later update may legitimately move: delivery outcome read
#: back from Frappe's own email machinery.
MUTABLE_AFTER_INSERT = ("status", "sent_on", "retry_count", "failure_reason",
                        "email_queue", "communication")


class YOBPaymentReminderLog(Document):
    def validate(self):
        self.set_customer()
        self.validate_snapshot_immutable()

    def set_customer(self):
        """Derived from the obligation, never accepted from a caller."""

        if not self.payment_request:
            frappe.throw(_("A reminder log needs a Payment Request."),
                         frappe.ValidationError)

        party_type, party = frappe.db.get_value(
            "Payment Request", self.payment_request,
            ["party_type", "party"]) or (None, None)

        self.customer = party if party_type == "Customer" else None

    def validate_snapshot_immutable(self):
        if self.is_new():
            return

        before = self.get_doc_before_save()

        if not before:
            return

        changed = [f for f in FROZEN if (before.get(f) or None) != (self.get(f) or None)]

        if changed:
            frappe.throw(
                _("A reminder log is a historical record and cannot be edited: "
                  "{0}. Only the delivery outcome may be updated.").format(
                    ", ".join(changed)),
                frappe.ValidationError)
