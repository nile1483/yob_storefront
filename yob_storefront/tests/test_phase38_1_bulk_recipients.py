# Copyright (c) 2026, YOB and Shayona
"""Applying a Customer's reminder recipients to existing obligations (38.1).

NO REAL EMAIL IS EVER SENT, and every case asserts it: these inherit the
Phase 38 `RecipientCase`, whose `setUp` patches `frappe.sendmail` before any
fixture exists. `self.sent` staying empty is a positive assertion in this
module, not an incidental fact -- requirement 5 forbids this operation sending
anything, and it would be an easy thing to break by routing the merge through
`send()` or the preview through `compose()`.

WHAT THIS FEATURE IS. Phase 38 made the Customer's lists DEFAULTS, read once
when an obligation is created and never again -- which is what makes an address
staff removed stay removed. The cost of that rule is that configuring a
customer does nothing for obligations already issued to them. This is the
operator action that closes the gap, and the tests below are mostly about the
boundary it must not cross: it ADDS recipients, it never removes one, it never
freezes a customer's current email onto an obligation that gains nothing, and
it never copies the site-wide CC/BCC into individual rows.
"""

from unittest.mock import patch

import frappe

from yob_storefront.desk import payment_reminder as api
from yob_storefront.services import collection_service as cs
from yob_storefront.services import reminder_service as rs
from yob_storefront.tests import payment_fixtures as fx
from yob_storefront.tests.test_phase38_recipients import RecipientCase

# The Desk user fixtures, imported rather than rebuilt. `test_payment_request_panel`
# already establishes the roles that do and do not hold Payment Request access on
# stock ERPNext, and a second set of test users would be a second answer to the
# same question.
from yob_storefront.tests.test_payment_request_panel import (
    OPERATOR,
    OUTSIDER,
    _user,
)

#: Everything this operation must leave exactly as it found it. Requirement 5
#: names schedules, policies, templates, payment links, collection status and
#: amounts; `modified` is here too, because the write is deliberately
#: `update_modified=False` and a bulk sweep that re-dated a merchant's whole
#: receivables ledger would reorder every list sorted by modification.
UNTOUCHED = (
    "modified",
    "docstatus",
    "status",
    "grand_total",
    "custom_checkout_token",
    "custom_checkout_expiry",
    "custom_payment_due_date",
    cs.COLLECTION_STATUS_FIELD,
    rs.F_ENABLED,
    rs.F_POLICY,
    rs.F_DUE,
    rs.F_NEXT_ON,
    rs.F_STATUS,
    rs.F_TEMPLATE,
    rs.F_SUBJECT,
    rs.F_MESSAGE,
    rs.F_LAST_SENT,
    rs.F_COUNT,
)


class BulkCase(RecipientCase):
    """Shared helpers. No tests of its own.

    THE SEEDED SITE ALREADY OWES MONEY. `YOB Demo Buyer` carries Payment
    Requests created by `seed_demo_data` long before any of these fixtures, and
    they are legitimately eligible -- reaching obligations that already existed
    is the entire point of this feature. So the assertions below are about the
    rows each test CREATED, measured against `self.pre_existing`, rather than
    absolute counts. An absolute count would pass or fail on how much demo data
    a bench happens to hold, which is not a property of this code.
    """

    def setUp(self):
        super().setUp()
        self.pre_existing = set(self.eligible_names())

    def snapshot(self, pr):
        return frappe.db.get_value("Payment Request", pr.name,
                                   list(UNTOUCHED), as_dict=True)

    def apply(self):
        return api.apply_recipient_update(customer=fx.CUSTOMER)

    def preview(self):
        return api.preview_recipient_update(customer=fx.CUSTOMER)

    def lists(self, pr):
        return frappe.db.get_value(
            "Payment Request", pr.name,
            [rs.F_RECIPIENT, rs.F_CC, rs.F_BCC], as_dict=True)

    def collect(self, pr, amount):
        """Record money against an obligation, the way staff would."""

        cs.record_manual_collection(pr, amount=amount, method="Cash")
        frappe.clear_document_cache("Payment Request", pr.name)

    def eligible_names(self):
        return rs.requests_open_for(fx.CUSTOMER)


# =========================================================
# 1. ELIGIBILITY
# =========================================================

class EligibilityCase(BulkCase):

    def test_an_unpaid_request_is_eligible(self):
        pr, _pol = self.obligation()

        self.assertEqual(cs.derived_status(pr), cs.UNPAID)
        self.assertIn(pr.name, self.eligible_names())

    def test_a_partially_paid_request_is_eligible(self):
        pr, _pol = self.obligation()
        self.collect(pr, 1)

        self.assertEqual(cs.derived_status(pr), cs.PARTIALLY_PAID)
        self.assertIn(pr.name, self.eligible_names())

    def test_a_fully_paid_request_is_excluded(self):
        pr, _pol = self.obligation()
        self.collect(pr, frappe.db.get_value("Payment Request", pr.name,
                                             "grand_total"))

        self.assertEqual(cs.derived_status(pr), cs.PAID)
        self.assertNotIn(pr.name, self.eligible_names())

    def test_a_cancelled_request_is_excluded(self):
        pr, _pol = self.obligation()
        frappe.get_doc("Payment Request", pr.name).cancel()
        frappe.clear_document_cache("Payment Request", pr.name)

        self.assertEqual(cs.derived_status(pr.name), cs.CANCELLED)
        self.assertNotIn(pr.name, self.eligible_names())

    def test_a_draft_request_is_eligible(self):
        pr, _pol = self.obligation(submit=False)

        self.assertEqual(frappe.db.get_value("Payment Request", pr.name,
                                             "docstatus"), 0)
        self.assertIn(pr.name, self.eligible_names())

    def test_eligibility_asks_the_live_status_not_the_stored_projection(self):
        """A forged projection must not decide what an operator's action reaches.

        The stored field is display and filtering only (Phase 36A). Here it is
        corrupted in both directions: a paid obligation labelled `Unpaid` stays
        excluded, and an unpaid one labelled `Paid` stays included.
        """

        paid, _pol = self.obligation()
        self.collect(paid, frappe.db.get_value("Payment Request", paid.name,
                                               "grand_total"))
        unpaid, _pol2 = self.obligation()

        frappe.db.set_value("Payment Request", paid.name,
                            cs.COLLECTION_STATUS_FIELD, cs.UNPAID,
                            update_modified=False)
        frappe.db.set_value("Payment Request", unpaid.name,
                            cs.COLLECTION_STATUS_FIELD, cs.PAID,
                            update_modified=False)
        frappe.clear_document_cache("Payment Request", paid.name)
        frappe.clear_document_cache("Payment Request", unpaid.name)

        names = self.eligible_names()

        self.assertNotIn(paid.name, names)
        self.assertIn(unpaid.name, names)

    def test_another_customers_obligation_is_never_touched(self):
        other = self.other_customer()
        mine, _pol = self.obligation()
        theirs, _pol2 = self.obligation()

        frappe.db.set_value("Payment Request", theirs.name, "party", other,
                            update_modified=False)
        frappe.clear_document_cache("Payment Request", theirs.name)

        self.customer_defaults(**{rs.CUSTOMER_RECIPIENTS: "ops@example.test"})
        self.apply()

        self.assertIn("ops@example.test",
                      self.lists(mine)[rs.F_RECIPIENT])
        self.assertNotIn("ops@example.test",
                         self.lists(theirs)[rs.F_RECIPIENT] or "")

    def other_customer(self):
        """A second Customer, inside this test's savepoint."""

        name = "_Test Other Reminder Buyer"

        if not frappe.db.exists("Customer", name):
            doc = frappe.get_doc({
                "doctype": "Customer",
                "customer_name": name,
                "customer_group": frappe.db.get_value("Customer Group",
                                                      {"is_group": 0}, "name"),
                "territory": frappe.db.get_value("Territory",
                                                 {"is_group": 0}, "name"),
            })
            doc.insert(ignore_permissions=True)

        return name


# =========================================================
# 2. THE MERGE
# =========================================================

class MergeCase(BulkCase):

    def test_additional_recipients_are_added_to_an_existing_list(self):
        """A manually configured recipient is PRESERVED, not replaced."""

        pr, _pol = self.obligation()
        self.set_lists(pr, **{rs.F_RECIPIENT: "manual@example.test"})
        self.customer_defaults(**{rs.CUSTOMER_RECIPIENTS: "ops@example.test"})

        self.apply()

        self.assertEqual(self.lists(pr)[rs.F_RECIPIENT],
                         "manual@example.test, ops@example.test")

    def test_a_blank_to_list_keeps_the_primary_customer_email(self):
        """Requirement 4's fallback clause, and why it exists.

        A blank TO list MEANS "the customer's own address". Adding to it makes
        it non-blank, and a non-blank list is taken exactly as it is at send
        time -- so writing the additions alone would silently stop addressing
        the customer.
        """

        pr, _pol = self.obligation()
        frappe.db.set_value("Payment Request", pr.name, rs.F_RECIPIENT, None,
                            update_modified=False)
        frappe.clear_document_cache("Payment Request", pr.name)

        self.customer_defaults(**{rs.CUSTOMER_RECIPIENTS: "ops@example.test"})
        self.apply()

        self.assertEqual(self.lists(pr)[rs.F_RECIPIENT],
                         f"{self.customer_email}, ops@example.test")

    def test_a_blank_to_list_is_left_blank_when_nothing_joins_it(self):
        """A STATED design decision, pinned so it cannot regress.

        With only a CC configured, the TO list gains nothing -- so it stays
        blank and keeps meaning "whatever the customer's address is today".
        Materialising the primary here would freeze the current address onto
        the obligation, which is exactly the backfill Phase 38 refused: a
        customer who later corrected their email would stop being reminded.
        """

        pr, _pol = self.obligation()
        frappe.db.set_value("Payment Request", pr.name, rs.F_RECIPIENT, None,
                            update_modified=False)
        frappe.clear_document_cache("Payment Request", pr.name)

        self.customer_defaults(**{rs.CUSTOMER_CC: "cc@example.test"})
        self.apply()

        stored = self.lists(pr)

        self.assertFalse(stored[rs.F_RECIPIENT])
        self.assertEqual(stored[rs.F_CC], "cc@example.test")
        self.assertEqual(rs.resolve_recipients(pr.name)["to"],
                         [self.customer_email])

    def test_cc_and_bcc_are_merged_independently(self):
        pr, _pol = self.obligation()
        self.set_lists(pr, **{rs.F_CC: "own-cc@example.test"})
        self.customer_defaults(**{rs.CUSTOMER_CC: "ops-cc@example.test",
                                  rs.CUSTOMER_BCC: "audit@example.test"})

        self.apply()
        stored = self.lists(pr)

        self.assertEqual(stored[rs.F_CC],
                         "own-cc@example.test, ops-cc@example.test")
        self.assertEqual(stored[rs.F_BCC], "audit@example.test")

    def test_an_address_removed_from_the_customer_is_not_removed_here(self):
        """Requirement 4, last clause. This operation only ever ADDS."""

        pr, _pol = self.obligation()
        self.customer_defaults(**{rs.CUSTOMER_RECIPIENTS: "ops@example.test"})
        self.apply()
        self.assertIn("ops@example.test", self.lists(pr)[rs.F_RECIPIENT])

        # The customer master changes its mind; the obligation does not.
        self.customer_defaults(**{rs.CUSTOMER_RECIPIENTS: "finance@example.test"})
        self.apply()

        stored = self.lists(pr)[rs.F_RECIPIENT]

        self.assertIn("ops@example.test", stored)
        self.assertIn("finance@example.test", stored)

    def test_the_site_wide_cc_is_never_copied_onto_an_obligation(self):
        """Requirement 4. `resolve_recipients` adds it at SEND time instead.

        Copying it in would freeze today's site-wide list onto each row, so a
        merchant who later changed their accounts mailbox would keep copying the
        old one from every obligation that had been through this button.
        """

        frappe.db.set_single_value("YOB Store Settings", {
            "reminder_cc": "global-cc@example.test",
            "reminder_bcc": "global-bcc@example.test"})
        frappe.clear_document_cache("YOB Store Settings", "YOB Store Settings")

        pr, _pol = self.obligation()
        self.customer_defaults(**{rs.CUSTOMER_CC: "ops-cc@example.test"})
        self.apply()

        stored = self.lists(pr)

        self.assertEqual(stored[rs.F_CC], "ops-cc@example.test")
        self.assertFalse(stored[rs.F_BCC])

        # ... and it still reaches the reminder, from the settings.
        groups = rs.resolve_recipients(pr.name)
        self.assertIn("global-cc@example.test", groups["cc"])
        self.assertIn("global-bcc@example.test", groups["bcc"])

    def test_duplicates_are_collapsed_with_to_winning_over_cc(self):
        pr, _pol = self.obligation()
        self.set_lists(pr, **{rs.F_RECIPIENT: "both@example.test"})
        self.customer_defaults(**{rs.CUSTOMER_CC: "BOTH@example.test, cc@example.test"})

        self.apply()
        stored = self.lists(pr)

        self.assertEqual(stored[rs.F_RECIPIENT], "both@example.test")
        self.assertEqual(stored[rs.F_CC], "cc@example.test")

    def test_an_address_already_present_in_a_different_case_is_not_doubled(self):
        pr, _pol = self.obligation()
        self.set_lists(pr, **{rs.F_RECIPIENT: "Ops@Example.test"})
        self.customer_defaults(**{rs.CUSTOMER_RECIPIENTS: "ops@example.test"})

        result = self.apply()

        self.assertEqual(self.lists(pr)[rs.F_RECIPIENT], "Ops@Example.test")
        self.assertNotIn(pr.name, result["updated_requests"])


# =========================================================
# 3. IDEMPOTENCE
# =========================================================

class IdempotenceCase(BulkCase):

    def test_a_second_run_changes_nothing(self):
        pr, _pol = self.obligation()
        self.customer_defaults(**{rs.CUSTOMER_RECIPIENTS: "ops@example.test",
                                  rs.CUSTOMER_CC: "cc@example.test",
                                  rs.CUSTOMER_BCC: "bcc@example.test"})

        first = self.apply()
        after_first = self.lists(pr)

        second = self.apply()
        third = self.apply()

        self.assertIn(pr.name, first["updated_requests"])
        self.assertEqual(second["updated"], 0)
        self.assertEqual(third["updated"], 0)
        self.assertEqual(second["skipped"], second["eligible"])
        self.assertEqual(self.lists(pr), after_first)

    def test_the_preview_reports_nothing_left_to_do(self):
        pr, _pol = self.obligation()
        self.customer_defaults(**{rs.CUSTOMER_RECIPIENTS: "ops@example.test"})

        before = self.preview()
        self.apply()
        after = self.preview()

        self.assertGreaterEqual(before["to_update"], 1)
        self.assertEqual(after["to_update"], 0)
        self.assertEqual(after["unchanged"], after["eligible"])

    def test_an_unconfigured_customer_proposes_nothing(self):
        pr, _pol = self.obligation()

        plan = self.preview()
        result = self.apply()

        self.assertFalse(plan["configured"])
        self.assertEqual(plan["to_update"], 0)
        self.assertEqual(result["updated"], 0)
        self.assertEqual(result["skipped"], result["eligible"])
        self.assertEqual(self.lists(pr)[rs.F_RECIPIENT], self.customer_email)


# =========================================================
# 4. SUBMITTED OBLIGATIONS, AND WHAT IS NOT WRITTEN
# =========================================================

class SubmittedCase(BulkCase):

    def test_a_submitted_obligation_is_updated(self):
        pr, _pol = self.obligation(submit=True)
        self.assertEqual(frappe.db.get_value("Payment Request", pr.name,
                                             "docstatus"), 1)

        self.customer_defaults(**{rs.CUSTOMER_RECIPIENTS: "ops@example.test"})
        result = self.apply()

        self.assertIn(pr.name, result["updated_requests"])
        self.assertIn("ops@example.test", self.lists(pr)[rs.F_RECIPIENT])

    def test_nothing_but_the_three_recipient_fields_is_written(self):
        pr, _pol = self.obligation(submit=True)
        self.customer_defaults(**{rs.CUSTOMER_RECIPIENTS: "ops@example.test",
                                  rs.CUSTOMER_BCC: "audit@example.test"})

        before = self.snapshot(pr)
        self.apply()
        after = self.snapshot(pr)

        for field in UNTOUCHED:
            with self.subTest(field=field):
                self.assertEqual(before[field], after[field])

    def test_the_collection_state_itself_is_unmoved(self):
        pr, _pol = self.obligation()
        self.collect(pr, 1)

        before = cs.collection_summary(pr.name)
        records = frappe.db.count("YOB Payment Record",
                                  {"payment_request": pr.name})

        self.customer_defaults(**{rs.CUSTOMER_RECIPIENTS: "ops@example.test"})
        self.apply()

        self.assertEqual(cs.derived_status(pr.name), cs.PARTIALLY_PAID)
        self.assertEqual(cs.collection_summary(pr.name)["remaining_amount"],
                         before["remaining_amount"])
        self.assertEqual(frappe.db.count("YOB Payment Record",
                                         {"payment_request": pr.name}), records)


# =========================================================
# 5. IT SENDS NOTHING
# =========================================================

class NoDispatchCase(BulkCase):

    def test_no_email_is_sent_and_no_history_row_is_written(self):
        pr, _pol = self.obligation(due_in=0)
        logs_before = frappe.db.count(rs.LOG, {"payment_request": pr.name})
        # A DELTA, not zero: other suites on this bench leave queue rows behind,
        # and what matters is that THIS operation adds none.
        queued_before = frappe.db.count("Email Queue", {})

        self.customer_defaults(**{rs.CUSTOMER_RECIPIENTS: "ops@example.test"})
        self.apply()

        self.assertEqual(self.sent, [], "this operation must send nothing")
        self.assertEqual(frappe.db.count(rs.LOG, {"payment_request": pr.name}),
                         logs_before)
        self.assertEqual(frappe.db.count("Email Queue", {}), queued_before)

    def test_the_preview_writes_nothing_at_all(self):
        pr, _pol = self.obligation()
        self.customer_defaults(**{rs.CUSTOMER_RECIPIENTS: "ops@example.test"})

        before = self.snapshot(pr)
        before_lists = self.lists(pr)

        plan = self.preview()

        self.assertGreaterEqual(plan["to_update"], 1)
        self.assertEqual(self.lists(pr), before_lists)
        self.assertEqual(self.snapshot(pr), before)
        self.assertEqual(self.sent, [])

    def test_the_resolved_reminder_recipients_follow_afterwards(self):
        """The point of the whole operation, end to end -- still unsent."""

        pr, _pol = self.obligation(due_in=0)
        self.customer_defaults(**{rs.CUSTOMER_RECIPIENTS: "ops@example.test",
                                  rs.CUSTOMER_CC: "cc@example.test"})
        self.apply()

        groups = rs.resolve_recipients(pr.name)

        self.assertEqual(groups["to"], [self.customer_email, "ops@example.test"])
        self.assertEqual(groups["cc"], ["cc@example.test"])
        self.assertEqual(self.sent, [])


# =========================================================
# 6. REPORTING
# =========================================================

class ReportingCase(BulkCase):

    def test_updated_and_skipped_are_counted_separately(self):
        changed, _pol = self.obligation()
        already, _pol2 = self.obligation(policy=_pol)

        self.set_lists(already, **{
            rs.F_RECIPIENT: f"{self.customer_email}, ops@example.test"})
        self.customer_defaults(**{rs.CUSTOMER_RECIPIENTS: "ops@example.test"})

        result = self.apply()

        self.assertEqual(result["eligible"], len(self.pre_existing) + 2)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(result["updated"] + result["skipped"],
                         result["eligible"])
        self.assertIn(changed.name, result["updated_requests"])
        self.assertNotIn(already.name, result["updated_requests"])

    def test_a_failure_is_named_and_never_counted_as_an_update(self):
        """Requirement 6: do not claim an unsuccessful update as completed."""

        good, _pol = self.obligation()
        bad, _pol2 = self.obligation(policy=_pol)
        self.customer_defaults(**{rs.CUSTOMER_RECIPIENTS: "ops@example.test"})

        original = frappe.db.set_value

        def explode(doctype, name, *args, **kwargs):
            if doctype == "Payment Request" and name == bad.name:
                raise frappe.ValidationError("forced failure")

            return original(doctype, name, *args, **kwargs)

        with patch.object(frappe.db, "set_value", side_effect=explode):
            result = self.apply()

        self.assertIn(good.name, result["updated_requests"])
        self.assertNotIn(bad.name, result["updated_requests"])
        self.assertEqual(result["failed"], 1)
        self.assertEqual(result["failures"][0]["payment_request"], bad.name)
        self.assertIn("forced failure", result["failures"][0]["reason"])

        # The failure left its own obligation alone AND did not undo the other.
        self.assertIn("ops@example.test", self.lists(good)[rs.F_RECIPIENT])
        self.assertNotIn("ops@example.test",
                         self.lists(bad)[rs.F_RECIPIENT] or "")

    def test_the_preview_publishes_the_configured_lists(self):
        self.obligation()
        self.customer_defaults(**{rs.CUSTOMER_RECIPIENTS: "ops@example.test",
                                  rs.CUSTOMER_CC: "cc@example.test",
                                  rs.CUSTOMER_BCC: "bcc@example.test"})

        plan = self.preview()

        self.assertTrue(plan["configured"])
        self.assertEqual(plan["recipients"], ["ops@example.test"])
        self.assertEqual(plan["cc"], ["cc@example.test"])
        self.assertEqual(plan["bcc"], ["bcc@example.test"])


# =========================================================
# 7. PERMISSIONS
# =========================================================

class PermissionCase(BulkCase):
    """Exercised as REAL users. Administrator is permission-blind."""

    def setUp(self):
        super().setUp()
        self.addCleanup(lambda: frappe.set_user("Administrator"))

        _user(OPERATOR, ("System Manager", "Accounts Manager"))
        _user(OUTSIDER, ("Sales User",))

        self.pr, _pol = self.obligation()
        self.customer_defaults(**{rs.CUSTOMER_RECIPIENTS: "ops@example.test"})

    def test_an_operator_may_run_it(self):
        frappe.set_user(OPERATOR)

        result = api.apply_recipient_update(customer=fx.CUSTOMER)

        self.assertIn(self.pr.name, result["updated_requests"])

    def test_a_user_without_payment_request_access_is_refused(self):
        """`Sales User` can read the Customer and holds no Payment Request.

        So this isolates the right gate: the Customer check passes and the
        Payment Request `write` check is what refuses.
        """

        frappe.set_user(OUTSIDER)

        with self.assertRaises(frappe.PermissionError):
            api.apply_recipient_update(customer=fx.CUSTOMER)

        with self.assertRaises(frappe.PermissionError):
            api.preview_recipient_update(customer=fx.CUSTOMER)

    def test_a_refused_user_changes_nothing(self):
        before = self.lists(self.pr)

        frappe.set_user(OUTSIDER)

        with self.assertRaises(frappe.PermissionError):
            api.apply_recipient_update(customer=fx.CUSTOMER)

        frappe.set_user("Administrator")

        self.assertEqual(self.lists(self.pr), before)
        self.assertEqual(self.sent, [])

    def test_guest_is_refused(self):
        frappe.set_user("Guest")

        with self.assertRaises((frappe.PermissionError,
                                frappe.DoesNotExistError)):
            api.apply_recipient_update(customer=fx.CUSTOMER)

    def test_an_unsaved_customer_is_refused(self):
        """A `Not Saved` form has a provisional name that does not exist."""

        with self.assertRaises(frappe.ValidationError):
            api.apply_recipient_update(customer="new-customer-abc123")

    def test_a_missing_customer_argument_is_refused(self):
        with self.assertRaises(frappe.ValidationError):
            api.apply_recipient_update()
