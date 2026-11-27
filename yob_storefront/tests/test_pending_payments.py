# Copyright (c) 2026, YOB and Shayona
"""The buyer can find an unpaid obligation again (Phase 34J).

THE GAP THIS CLOSES
-------------------
A buyer who reached the payment page and closed it -- or who chose Pay Later --
still had a real obligation, a real Draft Sales Order and a live link, and
nothing in the storefront could find it again. Returning to the cart did not
help either: after commitment the Cart is `Ordered`, so Proceed answers
`cart_not_found`.

TENANT ISOLATION is the security claim here, and it is asserted by
construction: the Customer comes from the trusted auth context and is the only
filter that selects rows, and `get_payment_link` answers the same thing for
"does not exist" and "belongs to somebody else".

The auth context is built directly rather than driven through
`require_application`: the real decorator is covered by
`test_storefront_login` and `test_tenant_isolation`, and what matters here is
the FILTER the endpoint applies to whatever customer it was given.
"""

import inspect
import unittest

import frappe

from yob_storefront.api import order
from yob_storefront.services import collection_service as cs
from yob_storefront.tests import payment_fixtures as fx

CUSTOMER_B = "_Test Pending Payments Customer B"


def _raw(fn):
    return inspect.unwrap(fn)


def _ctx(customer):
    """A minimal AuthContext: what `get_storefront_customer` actually reads."""

    return frappe._dict(profile_doctype="Customer", profile_name=customer)


def _pending(customer):
    return _raw(order.get_pending_payments)(auth_context=_ctx(customer))


def _pay_now(customer, payment_request):
    return _raw(order.get_payment_link)(payment_request=payment_request,
                                        auth_context=_ctx(customer))


def _code(response):
    return response.get("errors", [{}])[0].get("code") if "errors" in response else None


class PendingPaymentsCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not fx.seeded():
            raise unittest.SkipTest("requires seed_demo_data on the test site")

    def setUp(self):
        frappe.set_user("Administrator")
        self.addCleanup(frappe.db.rollback)
        self.addCleanup(frappe.clear_cache)
        fx.set_public_base_url()

        if not frappe.db.exists("Customer", CUSTOMER_B):
            frappe.get_doc({"doctype": "Customer",
                            "customer_name": CUSTOMER_B}).insert(ignore_permissions=True)

    def _obligation(self, customer=fx.CUSTOMER, qty=3):
        so = fx.make_sales_order(qty=qty, customer=customer)
        return so, fx.make_backend_payment_request(so, party=customer)

    # ------------------------------------------------------------- listing

    def test_an_unpaid_obligation_is_listed(self):
        so, pr = self._obligation()

        rows = _pending(fx.CUSTOMER)["data"]
        listed = {row["payment_request"]: row for row in rows}

        self.assertIn(pr.name, listed)
        row = listed[pr.name]
        self.assertEqual(row["reference_doctype"], "Sales Order")
        self.assertEqual(row["reference_name"], so.name)
        self.assertEqual(row["requested_amount"], pr.grand_total)
        self.assertEqual(row["remaining_amount"], pr.grand_total)
        self.assertEqual(row["collection_status"], cs.UNPAID)
        self.assertTrue(row["payable"])

    def test_a_partially_collected_obligation_shows_the_remainder(self):
        so, pr = self._obligation(qty=4)
        part = round(pr.grand_total / 2, 2)
        cs.record_manual_collection(pr, amount=part)

        row = next(r for r in _pending(fx.CUSTOMER)["data"]
                   if r["payment_request"] == pr.name)

        self.assertEqual(row["collected_amount"], part)
        self.assertEqual(row["remaining_amount"], pr.grand_total - part)
        self.assertEqual(row["collection_status"], cs.PARTIALLY_PAID)

    def test_a_fully_collected_obligation_is_not_listed(self):
        so, pr = self._obligation()
        cs.record_manual_collection(pr, amount=pr.grand_total)

        names = {row["payment_request"] for row in _pending(fx.CUSTOMER)["data"]}

        self.assertNotIn(pr.name, names)

    def test_a_cancelled_obligation_is_not_listed(self):
        so, pr = self._obligation()
        pr.submit()
        pr.cancel()

        names = {row["payment_request"] for row in _pending(fx.CUSTOMER)["data"]}

        self.assertNotIn(pr.name, names)

    def test_the_list_never_carries_a_bearer_token(self):
        """A list response may be cached or logged. The token is not in it."""

        so, pr = self._obligation()
        from yob_storefront.services.payment_request_service import issue_public_credential
        token = issue_public_credential(pr)["token"]

        import json
        body = json.dumps(_pending(fx.CUSTOMER), default=str)

        self.assertNotIn(token, body)
        self.assertNotIn("custom_checkout_token", body)

    # ------------------------------------------------------ TENANT ISOLATION

    def test_a_customer_cannot_see_another_customers_obligations(self):
        _, mine = self._obligation(customer=fx.CUSTOMER)
        _, theirs = self._obligation(customer=CUSTOMER_B)

        mine_names = {row["payment_request"] for row in _pending(fx.CUSTOMER)["data"]}
        their_names = {row["payment_request"] for row in _pending(CUSTOMER_B)["data"]}

        self.assertIn(mine.name, mine_names)
        self.assertNotIn(theirs.name, mine_names)

        self.assertIn(theirs.name, their_names)
        self.assertNotIn(mine.name, their_names)

    def test_pay_now_refuses_another_customers_obligation(self):
        _, theirs = self._obligation(customer=CUSTOMER_B)

        response = _pay_now(fx.CUSTOMER, theirs.name)

        self.assertEqual(_code(response), "order_not_found")

    def test_pay_now_answers_the_same_for_missing_and_for_someone_elses(self):
        """Non-enumeration: the two cases must be indistinguishable."""

        _, theirs = self._obligation(customer=CUSTOMER_B)

        missing = _pay_now(fx.CUSTOMER, "ACC-PRQ-DOES-NOT-EXIST")
        foreign = _pay_now(fx.CUSTOMER, theirs.name)

        self.assertEqual(missing, foreign)

    # --------------------------------------------------------- PAY NOW

    def test_pay_now_returns_the_path_to_the_same_obligation(self):
        so, pr = self._obligation()

        response = _pay_now(fx.CUSTOMER, pr.name)["data"]

        self.assertEqual(response["payment_request"], pr.name)
        self.assertEqual(response["payment_url"], f"/payment/{response['token']}")
        self.assertEqual(response["remaining_amount"], pr.grand_total)

    def test_pay_now_creates_no_second_payment_request_or_order(self):
        """THE rule: returning later reuses the obligation, never clones it."""

        so, pr = self._obligation()
        requests = frappe.db.count("Payment Request")
        orders = frappe.db.count("Sales Order")

        _pay_now(fx.CUSTOMER, pr.name)
        _pay_now(fx.CUSTOMER, pr.name)

        self.assertEqual(frappe.db.count("Payment Request"), requests)
        self.assertEqual(frappe.db.count("Sales Order"), orders)

    def test_pay_now_rotates_an_expired_credential_on_the_same_obligation(self):
        so, pr = self._obligation()
        from yob_storefront.services.payment_request_service import issue_public_credential
        stale = issue_public_credential(pr)["token"]
        frappe.db.set_value("Payment Request", pr.name,
                            "custom_checkout_expiry", "2020-01-01 00:00:00")

        response = _pay_now(fx.CUSTOMER, pr.name)["data"]

        self.assertNotEqual(response["token"], stale)
        self.assertEqual(response["payment_request"], pr.name,
                         "rotation must not move the obligation")

    def test_pay_now_refuses_a_fully_collected_obligation(self):
        so, pr = self._obligation()
        cs.record_manual_collection(pr, amount=pr.grand_total)

        response = _pay_now(fx.CUSTOMER, pr.name)

        self.assertEqual(_code(response), "payment_already_processed")

    def test_pay_now_needs_a_payment_request(self):
        self.assertEqual(_code(_pay_now(fx.CUSTOMER, None)), "validation_failed")


if __name__ == "__main__":
    unittest.main()
