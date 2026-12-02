import frappe
import razorpay
from frappe.utils import cint, flt, now_datetime

from yob_storefront.api.response import (
    HTTP_CONFLICT,
    HTTP_INTERNAL_SERVER_ERROR,
    HTTP_UNPROCESSABLE,
    PAYMENT_ALREADY_PROCESSED,
    PAYMENT_AMOUNT_MISMATCH,
    PAYMENT_CURRENCY_MISMATCH,
    PAYMENT_NOT_CAPTURED,
    PAYMENT_REFERENCE_INVALID,
    PAYMENT_SIGNATURE_INVALID,
    PAYMENT_VERIFICATION_FAILED,
    error_response,
    is_error,
    success_response,
)
from yob_storefront.integrations.razorpay import client as razorpay_client
from yob_storefront.services.collection_service import (
    TOLERANCE,
    payable_now,
    record_provider_collection,
    remaining_amount,
)
from yob_storefront.services.payment_request_service import (
    validate_reference_source,
)

# Provider credentials and SDK calls live in integrations/razorpay/client.py.
# The previous get_razorpay_settings() helper cached the DECRYPTED api_secret in
# Redis, which this deployment runs without authentication; it was removed
# rather than moved. `razorpay` stays imported only for the SDK exception type
# translated below.

# =========================================================
# SAVE PAYMENT LOG
# =========================================================

def save_razorpay_payment_log(
    pr,
    payment,
    razorpay_order_id,
    razorpay_payment_id,
    razorpay_signature,
    status="Received"
):

    log = frappe.new_doc("Razorpay Payment Log")

    # Razorpay
    log.razorpay_order_id = razorpay_order_id
    log.razorpay_payment_id = razorpay_payment_id
    log.razorpay_signature = razorpay_signature

    # Payment
    log.payment_status = payment.get("status")
    log.payment_method = payment.get("method")
    log.payment_amount = payment.get("amount", 0) / 100
    log.currency = payment.get("currency")
    log.gateway_response = frappe.as_json(payment)

    # Payment Request
    log.payment_request = pr.name
    log.customer = pr.party
    log.reference_doctype = pr.reference_doctype
    log.reference_name = pr.reference_name

    # Customer Details (optional)
    if pr.party_type == "Customer":
        customer = frappe.get_doc("Customer", pr.party)

        log.email = customer.email_id or ""
        log.contact = customer.mobile_no or ""

    # Log Status
    log.status = status

    log.insert(ignore_permissions=True)

    return log


# =========================================================
# VERIFY SIGNATURE
# =========================================================

def verify_razorpay_signature(
    razorpay_order_id,
    razorpay_payment_id,
    razorpay_signature
):
    try:
        razorpay_client.verify_payment_signature(
            razorpay_order_id, razorpay_payment_id, razorpay_signature
        )

        return success_response(
            notice="Payment signature verified successfully."
        )

    except razorpay.errors.SignatureVerificationError:

        return error_response(
            PAYMENT_SIGNATURE_INVALID,
            "Invalid payment signature.",
            status_code=HTTP_UNPROCESSABLE,
        )

    except Exception:

        frappe.log_error(
            frappe.get_traceback(),
            "Razorpay Signature Verification Error"
        )

        return error_response(
            PAYMENT_VERIFICATION_FAILED,
            "Unable to verify payment signature.",
            status_code=HTTP_INTERNAL_SERVER_ERROR,
        )


# =========================================================
# Fetch Razorpay order details. using Razorpay Order ID
# =========================================================
def get_razorpay_order(order_id):
    """
    Fetch Razorpay order details.

    Args:
        order_id (str): Razorpay Order ID

    Returns:
        dict: Razorpay order response
    """

    return razorpay_client.fetch_order(order_id)
    
# =========================================================
# Fetch Razorpay payment details. using Razorpay Payment ID
# =========================================================
def get_razorpay_payment(payment_id):

    return razorpay_client.fetch_payment(payment_id)
    
# =========================================================
# GET PAYMENT REQUEST
# =========================================================

def get_payment_request_by_razorpay_order_id(razorpay_order_id):
    """Provider order id -> Payment Request, or a safe error envelope.

    Returns an envelope rather than throwing so an unknown provider order gives
    a stable machine-readable code instead of a raw exception message reaching
    the client through ``verify_payment``'s ValidationError handler.
    """

    if not razorpay_order_id:
        return error_response(
            PAYMENT_REFERENCE_INVALID,
            "This payment could not be matched to an order.",
            status_code=HTTP_UNPROCESSABLE,
        )

    pr_name = frappe.db.get_value(
        "Payment Request",
        {"custom_razorpay_order_id": razorpay_order_id},
        "name"
    )

    if not pr_name:
        return error_response(
            PAYMENT_REFERENCE_INVALID,
            "This payment could not be matched to an order.",
            status_code=HTTP_UNPROCESSABLE,
        )

    return frappe.get_doc("Payment Request", pr_name)


# # =========================================================
# # CREATE SALES ORDER FROM CART
# # =========================================================

# def create_sales_order_from_cart_v1(cart):

#     so = frappe.new_doc("Sales Order")

#     so.customer = cart.customer
#     so.company = cart.company
#     so.currency = cart.currency
#     so.selling_price_list = cart.price_list
#     so.delivery_date = today()

#     # coupon support
#     if getattr(cart, "coupon_code", None):
#         so.coupon_code = cart.coupon_code

#     # addresses
#     so.customer_address = cart.billing_address
#     so.shipping_address_name = cart.shipping_address

#     # taxes
#     if getattr(cart, "taxes_and_charges", None):
#         so.taxes_and_charges = cart.taxes_and_charges

#     for row in cart.items:
#         so.append("items", {
#             "item_code": row.item_code,
#             "qty": row.quantity,
#             "uom": row.uom,
#             "rate": row.rate,
#             "delivery_date": today()
#         })

#     # allow ERPNext pricing engine
#     so.set_missing_values()
#     so.calculate_taxes_and_totals()

#     so.insert(ignore_permissions=True)
#     # so.submit()

#     return so


# =========================================================
# PROCESS SUCCESS PAYMENT
# =========================================================


def process_success_payment(
    razorpay_order_id,
    razorpay_payment_id,
    razorpay_signature
):
    """Settle a verified Razorpay payment against the ALREADY-COMMITTED order.

    By settlement time the Sales Order must already exist: ``process_payment``
    committed it before the provider was ever contacted. This function
    therefore never creates one, and never returns to a Cart for financial
    truth -- the authoritative chain is

        provider order id -> Payment Request -> exact Sales Order

    Settlement effects are the ones this repository already intended, and no
    others. Inspection of the pre-2B code found NO Payment Entry creation and NO
    Sales Order submission anywhere in the app (``submit_sales_order`` exists in
    order_service but has zero callers, and ``so.submit()`` is commented out).
    Adding payment accounting here would be inventing behaviour, not preserving
    it, so it is deliberately not added and is reported as a gap instead.

    What settlement does: record the Razorpay Payment Log, stamp the provider
    fields and mode of payment on the Payment Request, and leave the checkout
    credential alive so the paid link can serve a receipt.

    It does NOT write ERPNext's native `status` (Phase 36A.1). What the
    obligation has collected is `YOB Payment Record` evidence, calculated by
    `collection_service.derived_status`; the native field stays ERPNext's own.
    """

    log = None

    # -------------------------------------------------
    # Verify Razorpay Signature -- never trust the caller's claim of success
    # -------------------------------------------------
    result = verify_razorpay_signature(
        razorpay_order_id,
        razorpay_payment_id,
        razorpay_signature
    )

    if is_error(result):
        return result

    # -------------------------------------------------
    # Provider order -> Payment Request
    # -------------------------------------------------
    pr = get_payment_request_by_razorpay_order_id(razorpay_order_id)

    if is_error(pr):
        return pr

    # -------------------------------------------------
    # Idempotency, BEFORE any state change
    # -------------------------------------------------
    # Pre-2B this guard read `pr.status == "Paid"` -- but nothing in the app
    # ever set that status, so it never fired and a repeated verification
    # created a SECOND Sales Order. Phase 2B made the guard real by WRITING that
    # status here; Phase 36A.1 makes it real without writing anything ERPNext
    # owns. The provider payment id distinguishes a replay of the same payment
    # from a different payment, and the authoritative collection calculation
    # answers whether anything is left to collect at all. See
    # `_already_settled`.
    settled = _already_settled(pr, razorpay_payment_id)

    if settled is not None:
        return settled

    # -------------------------------------------------
    # The exact reference this obligation was issued against
    # -------------------------------------------------
    # The generic dispatcher, not the Sales-Order-only validator.
    #
    # THE DEFECT THIS FIXES. Settlement validated the reference as a Sales Order
    # unconditionally, so a Sales-Invoice-origin payment was refused at its first
    # check (`reference_doctype != "Sales Order"`) -- AFTER the provider had
    # captured the money. The customer paid, YOB recorded nothing, the
    # obligation stayed Unpaid with a live token, and a retry answered "payment
    # has already been completed" because the driver found the captured payment.
    # The cart flow never saw it: its reference is always a Sales Order.
    #
    # `validate_reference_source` routes a Sales Invoice to
    # `validate_sales_invoice_source` and everything else to the Sales Order
    # validator, so the identity rules are the SAME ones the public page already
    # applies -- there is no second copy of the logic.
    so = validate_reference_source(pr)

    if is_error(so):
        return so

    # -------------------------------------------------
    # Provider truth
    # -------------------------------------------------
    order = get_razorpay_order(razorpay_order_id)
    payment = get_razorpay_payment(razorpay_payment_id)

    if order.get("status") != "paid":
        return error_response(
            PAYMENT_NOT_CAPTURED,
            "The payment has not been completed.",
            status_code=HTTP_UNPROCESSABLE,
        )

    if payment.get("status") != "captured":
        return error_response(
            PAYMENT_NOT_CAPTURED,
            "The payment has not been captured.",
            status_code=HTTP_UNPROCESSABLE,
        )

    # The payment must belong to the order we resolved the obligation from.
    if payment.get("order_id") and payment.get("order_id") != razorpay_order_id:
        return error_response(
            PAYMENT_REFERENCE_INVALID,
            "This payment does not belong to this order.",
            status_code=HTTP_CONFLICT,
        )

    if payment.get("currency") != pr.currency:
        return error_response(
            PAYMENT_CURRENCY_MISMATCH,
            "The payment currency does not match the payment request.",
            status_code=HTTP_CONFLICT,
        )

    # THE AMOUNT WE ASKED FOR, not simply `grand_total`.
    #
    # Until Phase 34 those were the same number, because a storefront attempt
    # always asks for the whole obligation. A BACKEND obligation may have part
    # of its amount collected already -- manually, or capped by the reference
    # document's own remaining payable amount -- so the provider order is
    # created for `payable_now` and `custom_provider_amount_minor` records it.
    #
    # A legacy row has no such field and falls back to the old rule, so every
    # pre-34 obligation is verified exactly as before.
    requested_minor = int(round(float(pr.grand_total) * 100))
    expected_amount = cint(pr.get("custom_provider_amount_minor")) or requested_minor

    # Sanity, not policy: the field is server-written and read-only, so a value
    # outside the obligation means the row is corrupt. Fail closed.
    if expected_amount <= 0 or expected_amount > requested_minor:
        frappe.log_error(
            f"{pr.name} provider amount {expected_amount} is outside its "
            f"obligation of {requested_minor}",
            "YOB Payment Amount Integrity",
        )
        return error_response(
            PAYMENT_AMOUNT_MISMATCH,
            "This payment cannot be verified right now.",
            status_code=HTTP_CONFLICT,
        )

    if payment.get("amount") != expected_amount:
        return error_response(
            PAYMENT_AMOUNT_MISMATCH,
            "The paid amount does not match the payment request.",
            status_code=HTTP_CONFLICT,
        )

    if order.get("amount") != expected_amount:
        return error_response(
            PAYMENT_AMOUNT_MISMATCH,
            "The order amount does not match the payment request.",
            status_code=HTTP_CONFLICT,
        )

    # -------------------------------------------------
    # Settlement
    # -------------------------------------------------
    log = save_razorpay_payment_log(
        pr=pr,
        payment=payment,
        razorpay_order_id=razorpay_order_id,
        razorpay_payment_id=razorpay_payment_id,
        razorpay_signature=razorpay_signature,
        status="Received"
    )

    # ONE collection record. It is the evidence the collection status is
    # DERIVED from, rather than a status being asserted anywhere.
    #
    # Idempotent on the provider payment id, with a UNIQUE index behind it, so a
    # retried callback, a duplicate webhook or a browser refresh can never
    # produce a second record. It creates NO accounting document: no Payment
    # Entry, no Journal Entry, no Sales Invoice, no GL effect.
    record_provider_collection(
        pr,
        amount=flt(payment["amount"]) / 100,
        paid_on=now_datetime(),
        method=payment.get("method"),
        provider_order_id=razorpay_order_id,
        provider_payment_id=razorpay_payment_id,
        provider_log=log.name,
    )

    # Narrow field updates, never pr.save(): a whole-document save on an issued
    # Payment Request rewrites grand_total and currency from whatever the
    # in-memory document holds. This was the last such save in the payment path.
    values = {
        "transaction_date": frappe.utils.today(),
        "mode_of_payment": "Razorpay",
        "custom_razorpay_payment_id": razorpay_payment_id,
        "custom_razorpay_signature": razorpay_signature,
        "custom_razorpay_status": payment["status"],
        "custom_razorpay_response": frappe.as_json(payment),
    }

    # NO NATIVE `status` WRITE (Phase 36A.1). Settlement used to map the derived
    # collection status onto ERPNext's own field here. That made YOB a writer of
    # a field ERPNext owns, and it made the replay guard below circular -- it
    # trusted a value this very function had asserted. ERPNext's native status
    # now follows only ERPNext's own lifecycle (submission, Payment Entry
    # references, cancellation, discard); YOB's collection state lives in
    # `YOB Payment Record` rows, is calculated by
    # `collection_service.derived_status`, and is projected for Desk filtering
    # by the Phase 36A hooks in `payments/collection_status_hooks.py`.
    #
    # Manual collection and manual reversal never wrote it either, so both
    # collection paths now follow one status policy.

    # THE CREDENTIAL SURVIVES (Phase 34). It used to be destroyed here, which
    # made the paid link answer `checkout_token_invalid` -- an error page where a
    # receipt belongs, and nothing left for a partially collected obligation to
    # be paid against. Replay protection moved to where it belongs: the payment
    # path refuses a closed or fully collected obligation, while the status page
    # may still render it. See `resolve_checkout_token(allow_closed=...)`.
    frappe.db.set_value("Payment Request", pr.name, values)
    frappe.clear_document_cache("Payment Request", pr.name)

    log.status = "Completed"
    # The OBLIGATION's reference, not a hardcoded "Sales Order".
    #
    # The second half of the same defect. `save_razorpay_payment_log` already
    # sets this pair from the Payment Request at insert; these two lines then
    # overwrote the doctype with a constant, so an invoice-origin settlement
    # wrote `reference_doctype = "Sales Order"` with an invoice NAME and the
    # Dynamic Link refused it -- "Could not find Reference Name: SINV-..." --
    # again after the provider had captured the money. The log's own Select
    # already allows Sales Invoice.
    log.reference_doctype = pr.reference_doctype
    log.reference_name = pr.reference_name
    log.save(ignore_permissions=True)

    return success_response(
        {
            # CANONICAL since Phase 34 -- see `api/payment._client_response`.
            "reference_doctype": pr.reference_doctype,
            "reference_name": pr.reference_name,
            # DEPRECATED compatibility alias, same value.
            "sales_order": so.name,
            "payment_request": pr.name,
            "payment_id": razorpay_payment_id
        },
        notice="Payment verified and order created successfully."
    )


def _already_settled(pr, razorpay_payment_id):
    """Converge on the settled result, or refuse a second payment. Else None.

    AUTHORITATIVE EVIDENCE ONLY (Phase 36A.1)
    -----------------------------------------
    This guard used to open with ``pr.status != "Paid"`` -- ERPNext's native
    field, which settlement itself had written a few lines earlier. The check
    was therefore circular: it trusted an assertion YOB had made rather than
    evidence YOB could prove, and it would have gone silently inert the moment
    that writer was removed. Both questions are now answered from the
    authoritative sources:

    * ``custom_razorpay_payment_id`` is the IDENTITY of the one online
      settlement this obligation has already taken -- server-written, read-only
      and unique to a provider payment;
    * ``remaining_amount`` and ``payable_now`` are the authoritative collection
      and accounting-ceiling calculations, the same pair that gates dispatch in
      ``api.payment.process_payment``.

    Three cases, which must not be conflated:

    1. the SAME provider payment is being verified again -- a callback retry, a
       browser refresh, a duplicate webhook. Return the settled result
       unchanged. Checked FIRST, so a replay converges whatever else has moved
       since;
    2. a DIFFERENT payment arrives against an obligation that has already taken
       one online settlement -- refuse. One successful Razorpay settlement per
       Payment Request remains the rule; online installments are not supported
       in this phase;
    3. a payment arrives against an obligation with nothing left to collect --
       refuse, because paying twice must never be silently absorbed. This case
       now covers two situations the native status could not describe
       reliably: an obligation filled by a MANUAL collection since the provider
       order was created, and one whose reference was settled in accounting
       (the `payable_now` ceiling, which is what made ERPNext write `Paid` in
       the first place). Previously the first of those reached
       `record_provider_collection` and died inside the headroom validation as
       an unexpected fault; it is now a clean refusal.

    What this function never does is decide that money MAY be taken. It only
    refuses or converges, and the stored Desk projection of the collection
    status is not consulted anywhere in it -- nor anywhere else in this module.
    `test_collection_status_projection` enforces that with a source scan, which
    is why the field is not named here.
    """

    stored_payment_id = pr.get("custom_razorpay_payment_id")

    # 1 -- replay of the same provider payment.
    if stored_payment_id and stored_payment_id == razorpay_payment_id:
        return success_response(
            {
                # The same canonical pair, so a REPLAYED settlement answers the
                # same shape as the first one. Without it the two differed, and
                # a client could not read the reference from a retry at all.
                "reference_doctype": pr.reference_doctype,
                "reference_name": pr.reference_name,
                # The legacy alias keeps its exact existing value, None for a
                # non-Sales-Order reference included: it is deprecated, and
                # widening it would change a published value rather than add one.
                "sales_order": pr.reference_name if pr.reference_doctype == "Sales Order" else None,
                "payment_request": pr.name,
                "payment_id": razorpay_payment_id,
            },
            notice="Payment already processed."
        )

    # 2 -- a different payment against an obligation already settled online.
    if stored_payment_id:
        return error_response(
            PAYMENT_ALREADY_PROCESSED,
            "This payment request has already been paid.",
            status_code=HTTP_CONFLICT,
        )

    # 3 -- nothing left to collect, by calculation rather than by label.
    if remaining_amount(pr) <= TOLERANCE or payable_now(pr) <= TOLERANCE:
        return error_response(
            PAYMENT_ALREADY_PROCESSED,
            "This payment request has already been paid.",
            status_code=HTTP_CONFLICT,
        )

    return None
