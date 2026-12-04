import frappe
from yob_core.api.boundary import yob_api
from yob_auth.security.decorators import require_application
from frappe.utils import get_datetime, now_datetime

from yob_storefront.api.response import (
    HTTP_CONFLICT,
    HTTP_NOT_FOUND,
    HTTP_UNPROCESSABLE,
    ORDER_NOT_FOUND,
    PAYMENT_ALREADY_PROCESSED,
    VALIDATION_FAILED,
    error_response,
    success_response,
)
from yob_storefront.services.collection_service import (
    collection_summary,
    is_collectible,
)
from yob_storefront.services.order_service import order_address_display
from yob_storefront.services.payment_request_service import rotate_credential
from yob_storefront.utils.context import STOREFRONT_APP, get_storefront_customer

# ---------------- ORDER LIST ----------------

@frappe.whitelist(methods=["GET"])
@yob_api
@require_application(STOREFRONT_APP, profile_doctype="Customer")
def get_orders(auth_context=None):
    customer = get_storefront_customer(auth_context).name

    orders = frappe.get_all(
        "Sales Order",
        filters={"customer": customer},
        fields=[
            "name",
            "status",
            "grand_total",
            # The order's OWN stored currency. Previously absent, which forced
            # the client to infer it from environment configuration -- wrong for
            # any order not placed in the store's current default.
            "currency",
            "transaction_date",
            "delivery_date"
        ],
        order_by="creation desc"
    )
    
    return success_response(
        data=orders,
        notice="Orders fetched successfully",
        meta={"count": len(orders)},
    )


@frappe.whitelist(methods=["GET"])
@yob_api
@require_application(STOREFRONT_APP, profile_doctype="Customer")
def get_order_details(order_id=None, auth_context=None):

    if not order_id:
        return error_response(
            VALIDATION_FAILED,
            "Order ID is required.",
            field="order_id",
            status_code=HTTP_UNPROCESSABLE,
        )

    customer = get_storefront_customer(auth_context).name

    if not frappe.db.exists(
        "Sales Order",
        {
            "name": order_id,
            "customer": customer
        }
    ):
        # Not-owned and non-existent orders answer identically, so the response
        # cannot be used to probe for other customers' orders.
        return error_response(
            ORDER_NOT_FOUND,
            "Order not found.",
            field="order_id",
            status_code=HTTP_NOT_FOUND,
        )

    order = frappe.get_doc("Sales Order", order_id)

    # ---------------------------------------------------------
    # Calculate Discount
    # ---------------------------------------------------------
    total_item_discount = sum(
        (item.price_list_rate - item.rate) * item.qty
        for item in order.items
    )

    original_total = order.total + total_item_discount

    # ---------------------------------------------------------
    # Payment Details
    # ---------------------------------------------------------
    payment_logs = frappe.get_all(
        "Razorpay Payment Log",
        filters={
            "reference_doctype": "Sales Order",
            "reference_name": order.name
        },
        fields=[
            "name",
            "payment_status",
            "payment_method",
            "payment_amount",
            "currency",
            "razorpay_order_id",
            "razorpay_payment_id",
            "email",
            "contact",
            "creation"
        ],
        order_by="creation desc"
    )

    data = {
        "name": order.name,
        "customer": order.customer,
        "status": order.status,

        "transaction_date": order.transaction_date,
        "delivery_date": order.delivery_date,

        "currency": order.currency,

        "original_total": original_total,
        "discount": total_item_discount,
        "subtotal": order.total,
        "net_total": order.net_total,
        "tax": order.total_taxes_and_charges,
        "grand_total": order.grand_total,
        "rounded_total": order.rounded_total,

        "contact_person": order.contact_person,
        "contact_email": order.contact_email,
        "contact_mobile": order.contact_mobile,

        # IDENTIFIERS -- the linked Address masters, for "use this again" style
        # actions. They point at CURRENT masters and may have been edited or
        # deleted since; never render them as the order's address.
        "billing_address_name": order.customer_address,
        "shipping_address_name": order.shipping_address_name,

        # HISTORICAL DISPLAY -- plain text, from the order's own immutable
        # snapshot. This is what the order was placed against and what an
        # invoice must show. Always `str | None`; never an object, in either the
        # normal or the legacy-fallback case.
        #
        # NOTE the ERPNext field naming: `address_display` is billing, and
        # `shipping_address` holds the shipping DISPLAY while
        # `shipping_address_name` holds the shipping LINK.
        "billing_address_display": order_address_display(
            order.address_display, order.customer_address),
        "shipping_address_display": order_address_display(
            order.shipping_address, order.shipping_address_name),

        "payment_terms_template": order.payment_terms_template,
        "tc_name": order.tc_name,
        "terms": order.terms,

        "items": [
                {
                    "item_code": item.item_code,
                    "item_name": item.item_name,
                    "description": item.description,
                    "image": item.image,
                    "qty": item.qty,
                    "uom": item.uom,
                    "price_list_rate": item.price_list_rate,
                    "rate": item.rate,
                    "discount_percentage": item.discount_percentage,
                    "discount_amount": (item.price_list_rate - item.rate) * item.qty,
                    "amount": item.amount,
                    "net_amount": item.net_amount,
                }
                for item in order.items
            ],
        "taxes": order.taxes,  

        "payment_logs": payment_logs
    }

    # The former `billing_address` / `shipping_address` objects, built by
    # reading the linked Address MASTER live, are deliberately gone. They made
    # every historical order re-render with today's address, so editing an
    # address silently rewrote the past. `*_address_display` above carries the
    # order-time snapshot instead. See services/order_service.py.

    return success_response(
        data=data,
        notice="Order fetched successfully"
    )

# ---------------- PENDING PAYMENTS ----------------

@frappe.whitelist(methods=["GET"])
@yob_api
@require_application(STOREFRONT_APP, profile_doctype="Customer")
def get_pending_payments(auth_context=None):
    """The buyer's own payment obligations that still owe money (Phase 34J).

    WHY THIS EXISTS. A buyer who reaches the payment page and closes it -- or
    who chooses Pay Later -- still has a real obligation, a real Draft Sales
    Order and a live payment link. Until now nothing in the storefront could
    find it again, so the only way back was the original URL. Returning to the
    cart was no help either: after commitment the Cart is `Ordered`, so Proceed
    answers `cart_not_found`.

    TENANT ISOLATION. The Customer comes from the trusted `auth_context` and is
    the ONLY filter that selects rows -- never a request parameter. A buyer
    therefore cannot list another Customer's obligations even by guessing a
    Payment Request name, because the name is not an input here at all.

    The token is deliberately NOT published. `get_payment_link` issues the path
    on demand, which keeps a live bearer credential out of a list response that
    a browser may cache or log.
    """

    customer = get_storefront_customer(auth_context).name

    rows = frappe.get_all(
        "Payment Request",
        filters={
            "party_type": "Customer",
            "party": customer,
            "docstatus": ["<", 2],
            # ERPNext's own cancellation value, which it writes with `db_set`
            # on discard without submitting, so `docstatus` alone would miss it.
            #
            # `Paid` left this filter in Phase 36A.1: it was a value YOB wrote
            # onto ERPNext's field during settlement, and a SQL filter cannot
            # see collected money anyway. Whether anything is still owed is
            # decided below by `is_collectible` -- the SAME gate `get_payment_link`
            # applies when the buyer presses Pay Now, so the list and the button
            # can no longer disagree.
            "status": ["!=", "Cancelled"],
        },
        fields=["name", "reference_doctype", "reference_name", "grand_total",
                "currency", "creation", "transaction_date", "custom_cart",
                "custom_committed_at", "custom_checkout_token",
                "custom_checkout_expiry", "custom_razorpay_order_id",
                "custom_razorpay_payment_id", "status", "docstatus"],
        order_by="creation desc",
        ignore_permissions=True,
    )

    pending = []

    for row in rows:
        # AUTHORITATIVE, and deliberately not `summary["payable_now"]`:
        # `collection_summary` zeroes that for an EXPIRED credential, and an
        # expired link is exactly what this list exists to let its owner rotate.
        # `is_collectible` ignores expiry and asks the three questions that
        # matter -- the obligation is not Paid or Cancelled, YOB still has money
        # to collect, and ERPNext's accounting ceiling still permits collecting
        # it.
        if not is_collectible(row):
            continue

        summary = collection_summary(row)

        pending.append({
            "payment_request": row.name,
            "reference_doctype": row.reference_doctype,
            "reference_name": row.reference_name,
            "date": row.transaction_date or row.creation,
            "currency": row.currency,
            "requested_amount": summary["requested_amount"],
            "collected_amount": summary["collected_amount"],
            "remaining_amount": summary["remaining_amount"],
            "collection_status": summary["collection_status"],
            # The SPA calls `get_payment_link` for the path; a list must not
            # carry bearer credentials.
            "payable": summary["is_payable"],
        })

    return success_response(
        data=pending,
        notice="Pending payments fetched successfully",
        meta={"count": len(pending)},
    )


@frappe.whitelist(methods=["POST"])
@yob_api
@require_application(STOREFRONT_APP, profile_doctype="Customer")
def get_payment_link(payment_request=None, auth_context=None):
    """Pay Now: the path to the buyer's EXISTING obligation (Phase 34J).

    Opens the same Payment Request. It never creates another Payment Request
    and never creates another Sales Order -- which is the whole point: a buyer
    returning later must land on the obligation they already have, not generate
    a second one.

    An expired credential is ROTATED on the obligation the caller already owns.
    That is the behaviour `issue_checkout_credential` already has for a live
    cart (expiry kills the credential, not the obligation); this makes it
    reachable for a committed one, where there is no Draft Cart left for
    Proceed to find.

    Ownership is re-derived from `auth_context` and compared against the stored
    party. A Payment Request belonging to another Customer answers exactly what
    a non-existent one answers.
    """

    customer = get_storefront_customer(auth_context).name

    if not payment_request:
        return error_response(
            VALIDATION_FAILED,
            "A payment request is required.",
            field="payment_request",
            status_code=HTTP_UNPROCESSABLE,
        )

    row = frappe.db.get_value(
        "Payment Request", payment_request,
        ["name", "party_type", "party", "docstatus", "status"], as_dict=True)

    # ONE answer for "does not exist" and "belongs to somebody else", so the
    # endpoint cannot be used to discover another customer's payment requests.
    if not row or row.party_type != "Customer" or row.party != customer:
        return error_response(
            ORDER_NOT_FOUND,
            "That payment request was not found.",
            status_code=HTTP_NOT_FOUND,
        )

    pr = frappe.get_doc("Payment Request", row.name)
    summary = collection_summary(pr)

    # `is_collectible`, not `is_payable`. The difference is credential expiry:
    # the caller here is the authenticated OWNER, so an expired link is rotated
    # below rather than treated as a closed obligation. A public token holder
    # gets the stricter `is_payable` test on the payment page.
    if not is_collectible(pr):
        return error_response(
            PAYMENT_ALREADY_PROCESSED,
            "There is nothing left to pay on this request.",
            status_code=HTTP_CONFLICT,
        )

    token = pr.custom_checkout_token

    if not token or (pr.custom_checkout_expiry
                     and get_datetime(pr.custom_checkout_expiry) < now_datetime()):
        token = rotate_credential(pr.name)

    return success_response(
        {
            "payment_request": pr.name,
            "token": token,
            "payment_url": f"/payment/{token}",
            "remaining_amount": summary["remaining_amount"],
            "currency": pr.currency,
        },
        notice="Payment link ready",
    )
