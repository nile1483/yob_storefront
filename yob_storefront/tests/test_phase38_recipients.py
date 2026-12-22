# Copyright (c) 2026, YOB and Shayona
"""Multiple payment reminder recipients (Phase 38).

NO REAL EMAIL IS EVER SENT. These cases inherit `ReminderCase`, which patches
`frappe.sendmail` in `setUp` before any fixture exists and records the call
instead of performing it. Inheriting rather than re-building that harness is
deliberate: a second fixture base for the same feature is a second place for
"a reminder was sent" to mean something slightly different.

WHAT IS BEING PINNED. The feature is three stored lists plus one resolver, and
nearly every requirement is about the BOUNDARY between a default and a decision:

* the Customer's lists are DEFAULTS, read once when a Payment Request is
  created and never again -- so a later edit to the Customer cannot reach an
  obligation, and an address staff removed is never restored;
* a blank TO list still resolves to the Customer's own email address, which is
  what every request created before this phase stores;
* the site-wide CC/BCC still apply to everything, on top of the per-obligation
  lists rather than instead of them.
"""

import frappe

from yob_storefront.desk import payment_reminder as api
from yob_storefront.services import reminder_service as rs
from yob_storefront.tests import payment_fixtures as fx
from yob_storefront.tests.test_payment_reminders import ReminderCase


class RecipientCase(ReminderCase):
    """Shared helpers. No tests of its own."""

    def customer_defaults(self, **values):
        """Set the Customer's reminder defaults, inside the test's savepoint."""

        doc = frappe.get_doc("Customer", fx.CUSTOMER)

        for field, value in values.items():
            doc.set(field, value)

        doc.save()
        frappe.clear_document_cache("Customer", fx.CUSTOMER)

        return doc

    def set_lists(self, pr, **values):
        """Write the obligation's own lists the way the Desk form would.

        A `save()`, not `db.set_value`: these fields are `allow_on_submit`, so
        the point of several of these tests is that the hooks registered on the
        SUBMITTED save path run.
        """

        doc = frappe.get_doc("Payment Request", pr.name)

        for field, value in values.items():
            doc.set(field, value)

        doc.save()
        frappe.clear_document_cache("Payment Request", pr.name)

        return doc

    def stored(self, pr, field):
        return frappe.db.get_value("Payment Request", pr.name, field)


# =========================================================
# 1. SEEDING A NEW OBLIGATION
# =========================================================

class DefaultsCase(RecipientCase):

    def test_a_request_with_no_customer_extras_seeds_only_the_primary(self):
        pr, _pol = self.obligation()

        self.assertEqual(self.stored(pr, rs.F_RECIPIENT), self.customer_email)
        self.assertFalse(self.stored(pr, rs.F_CC))
        self.assertFalse(self.stored(pr, rs.F_BCC))

    def test_customer_additional_recipients_follow_the_primary(self):
        self.customer_defaults(
            **{rs.CUSTOMER_RECIPIENTS: "ops@example.test, finance@example.test"})

        pr, _pol = self.obligation()

        self.assertEqual(
            self.stored(pr, rs.F_RECIPIENT),
            f"{self.customer_email}, ops@example.test, finance@example.test")

    def test_customer_cc_and_bcc_are_seeded_onto_the_request(self):
        self.customer_defaults(**{rs.CUSTOMER_CC: "sales@example.test",
                                  rs.CUSTOMER_BCC: "audit@example.test"})

        pr, _pol = self.obligation()

        self.assertEqual(self.stored(pr, rs.F_CC), "sales@example.test")
        self.assertEqual(self.stored(pr, rs.F_BCC), "audit@example.test")

    def test_the_customer_primary_is_not_duplicated_by_its_own_additions(self):
        self.customer_defaults(
            **{rs.CUSTOMER_RECIPIENTS: f"{self.customer_email.upper()}, ops@example.test"})

        pr, _pol = self.obligation()

        self.assertEqual(self.stored(pr, rs.F_RECIPIENT),
                         f"{self.customer_email}, ops@example.test")

    def test_a_customer_without_an_email_seeds_only_the_additions(self):
        frappe.db.set_value("Customer", fx.CUSTOMER, "email_id", "")
        frappe.clear_document_cache("Customer", fx.CUSTOMER)
        self.customer_defaults(**{rs.CUSTOMER_RECIPIENTS: "ops@example.test"})

        pr, _pol = self.obligation()

        self.assertEqual(self.stored(pr, rs.F_RECIPIENT), "ops@example.test")

    def test_a_later_change_to_the_customer_never_reaches_an_existing_request(self):
        pr, _pol = self.obligation()

        self.customer_defaults(**{rs.CUSTOMER_RECIPIENTS: "late@example.test"})

        self.assertEqual(self.stored(pr, rs.F_RECIPIENT), self.customer_email)
        self.assertNotIn("late@example.test",
                         rs.resolve_recipients(pr.name)["to"])

    def test_a_removed_recipient_is_not_restored_by_the_next_save(self):
        """The requirement in one test: "do not silently re-add"."""

        self.customer_defaults(**{rs.CUSTOMER_RECIPIENTS: "ops@example.test"})
        pr, _pol = self.obligation()

        # Staff delete the customer's own address, keeping only the addition.
        self.set_lists(pr, **{rs.F_RECIPIENT: "ops@example.test"})
        # ... and save again, which is when a re-asserting default would strike.
        self.set_lists(pr, **{rs.F_SUBJECT: "Unrelated edit"})

        self.assertEqual(self.stored(pr, rs.F_RECIPIENT), "ops@example.test")
        self.assertEqual(rs.resolve_recipients(pr.name)["to"],
                         ["ops@example.test"])

    def test_recipient_fields_remain_editable_after_submission(self):
        pr, _pol = self.obligation(submit=True)

        self.assertEqual(frappe.db.get_value("Payment Request", pr.name,
                                             "docstatus"), 1)

        self.set_lists(pr, **{rs.F_RECIPIENT: "after@example.test",
                              rs.F_CC: "cc@example.test"})

        self.assertEqual(self.stored(pr, rs.F_RECIPIENT), "after@example.test")
        self.assertEqual(self.stored(pr, rs.F_CC), "cc@example.test")


# =========================================================
# 2. RESOLUTION
# =========================================================

class ResolutionCase(RecipientCase):

    def test_a_blank_list_still_resolves_the_customer_email(self):
        """Backward compatibility: every pre-Phase-38 request stores blank."""

        pr, _pol = self.obligation()

        # Exactly the stored state of a request created before this phase.
        frappe.db.set_value("Payment Request", pr.name,
                            {rs.F_RECIPIENT: None, rs.F_CC: None, rs.F_BCC: None},
                            update_modified=False)
        frappe.clear_document_cache("Payment Request", pr.name)

        groups = rs.resolve_recipients(pr.name)

        self.assertEqual(groups["to"], [self.customer_email])
        self.assertEqual(groups["cc"], [])
        self.assertEqual(groups["bcc"], [])
        self.assertEqual(rs.resolve_recipient(pr.name), self.customer_email)

    def test_global_cc_and_bcc_apply_on_top_of_the_request_lists(self):
        frappe.db.set_single_value("YOB Store Settings", {
            "reminder_cc": "global-cc@example.test",
            "reminder_bcc": "global-bcc@example.test"})
        frappe.clear_document_cache("YOB Store Settings", "YOB Store Settings")

        pr, _pol = self.obligation()
        self.set_lists(pr, **{rs.F_CC: "own-cc@example.test",
                              rs.F_BCC: "own-bcc@example.test"})

        groups = rs.resolve_recipients(pr.name)

        self.assertEqual(groups["cc"],
                         ["own-cc@example.test", "global-cc@example.test"])
        self.assertEqual(groups["bcc"],
                         ["own-bcc@example.test", "global-bcc@example.test"])

    def test_to_wins_over_cc_and_cc_over_bcc(self):
        pr, _pol = self.obligation()
        self.set_lists(pr, **{
            rs.F_RECIPIENT: "one@example.test, two@example.test",
            rs.F_CC: "TWO@example.test, three@example.test",
            rs.F_BCC: "Three@example.test, four@example.test",
        })

        groups = rs.resolve_recipients(pr.name)

        self.assertEqual(groups["to"], ["one@example.test", "two@example.test"])
        self.assertEqual(groups["cc"], ["three@example.test"])
        self.assertEqual(groups["bcc"], ["four@example.test"])

    def test_an_address_repeated_inside_one_group_appears_once(self):
        pr, _pol = self.obligation()
        self.set_lists(pr, **{
            rs.F_RECIPIENT: "dup@example.test, DUP@example.test, other@example.test"})

        self.assertEqual(rs.resolve_recipients(pr.name)["to"],
                         ["dup@example.test", "other@example.test"])

    def test_an_emptied_list_falls_back_to_the_customer_email(self):
        """A STATED limitation, pinned so it cannot change unnoticed.

        Blank has to keep meaning "the customer's own address", because that is
        what every request created before this phase stores and requirement 5
        says those must keep working. Clearing the field therefore restores the
        default rather than addressing nobody; staff who want no reminder at all
        turn reminders off, which is the switch that says so.
        """

        pr, _pol = self.obligation()
        self.set_lists(pr, **{rs.F_RECIPIENT: ""})

        self.assertEqual(rs.resolve_recipients(pr.name)["to"],
                         [self.customer_email])

    def test_no_address_anywhere_resolves_to_nobody(self):
        frappe.db.set_value("Customer", fx.CUSTOMER, "email_id", "")
        frappe.clear_document_cache("Customer", fx.CUSTOMER)

        pr, _pol = self.obligation()
        frappe.db.set_value("Payment Request", pr.name, rs.F_RECIPIENT, None,
                            update_modified=False)
        frappe.clear_document_cache("Payment Request", pr.name)

        self.assertEqual(rs.resolve_recipients(pr.name)["to"], [])
        self.assertIsNone(rs.resolve_recipient(pr.name))


# =========================================================
# 3. VALIDATION
# =========================================================

class ValidationCase(RecipientCase):

    def test_an_invalid_customer_address_is_refused(self):
        with self.assertRaises(frappe.ValidationError):
            self.customer_defaults(
                **{rs.CUSTOMER_RECIPIENTS: "ops@example.test, not-an-address"})

    def test_an_invalid_request_address_is_refused(self):
        pr, _pol = self.obligation(submit=False)

        with self.assertRaises(frappe.ValidationError):
            self.set_lists(pr, **{rs.F_CC: "fine@example.test, broken"})

    def test_an_invalid_address_is_refused_on_a_submitted_request(self):
        """`validate` does not run on a submitted save; the validator is also
        registered on `before_update_after_submit` precisely for this."""

        pr, _pol = self.obligation(submit=True)

        with self.assertRaises(frappe.ValidationError):
            self.set_lists(pr, **{rs.F_RECIPIENT: "still@example.test, broken"})

    def test_stored_lists_are_canonicalised_on_save(self):
        pr, _pol = self.obligation()
        self.set_lists(pr, **{
            rs.F_RECIPIENT: "  a@example.test ;\n b@example.test , A@example.test "})

        self.assertEqual(self.stored(pr, rs.F_RECIPIENT),
                         "a@example.test, b@example.test")

    def test_customer_lists_are_canonicalised_on_save(self):
        doc = self.customer_defaults(
            **{rs.CUSTOMER_CC: "x@example.test;\ny@example.test"})

        self.assertEqual(doc.get(rs.CUSTOMER_CC),
                         "x@example.test, y@example.test")


# =========================================================
# 4. DISPATCH
# =========================================================

class DispatchCase(RecipientCase):

    def sent_call(self):
        self.assertEqual(len(self.sent), 1, "expected exactly one mail")
        return self.sent[0]

    def test_every_to_address_reaches_the_mailer(self):
        pr, _pol = self.obligation(due_in=0)
        self.set_lists(pr, **{
            rs.F_RECIPIENT: "a@example.test, b@example.test",
            rs.F_CC: "c@example.test",
            rs.F_BCC: "d@example.test"})

        log = rs.send(pr.name, trigger="Manual")

        self.assertEqual(log.status, "Queued")
        call = self.sent_call()
        self.assertEqual(call["recipients"], ["a@example.test", "b@example.test"])
        self.assertEqual(call["cc"], ["c@example.test"])
        self.assertEqual(call["bcc"], ["d@example.test"])

    def test_bcc_is_never_in_the_to_or_cc_lists(self):
        pr, _pol = self.obligation(due_in=0)
        self.set_lists(pr, **{rs.F_RECIPIENT: "a@example.test",
                              rs.F_BCC: "hidden@example.test"})

        rs.send(pr.name, trigger="Manual")
        call = self.sent_call()

        self.assertNotIn("hidden@example.test", call["recipients"])
        self.assertNotIn("hidden@example.test", call.get("cc") or [])
        self.assertIn("hidden@example.test", call["bcc"])

    def test_manual_and_scheduled_sends_resolve_the_same_recipients(self):
        self.customer_defaults(**{rs.CUSTOMER_RECIPIENTS: "ops@example.test",
                                  rs.CUSTOMER_CC: "cc@example.test"})

        manual_pr, pol = self.obligation(due_in=0)
        rs.send(manual_pr.name, trigger="Manual")
        manual = self.sent_call()

        self.sent.clear()

        scheduled_pr, _pol = self.obligation(due_in=0, policy=pol)
        rs.send(scheduled_pr.name, trigger="Automatic")
        scheduled = self.sent_call()

        for key in ("recipients", "cc", "bcc"):
            self.assertEqual(manual.get(key), scheduled.get(key), key)

        self.assertEqual(manual["recipients"],
                         [self.customer_email, "ops@example.test"])

    def test_an_obligation_with_no_recipient_is_skipped_not_sent(self):
        frappe.db.set_value("Customer", fx.CUSTOMER, "email_id", "")
        frappe.clear_document_cache("Customer", fx.CUSTOMER)

        pr, _pol = self.obligation(due_in=0)
        frappe.db.set_value("Payment Request", pr.name, rs.F_RECIPIENT, None,
                            update_modified=False)
        frappe.clear_document_cache("Payment Request", pr.name)

        log = rs.send(pr.name, trigger="Manual")

        self.assertEqual(log.status, "Skipped")
        self.assertEqual(self.sent, [])
        self.assertIn("No recipient", log.failure_reason)


# =========================================================
# 5. PREVIEW AND HISTORY
# =========================================================

class PreviewAndHistoryCase(RecipientCase):

    def test_the_preview_publishes_the_complete_lists(self):
        frappe.db.set_single_value("YOB Store Settings",
                                   "reminder_cc", "global@example.test")
        frappe.clear_document_cache("YOB Store Settings", "YOB Store Settings")

        pr, _pol = self.obligation(due_in=0)
        self.set_lists(pr, **{rs.F_RECIPIENT: "a@example.test, b@example.test",
                              rs.F_CC: "c@example.test",
                              rs.F_BCC: "d@example.test"})

        preview = api.preview_reminder(payment_request=pr.name)

        self.assertEqual(preview["recipients"],
                         ["a@example.test", "b@example.test"])
        self.assertEqual(preview["recipient"], "a@example.test")
        self.assertEqual(preview["cc"], ["c@example.test", "global@example.test"])
        self.assertEqual(preview["bcc"], ["d@example.test"])
        self.assertEqual(self.sent, [], "a preview must send nothing")

    def test_the_panel_publishes_the_complete_to_list(self):
        pr, _pol = self.obligation()
        self.set_lists(pr, **{rs.F_RECIPIENT: "a@example.test, b@example.test"})

        panel = api.get_reminder_panel(payment_request=pr.name)

        self.assertEqual(panel["recipients"],
                         ["a@example.test", "b@example.test"])
        self.assertEqual(panel["recipient"], "a@example.test")

    def test_history_records_every_address_actually_written_to(self):
        pr, _pol = self.obligation(due_in=0)
        addresses = [f"person{n}@example.test" for n in range(1, 8)]
        self.set_lists(pr, **{rs.F_RECIPIENT: ", ".join(addresses),
                              rs.F_CC: "cc@example.test",
                              rs.F_BCC: "bcc@example.test"})

        log = rs.send(pr.name, trigger="Manual")
        stored = frappe.get_doc(rs.LOG, log.name)

        # Longer than the 140 characters the field held before this phase, which
        # is why it was widened: a truncated history would misreport who was
        # written to.
        self.assertGreater(len(stored.recipient), 140)
        self.assertEqual(stored.recipient, ", ".join(addresses))
        self.assertEqual(stored.cc, "cc@example.test")
        self.assertEqual(stored.bcc, "bcc@example.test")

        self.assertEqual(self.sent_recipients(), addresses)

    def sent_recipients(self):
        self.assertEqual(len(self.sent), 1)
        return self.sent[0]["recipients"]
