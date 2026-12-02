# Copyright (c) 2026, YOB and Shayona
"""THE HARD RULE: YOB collection tracking creates no accounting (Phase 34).

Collection tracking and accounting posting are deliberately separate. This
module is the assertion of that decision, not a description of it: after every
way YOB can record money -- a verified Razorpay payment and a manual
collection -- it proves that none of the following appeared:

    Payment Entry        Journal Entry        GL Entry
    Sales Invoice        Payment Ledger Entry

and that no Sales Order was submitted, and that a Sales Invoice's own
`outstanding_amount` did not move.

Counts are compared BEFORE and AFTER the YOB action rather than against zero,
because a fixture may legitimately create accounting documents of its own: a
submitted Sales Invoice writes GL Entries, and that is ERPNext doing its job.
What must be true is that the YOB action adds none.

A source scan backs the behavioural assertions up: the payment modules must not
so much as name the accounting APIs that would create these documents.
"""

import ast
import inspect
import pathlib
import unittest

import frappe

from yob_storefront.services import collection_service as cs
from yob_storefront.tests import payment_fixtures as fx
from yob_storefront.tests.test_payment_cutover import CutoverCase

APP_ROOT = pathlib.Path(frappe.get_app_path("yob_storefront"))

#: Calls that would create or move accounting state. None of them may appear in
#: the executable code of the payment, collection or Desk modules.
FORBIDDEN_CALLS = (
    "get_payment_entry",
    "set_as_paid",
    "create_payment_entry",
    "make_payment_entry",
    "make_sales_invoice",
    "make_invoice",
    "update_outstanding_amt",
    "make_gl_entries",
    "set_advance_payment_status",
)

#: Modules that touch payment and must stay accounting-free.
GUARDED_MODULES = (
    "services/collection_service.py",
    "services/payment_service.py",
    "services/payment_request_service.py",
    "services/commitment_service.py",
    "desk/payment_request.py",
    "api/payment.py",
    "yob_storefront/doctype/yob_payment_record/yob_payment_record.py",
)


def _executable_source(path: pathlib.Path) -> str:
    """Source with docstrings removed, so prose cannot fail a scan."""

    tree = ast.parse(path.read_text())

    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                             ast.AsyncFunctionDef)) and ast.get_docstring(node):
            node.body = node.body[1:]

    return ast.unparse(tree)


class AccountingSourceBoundaryCase(unittest.TestCase):
    """No payment module may even reference the accounting APIs."""

    def test_no_payment_module_calls_an_accounting_api(self):
        offenders = []

        for relative in GUARDED_MODULES:
            path = APP_ROOT / relative

            if not path.exists():
                offenders.append(f"{relative}: missing")
                continue

            code = _executable_source(path)

            for call in FORBIDDEN_CALLS:
                if call in code:
                    offenders.append(f"{relative}: {call}")

        self.assertEqual(
            offenders, [],
            "payment code must create no accounting documents:\n" + "\n".join(offenders))

    def test_the_collection_record_controller_posts_nothing(self):
        from yob_storefront.yob_storefront.doctype.yob_payment_record import (
            yob_payment_record,
        )

        code = _executable_source(
            pathlib.Path(inspect.getfile(yob_payment_record)))

        for hook in ("on_submit", "on_update_after_submit", "on_cancel"):
            with self.subTest(hook=hook):
                self.assertNotIn(f"def {hook}", code,
                                 "a collection record must have no submit "
                                 "lifecycle; it is not an accounting document")

    def test_the_collection_record_is_not_submittable(self):
        """A docstatus lifecycle would invite accounting semantics onto it."""

        self.assertFalse(frappe.get_meta("YOB Payment Record").is_submittable)


class ManualCollectionBoundaryCase(unittest.TestCase):
    """Recording a manual collection changes no accounting state."""

    @classmethod
    def setUpClass(cls):
        if not fx.seeded():
            raise unittest.SkipTest("requires seed_demo_data on the test site")

    def setUp(self):
        frappe.set_user("Administrator")
        self.addCleanup(frappe.db.rollback)
        self.addCleanup(frappe.clear_cache)

    def test_a_manual_collection_against_a_sales_order_posts_nothing(self):
        so = fx.make_sales_order(qty=3)
        pr = fx.make_backend_payment_request(so)

        before = fx.accounting_snapshot()

        cs.record_manual_collection(pr, amount=pr.grand_total, method="Cash",
                                    reference="RCPT-1")

        self.assertEqual(fx.accounting_snapshot(), before,
                         "recording a manual collection created accounting documents")

        so.reload()
        self.assertEqual(so.docstatus, 1, "the Sales Order docstatus changed")
        self.assertFalse(frappe.db.exists("Payment Entry Reference",
                                          {"payment_request": pr.name}))

    def test_a_manual_collection_against_an_invoice_leaves_outstanding_alone(self):
        """YOB remaining and invoice outstanding are different numbers."""

        si = fx.make_sales_invoice(qty=2)
        pr = fx.make_backend_payment_request(si)

        outstanding_before = frappe.db.get_value("Sales Invoice", si.name,
                                                 "outstanding_amount")
        before = fx.accounting_snapshot()

        cs.record_manual_collection(pr, amount=pr.grand_total,
                                    method="Bank Transfer", reference="UTR-9")

        self.assertEqual(fx.accounting_snapshot(), before)
        self.assertEqual(
            frappe.db.get_value("Sales Invoice", si.name, "outstanding_amount"),
            outstanding_before,
            "YOB collection tracking moved the invoice's accounting outstanding")

        # YOB says collected in full; accounting still says outstanding. Both
        # are correct, and the design depends on them being separate.
        self.assertEqual(cs.derived_status(pr), cs.PAID)
        self.assertGreater(outstanding_before, 0)

    def test_the_native_payment_request_status_is_not_touched_by_a_manual_collection(self):
        """ERPNext's own field stays ERPNext's. YOB's status is derived."""

        so = fx.make_sales_order(qty=2)
        pr = fx.make_backend_payment_request(so, submit=True)
        native_before = frappe.db.get_value("Payment Request", pr.name, "status")

        cs.record_manual_collection(pr, amount=pr.grand_total)

        self.assertEqual(
            frappe.db.get_value("Payment Request", pr.name, "status"),
            native_before,
            "a manual collection rewrote ERPNext's own Payment Request status")
        self.assertEqual(cs.derived_status(pr), cs.PAID)


class OnlinePaymentBoundaryCase(CutoverCase):
    """A verified Razorpay payment records collection and posts nothing."""

    def paid(self, qty=12):
        cart, data = self.started(qty=qty)
        initiation = self.pay(data["token"], "Razorpay")
        order_id = initiation["data"]["order_id"]
        payment_id = self.fake.pay(order_id)
        return cart, data, initiation, order_id, payment_id

    def test_settlement_creates_exactly_one_collection_record(self):
        cart, data, initiation, order_id, payment_id = self.paid()

        self.verify(order_id, payment_id)

        records = frappe.get_all(
            "YOB Payment Record",
            filters={"payment_request": data["payment_request"]},
            fields=["name", "amount", "source", "provider_payment_id", "status",
                    "method", "provider_order_id"])

        self.assertEqual(len(records), 1, f"expected one record, got {records}")
        row = records[0]
        self.assertEqual(row.source, "Razorpay")
        self.assertEqual(row.provider_payment_id, payment_id)
        self.assertEqual(row.provider_order_id, order_id)
        self.assertEqual(row.status, "Recorded")

    def test_a_repeated_callback_creates_no_second_record(self):
        cart, data, initiation, order_id, payment_id = self.paid()

        self.verify(order_id, payment_id)
        self.verify(order_id, payment_id)
        self.verify(order_id, payment_id)

        self.assertEqual(
            frappe.db.count("YOB Payment Record",
                            {"payment_request": data["payment_request"]}), 1)

    def test_settlement_posts_no_accounting_and_submits_no_order(self):
        cart, data, initiation, order_id, payment_id = self.paid()

        pr_name = data["payment_request"]
        sales_order = frappe.db.get_value("Payment Request", pr_name, "reference_name")
        before = fx.accounting_snapshot()

        self.verify(order_id, payment_id)

        self.assertEqual(fx.accounting_snapshot(), before,
                         "settlement created accounting documents")
        self.assertEqual(
            frappe.db.get_value("Sales Order", sales_order, "docstatus"), 0,
            "settlement submitted the Sales Order")
        self.assertFalse(frappe.db.exists("Payment Entry Reference",
                                          {"payment_request": pr_name}))

    def test_the_collection_makes_the_obligation_paid_in_yob_terms(self):
        cart, data, initiation, order_id, payment_id = self.paid()

        self.verify(order_id, payment_id)

        pr = frappe.get_doc("Payment Request", data["payment_request"])

        self.assertEqual(cs.derived_status(pr), cs.PAID)
        self.assertEqual(cs.remaining_amount(pr), 0)
        # IN YOB TERMS ONLY (Phase 36A.1). The payment-safety assertions above
        # are untouched -- the obligation is Paid and nothing remains -- but
        # settlement no longer writes ERPNext's native field. "Paid in YOB" is a
        # statement about collected evidence, not about accounting, and the
        # native status is now exactly what ERPNext's own lifecycle left there.
        self.assertNotEqual(
            pr.status, "Paid",
            "settlement wrote ERPNext's native status, which YOB does not own")
        self.assertEqual(
            pr.status,
            frappe.db.get_value("Payment Request", pr.name, "status"),
            "the in-memory native status drifted from the stored row")
        # The Desk-facing projection is what carries the collection state.
        self.assertEqual(pr.get(cs.COLLECTION_STATUS_FIELD), cs.PAID)

    def test_a_failed_signature_records_no_collection(self):
        cart, data, initiation, order_id, payment_id = self.paid()

        self.verify(order_id, payment_id, signature="forged")

        self.assertEqual(
            frappe.db.count("YOB Payment Record",
                            {"payment_request": data["payment_request"]}), 0,
            "a forged signature produced a collection record")
        self.assertEqual(
            cs.collected_amount(frappe.get_doc("Payment Request",
                                               data["payment_request"])), 0)

    def test_an_abandoned_attempt_records_no_collection(self):
        """Opened the provider checkout and walked away: nothing collected."""

        cart, data = self.started()
        self.pay(data["token"], "Razorpay")

        pr = frappe.get_doc("Payment Request", data["payment_request"])

        self.assertEqual(cs.collected_amount(pr), 0)
        self.assertEqual(cs.derived_status(pr), cs.PROCESSING)
        self.assertEqual(
            frappe.db.count("YOB Payment Record", {"payment_request": pr.name}), 0)


if __name__ == "__main__":
    unittest.main()
