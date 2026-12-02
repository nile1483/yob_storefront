# Copyright (c) 2026, YOB and Shayona
"""Two end-to-end rules Phase 34 left asserted only in pieces.

Both are REGRESSION tests for behaviour that already exists. Neither changes
production code, and neither relaxes an existing guarantee: each one walks the
real endpoints in the real order and pins the outcome the implementation
already produces.

Gap A -- Pay Later -> Awaiting Payment -> Pay Now, as one journey. The
individual steps were covered (Pay Later records nothing; the derived status is
Awaiting Payment; Pending Payments lists an obligation; Pay Now reuses it) but
nothing walked a buyer from Proceed through to paying later, which is the
sequence that actually happens in production.

Gap B -- ONE successful Razorpay collection per Payment Request. Phase 34
deliberately stopped short of multiple online installments, because a Payment
Request carries exactly one `custom_razorpay_order_id`. That limitation was
reported in prose; this pins it as behaviour, so a future author who tries to
collect a second online payment against one request gets a failing test rather
than a silent, untrackable payment.
"""

import unittest

import frappe

from yob_storefront.api import order as order_api
from yob_storefront.services import collection_service as cs
from yob_storefront.services.payment_request_service import issue_public_credential
from yob_storefront.tests import payment_fixtures as fx
from yob_storefront.tests.test_payment_cutover import CutoverCase
from yob_storefront.tests.test_payment_lifecycle import _error_code, _raw


def _auth_context(customer):
    """What `get_storefront_customer` actually reads from an AuthContext.

    The decorator itself is covered by `test_storefront_login` and
    `test_tenant_isolation`; what matters here is the journey, not the
    authentication of it.
    """

    return frappe._dict(profile_doctype="Customer", profile_name=customer)


def _invoice_obligation(case, qty=8, constrain=True):
    """A submitted Sales Invoice, its Payment Request and a public token.

    With `constrain=True` the invoice's payable amount is later HALVED. ERPNext
    refuses a Payment Request larger than the document's payable amount at
    creation time (`validate_payment_request_amount`), so the only way the two
    can diverge is for accounting to be posted ELSEWHERE after the link was
    issued. That is simulated by reducing the invoice's own outstanding, which
    is exactly what a Payment Entry booked in Desk would do -- and which YOB
    deliberately never does itself.

    Returns `(invoice, payment_request, token, requested, payable)`.
    """

    fx.set_public_base_url()

    si = fx.make_sales_invoice(qty=qty)
    pr = fx.make_backend_payment_request(si)
    token = issue_public_credential(pr)["token"]
    pr.reload()

    requested = pr.grand_total
    payable = requested

    if constrain:
        payable = round(requested / 2, 2)
        frappe.db.set_value("Sales Invoice", si.name,
                            "outstanding_amount", payable)
        frappe.clear_document_cache("Sales Invoice", si.name)

        case.assertEqual(cs.payable_now(pr), payable,
                         "the fixture did not constrain payable_now")
        case.assertLess(payable, requested)

    return si, pr, token, requested, payable


class PayLaterThenPayNowCase(CutoverCase):
    """GAP A. Cart -> Proceed -> Pay Later -> Awaiting Payment -> Pay Now.

    One test, walked end to end, because the value is in the SEQUENCE: each
    step's input is the previous step's output, and the obligation must be the
    same object at every point.
    """

    def test_pay_later_leaves_one_payable_obligation_the_buyer_can_find_again(self):
        fx.set_public_base_url()

        orders_before = frappe.db.count("Sales Order")
        requests_before = frappe.db.count("Payment Request")
        accounting_before = fx.accounting_snapshot()

        # 1. Cart -> Proceed -> the obligation.
        cart, data = self.started(qty=12)
        payment_request = data["payment_request"]
        sales_order = frappe.db.get_value("Payment Request", payment_request,
                                          "reference_name")

        self.assertEqual(frappe.db.count("Sales Order"), orders_before + 1,
                         "Proceed should create exactly one attempt order")
        self.assertEqual(frappe.db.count("Payment Request"), requests_before + 1)

        # 2. The buyer chooses Pay Later.
        later = self.pay(data["token"], "Pay Later")

        self.assertNotIn("errors", later, f"Pay Later failed: {later}")
        self.assertEqual(later["data"]["payment_method"], "paylater")
        self.assertEqual(later["data"]["payment_request"], payment_request)
        self.assertEqual(later["data"]["payment_status"], "Unpaid")

        # 3. The Cart is committed, exactly as designed.
        cart.reload()
        self.assertEqual(cart.status, "Ordered")
        self.assertEqual(cart.sales_order, sales_order)

        # 4. The same obligation is still unpaid -- no collection, no provider.
        pr = frappe.get_doc("Payment Request", payment_request)
        self.assertEqual(cs.collected_amount(pr), 0)
        self.assertEqual(cs.remaining_amount(pr), pr.grand_total)
        self.assertEqual(frappe.db.count("YOB Payment Record",
                                         {"payment_request": pr.name}), 0)
        self.assertFalse(pr.get("custom_razorpay_order_id"))

        # 5. The derived status is exactly Awaiting Payment.
        self.assertEqual(cs.derived_status(pr), cs.AWAITING_PAYMENT)

        summary = cs.collection_summary(pr)
        self.assertEqual(summary["collection_status"], cs.AWAITING_PAYMENT)
        self.assertTrue(summary["is_payable"])

        # 6. It appears in the buyer's own Pending Payments.
        pending = _raw(order_api.get_pending_payments)(
            auth_context=_auth_context(cart.customer))
        rows = {row["payment_request"]: row for row in pending["data"]}

        self.assertIn(pr.name, rows, "a Pay Later obligation is not discoverable")
        row = rows[pr.name]
        self.assertEqual(row["collection_status"], cs.AWAITING_PAYMENT)
        self.assertEqual(row["remaining_amount"], pr.grand_total)
        self.assertEqual(row["reference_name"], sales_order)
        self.assertTrue(row["payable"])

        # 7. Pay Now reopens the SAME obligation.
        pay_now = _raw(order_api.get_payment_link)(
            payment_request=pr.name, auth_context=_auth_context(cart.customer))

        self.assertNotIn("errors", pay_now, f"Pay Now failed: {pay_now}")
        self.assertEqual(pay_now["data"]["payment_request"], pr.name)
        self.assertEqual(pay_now["data"]["remaining_amount"], pr.grand_total)
        self.assertEqual(pay_now["data"]["payment_url"],
                         f"/payment/{pay_now['data']['token']}")

        # 8 + 9. Nothing was duplicated by paying later or by returning.
        self.assertEqual(frappe.db.count("Sales Order"), orders_before + 1,
                         "a second Sales Order appeared")
        self.assertEqual(frappe.db.count("Payment Request"), requests_before + 1,
                         "a second Payment Request appeared")

        # 10. And it is still payable -- through the link the buyer just got.
        page = self.checkout(pay_now["data"]["token"])

        self.assertNotIn("errors", page, f"the reopened link does not render: {page}")
        self.assertEqual(page["data"]["payment_request"], pr.name)
        self.assertTrue(page["data"]["state"]["is_payable"])
        self.assertEqual(page["data"]["money"]["payable_now"], pr.grand_total)
        self.assertTrue(page["data"]["payment_methods"],
                        "no payment method is offered on a payable obligation")

        # Choosing to pay later is not an accounting event.
        self.assertEqual(fx.accounting_snapshot(), accounting_before,
                         "Pay Later created accounting documents")
        self.assertEqual(
            frappe.db.get_value("Sales Order", sales_order, "docstatus"), 0,
            "Pay Later submitted the Sales Order")

    def test_pay_now_rotates_rather_than_reissues_after_the_link_expires(self):
        """The Pay Later case that has no cart to go back to.

        Once the Cart is `Ordered`, Proceed answers `cart_not_found` -- so if
        the credential expires, rotation on the SAME obligation is the only way
        back. Asserted here because this is the sequence in which it matters.
        """

        cart, data = self.started(qty=12)
        self.pay(data["token"], "Pay Later")

        payment_request = data["payment_request"]
        frappe.db.set_value("Payment Request", payment_request,
                            "custom_checkout_expiry", "2020-01-01 00:00:00")
        frappe.clear_document_cache("Payment Request", payment_request)

        orders_before = frappe.db.count("Sales Order")
        requests_before = frappe.db.count("Payment Request")

        # The expired link is refused, as it must be.
        self.assertEqual(_error_code(self.checkout(data["token"])),
                         "checkout_token_expired")

        pay_now = _raw(order_api.get_payment_link)(
            payment_request=payment_request,
            auth_context=_auth_context(cart.customer))

        self.assertNotIn("errors", pay_now)
        self.assertNotEqual(pay_now["data"]["token"], data["token"])
        self.assertEqual(pay_now["data"]["payment_request"], payment_request)
        self.assertEqual(frappe.db.count("Sales Order"), orders_before)
        self.assertEqual(frappe.db.count("Payment Request"), requests_before)


class OneOnlineCollectionPerRequestCase(CutoverCase):
    """GAP B. One successful Razorpay collection per Payment Request.

    THE RULE THIS PINS
    ------------------
    A Payment Request carries exactly one `custom_razorpay_order_id`, so YOB can
    track exactly one provider order against it. A PARTIAL online collection is
    supported -- the provider is asked for `payable_now`, which the reference
    ceiling may have reduced -- but a SECOND online payment against the same
    request is not, and must stay refused.

    Multiple online installments would need a provider-attempt DocType, so that
    each attempt carries its own provider order and payment. Until that exists,
    the remainder is collected manually. This test is the tripwire: a future
    author who makes a second online payment possible will see it fail here.
    """

    def test_one_online_collection_then_the_remainder_is_manual_only(self):
        si, pr, token, requested, ceiling = _invoice_obligation(self)
        accounting_before = fx.accounting_snapshot()

        # The provider is asked for the CLAMPED amount, not the request total.
        initiation = self.pay(token, "Razorpay")
        self.assertNotIn("errors", initiation, f"initiation failed: {initiation}")
        order_id = initiation["data"]["order_id"]
        self.assertEqual(initiation["data"]["amount"], int(round(ceiling * 100)))

        payment_id = self.fake.pay(order_id)
        settlement = self.verify(order_id, payment_id)
        self.assertNotIn("errors", settlement, f"settlement failed: {settlement}")

        # 1. Exactly one collection record, for the provider payment.
        records = frappe.get_all(
            "YOB Payment Record", filters={"payment_request": pr.name},
            fields=["name", "amount", "source", "provider_payment_id", "status"])

        self.assertEqual(len(records), 1, f"expected one record, got {records}")
        self.assertEqual(records[0].source, "Razorpay")
        self.assertEqual(records[0].provider_payment_id, payment_id)
        self.assertEqual(records[0].amount, ceiling)

        # 2 + 3. Partially paid, with a positive remainder.
        pr.reload()
        self.assertEqual(cs.derived_status(pr), cs.PARTIALLY_PAID)
        self.assertEqual(cs.collected_amount(pr), ceiling)
        self.assertEqual(cs.remaining_amount(pr), requested - ceiling)
        self.assertGreater(cs.remaining_amount(pr), 0)
        # Phase 36A.1: the partial collection is recorded in YOB's own terms and
        # in the Desk projection. ERPNext's native field is NOT written -- the
        # three assertions above are the payment-safety ones and they stand.
        self.assertNotEqual(
            pr.status, "Partially Paid",
            "settlement wrote ERPNext's native status, which YOB does not own")
        self.assertEqual(pr.get(cs.COLLECTION_STATUS_FIELD), cs.PARTIALLY_PAID)

        # 4. The gateway is no longer offered for this obligation.
        page = self.checkout(token)
        self.assertNotIn("errors", page, f"the page stopped rendering: {page}")
        codes = {m["method_code"] for m in page["data"]["payment_methods"]}

        self.assertNotIn("razorpay", codes,
                         "a second online payment was offered against a request "
                         "that already holds a provider payment")

        # 5. And it cannot be initiated even if the client asks anyway.
        second = self.pay(token, "Razorpay")

        self.assertIn("errors", second,
                      "a second online payment was accepted for one Payment Request")
        self.assertEqual(
            frappe.db.count("YOB Payment Record", {"payment_request": pr.name}), 1,
            "a second online attempt produced another collection record")

        # 6. The remainder is collectible manually.
        remainder = cs.remaining_amount(pr)
        cs.record_manual_collection(pr, amount=remainder, method="Bank Transfer",
                                    reference="UTR-REMAINDER")

        # 7. Which completes the obligation.
        pr.reload()
        self.assertEqual(cs.derived_status(pr), cs.PAID)
        self.assertEqual(cs.remaining_amount(pr), 0)
        self.assertEqual(
            frappe.db.count("YOB Payment Record", {"payment_request": pr.name}), 2)

        # 8. None of it posted accounting, and the invoice's own outstanding is
        # untouched by YOB -- the whole point of keeping the two separate.
        self.assertEqual(fx.accounting_snapshot(), accounting_before,
                         "the collection flow created accounting documents")
        self.assertEqual(
            frappe.db.get_value("Sales Invoice", si.name, "outstanding_amount"),
            ceiling,
            "YOB moved the invoice's accounting outstanding")
        self.assertEqual(
            frappe.db.get_value("Sales Invoice", si.name, "docstatus"), 1)
        self.assertFalse(frappe.db.exists("Payment Entry Reference",
                                          {"payment_request": pr.name}))

    def test_one_provider_order_is_the_architectural_limit(self):
        """WHY only one: the field that records it is single-valued.

        A guard on the model rather than on the flow, so the limitation is
        visible to whoever next tries to lift it.
        """

        si, pr, token, requested, ceiling = _invoice_obligation(self)

        initiation = self.pay(token, "Razorpay")
        order_id = initiation["data"]["order_id"]
        payment_id = self.fake.pay(order_id)
        self.verify(order_id, payment_id)

        pr.reload()

        # One order id, one payment id. There is nowhere to put a second.
        self.assertEqual(pr.custom_razorpay_order_id, order_id)
        self.assertEqual(pr.custom_razorpay_payment_id, payment_id)

        meta = frappe.get_meta("Payment Request")
        for fieldname in ("custom_razorpay_order_id", "custom_razorpay_payment_id"):
            with self.subTest(field=fieldname):
                field = meta.get_field(fieldname)
                self.assertIsNotNone(field)
                self.assertEqual(
                    field.fieldtype, "Data",
                    "a single Data field cannot hold several provider payments; "
                    "multiple online installments need a provider-attempt DocType")

        # The provider was contacted exactly once for this obligation.
        self.assertEqual(len(self.fake.orders), 1,
                         "more than one provider order exists for one request")


class ReferenceFieldsContractCase(CutoverCase):
    """`reference_doctype` / `reference_name` are canonical; `sales_order` is legacy.

    THE PROBLEM THESE FIELDS SOLVE
    ------------------------------
    The initiation and settlement responses have always carried the paid
    document under a field called `sales_order`. Once a Sales Invoice could be
    paid (Phase 34) that field started carrying an INVOICE name -- the right
    value under a semantically wrong name. A client switching on it would
    conclude every payment was against a Sales Order.

    So both responses now also carry the obligation's own
    `reference_doctype` + `reference_name`, which is what new client code must
    read. `sales_order` is kept, unchanged, because the deployed Angular
    storefront reads it; it is a deprecated alias, not a type discriminator.

    Additive only: no field was removed, renamed, or given a different value.
    """

    def _initiate(self, token):
        initiation = self.pay(token, "Razorpay")
        self.assertNotIn("errors", initiation, f"initiation failed: {initiation}")
        return initiation["data"]

    def _settle(self, token):
        data = self._initiate(token)
        order_id = data["order_id"]
        payment_id = self.fake.pay(order_id)
        settlement = self.verify(order_id, payment_id)
        self.assertNotIn("errors", settlement, f"settlement failed: {settlement}")
        return settlement["data"], order_id, payment_id

    def assertReference(self, data, doctype, name):
        self.assertEqual(data["reference_doctype"], doctype)
        self.assertEqual(data["reference_name"], name)
        # The legacy alias survives and carries the SAME document name.
        self.assertIn("sales_order", data,
                      "the compatibility alias was removed; the deployed SPA reads it")
        self.assertEqual(data["sales_order"], name)

    # --------------------------------------------------------- Sales Order

    def test_a_sales_order_initiation_carries_the_canonical_reference(self):
        cart, data = self.started(qty=12)
        sales_order = frappe.db.get_value("Payment Request",
                                          data["payment_request"], "reference_name")

        self.assertReference(self._initiate(data["token"]), "Sales Order", sales_order)

    def test_a_sales_order_settlement_carries_the_canonical_reference(self):
        cart, data = self.started(qty=12)
        sales_order = frappe.db.get_value("Payment Request",
                                          data["payment_request"], "reference_name")

        settled, order_id, payment_id = self._settle(data["token"])

        self.assertReference(settled, "Sales Order", sales_order)
        self.assertEqual(settled["payment_request"], data["payment_request"])
        self.assertEqual(settled["payment_id"], payment_id)

    # ------------------------------------------------------- Sales Invoice

    def test_a_sales_invoice_initiation_carries_the_canonical_reference(self):
        si, pr, token, requested, payable = _invoice_obligation(self, constrain=False)

        self.assertReference(self._initiate(token), "Sales Invoice", si.name)

    def test_a_sales_invoice_settlement_carries_the_canonical_reference(self):
        si, pr, token, requested, payable = _invoice_obligation(self, constrain=False)

        settled, order_id, payment_id = self._settle(token)

        self.assertReference(settled, "Sales Invoice", si.name)
        self.assertEqual(settled["payment_request"], pr.name)

    def test_an_invoice_response_never_claims_to_be_a_sales_order(self):
        """THE regression. A client switching on the type must not be misled."""

        si, pr, token, requested, payable = _invoice_obligation(self, constrain=False)

        initiation = self._initiate(token)
        self.assertNotEqual(initiation["reference_doctype"], "Sales Order")
        self.assertEqual(initiation["reference_doctype"], "Sales Invoice")

        order_id = initiation["order_id"]
        payment_id = self.fake.pay(order_id)
        settled = self.verify(order_id, payment_id)["data"]

        self.assertNotEqual(settled["reference_doctype"], "Sales Order")
        self.assertEqual(settled["reference_doctype"], "Sales Invoice")

        # And the legacy field is exactly what makes this necessary: it carries
        # an INVOICE name under a field named `sales_order`.
        self.assertEqual(settled["sales_order"], si.name)
        self.assertTrue(si.name.startswith("SINV"),
                        "fixture no longer produces a recognisable invoice name")

    # ------------------------------------------------------------- replay

    def test_a_replayed_settlement_carries_the_same_reference(self):
        """A retried callback must answer the same shape as the first one."""

        si, pr, token, requested, payable = _invoice_obligation(self, constrain=False)

        first, order_id, payment_id = self._settle(token)
        replay = self.verify(order_id, payment_id)

        self.assertNotIn("errors", replay, f"replay failed: {replay}")
        replayed = replay["data"]

        self.assertEqual(replayed["reference_doctype"], first["reference_doctype"])
        self.assertEqual(replayed["reference_name"], first["reference_name"])
        self.assertEqual(replayed["payment_request"], first["payment_request"])

        # The deprecated alias keeps its pre-existing per-branch value, which
        # for a non-Sales-Order reference is None. Deliberately NOT widened:
        # that would change a published value rather than add one.
        self.assertIsNone(replayed["sales_order"])

    def test_a_replayed_sales_order_settlement_keeps_its_legacy_alias(self):
        cart, data = self.started(qty=12)
        sales_order = frappe.db.get_value("Payment Request",
                                          data["payment_request"], "reference_name")

        first, order_id, payment_id = self._settle(data["token"])
        replayed = self.verify(order_id, payment_id)["data"]

        self.assertReference(replayed, "Sales Order", sales_order)


if __name__ == "__main__":
    unittest.main()
