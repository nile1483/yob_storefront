# Copyright (c) 2026, YOB and Shayona
"""`YOB Payment Record` and the collection authority (Phase 34C).

WHAT IS BEING ASSERTED
----------------------
That YOB's answer to "how much of this Payment Request has been collected?"
comes from recorded evidence, is immutable once recorded, is reversible without
destroying history, and can never exceed what was requested.

NOT an accounting model. `test_accounting_boundary` asserts that side
separately -- here the concern is the arithmetic and the lifecycle.
"""

import unittest

import frappe

from yob_storefront.services import collection_service as cs
from yob_storefront.tests import payment_fixtures as fx

RECORD = "YOB Payment Record"


class CollectionRecordCase(unittest.TestCase):
    """One backend Sales Order obligation, collected in pieces."""

    @classmethod
    def setUpClass(cls):
        if not fx.seeded():
            raise unittest.SkipTest("requires seed_demo_data on the test site")

    def setUp(self):
        frappe.set_user("Administrator")
        self.addCleanup(frappe.db.rollback)
        self.addCleanup(frappe.clear_cache)

        self.so = fx.make_sales_order(qty=4)
        self.pr = fx.make_backend_payment_request(self.so)

    # --------------------------------------------------------------- recording

    def test_a_manual_collection_is_recorded_with_server_owned_fields(self):
        record = cs.record_manual_collection(
            self.pr, amount=10, method="Bank Transfer", reference="UTR-1",
            notes="deposit")

        doc = frappe.get_doc(RECORD, record.name)

        self.assertEqual(doc.payment_request, self.pr.name)
        self.assertEqual(doc.amount, 10)
        self.assertEqual(doc.currency, self.pr.currency)
        self.assertEqual(doc.source, "Manual")
        self.assertEqual(doc.status, "Recorded")
        # Derived, never supplied by the caller.
        self.assertEqual(doc.customer, self.pr.party)
        self.assertEqual(doc.recorded_by, "Administrator")
        self.assertTrue(doc.paid_on)

    def test_collected_and_remaining_follow_the_records(self):
        self.assertEqual(cs.collected_amount(self.pr), 0)
        self.assertEqual(cs.remaining_amount(self.pr), self.pr.grand_total)

        cs.record_manual_collection(self.pr, amount=10)
        cs.record_manual_collection(self.pr, amount=5)

        self.assertEqual(cs.collected_amount(self.pr), 15)
        self.assertEqual(cs.remaining_amount(self.pr), self.pr.grand_total - 15)

    def test_a_zero_or_negative_amount_is_refused(self):
        for amount in (0, -1):
            with self.subTest(amount=amount):
                with self.assertRaises(frappe.ValidationError):
                    cs.record_manual_collection(self.pr, amount=amount)

    def test_collecting_more_than_was_requested_is_refused(self):
        with self.assertRaises(frappe.ValidationError):
            cs.record_manual_collection(self.pr, amount=self.pr.grand_total + 1)

    def test_collecting_more_than_remains_is_refused(self):
        cs.record_manual_collection(self.pr, amount=self.pr.grand_total - 1)

        with self.assertRaises(frappe.ValidationError):
            cs.record_manual_collection(self.pr, amount=2)

    def test_the_whole_amount_may_be_collected_exactly(self):
        cs.record_manual_collection(self.pr, amount=self.pr.grand_total)

        self.assertEqual(cs.remaining_amount(self.pr), 0)
        self.assertEqual(cs.derived_status(self.pr), cs.PAID)

    def test_a_mismatched_currency_is_refused(self):
        with self.assertRaises(frappe.ValidationError):
            frappe.get_doc({
                "doctype": RECORD,
                "payment_request": self.pr.name,
                "amount": 1,
                "currency": "USD",
                "source": "Manual",
            }).insert()

    def test_a_cancelled_obligation_cannot_collect(self):
        self.pr.submit()
        self.pr.cancel()

        with self.assertRaises(frappe.ValidationError):
            cs.record_manual_collection(self.pr, amount=1)

    def test_a_collection_is_refused_while_a_provider_attempt_is_live(self):
        """The only over-collection race, closed by refusing the overlap.

        A provider order is created for the headroom that existed at dispatch.
        A manual collection recorded in between could make the captured amount
        exceed what remains -- after the customer's money has already moved.
        """

        frappe.db.set_value("Payment Request", self.pr.name,
                            "custom_razorpay_order_id", "order_test_live")
        self.pr.reload()

        with self.assertRaises(frappe.ValidationError):
            cs.record_manual_collection(self.pr, amount=1)

    # ---------------------------------------------------------- immutability

    def test_the_money_fields_cannot_be_edited(self):
        record = cs.record_manual_collection(self.pr, amount=10)

        for field, value in (("amount", 20), ("currency", "USD"),
                             ("source", "Razorpay"), ("reference", "changed")):
            with self.subTest(field=field):
                doc = frappe.get_doc(RECORD, record.name)
                doc.set(field, value)
                with self.assertRaises(frappe.ValidationError):
                    doc.save()

    def test_the_obligation_cannot_be_repointed(self):
        other = fx.make_backend_payment_request(fx.make_sales_order(qty=1))
        record = cs.record_manual_collection(self.pr, amount=10)

        doc = frappe.get_doc(RECORD, record.name)
        doc.payment_request = other.name

        with self.assertRaises(frappe.ValidationError):
            doc.save()

    def test_a_system_manager_cannot_delete_collection_history(self):
        """Collection history is append-only; the DocType grants no delete."""

        record = cs.record_manual_collection(self.pr, amount=10)

        self.assertFalse(
            frappe.permissions.has_permission(RECORD, "delete", user="Administrator",
                                              doc=record.name)
            if False else
            any(p.get("delete") for p in frappe.get_meta(RECORD).permissions),
            "the DocType grants delete to a role; collection history must be "
            "append-only")

    # -------------------------------------------------------------- reversal

    def test_reversing_stops_a_record_counting_but_keeps_it(self):
        record = cs.record_manual_collection(self.pr, amount=10)

        cs.reverse_collection(record.name, "recorded against the wrong request")

        doc = frappe.get_doc(RECORD, record.name)
        self.assertEqual(doc.status, "Reversed")
        self.assertEqual(doc.reversal_reason, "recorded against the wrong request")
        self.assertTrue(doc.reversed_on)
        self.assertEqual(doc.reversed_by, "Administrator")

        self.assertEqual(cs.collected_amount(self.pr), 0)
        self.assertEqual(cs.remaining_amount(self.pr), self.pr.grand_total)
        # And it is still in the history.
        self.assertEqual(len(cs.all_records(self.pr.name)), 1)
        self.assertEqual(len(cs.active_records(self.pr.name)), 0)

    def test_a_reversal_needs_a_reason(self):
        record = cs.record_manual_collection(self.pr, amount=10)

        for reason in (None, "", "   "):
            with self.subTest(reason=reason):
                with self.assertRaises(frappe.ValidationError):
                    cs.reverse_collection(record.name, reason)

    def test_a_reversed_record_cannot_be_reversed_again_or_reinstated(self):
        record = cs.record_manual_collection(self.pr, amount=10)
        cs.reverse_collection(record.name, "wrong")

        with self.assertRaises(frappe.ValidationError):
            cs.reverse_collection(record.name, "again")

        doc = frappe.get_doc(RECORD, record.name)
        doc.status = "Recorded"
        with self.assertRaises(frappe.ValidationError):
            doc.save()

    def test_reversing_frees_the_headroom_again(self):
        record = cs.record_manual_collection(self.pr, amount=self.pr.grand_total)
        cs.reverse_collection(record.name, "mistake")

        # Which is the point: a mis-recorded payment is corrected by reversing
        # and re-recording, never by editing.
        cs.record_manual_collection(self.pr, amount=self.pr.grand_total)

        self.assertEqual(cs.derived_status(self.pr), cs.PAID)

    # ------------------------------------------------------- provider records

    def test_a_provider_collection_is_idempotent(self):
        first = cs.record_provider_collection(
            self.pr, amount=5, method="upi",
            provider_order_id="order_x", provider_payment_id="pay_x")

        second = cs.record_provider_collection(
            self.pr, amount=5, method="upi",
            provider_order_id="order_x", provider_payment_id="pay_x")

        self.assertEqual(first.name, second.name)
        self.assertEqual(frappe.db.count(RECORD, {"payment_request": self.pr.name}), 1)
        self.assertEqual(cs.collected_amount(self.pr), 5)

    def test_a_provider_collection_needs_a_provider_payment_id(self):
        with self.assertRaises(frappe.ValidationError):
            cs.record_provider_collection(self.pr, amount=5,
                                          provider_payment_id=None)

    def test_the_provider_payment_id_is_unique_across_records(self):
        cs.record_provider_collection(self.pr, amount=5,
                                     provider_payment_id="pay_dup")

        other = fx.make_backend_payment_request(fx.make_sales_order(qty=1))

        # A different obligation may not claim the same provider payment: the
        # UNIQUE index is the backstop behind the existence check.
        with self.assertRaises((frappe.UniqueValidationError, frappe.DuplicateEntryError)):
            frappe.get_doc({
                "doctype": RECORD,
                "payment_request": other.name,
                "amount": 1,
                "currency": other.currency,
                "source": "Razorpay",
                "provider_payment_id": "pay_dup",
            }).insert(ignore_permissions=True)


class DerivedStatusCase(unittest.TestCase):
    """The status is CALCULATED. There is no second stored status field."""

    @classmethod
    def setUpClass(cls):
        if not fx.seeded():
            raise unittest.SkipTest("requires seed_demo_data on the test site")

    def setUp(self):
        frappe.set_user("Administrator")
        self.addCleanup(frappe.db.rollback)
        self.addCleanup(frappe.clear_cache)

        self.so = fx.make_sales_order(qty=4)
        self.pr = fx.make_backend_payment_request(self.so)

    def test_nothing_collected_is_unpaid(self):
        self.assertEqual(cs.derived_status(self.pr), cs.UNPAID)

    def test_part_collected_is_partially_paid(self):
        cs.record_manual_collection(self.pr, amount=1)

        self.assertEqual(cs.derived_status(self.pr), cs.PARTIALLY_PAID)

    def test_all_collected_is_paid(self):
        cs.record_manual_collection(self.pr, amount=self.pr.grand_total)

        self.assertEqual(cs.derived_status(self.pr), cs.PAID)

    def test_a_live_provider_attempt_is_processing(self):
        frappe.db.set_value("Payment Request", self.pr.name,
                            "custom_razorpay_order_id", "order_live")
        self.pr.reload()

        self.assertEqual(cs.derived_status(self.pr), cs.PROCESSING)

    def test_money_outranks_a_live_provider_attempt(self):
        """Collected money is a fact; an attempt is an intention."""

        frappe.db.set_value("Payment Request", self.pr.name,
                            "custom_razorpay_order_id", "order_live")
        self.pr.reload()
        cs.record_provider_collection(self.pr, amount=self.pr.grand_total,
                                      provider_payment_id="pay_done")

        self.assertEqual(cs.derived_status(self.pr), cs.PAID)

    def test_an_expired_link_on_an_unpaid_request_is_expired(self):
        frappe.db.set_value("Payment Request", self.pr.name, {
            "custom_checkout_token": "tok-expired-test",
            "custom_checkout_expiry": "2020-01-01 00:00:00",
        })
        self.pr.reload()

        self.assertEqual(cs.derived_status(self.pr), cs.EXPIRED)

    def test_a_cancelled_request_is_cancelled(self):
        self.pr.submit()
        self.pr.cancel()
        self.pr.reload()

        self.assertEqual(cs.derived_status(self.pr), cs.CANCELLED)

    def test_a_cancelled_reference_is_cancelled(self):
        self.so.cancel()

        self.assertEqual(cs.derived_status(self.pr), cs.CANCELLED)

    def test_a_native_failed_status_is_failed(self):
        frappe.db.set_value("Payment Request", self.pr.name, "status", "Failed")
        self.pr.reload()

        self.assertEqual(cs.derived_status(self.pr), cs.FAILED)


class PayableCeilingCase(unittest.TestCase):
    """`payable_now` = min(YOB remaining, ERPNext reference payable amount).

    The ceiling may only REDUCE what can be collected. It is never used to
    decide that a Payment Request has been paid -- which is the distinction the
    whole phase rests on.
    """

    @classmethod
    def setUpClass(cls):
        if not fx.seeded():
            raise unittest.SkipTest("requires seed_demo_data on the test site")

    def setUp(self):
        frappe.set_user("Administrator")
        self.addCleanup(frappe.db.rollback)
        self.addCleanup(frappe.clear_cache)

    def test_a_sales_order_request_is_capped_by_the_order(self):
        so = fx.make_sales_order(qty=4)
        pr = fx.make_backend_payment_request(so, amount=so.grand_total)

        self.assertEqual(cs.payable_now(pr), so.grand_total)

    def test_a_partial_request_is_payable_in_full(self):
        so = fx.make_sales_order(qty=4)
        part = round(so.grand_total / 2, 2)
        pr = fx.make_backend_payment_request(so, amount=part)

        self.assertEqual(cs.payable_now(pr), part)

    def test_an_invoice_request_is_capped_by_the_invoice_outstanding(self):
        """THE example from the brief, as an assertion.

        Requested 20, invoice outstanding lower -> the link may collect only
        the outstanding, and collecting it leaves the REQUEST partially paid,
        because only that much was collected through YOB.
        """

        si = fx.make_sales_invoice(qty=1)
        requested = si.outstanding_amount
        pr = fx.make_backend_payment_request(si, amount=requested)

        self.assertEqual(cs.payable_now(pr), requested)

        # Accounting is posted ELSEWHERE -- a Payment Entry, a credit note, a
        # journal -- and the invoice's outstanding drops. ERPNext would have
        # refused a request larger than the outstanding at creation time
        # (`validate_payment_request_amount`), so this is the only way the
        # mismatch can arise: the outstanding moved after the link was issued.
        reduced = round(requested / 2, 2)
        frappe.db.set_value("Sales Invoice", si.name, "outstanding_amount", reduced)
        frappe.clear_document_cache("Sales Invoice", si.name)

        self.assertEqual(cs.reference_payable_ceiling(pr), reduced)
        self.assertEqual(cs.payable_now(pr), reduced,
                         "the old link may still collect the full request")

        # Collecting the clamped amount leaves the REQUEST partially paid: only
        # that much was collected through YOB, and accounting state is never
        # used to declare a YOB request paid.
        cs.record_manual_collection(pr, amount=reduced)

        self.assertEqual(cs.derived_status(pr), cs.PARTIALLY_PAID)
        self.assertEqual(cs.remaining_amount(pr), requested - reduced)

    def test_a_cancelled_reference_has_no_payable_amount(self):
        so = fx.make_sales_order(qty=2)
        pr = fx.make_backend_payment_request(so)
        so.cancel()

        self.assertEqual(cs.reference_payable_ceiling(pr), 0)
        self.assertEqual(cs.payable_now(pr), 0)

    def test_a_cart_obligation_has_no_ceiling(self):
        """Its reference IS its own immutable snapshot, asserted equal elsewhere.

        Returning None keeps the storefront path off any new dependency on
        `advance_paid`.
        """

        so = fx.make_sales_order(qty=2, submit=False)
        pr = fx.make_backend_payment_request(so)
        frappe.db.set_value("Payment Request", pr.name, "custom_cart", "CART-FAKE")
        pr.reload()

        self.assertIsNone(cs.reference_payable_ceiling(pr))
        self.assertEqual(cs.payable_now(pr), pr.grand_total)

    def test_a_closed_obligation_is_never_payable(self):
        so = fx.make_sales_order(qty=2)
        pr = fx.make_backend_payment_request(so)
        cs.record_manual_collection(pr, amount=pr.grand_total)

        summary = cs.collection_summary(pr)

        self.assertEqual(summary["collection_status"], cs.PAID)
        self.assertEqual(summary["payable_now"], 0)
        self.assertFalse(summary["is_payable"])


if __name__ == "__main__":
    unittest.main()
