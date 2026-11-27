# Copyright (c) 2026, YOB and Shayona
"""The YOB Payment panel on ERPNext's Payment Request (Phase 34B).

The panel is an ADAPTER. Every amount it shows comes from
`collection_service`, every action goes through the real DocTypes, and it
stores no display value of its own -- so it cannot drift from the obligation it
describes.

Permissions are exercised as real users. A test running as Administrator would
be permission-blind: `frappe.has_permission` short-circuits for it entirely.
"""

import unittest

import frappe

from yob_storefront.desk import payment_request as api
from yob_storefront.services import collection_service as cs
from yob_storefront.tests import payment_fixtures as fx

OPERATOR = "_test-pay-operator@yob.invalid"
VIEWER = "_test-pay-viewer@yob.invalid"
OUTSIDER = "_test-pay-outsider@yob.invalid"


def _user(email, roles):
    if not frappe.db.exists("User", email):
        doc = frappe.get_doc({
            "doctype": "User", "email": email, "first_name": email.split("@")[0],
            "user_type": "System User", "send_welcome_email": 0,
        })
        for role in roles:
            doc.append("roles", {"role": role})
        doc.insert(ignore_permissions=True)
    return email


class PaymentPanelCase(unittest.TestCase):
    """What the panel answers, for each source."""

    @classmethod
    def setUpClass(cls):
        if not fx.seeded():
            raise unittest.SkipTest("requires seed_demo_data on the test site")

    def setUp(self):
        frappe.set_user("Administrator")
        self.addCleanup(frappe.db.rollback)
        self.addCleanup(frappe.clear_cache)
        self.addCleanup(lambda: frappe.set_user("Administrator"))
        fx.set_public_base_url()

    def test_the_panel_names_the_sales_order_reference(self):
        so = fx.make_sales_order(qty=3)
        pr = fx.make_backend_payment_request(so)

        panel = api.get_payment_panel(pr.name)

        self.assertEqual(panel["reference_doctype"], "Sales Order")
        self.assertEqual(panel["reference_name"], so.name)
        self.assertEqual(panel["source_kind"], "sales_order")

    def test_the_panel_names_the_sales_invoice_reference(self):
        si = fx.make_sales_invoice(qty=2)
        pr = fx.make_backend_payment_request(si)

        panel = api.get_payment_panel(pr.name)

        self.assertEqual(panel["reference_doctype"], "Sales Invoice")
        self.assertEqual(panel["reference_name"], si.name)
        self.assertEqual(panel["source_kind"], "sales_invoice")
        # Accounting outstanding is shown beside YOB's remaining, labelled.
        self.assertEqual(panel["reference_accounting_outstanding"],
                         si.outstanding_amount)

    def test_the_panel_shows_requested_collected_and_remaining(self):
        so = fx.make_sales_order(qty=4)
        pr = fx.make_backend_payment_request(so)
        part = round(pr.grand_total / 4, 2)
        cs.record_manual_collection(pr, amount=part, method="Cash")

        panel = api.get_payment_panel(pr.name)

        self.assertEqual(panel["requested_amount"], pr.grand_total)
        self.assertEqual(panel["collected_amount"], part)
        self.assertEqual(panel["remaining_amount"], pr.grand_total - part)
        self.assertEqual(panel["collection_status"], cs.PARTIALLY_PAID)

    def test_the_panel_distinguishes_document_status_from_collection_status(self):
        """Two different questions, both answered, never conflated."""

        so = fx.make_sales_order(qty=2)
        pr = fx.make_backend_payment_request(so, submit=True)
        cs.record_manual_collection(pr, amount=pr.grand_total)

        panel = api.get_payment_panel(pr.name)

        self.assertEqual(panel["document_status"], "Submitted")
        self.assertEqual(panel["collection_status"], cs.PAID)

        draft = fx.make_backend_payment_request(fx.make_sales_order(qty=2))
        draft_panel = api.get_payment_panel(draft.name)

        self.assertEqual(draft_panel["document_status"], "Draft")
        self.assertEqual(draft_panel["collection_status"], cs.UNPAID)

    def test_the_panel_states_that_accounting_is_not_managed_by_yob(self):
        """Not an alarm. Accounting is separate by decision."""

        pr = fx.make_backend_payment_request(fx.make_sales_order(qty=2))

        panel = api.get_payment_panel(pr.name)

        self.assertEqual(panel["accounting_note"],
                         "Accounting posting: Not managed by YOB")
        self.assertNotIn("error", panel["accounting_note"].lower())
        self.assertNotIn("missing", panel["accounting_note"].lower())

    def test_the_panel_offers_a_link_only_after_it_is_generated(self):
        pr = fx.make_backend_payment_request(fx.make_sales_order(qty=2))

        before = api.get_payment_panel(pr.name)
        self.assertIsNone(before["payment_link"])
        self.assertTrue(before["can_generate_link"])

        api.generate_payment_link(pr.name)
        after = api.get_payment_panel(pr.name)

        self.assertTrue(after["payment_link"].startswith(fx.PUBLIC_BASE_URL))
        self.assertIn("/payment/", after["payment_link"])

    def test_generating_twice_keeps_one_link(self):
        pr = fx.make_backend_payment_request(fx.make_sales_order(qty=2))

        first = api.generate_payment_link(pr.name)
        second = api.generate_payment_link(pr.name)

        self.assertEqual(first["payment_link"], second["payment_link"])
        self.assertTrue(first["token_created"])
        self.assertFalse(second["token_created"])

    def test_a_cart_obligation_explains_why_it_has_no_generate_button(self):
        pr = fx.make_backend_payment_request(fx.make_sales_order(qty=2, submit=False))
        frappe.db.set_value("Payment Request", pr.name, "custom_cart", "CART-FAKE")

        panel = api.get_payment_panel(pr.name)

        self.assertFalse(panel["can_generate_link"])
        self.assertIn("storefront cart", panel["generate_refusal"])

    def test_the_panel_says_when_the_base_url_is_not_configured(self):
        fx.set_public_base_url("")
        pr = fx.make_backend_payment_request(fx.make_sales_order(qty=2))

        panel = api.get_payment_panel(pr.name)

        self.assertFalse(panel["public_base_url_configured"])
        self.assertIsNone(panel["payment_link"])

    # ------------------------------------------------------------- history

    def test_the_history_lists_collections_including_reversed_ones(self):
        so = fx.make_sales_order(qty=4)
        pr = fx.make_backend_payment_request(so)
        kept = cs.record_manual_collection(pr, amount=5, method="Cash",
                                           reference="R-1")
        gone = cs.record_manual_collection(pr, amount=3, method="UPI",
                                           reference="R-2")
        cs.reverse_collection(gone.name, "duplicate entry")

        panel = api.get_payment_panel(pr.name)
        rows = {row["record"]: row for row in panel["history"]}

        self.assertEqual(len(panel["history"]), 2)
        self.assertEqual(rows[kept.name]["status"], "Recorded")
        self.assertEqual(rows[gone.name]["status"], "Reversed")
        self.assertEqual(rows[gone.name]["reversal_reason"], "duplicate entry")
        self.assertEqual(panel["collected_amount"], 5)

    def test_a_legacy_provider_payment_is_shown_without_being_inserted(self):
        """Production holds settled requests that predate YOB Payment Record.

        They are DERIVED for display. Opening a document must never create a
        collection record.
        """

        so = fx.make_sales_order(qty=2)
        pr = fx.make_backend_payment_request(so)
        frappe.db.set_value("Payment Request", pr.name, {
            "custom_razorpay_payment_id": "pay_legacy_demo",
            "custom_razorpay_order_id": "order_legacy_demo",
            "status": "Paid",
        })

        panel = api.get_payment_panel(pr.name)

        self.assertEqual(frappe.db.count("YOB Payment Record",
                                         {"payment_request": pr.name}), 0,
                         "reading the panel inserted a collection record")
        legacy = [row for row in panel["history"] if row["legacy"]]
        self.assertEqual(len(legacy), 1)
        self.assertIn("Legacy", legacy[0]["source"])
        # It counts, so a historically paid obligation is not collectable twice.
        self.assertEqual(panel["collection_status"], cs.PAID)
        self.assertEqual(panel["remaining_amount"], 0)

    # ---------------------------------------------------------- mutations

    def test_recording_a_manual_payment_through_the_panel(self):
        so = fx.make_sales_order(qty=4)
        pr = fx.make_backend_payment_request(so)

        result = api.record_manual_payment(
            payment_request=pr.name, amount=10, method="Cheque",
            reference="CHQ-1", notes="collected at counter")

        doc = frappe.get_doc("YOB Payment Record", result["record"])
        self.assertEqual(doc.amount, 10)
        self.assertEqual(doc.method, "Cheque")
        self.assertEqual(doc.source, "Manual")
        self.assertEqual(result["panel"]["collected_amount"], 10)

    def test_the_panel_refuses_to_over_collect(self):
        pr = fx.make_backend_payment_request(fx.make_sales_order(qty=2))

        with self.assertRaises(frappe.ValidationError):
            api.record_manual_payment(payment_request=pr.name,
                                      amount=pr.grand_total + 1)

    def test_reversing_through_the_panel_updates_the_derived_status(self):
        pr = fx.make_backend_payment_request(fx.make_sales_order(qty=2))
        result = api.record_manual_payment(payment_request=pr.name,
                                           amount=pr.grand_total)

        self.assertEqual(result["panel"]["collection_status"], cs.PAID)

        after = api.reverse_payment(record=result["record"], reason="wrong request")

        self.assertEqual(after["panel"]["collection_status"], cs.UNPAID)
        self.assertEqual(after["panel"]["collected_amount"], 0)

    def test_a_reversal_needs_a_reason(self):
        pr = fx.make_backend_payment_request(fx.make_sales_order(qty=2))
        result = api.record_manual_payment(payment_request=pr.name, amount=1)

        with self.assertRaises(frappe.ValidationError):
            api.reverse_payment(record=result["record"], reason="")

    def test_an_unknown_payment_request_is_refused(self):
        with self.assertRaises(frappe.DoesNotExistError):
            api.get_payment_panel("ACC-PRQ-DOES-NOT-EXIST")


class PaymentPanelPermissionCase(unittest.TestCase):
    """Run as real users. Administrator would be permission-blind."""

    @classmethod
    def setUpClass(cls):
        if not fx.seeded():
            raise unittest.SkipTest("requires seed_demo_data on the test site")

    def setUp(self):
        frappe.set_user("Administrator")
        self.addCleanup(frappe.db.rollback)
        self.addCleanup(frappe.clear_cache)
        self.addCleanup(lambda: frappe.set_user("Administrator"))
        fx.set_public_base_url()

        _user(OPERATOR, ("System Manager", "Accounts Manager"))
        _user(VIEWER, ("Accounts User",))
        _user(OUTSIDER, ("Sales User",))

        self.pr = fx.make_backend_payment_request(fx.make_sales_order(qty=4))

    def test_an_operator_can_read_and_collect(self):
        frappe.set_user(OPERATOR)

        panel = api.get_payment_panel(self.pr.name)
        self.assertEqual(panel["payment_request"], self.pr.name)

        result = api.record_manual_payment(payment_request=self.pr.name, amount=1)
        self.assertTrue(result["record"])

    def test_a_user_without_record_create_cannot_collect(self):
        frappe.set_user(VIEWER)

        with self.assertRaises(frappe.PermissionError):
            api.record_manual_payment(payment_request=self.pr.name, amount=1)

    def test_a_user_without_payment_request_access_sees_nothing(self):
        frappe.set_user(OUTSIDER)

        with self.assertRaises(frappe.PermissionError):
            api.get_payment_panel(self.pr.name)

    def test_a_user_with_no_payment_request_access_cannot_mint_a_link(self):
        """Minting a public bearer credential modifies the obligation.

        The gate is Payment Request `write`. It is exercised through a user with
        no Payment Request access at all, because on stock ERPNext every role
        that can READ a Payment Request can also WRITE one -- only
        `Accounts User` and `Accounts Manager` hold the DocType, and both have
        write. So "read but not write" is not a reachable state to test, while
        "no access" is.
        """

        frappe.set_user(OUTSIDER)

        with self.assertRaises(frappe.PermissionError):
            api.generate_payment_link(self.pr.name)

    def test_an_accounts_user_may_mint_a_link_but_still_cannot_collect(self):
        """The two permissions are genuinely separate gates."""

        frappe.set_user(VIEWER)

        result = api.generate_payment_link(self.pr.name)
        self.assertTrue(result["payment_link"])

        with self.assertRaises(frappe.PermissionError):
            api.record_manual_payment(payment_request=self.pr.name, amount=1)

    def test_the_guest_user_cannot_reach_the_panel_at_all(self):
        frappe.set_user("Guest")

        with self.assertRaises((frappe.PermissionError, frappe.DoesNotExistError)):
            api.get_payment_panel(self.pr.name)

    def test_no_panel_method_uses_ignore_permissions(self):
        """Source guard: a Desk action runs as the Desk user, or it fails."""

        import inspect as py_inspect

        source = py_inspect.getsource(api)
        body = source.split('"""', 2)[-1]

        self.assertNotIn("ignore_permissions=True", body,
                         "the Desk adapter bypasses permissions somewhere")


if __name__ == "__main__":
    unittest.main()
