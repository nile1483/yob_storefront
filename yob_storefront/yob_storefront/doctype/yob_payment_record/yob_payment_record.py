# Copyright (c) 2026, YOB and Shayona
"""One collected payment against one Payment Request.

WHAT THIS IS
------------
Operational evidence that money arrived. It is the only thing YOB counts when
it answers "how much of this Payment Request has been collected?".

WHAT THIS IS NOT
----------------
An accounting document. Inserting one creates **no** Payment Entry, no Journal
Entry, no Sales Invoice, no accounting advance and no GL entry; it submits no
Sales Order and it does not touch a Sales Invoice's `outstanding_amount`.
Accounting posting stays with ERPNext and remains a separate, deliberate act.
`tests/test_accounting_boundary.py` asserts this rather than trusting it.

IMMUTABILITY
------------
A collection record is history. Once inserted, the money fields, the source,
the obligation and the provider identifiers can never change -- the only
permitted transition is Recorded -> Reversed, which keeps the row and stops it
counting. That is why every field is `read_only` in the form and why
`validate()` refuses an edit to anything else: a mis-recorded payment is
reversed and re-recorded, never silently rewritten.

IDEMPOTENCY
-----------
`provider_payment_id` carries a UNIQUE index. Frappe coerces a blank value on a
unique field to NULL and MySQL permits unlimited NULLs, so manual records (which
have no provider payment) never collide, while one Razorpay payment can be
recorded exactly once -- enforced by the database, not only by a lookup.
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, now_datetime

#: Fields that describe the collection itself. None of them may change after
#: the row exists.
IMMUTABLE_FIELDS = (
    "payment_request",
    "customer",
    "amount",
    "currency",
    "paid_on",
    "source",
    "method",
    "reference",
    "provider_order_id",
    "provider_payment_id",
    "provider_log",
    "notes",
)

#: Instruments the Desk dialog offers for a manual collection. Advisory: the
#: field is Data because a provider reports its own vocabulary (`upi`, `card`,
#: `netbanking`, `wallet`), which must be stored as given.
MANUAL_METHODS = (
    "UPI",
    "Card",
    "Net Banking",
    "Bank Transfer",
    "Cheque",
    "Cash",
    "Other",
)


class YOBPaymentRecord(Document):
    def validate(self):
        self.set_server_owned_defaults()
        self.validate_obligation()
        self.validate_money()
        self.validate_reversal()
        self.validate_immutability()

    # ------------------------------------------------------------- defaults

    def set_server_owned_defaults(self):
        """Fill what the server owns. A caller never supplies these."""

        if not self.status:
            self.status = "Recorded"

        if not self.paid_on:
            self.paid_on = now_datetime()

        if not self.recorded_by:
            self.recorded_by = frappe.session.user

        if self.is_new() and self.payment_request:
            party_type, party, currency = frappe.db.get_value(
                "Payment Request", self.payment_request,
                ["party_type", "party", "currency"]) or (None, None, None)

            # The customer is DERIVED, never accepted: the obligation names the
            # party, and a record claiming another one would corrupt every
            # per-customer view built on this table.
            self.customer = party if party_type == "Customer" else None

            if not self.currency:
                self.currency = currency

    # ------------------------------------------------------------ obligation

    def validate_obligation(self):
        if not self.payment_request:
            frappe.throw(_("A Payment Request is required."), frappe.ValidationError)

        pr = frappe.db.get_value(
            "Payment Request", self.payment_request,
            ["name", "docstatus", "status", "currency", "grand_total",
             "party_type", "party"], as_dict=True)

        if not pr:
            frappe.throw(_("Payment Request {0} does not exist.").format(self.payment_request),
                         frappe.DoesNotExistError)

        if pr.docstatus == 2:
            frappe.throw(
                _("Payment Request {0} is cancelled and cannot collect payment.").format(pr.name),
                frappe.ValidationError,
            )

        self._pr = pr

    # ----------------------------------------------------------------- money

    def validate_money(self):
        from yob_storefront.services.collection_service import collectible_amount

        if flt(self.amount) <= 0:
            frappe.throw(_("Amount Collected must be greater than zero."),
                         frappe.ValidationError)

        if self.currency != self._pr.currency:
            frappe.throw(
                _("Currency {0} does not match the Payment Request currency {1}.").format(
                    self.currency, self._pr.currency),
                frappe.ValidationError,
            )

        # Only a NEW record consumes headroom. Re-validating an existing row
        # against the total that already includes it would refuse every edit.
        if not self.is_new():
            return

        headroom = collectible_amount(self.payment_request)

        if flt(self.amount) > headroom + 0.005:
            frappe.throw(
                _("Amount Collected {0} is more than the {1} still collectible "
                  "against Payment Request {2}.").format(
                    frappe.format_value(flt(self.amount), {"fieldtype": "Currency"}),
                    frappe.format_value(headroom, {"fieldtype": "Currency"}),
                    self.payment_request),
                frappe.ValidationError,
            )

    # -------------------------------------------------------------- reversal

    def validate_reversal(self):
        if self.status != "Reversed":
            # Nothing may be left behind from a reversal that is being undone;
            # undoing one is not a supported transition, so this only guards a
            # hand-built document.
            if self.reversed_on or self.reversed_by or self.reversal_reason:
                frappe.throw(
                    _("Reversal details are only valid on a Reversed record."),
                    frappe.ValidationError,
                )
            return

        if not (self.reversal_reason or "").strip():
            frappe.throw(_("A reversal reason is required."), frappe.ValidationError)

        if not self.reversed_on:
            self.reversed_on = now_datetime()

        if not self.reversed_by:
            self.reversed_by = frappe.session.user

    # ----------------------------------------------------------- immutability

    def validate_immutability(self):
        """Collection history is append-only; only the reversal may change it."""

        if self.is_new():
            return

        before = self.get_doc_before_save()

        if not before:
            return

        for field in IMMUTABLE_FIELDS:
            if (before.get(field) or None) != (self.get(field) or None):
                frappe.throw(
                    _("{0} cannot be changed on a payment record. Reverse it and "
                      "record a correction instead.").format(
                        self.meta.get_label(field)),
                    frappe.ValidationError,
                )

        if before.status == "Reversed" and self.status != "Reversed":
            frappe.throw(_("A reversed payment record cannot be reinstated."),
                         frappe.ValidationError)
