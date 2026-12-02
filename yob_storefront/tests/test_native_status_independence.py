# Copyright (c) 2026, YOB and Shayona
"""Phase 36A.1 -- YOB no longer reads or writes ERPNext's native status.

WHAT THIS SUITE DEFENDS
-----------------------
`Payment Request.status` belongs to ERPNext. Until Phase 36A.1, YOB wrote
`Paid`/`Partially Paid` onto it during provider settlement and then read that
same value back to decide whether a token could still be used and whether a
payment was a replay. The assertion and the check were the same value, so the
check proved nothing -- and it was asymmetric besides, because manual collection
never wrote it.

Both the writer and every read of a YOB-written value are gone. These tests fix
that in place, because the dangerous failure mode is SILENT: a guard that used
to read `status == "Paid"` still *runs* after the writer is removed, it just
never fires. Every test here therefore asserts against evidence YOB can prove --
`YOB Payment Record` rows, `collected_amount`, `derived_status` -- rather than
against a label.

NOT a projection test. `custom_collection_status` is display and filtering only;
`test_collection_status_projection` owns it, and `ProjectionIsNotAuthorityCase`
below re-proves that tampering with it cannot authorize a payment.
"""

import ast
import inspect
import pathlib
import unittest

import frappe

from yob_storefront.services import collection_service as cs
from yob_storefront.services import payment_request_service as prs
from yob_storefront.tests import payment_fixtures as fx
from yob_storefront.tests.test_payment_cutover import CutoverCase
from yob_storefront.tests.test_payment_lifecycle import _error_code, _raw


def _native(pr_name):
    return frappe.db.get_value("Payment Request", pr_name, "status")


def _ctx(customer):
    """A minimal AuthContext: what `get_storefront_customer` actually reads."""

    return frappe._dict(profile_doctype="Customer", profile_name=customer)


def _token(pr):
    """`issue_public_credential` answers a dict; the credential is inside it."""

    return prs.issue_public_credential(pr)["token"]


class NativeStatusCase(CutoverCase):
    """`CutoverCase` plus the settlement helper.

    `paid()` lives on `SettlementCase`, and inheriting that class would re-run
    its entire suite inside this module, so the four lines are repeated here
    deliberately rather than imported through a base nobody wants.
    """

    def paid(self, qty=12):
        """Drive a real initiation, then simulate a captured provider payment."""

        cart, data = self.started(qty=qty)
        initiation = self.pay(data["token"], "Razorpay")
        order_id = initiation["data"]["order_id"]
        payment_id = self.fake.pay(order_id)
        return cart, data, initiation, order_id, payment_id

    def pending(self):
        """The buyer's own Pending Payments, as names."""

        from yob_storefront.api import order as order_api

        response = _raw(order_api.get_pending_payments)(
            auth_context=_ctx(self.customer.name))
        self.assertIsNone(_error_code(response), f"unexpected: {response}")
        return {row["payment_request"] for row in response["data"]}


# =========================================================
# 1. THE WRITER IS GONE
# =========================================================

class NoNativeStatusWriteCase(NativeStatusCase):
    """Neither collection path, nor reversal, touches ERPNext's field."""

    def test_razorpay_settlement_does_not_write_native_status(self):
        cart, data, initiation, order_id, payment_id = self.paid()
        pr_name = data["payment_request"]
        before = _native(pr_name)

        settlement = self.verify(order_id, payment_id)

        self.assertIsNone(_error_code(settlement), f"settlement failed: {settlement}")
        # The money IS recorded -- otherwise this test would pass vacuously.
        pr = frappe.get_doc("Payment Request", pr_name)
        self.assertEqual(cs.derived_status(pr), cs.PAID)
        self.assertGreater(cs.collected_amount(pr), 0)

        self.assertEqual(_native(pr_name), before,
                         "settlement changed ERPNext's native status")
        self.assertNotIn(_native(pr_name), ("Paid", "Partially Paid"))

    def test_manual_collection_does_not_write_native_status(self):
        so = fx.make_sales_order(qty=3)
        pr = fx.make_backend_payment_request(so, submit=True)
        before = _native(pr.name)

        cs.record_manual_collection(pr.name, amount=float(pr.grand_total),
                                    method="Cash", reference="rcpt-1")

        pr.reload()
        self.assertEqual(cs.derived_status(pr), cs.PAID)
        self.assertEqual(_native(pr.name), before,
                         "manual collection changed ERPNext's native status")

    def test_partial_manual_collection_does_not_write_native_status(self):
        so = fx.make_sales_order(qty=4)
        pr = fx.make_backend_payment_request(so, submit=True)
        before = _native(pr.name)

        cs.record_manual_collection(pr.name, amount=float(pr.grand_total) / 2,
                                    method="Cash")

        pr.reload()
        self.assertEqual(cs.derived_status(pr), cs.PARTIALLY_PAID)
        self.assertEqual(_native(pr.name), before)

    def test_reversal_does_not_write_native_status(self):
        so = fx.make_sales_order(qty=3)
        pr = fx.make_backend_payment_request(so, submit=True)
        record = cs.record_manual_collection(pr.name,
                                             amount=float(pr.grand_total),
                                             method="Cash")
        before = _native(pr.name)

        cs.reverse_collection(record.name, "entered twice")

        pr.reload()
        self.assertEqual(cs.derived_status(pr), cs.UNPAID)
        self.assertEqual(_native(pr.name), before,
                         "reversal changed ERPNext's native status")

    def test_both_collection_paths_follow_one_policy(self):
        """Manual and Razorpay must not differ in what they write."""

        cart, data, initiation, order_id, payment_id = self.paid()
        self.verify(order_id, payment_id)
        online = _native(data["payment_request"])

        so = fx.make_sales_order(qty=3)
        pr = fx.make_backend_payment_request(so, submit=True)
        cs.record_manual_collection(pr.name, amount=float(pr.grand_total),
                                    method="Cash")
        manual = _native(pr.name)

        # Both obligations are fully collected in YOB terms.
        self.assertEqual(cs.derived_status(
            frappe.get_doc("Payment Request", data["payment_request"])), cs.PAID)
        self.assertEqual(cs.derived_status(
            frappe.get_doc("Payment Request", pr.name)), cs.PAID)
        # And neither path claimed anything about ERPNext's status.
        self.assertNotIn(online, ("Paid", "Partially Paid"))
        self.assertNotIn(manual, ("Paid", "Partially Paid"))


# =========================================================
# 2. NO SOURCE FILE READS A YOB-WRITTEN NATIVE STATUS
# =========================================================

class NoNativeStatusDependencyCase(unittest.TestCase):
    """A static guard, so the dependency cannot creep back in.

    Scans the app's own source for a comparison of a Payment Request's native
    `status` against a COLLECTION value. ERPNext's own lifecycle values --
    `Cancelled` and `Failed` -- are legitimate inputs and are allowed; so is
    the one presentation site that publishes the field under its own name.
    """

    #: Values that mean "money arrived". YOB must never read these from the
    #: native field, because YOB no longer puts them there.
    FORBIDDEN = {"Paid", "Partially Paid", "Requested", "Initiated",
                 "Payment Ordered"}

    #: Files allowed to name the native field at all, and why.
    ALLOWED_FILES = {
        # Publishes it as `native_status` for the Desk panel. Presentation.
        "desk/payment_request.py",
        # Reads ERPNext's own `Cancelled` / `Failed` lifecycle values.
        "services/collection_service.py",
        # Reads ERPNext's own `Cancelled`.
        "services/payment_request_service.py",
        "api/order.py",
    }

    def _source_files(self):
        root = pathlib.Path(inspect.getfile(prs)).parents[1]

        for path in sorted(root.rglob("*.py")):
            rel = path.relative_to(root).as_posix()

            if rel.startswith(("tests/", "patches/")):
                continue

            yield rel, path.read_text(encoding="utf-8")

    def test_no_collection_value_is_compared_against_native_status(self):
        offenders = []

        for rel, text in self._source_files():
            tree = ast.parse(text)

            for node in ast.walk(tree):
                if not isinstance(node, ast.Compare):
                    continue

                literals = {
                    c.value for c in [node.left, *node.comparators]
                    if isinstance(c, ast.Constant) and isinstance(c.value, str)
                }

                if not (literals & self.FORBIDDEN):
                    continue

                names = {
                    n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)
                }

                if "status" in names:
                    offenders.append(f"{rel}:{node.lineno}")

        self.assertEqual(
            offenders, [],
            "a collection value is read from ERPNext's native Payment Request "
            f"status at {offenders}; use collection_service instead")

    def test_the_native_status_writer_is_gone(self):
        from yob_storefront.services import payment_service

        self.assertFalse(
            hasattr(payment_service, "_native_status_after_collection"),
            "the native status writer is still present")

        source = pathlib.Path(inspect.getfile(payment_service)).read_text(
            encoding="utf-8")
        tree = ast.parse(source)

        # No dict literal in this module may carry a "status" key -- that is the
        # exact shape the writer used in its `frappe.db.set_value` payload.
        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue

            keys = {k.value for k in node.keys
                    if isinstance(k, ast.Constant) and isinstance(k.value, str)}

            self.assertNotIn(
                "status", keys,
                f"payment_service writes a bare `status` key at line {node.lineno}")

    def test_closed_statuses_is_retired(self):
        self.assertFalse(hasattr(prs, "CLOSED_STATUSES"),
                         "the native-status tuple is still exported")


# =========================================================
# 3. AUTHORIZATION STILL CLOSES A COLLECTED OBLIGATION
# =========================================================

class TokenAuthorizationCase(NativeStatusCase):
    """`resolve_checkout_token` closes on CALCULATED state, not on a label."""

    def _backend_link(self, qty=3):
        fx.set_public_base_url()
        so = fx.make_sales_order(qty=qty)
        pr = fx.make_backend_payment_request(so, submit=True)
        return pr, _token(pr)

    def test_a_fully_collected_obligation_refuses_the_payment_path(self):
        pr, token = self._backend_link()
        cs.record_manual_collection(pr.name, amount=float(pr.grand_total),
                                    method="Cash")

        # Native status says nothing about this -- nobody wrote it. That is
        # exactly what makes the refusal below meaningful.
        self.assertNotEqual(_native(pr.name), "Paid")

        resolved = prs.resolve_checkout_token(token)

        self.assertEqual(_error_code(resolved), "checkout_token_invalid",
                         "a fully collected obligation resolved for payment")

    def test_the_same_obligation_still_renders_as_a_receipt(self):
        """allow_closed=True is the status/receipt path and must still work."""

        pr, token = self._backend_link()
        cs.record_manual_collection(pr.name, amount=float(pr.grand_total),
                                    method="Cash")

        page = self.checkout(token)

        self.assertIsNone(_error_code(page), f"the receipt stopped rendering: {page}")
        self.assertEqual(page["data"]["state"]["collection_status"], cs.PAID)
        self.assertIn("receipt", page["data"])

    def test_a_partially_collected_obligation_still_resolves(self):
        pr, token = self._backend_link(qty=4)
        cs.record_manual_collection(pr.name, amount=float(pr.grand_total) / 2,
                                    method="Cash")

        resolved = prs.resolve_checkout_token(token)

        self.assertEqual(resolved.name, pr.name,
                         "a partially collected obligation was closed")

    def test_native_cancelled_still_closes_the_token(self):
        """ERPNext owns `Cancelled`, so it remains a legitimate input."""

        pr, token = self._backend_link()
        frappe.db.set_value("Payment Request", pr.name, "status", "Cancelled")
        frappe.clear_document_cache("Payment Request", pr.name)

        self.assertEqual(_error_code(prs.resolve_checkout_token(token)),
                         "checkout_token_invalid")

    def test_a_cancelled_reference_closes_the_token(self):
        """Wider than the old native tuple, which missed this entirely.

        The docstatus is written directly because ERPNext refuses
        ``Sales Order.cancel()`` while a submitted Payment Request links it --
        and cancelling the Payment Request first would prove the WRONG thing,
        since that closes the obligation on its own. What is under test is the
        reader: `reference_cancelled` consults the reference's stored docstatus,
        so a reference cancelled by any route, document hooks bypassed included,
        closes the token.
        """

        pr, token = self._backend_link()
        frappe.db.set_value("Sales Order", pr.reference_name, "docstatus", 2,
                            update_modified=False)
        frappe.clear_document_cache("Sales Order", pr.reference_name)

        self.assertEqual(_error_code(prs.resolve_checkout_token(token)),
                         "checkout_token_invalid")


# =========================================================
# 4. REPLAY AND DUPLICATE PROTECTION
# =========================================================

class ReplayProtectionCase(NativeStatusCase):

    def test_a_repeated_callback_converges_without_a_second_record(self):
        cart, data, initiation, order_id, payment_id = self.paid()
        pr_name = data["payment_request"]

        first = self.verify(order_id, payment_id)
        second = self.verify(order_id, payment_id)
        third = self.verify(order_id, payment_id)

        for response in (first, second, third):
            self.assertIsNone(_error_code(response), f"unexpected: {response}")
            self.assertEqual(response["data"]["payment_request"], pr_name)
            self.assertEqual(response["data"]["payment_id"], payment_id)
            self.assertEqual(response["data"]["reference_doctype"],
                             first["data"]["reference_doctype"])
            self.assertEqual(response["data"]["reference_name"],
                             first["data"]["reference_name"])

        self.assertEqual(
            frappe.db.count("YOB Payment Record", {"payment_request": pr_name}), 1,
            "a replayed callback produced a second collection record")

    def test_a_different_payment_against_a_settled_obligation_refuses(self):
        cart, data, initiation, order_id, payment_id = self.paid()
        self.verify(order_id, payment_id)

        other = self.fake.pay(order_id)
        response = self.verify(order_id, other)

        self.assertEqual(_error_code(response), "payment_already_processed")
        self.assertEqual(
            frappe.db.count("YOB Payment Record",
                            {"payment_request": data["payment_request"]}), 1)

    def test_a_manual_collection_between_dispatch_and_settlement_refuses(self):
        """The case the native status could not describe.

        The obligation is filled manually while a provider payment is in
        flight. Before Phase 36A.1 the guard read `status != "Paid"` -- which
        manual collection never set -- so settlement proceeded and died inside
        the collection record's headroom validation as an unexpected fault.
        It is now a clean, authoritative refusal.
        """

        cart, data, initiation, order_id, payment_id = self.paid()
        pr_name = data["payment_request"]

        # Clear the live provider attempt so the manual path is permitted, then
        # fill the obligation.
        frappe.db.set_value("Payment Request", pr_name,
                            "custom_razorpay_order_id", None)
        frappe.clear_document_cache("Payment Request", pr_name)
        pr = frappe.get_doc("Payment Request", pr_name)
        cs.record_manual_collection(pr_name, amount=float(pr.grand_total),
                                    method="Cash")
        frappe.db.set_value("Payment Request", pr_name,
                            "custom_razorpay_order_id", order_id)
        frappe.clear_document_cache("Payment Request", pr_name)

        response = self.verify(order_id, payment_id)

        self.assertEqual(_error_code(response), "payment_already_processed")
        # Exactly the one manual record. Nothing was over-collected.
        records = frappe.get_all("YOB Payment Record",
                                 filters={"payment_request": pr_name},
                                 fields=["source", "amount"])
        self.assertEqual(len(records), 1, f"over-collected: {records}")
        self.assertEqual(records[0].source, "Manual")


# =========================================================
# 5. HISTORICAL PAYMENTS
# =========================================================

class LegacyPaymentCase(NativeStatusCase):
    """A settled Payment Request that predates `YOB Payment Record`.

    Its only evidence is `custom_razorpay_payment_id` plus a native `Paid`
    that the OLD YOB wrote. Removing the writer must not reopen it -- and the
    native value must not be what keeps it closed either.
    """

    def _legacy(self, qty=3):
        fx.set_public_base_url()
        so = fx.make_sales_order(qty=qty)
        pr = fx.make_backend_payment_request(so, submit=True)
        token = _token(pr)

        frappe.db.set_value("Payment Request", pr.name, {
            "custom_razorpay_order_id": "order_legacy_36a1",
            "custom_razorpay_payment_id": "pay_legacy_36a1",
            # Exactly what the pre-36A.1 writer left behind.
            "status": "Paid",
        })
        frappe.clear_document_cache("Payment Request", pr.name)

        return frappe.get_doc("Payment Request", pr.name), token

    def test_a_legacy_provider_payment_is_still_recognised(self):
        pr, token = self._legacy()

        self.assertEqual(cs.derived_status(pr), cs.PAID)
        self.assertEqual(cs.remaining_amount(pr), 0)
        self.assertEqual(
            frappe.db.count("YOB Payment Record", {"payment_request": pr.name}), 0,
            "reading a legacy obligation inserted a collection record")

    def test_recognition_does_not_depend_on_the_native_value(self):
        """The decisive proof. Strip the native label; the obligation stays paid."""

        pr, token = self._legacy()
        frappe.db.set_value("Payment Request", pr.name, "status", "Requested")
        frappe.clear_document_cache("Payment Request", pr.name)
        pr.reload()

        self.assertEqual(cs.derived_status(pr), cs.PAID,
                         "legacy recognition relied on the native status")
        self.assertEqual(_error_code(prs.resolve_checkout_token(token)),
                         "checkout_token_invalid")

    def test_a_legacy_paid_obligation_cannot_be_collected_again(self):
        pr, token = self._legacy()

        self.assertEqual(_error_code(prs.resolve_checkout_token(token)),
                         "checkout_token_invalid")
        self.assertFalse(cs.is_collectible(pr))

    def test_its_receipt_is_still_reachable(self):
        pr, token = self._legacy()

        page = self.checkout(token)

        self.assertIsNone(_error_code(page), f"legacy receipt broke: {page}")
        self.assertEqual(page["data"]["state"]["collection_status"], cs.PAID)

    def test_a_legacy_settlement_replay_still_converges(self):
        pr, token = self._legacy()

        from yob_storefront.services.payment_service import _already_settled

        result = _already_settled(pr, "pay_legacy_36a1")

        self.assertIsNotNone(result, "a legacy replay was treated as new")
        self.assertNotIn("errors", result, f"a legacy replay was refused: {result}")
        self.assertEqual(result["data"]["payment_id"], "pay_legacy_36a1")

    def test_a_new_payment_against_a_legacy_settlement_refuses(self):
        pr, token = self._legacy()

        from yob_storefront.services.payment_service import _already_settled

        result = _already_settled(pr, "pay_something_else")

        self.assertEqual(_error_code(result), "payment_already_processed")

    def test_a_legacy_paid_obligation_is_not_a_pending_payment(self):
        pr, token = self._legacy()

        self.assertNotIn(pr.name, self.pending(),
                         "a historically paid obligation reappeared as pending")




# =========================================================
# 6. CART-ATTEMPT REUSE
# =========================================================

class CartAttemptReuseCase(NativeStatusCase):

    def test_an_uncollected_attempt_is_still_reused(self):
        cart, data = self.started()

        again = self.proceed()

        self.assertEqual(again["data"]["payment_request"],
                         data["payment_request"],
                         "an unpaid attempt was superseded for no reason")

    def test_a_collected_attempt_is_never_reused(self):
        """The guard the native `Paid` filter used to provide.

        Phase 34 stopped revoking the checkout credential on payment, so a
        collected attempt still satisfies every SQL condition in
        `_usable_candidates`. Without the collection calculation it would be
        selected again and the next buyer would land on a paid obligation.
        """

        cart, data = self.started()
        pr_name = data["payment_request"]
        pr = frappe.get_doc("Payment Request", pr_name)

        cs.record_manual_collection(pr_name, amount=float(pr.grand_total),
                                    method="Cash")

        candidates = prs._usable_candidates(frappe.get_doc("Cart", cart.name))

        self.assertNotIn(pr_name, {row.name for row in candidates},
                         "a collected attempt remained a reuse candidate")

    def test_a_partially_collected_attempt_is_not_reused_either(self):
        cart, data = self.started()
        pr_name = data["payment_request"]
        pr = frappe.get_doc("Payment Request", pr_name)

        cs.record_manual_collection(pr_name, amount=float(pr.grand_total) / 2,
                                    method="Cash")

        candidates = prs._usable_candidates(frappe.get_doc("Cart", cart.name))

        self.assertNotIn(pr_name, {row.name for row in candidates})


# =========================================================
# 7. PENDING PAYMENTS
# =========================================================

class PendingPaymentsCase(NativeStatusCase):

    def test_an_unpaid_obligation_is_listed(self):
        cart, data = self.started()

        self.assertIn(data["payment_request"], self.pending())

    def test_a_settled_obligation_is_not_listed_without_a_native_label(self):
        cart, data, initiation, order_id, payment_id = self.paid()
        self.verify(order_id, payment_id)

        self.assertNotEqual(_native(data["payment_request"]), "Paid")
        self.assertNotIn(data["payment_request"], self.pending(),
                         "a settled obligation stayed in Pending Payments")

    def test_an_expired_credential_is_still_listed_for_its_owner(self):
        """Expiry closes the credential, not the obligation."""

        cart, data = self.started()
        frappe.db.set_value("Payment Request", data["payment_request"],
                            "custom_checkout_expiry", "2020-01-01 00:00:00")
        frappe.clear_document_cache("Payment Request", data["payment_request"])

        self.assertIn(data["payment_request"], self.pending(),
                      "an expired link removed the debt from Pending Payments")

    def test_a_partially_paid_obligation_is_still_listed(self):
        cart, data = self.started()
        pr = frappe.get_doc("Payment Request", data["payment_request"])
        cs.record_manual_collection(pr.name, amount=float(pr.grand_total) / 2,
                                    method="Cash")

        self.assertIn(pr.name, self.pending())


# =========================================================
# 8. THE PROJECTION IS STILL NOT THE AUTHORITY
# =========================================================

class ProjectionIsNotAuthorityCase(NativeStatusCase):

    def test_a_tampered_projection_cannot_authorize_a_payment(self):
        """Forge `Unpaid` onto a settled obligation; it stays refused."""

        cart, data, initiation, order_id, payment_id = self.paid()
        pr_name = data["payment_request"]
        self.verify(order_id, payment_id)

        frappe.db.set_value("Payment Request", pr_name,
                            cs.COLLECTION_STATUS_FIELD, cs.UNPAID,
                            update_modified=False)
        frappe.clear_document_cache("Payment Request", pr_name)

        other = self.fake.pay(order_id)
        response = self.verify(order_id, other)

        self.assertEqual(_error_code(response), "payment_already_processed")
        self.assertEqual(
            frappe.db.count("YOB Payment Record", {"payment_request": pr_name}), 1)

    def test_a_tampered_projection_cannot_reopen_a_token(self):
        pr_so = fx.make_sales_order(qty=3)
        fx.set_public_base_url()
        pr = fx.make_backend_payment_request(pr_so, submit=True)
        token = _token(pr)
        cs.record_manual_collection(pr.name, amount=float(pr.grand_total),
                                    method="Cash")

        frappe.db.set_value("Payment Request", pr.name,
                            cs.COLLECTION_STATUS_FIELD, cs.UNPAID,
                            update_modified=False)
        frappe.clear_document_cache("Payment Request", pr.name)

        self.assertEqual(_error_code(prs.resolve_checkout_token(token)),
                         "checkout_token_invalid")


# =========================================================
# 9. ERPNEXT'S OWN LIFECYCLE IS UNTOUCHED
# =========================================================

class NativeLifecycleCase(NativeStatusCase):
    """ERPNext must still drive its field, and YOB must not read the result.

    `update_payment_requests_as_per_pe_references` is ERPNext's real native
    status writer -- Payment Entry's `on_submit`/`on_cancel` call it with the
    entry's reference rows. It is called directly here, with a reference row of
    its own shape, so the test exercises ERPNext's genuine code rather than a
    `db.set_value` imitation of it, without needing a company chart of accounts
    to build a postable Payment Entry.

    What that does NOT simulate is the reference document's own movement: a real
    Payment Entry also moves `Sales Order.advance_paid` /
    `Sales Invoice.outstanding_amount`, which is what the accounting ceiling
    reads. `AccountingCeilingCase` covers that separately.
    """

    @staticmethod
    def _apply_pe_reference(pr, amount, cancel=False):
        from erpnext.accounts.doctype.payment_request.payment_request import (
            update_payment_requests_as_per_pe_references,
        )

        update_payment_requests_as_per_pe_references(
            [frappe._dict(payment_request=pr.name, allocated_amount=amount)],
            cancel=cancel,
        )
        frappe.clear_document_cache("Payment Request", pr.name)

    def _submitted(self, qty=3):
        so = fx.make_sales_order(qty=qty)
        return fx.make_backend_payment_request(so, submit=True)

    def test_erpnext_still_drives_its_own_status(self):
        pr = self._submitted()
        self.assertEqual(_native(pr.name), "Requested")

        self._apply_pe_reference(pr, float(pr.grand_total))

        row = self.pr_row(pr.name, "status", "outstanding_amount")
        self.assertEqual(row.status, "Paid",
                         "removing YOB's writer broke ERPNext's own lifecycle")
        self.assertEqual(float(row.outstanding_amount), 0.0)

    def test_a_partial_payment_entry_still_gives_erpnext_partially_paid(self):
        pr = self._submitted(qty=4)

        self._apply_pe_reference(pr, float(pr.grand_total) / 2)

        self.assertEqual(_native(pr.name), "Partially Paid")

    def test_cancelling_the_payment_entry_restores_erpnexts_status(self):
        pr = self._submitted()
        total = float(pr.grand_total)

        self._apply_pe_reference(pr, total)
        self._apply_pe_reference(pr, total, cancel=True)

        row = self.pr_row(pr.name, "status", "outstanding_amount")
        self.assertEqual(row.status, "Requested")
        self.assertEqual(float(row.outstanding_amount), total)

    def test_erpnexts_paid_is_not_yob_collection_evidence(self):
        """The inverse of the rule, and the reason the writer had to go.

        Native `Paid` here is an ACCOUNTING fact: a Payment Entry was allocated
        against the request. YOB holds no collection evidence for it, so YOB
        must not claim to have collected anything.
        """

        pr = self._submitted()

        self._apply_pe_reference(pr, float(pr.grand_total))
        pr.reload()

        self.assertEqual(_native(pr.name), "Paid")
        self.assertEqual(cs.derived_status(pr), cs.UNPAID,
                         "YOB read an accounting fact as collection evidence")
        self.assertEqual(cs.collected_amount(pr), 0)
        self.assertEqual(
            frappe.db.count("YOB Payment Record", {"payment_request": pr.name}), 0)

    def test_erpnexts_write_does_not_move_the_projection(self):
        """`bulk_update` runs no document hook, which is the correct outcome.

        No YOB collection happened, so the projection must not change. It is
        refreshed from YOB's own events, never from ERPNext's accounting ones.
        """

        pr = self._submitted()
        before = frappe.db.get_value("Payment Request", pr.name,
                                     cs.COLLECTION_STATUS_FIELD)

        self._apply_pe_reference(pr, float(pr.grand_total))

        self.assertEqual(
            frappe.db.get_value("Payment Request", pr.name,
                                cs.COLLECTION_STATUS_FIELD),
            before)
        self.assertNotEqual(
            frappe.db.get_value("Payment Request", pr.name,
                                cs.COLLECTION_STATUS_FIELD),
            cs.PAID)


class AccountingCeilingCase(NativeStatusCase):
    """The accounting safety limit now carries what native `Paid` used to.

    `reference_payable_ceiling` reads ERPNext's own `get_amount()`, so a
    reference settled elsewhere clamps collection to zero. The invoice's
    `outstanding_amount` is written directly: it is the single field
    `get_amount` consults for a Sales Invoice, and what is under test is YOB's
    reader, not ERPNext's posting.
    """

    def _invoice_link(self):
        fx.set_public_base_url()
        sinv = fx.make_sales_invoice(qty=2)
        pr = fx.make_backend_payment_request(sinv, submit=True)
        return sinv, pr, _token(pr)

    def test_a_settled_reference_clamps_collection_to_zero(self):
        sinv, pr, token = self._invoice_link()

        self.assertGreater(cs.payable_now(pr), 0)

        frappe.db.set_value("Sales Invoice", sinv.name, "outstanding_amount", 0)
        frappe.clear_document_cache("Sales Invoice", sinv.name)
        pr.reload()

        self.assertEqual(cs.payable_now(pr), 0)
        # YOB holds no evidence, so the obligation is NOT "paid" in YOB terms --
        # it is simply uncollectible through this link.
        self.assertEqual(cs.derived_status(pr), cs.UNPAID)
        self.assertFalse(cs.is_collectible(pr))

    def test_a_settled_reference_refuses_settlement(self):
        sinv, pr, token = self._invoice_link()
        frappe.db.set_value("Sales Invoice", sinv.name, "outstanding_amount", 0)
        frappe.clear_document_cache("Sales Invoice", sinv.name)
        pr.reload()

        from yob_storefront.services.payment_service import _already_settled

        self.assertEqual(_error_code(_already_settled(pr, "pay_whatever")),
                         "payment_already_processed")

    def test_a_settled_reference_is_not_a_pending_payment(self):
        sinv, pr, token = self._invoice_link()
        frappe.db.set_value("Sales Invoice", sinv.name, "outstanding_amount", 0)
        frappe.clear_document_cache("Sales Invoice", sinv.name)

        self.assertNotIn(pr.name, self.pending())
