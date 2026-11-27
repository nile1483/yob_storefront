# Copyright (c) 2026, YOB and Shayona
"""Backend Sales Order / Sales Invoice public payment links (Phase 34E-G).

Three claims:

1. A backend Payment Request becomes publicly payable only when an
   administrator says so -- never because it was created.
2. The public page renders a source-specific, explicitly built projection, and
   leaks nothing. The leak contract is asserted, not described.
3. The link is a payment credential while payment is allowed and a STATUS
   credential afterwards: a paid or cancelled obligation still renders, and can
   never start another payment.
"""

import inspect
import json
import unittest

import frappe

from yob_storefront.api import payment
from yob_storefront.services import collection_service as cs
from yob_storefront.services.payment_request_service import (
    backend_link_refusal,
    issue_public_credential,
)
from yob_storefront.tests import payment_fixtures as fx
from yob_storefront.utils.public_url import public_payment_url


def _raw(fn):
    """The endpoint without the API boundary, so faults surface in the test."""

    return inspect.unwrap(fn)


def _checkout(token):
    return _raw(payment.get_checkout_data)(token=token)


def _code(response):
    return response.get("errors", [{}])[0].get("code") if "errors" in response else None


class TokenIssuanceCase(unittest.TestCase):
    """Deliberate, idempotent, permission-guarded, never automatic."""

    @classmethod
    def setUpClass(cls):
        if not fx.seeded():
            raise unittest.SkipTest("requires seed_demo_data on the test site")

    def setUp(self):
        frappe.set_user("Administrator")
        self.addCleanup(frappe.db.rollback)
        self.addCleanup(frappe.clear_cache)
        fx.set_public_base_url()

    def test_a_new_backend_request_has_no_public_token(self):
        """THE rule: creation does not publish. Data Import, the REST API and
        bulk creation all go through insert, so insert must mint nothing."""

        pr = fx.make_backend_payment_request(fx.make_sales_order(qty=2))

        self.assertFalse(pr.get("custom_checkout_token"))
        self.assertIsNone(backend_link_refusal(pr),
                          "this request should be eligible for a link")

    def test_issuing_mints_one_token(self):
        pr = fx.make_backend_payment_request(fx.make_sales_order(qty=2))

        result = issue_public_credential(pr)

        self.assertTrue(result["created"])
        self.assertTrue(result["token"])
        pr.reload()
        self.assertEqual(pr.custom_checkout_token, result["token"])
        self.assertTrue(pr.custom_checkout_expiry)

    def test_issuing_twice_returns_the_same_live_token(self):
        pr = fx.make_backend_payment_request(fx.make_sales_order(qty=2))

        first = issue_public_credential(pr)
        second = issue_public_credential(pr)

        self.assertEqual(first["token"], second["token"])
        self.assertFalse(second["created"])

    def test_an_expired_token_is_rotated_rather_than_revived(self):
        pr = fx.make_backend_payment_request(fx.make_sales_order(qty=2))
        first = issue_public_credential(pr)

        frappe.db.set_value("Payment Request", pr.name,
                            "custom_checkout_expiry", "2020-01-01 00:00:00")
        pr.reload()

        second = issue_public_credential(pr)

        self.assertNotEqual(first["token"], second["token"])
        self.assertTrue(second["created"])

    def test_the_link_uses_the_canonical_base_url(self):
        pr = fx.make_backend_payment_request(fx.make_sales_order(qty=2))
        token = issue_public_credential(pr)["token"]

        self.assertEqual(public_payment_url(token),
                         f"{fx.PUBLIC_BASE_URL}/payment/{token}")

    # -------------------------------------------------------------- refusals

    def test_a_storefront_cart_request_is_refused_here(self):
        """Its credential is issued by checkout, under the Cart lock."""

        pr = fx.make_backend_payment_request(fx.make_sales_order(qty=2, submit=False))
        frappe.db.set_value("Payment Request", pr.name, "custom_cart", "CART-FAKE")
        pr.reload()

        self.assertIsNotNone(backend_link_refusal(pr))
        with self.assertRaises(frappe.ValidationError):
            issue_public_credential(pr)

    def test_a_cancelled_request_is_refused(self):
        pr = fx.make_backend_payment_request(fx.make_sales_order(qty=2), submit=True)
        pr.cancel()
        pr.reload()

        self.assertIsNotNone(backend_link_refusal(pr))

    def test_a_cancelled_reference_is_refused(self):
        so = fx.make_sales_order(qty=2)
        pr = fx.make_backend_payment_request(so)
        so.cancel()

        self.assertIsNotNone(backend_link_refusal(pr))

    def test_an_outward_request_is_refused(self):
        pr = fx.make_backend_payment_request(fx.make_sales_order(qty=2))
        frappe.db.set_value("Payment Request", pr.name,
                            "payment_request_type", "Outward")
        pr.reload()

        self.assertIsNotNone(backend_link_refusal(pr))

    def test_a_fully_collected_request_is_refused(self):
        pr = fx.make_backend_payment_request(fx.make_sales_order(qty=2))
        cs.record_manual_collection(pr, amount=pr.grand_total)

        self.assertIsNotNone(backend_link_refusal(pr))

    def test_an_unsupported_reference_is_refused(self):
        """Only Sales Order and Sales Invoice are supported initially."""

        pr = fx.make_backend_payment_request(fx.make_sales_order(qty=2))
        frappe.db.set_value("Payment Request", pr.name,
                            "reference_doctype", "Purchase Order")
        pr.reload()

        self.assertIsNotNone(backend_link_refusal(pr))


class BackendPublicPageCase(unittest.TestCase):
    """What the public page answers for each backend source."""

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

    def _link(self, reference, amount=None):
        pr = fx.make_backend_payment_request(reference, amount=amount)
        token = issue_public_credential(pr)["token"]
        return pr, token

    def test_a_sales_order_link_renders_the_order(self):
        so = fx.make_sales_order(qty=3)
        pr, token = self._link(so)

        data = _checkout(token)["data"]

        self.assertEqual(data["source_kind"], "sales_order")
        self.assertEqual(data["source_doctype"], "Sales Order")
        self.assertEqual(data["source_name"], so.name)
        self.assertEqual(data["payment_request"], pr.name)
        self.assertTrue(data["items"])
        self.assertEqual(data["items"][0]["item_code"], fx.ITEM)
        self.assertEqual(data["money"]["requested_amount"], pr.grand_total)
        self.assertEqual(data["money"]["payable_now"], pr.grand_total)
        self.assertEqual(data["state"]["collection_status"], cs.UNPAID)
        self.assertTrue(data["state"]["is_payable"])

    def test_a_sales_invoice_link_renders_the_invoice(self):
        si = fx.make_sales_invoice(qty=2)
        pr, token = self._link(si)

        data = _checkout(token)["data"]

        self.assertEqual(data["source_kind"], "sales_invoice")
        self.assertEqual(data["source_doctype"], "Sales Invoice")
        self.assertEqual(data["source_name"], si.name)
        self.assertEqual(str(data["posting_date"]), str(si.posting_date))
        self.assertEqual(str(data["due_date"]), str(si.due_date))
        self.assertTrue(data["items"])
        # Accounting outstanding is published BESIDE YOB's remaining amount,
        # labelled, never instead of it.
        self.assertIn("invoice_accounting_outstanding", data)
        self.assertIn("remaining_amount", data["money"])

    def test_the_invoice_page_distinguishes_yob_remaining_from_accounting(self):
        si = fx.make_sales_invoice(qty=2)
        pr, token = self._link(si)

        part = round(pr.grand_total / 2, 2)
        cs.record_manual_collection(pr, amount=part)

        data = _checkout(token)["data"]

        self.assertEqual(data["money"]["collected_amount"], part)
        self.assertEqual(data["money"]["remaining_amount"], pr.grand_total - part)
        # Accounting has not been posted, so the invoice still owes everything.
        self.assertEqual(data["invoice_accounting_outstanding"],
                         si.outstanding_amount)
        self.assertEqual(data["state"]["collection_status"], cs.PARTIALLY_PAID)

    def test_pay_later_is_not_offered_on_a_backend_order(self):
        so = fx.make_sales_order(qty=3)
        pr, token = self._link(so)

        data = _checkout(token)["data"]
        codes = {m["method_code"] for m in data["payment_methods"]}

        self.assertNotIn("PayLater", codes,
                         "Pay Later was offered for a backend Sales Order")

    def test_pay_later_is_not_offered_on_an_invoice(self):
        si = fx.make_sales_invoice(qty=2)
        pr, token = self._link(si)

        data = _checkout(token)["data"]
        codes = {m["method_code"] for m in data["payment_methods"]}

        self.assertNotIn("PayLater", codes,
                         "Pay Later was offered for a Sales Invoice")

    def test_opening_the_link_changes_no_document(self):
        so = fx.make_sales_order(qty=3)
        pr, token = self._link(so)

        before = (frappe.db.get_value("Sales Order", so.name,
                                      ["docstatus", "status", "grand_total"], as_dict=True),
                  fx.accounting_snapshot())

        _checkout(token)
        _checkout(token)

        self.assertEqual(
            (frappe.db.get_value("Sales Order", so.name,
                                 ["docstatus", "status", "grand_total"], as_dict=True),
             fx.accounting_snapshot()),
            before,
            "opening a payment link changed the referenced document")
        self.assertEqual(frappe.db.count("YOB Payment Record",
                                         {"payment_request": pr.name}), 0,
                         "opening a payment link recorded a collection")

    # ------------------------------------------------------- LEAK CONTRACT

    #: Nothing here may appear anywhere in a public payment response for a
    #: backend source. Internal identifiers, control state and provider data.
    FORBIDDEN_KEYS = (
        "custom_checkout_token", "custom_checkout_expiry",
        "custom_source_fingerprint", "custom_provider_claim_at",
        "custom_razorpay_signature", "custom_razorpay_response",
        "custom_provider_amount_minor", "reference_payable_ceiling",
        "debit_to", "income_account", "cost_center", "customer_address",
        "contact_person", "contact_email", "contact_mobile",
        "base_grand_total", "base_net_total", "valuation_rate",
    )

    def _assert_no_leak(self, data):
        body = json.dumps(data, default=str)

        for key in self.FORBIDDEN_KEYS:
            with self.subTest(key=key):
                self.assertNotIn(key, body, f"{key} leaked to a public payment page")

    def test_the_sales_order_projection_leaks_nothing(self):
        so = fx.make_sales_order(qty=3)
        pr, token = self._link(so)

        data = _checkout(token)["data"]

        self._assert_no_leak(data)
        # The FIELD, not the value: the demo customer's docname happens to equal
        # its display name, so only the absence of the key is assertable here.
        self.assertNotIn('"customer":', json.dumps(data, default=str),
                         "the Customer docname field leaked; publish customer_name only")

    def test_the_sales_invoice_projection_leaks_nothing(self):
        si = fx.make_sales_invoice(qty=2)
        pr, token = self._link(si)

        data = _checkout(token)["data"]

        self._assert_no_leak(data)
        self.assertEqual(data["customer_name"], si.customer_name)
        self.assertNotIn('"customer":', json.dumps(data, default=str))

    def test_the_page_reveals_no_other_document(self):
        """One token, one obligation. Nothing about the customer's other work."""

        si = fx.make_sales_invoice(qty=2)
        other_invoice = fx.make_sales_invoice(qty=1)
        other_order = fx.make_sales_order(qty=1)
        pr, token = self._link(si)

        body = json.dumps(_checkout(token)["data"], default=str)

        self.assertNotIn(other_invoice.name, body)
        self.assertNotIn(other_order.name, body)

    def test_a_truncated_provider_reference_is_published_not_the_full_one(self):
        so = fx.make_sales_order(qty=3)
        pr, token = self._link(so)
        cs.record_provider_collection(pr, amount=pr.grand_total,
                                      provider_payment_id="pay_abcdefghijkl")

        data = _checkout(token)["data"]
        body = json.dumps(data, default=str)

        self.assertIn("receipt", data)
        self.assertNotIn("pay_abcdefghijkl", body,
                         "the full provider payment id reached a public page")


class PersistentStatusPageCase(unittest.TestCase):
    """The link renders after payment, and can never pay again.

    This replaces credential DESTRUCTION with a state distinction, so the
    replay protection has to be asserted explicitly rather than inherited from
    a NULL token.
    """

    @classmethod
    def setUpClass(cls):
        if not fx.seeded():
            raise unittest.SkipTest("requires seed_demo_data on the test site")

    def setUp(self):
        frappe.set_user("Administrator")
        self.addCleanup(frappe.db.rollback)
        self.addCleanup(frappe.clear_cache)
        fx.set_public_base_url()

        self.so = fx.make_sales_order(qty=3)
        self.pr = fx.make_backend_payment_request(self.so)
        self.token = issue_public_credential(self.pr)["token"]
        # Issuance wrote the credential with `db.set_value`, which bumps
        # `modified`. Reload, or a later submit/cancel in a test hits Frappe's
        # timestamp-mismatch guard.
        self.pr.reload()

    def _pay_attempt(self, method="Razorpay"):
        return _raw(payment.process_payment)(token=self.token, payment_method=method)

    def test_a_fully_collected_link_renders_a_receipt(self):
        cs.record_manual_collection(self.pr, amount=self.pr.grand_total,
                                    method="Cash", reference="RCPT-77")

        data = _checkout(self.token)["data"]

        self.assertEqual(data["state"]["collection_status"], cs.PAID)
        self.assertFalse(data["state"]["is_payable"])
        self.assertEqual(data["payment_methods"], [],
                         "a paid link still offered a payment method")
        self.assertEqual(data["money"]["payable_now"], 0)
        self.assertTrue(data["receipt"])
        self.assertEqual(data["receipt"][0]["amount"], self.pr.grand_total)

    def test_a_fully_collected_link_cannot_pay_again(self):
        cs.record_manual_collection(self.pr, amount=self.pr.grand_total)

        response = self._pay_attempt()

        self.assertIn("errors", response)
        self.assertEqual(frappe.db.count("YOB Payment Record",
                                         {"payment_request": self.pr.name}), 1)

    def test_a_partially_collected_link_offers_only_the_remainder(self):
        part = round(self.pr.grand_total / 4, 2)
        cs.record_manual_collection(self.pr, amount=part)

        data = _checkout(self.token)["data"]

        self.assertEqual(data["state"]["collection_status"], cs.PARTIALLY_PAID)
        self.assertTrue(data["state"]["is_payable"])
        self.assertEqual(data["money"]["payable_now"], self.pr.grand_total - part)

    def test_a_cancelled_request_renders_a_status_page_with_no_actions(self):
        self.pr.submit()
        self.pr.cancel()

        response = _checkout(self.token)

        self.assertNotIn("errors", response, f"expected a status page: {response}")
        data = response["data"]
        self.assertEqual(data["state"]["collection_status"], cs.CANCELLED)
        self.assertFalse(data["state"]["is_payable"])
        self.assertEqual(data["payment_methods"], [])

    def test_a_cancelled_request_cannot_pay(self):
        self.pr.submit()
        self.pr.cancel()

        response = self._pay_attempt()

        self.assertIn("errors", response)

    def test_a_cancelled_reference_renders_a_status_page(self):
        self.so.cancel()

        response = _checkout(self.token)

        self.assertNotIn("errors", response, f"expected a status page: {response}")
        self.assertEqual(response["data"]["state"]["collection_status"], cs.CANCELLED)
        self.assertFalse(response["data"]["state"]["is_payable"])

    def test_an_expired_link_is_still_refused(self):
        """Expiry is unchanged: an expired credential resolves to nothing."""

        frappe.db.set_value("Payment Request", self.pr.name,
                            "custom_checkout_expiry", "2020-01-01 00:00:00")

        response = _checkout(self.token)

        self.assertEqual(_code(response), "checkout_token_expired")

    def test_an_unknown_token_is_refused(self):
        self.assertEqual(_code(_checkout("not-a-real-token")), "checkout_token_invalid")

    def test_a_blank_token_is_refused_before_any_query(self):
        for token in (None, "", "   "):
            with self.subTest(token=token):
                self.assertEqual(_code(_checkout(token)), "checkout_token_invalid")


if __name__ == "__main__":
    unittest.main()
