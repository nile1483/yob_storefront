# Copyright (c) 2026, YOB and Shayona
"""Display-safe payment summary for either payment source.

A Payment Request starts Cart-backed and becomes Sales-Order-backed at
commitment. Code that assumes "a Payment Request always references a Cart" is
correct only until the first commitment, and then silently wrong -- which is
what this dispatcher exists to prevent.

    Payment Request -> Cart          (before commitment)
    Payment Request -> Sales Order   (after commitment)

Two rules this module encodes:

* The MONEY always comes from the immutable Payment Request, never from the
  source document. The source supplies what to show; the obligation supplies
  what is owed. Those are equal by validation, and reading the obligation is
  what keeps them equal.
* A committed Sales-Order-backed obligation is NEVER compared against a current
  or new Cart. Its Cart is finished. ``payment_source.snapshot_for`` and
  ``validate_payment_request_source_current`` deal only in Cart fingerprints,
  and a Sales Order must not be run through either.

Separate from ``payment_source.py`` on purpose: that module builds the
canonical FINGERPRINT input and deliberately excludes presentation fields, so
mixing a display DTO into it would contradict its own contract.

NOT wired into ``get_checkout_data`` in Phase 2A -- see the note on
``payment_summary``.
"""

import frappe
from frappe.utils import flt

from yob_storefront.api.response import (
    CART_NOT_FOUND,
    HTTP_NOT_FOUND,
    HTTP_UNPROCESSABLE,
    ORDER_NOT_FOUND,
    PAYMENT_REFERENCE_INVALID,
    error_response,
)

SUPPORTED_SOURCES = ("Cart", "Sales Order", "Sales Invoice")

#: What the public page is rendering. The discriminator the SPA switches on.
SOURCE_CART = "cart"
SOURCE_SALES_ORDER = "sales_order"
SOURCE_SALES_INVOICE = "sales_invoice"


def payment_summary(pr, cart=None) -> dict:
    """Display-safe view of what this Payment Request is asking to be paid.

    Returns a dict, or an error envelope when the source is unusable.

    Deliberately NOT wired into ``get_checkout_data`` yet. Today an
    SO-backed Payment Request answers ``payment_reference_invalid`` there, and
    Pay Later leaves its checkout token live after moving the reference. Making
    SO-backed sources renderable would therefore newly expose order data through
    a token that currently returns an error -- a public behaviour change that
    belongs with Phase 2B's coherent initiation/settlement rewrite, not as a
    side effect of adding a dispatcher.

    ``cart`` may be passed when the caller already holds the repriced Cart from
    ``validate_payment_request_source_current``, avoiding a second calculation.
    """

    # TWO QUESTIONS, NOT ONE.
    #
    # WHICH summary follows the attempt's PHASE, because since Phase 32C the
    # reference is a Sales Order from issuance and reading it would show every
    # buyer the post-commitment summary. WHETHER to answer at all still depends
    # on the reference being one this service understands -- dropping that check
    # would let a foreign reference fall through to the cart branch instead of
    # being refused.
    if pr.reference_doctype == "Sales Order":
        from yob_storefront.services.collection_service import is_cart_origin

        # A BACKEND Sales Order request has neither a Cart nor a commitment
        # stamp: the order is the merchant's own document and there was never a
        # cart phase. It renders the order summary directly. (Before Phase 34
        # this fell through to `payment_reference_invalid`, because the only
        # Sales-Order-backed obligations that existed came from a cart.)
        if not is_cart_origin(pr):
            return _sales_order_summary(pr, strict=True)

        if pr.custom_committed_at:
            return _sales_order_summary(pr)
        if pr.custom_cart:
            return _cart_summary(pr, cart)

    # A Cart reference can only be a row issued before Phase 32C.
    if pr.reference_doctype == "Sales Invoice":
        return _sales_invoice_summary(pr)

    if pr.reference_doctype == "Cart":
        return _cart_summary(pr, cart)

    return error_response(
        PAYMENT_REFERENCE_INVALID,
        "This checkout link is not valid.",
        status_code=HTTP_UNPROCESSABLE,
    )


def _cart_summary(pr, cart=None) -> dict:
    """Pre-commitment view, from the Cart the obligation was issued for."""

    if cart is None:
        # `custom_cart` since Phase 32C; `reference_name` only for a row issued
        # before it, when the Cart WAS the reference.
        cart_name = pr.custom_cart if pr.reference_doctype == "Sales Order" else pr.reference_name

        if not cart_name or not frappe.db.exists("Cart", cart_name):
            return error_response(
                CART_NOT_FOUND,
                "The cart for this checkout link no longer exists.",
                status_code=HTTP_NOT_FOUND,
            )
        cart = frappe.get_doc("Cart", cart_name)

    return {
        "source_doctype": "Cart",
        "source_name": cart.name,
        "customer": cart.customer,
        "company": cart.company,
        # From the obligation, not the Cart -- see module docstring.
        "amount": pr.grand_total,
        "currency": pr.currency,
        "items": [
            {
                "item_code": row.item_code,
                "item_name": row.item_name,
                "quantity": row.quantity,
                "uom": row.uom,
                "rate": row.rate,
                "amount": row.total_amount,
            }
            for row in cart.items
        ],
        "billing_address": cart.billing_address,
        "shipping_address": cart.shipping_address,
        "contact_person": cart.contact_person,
        "is_shippable": int(cart.is_shippable or 0),
    }


def _sales_order_summary(pr, strict=False) -> dict:
    """Sales Order view, from the authoritative Sales Order.

    The Sales Order recalculated its own totals at commitment and the three-way
    invariant was asserted then, so its lines are the right thing to display.
    The payable amount still comes from the Payment Request.

    TWO AUDIENCES, ONE BUILDER
    --------------------------
    ``strict=True`` is the Phase 34 projection for a BACKEND request: display
    names only, no internal docnames. It is a new public surface with no
    deployed client, so it starts clean.

    ``strict=False`` is the COMMITTED CART page the Angular storefront already
    consumes. It publishes `customer`, `billing_address`, `shipping_address`
    and `contact_person` as docnames, which is a pre-existing exposure rather
    than a new one -- the cart branch's `build_cart_response` publishes the
    whole Cart document, addresses and contact included. Removing them here
    would break the deployed SPA without closing that larger surface, so they
    are left exactly as they were and `customer_name` is ADDED beside them.
    Closing the cart-page exposure is a frontend-coordinated change, recorded in
    the Phase 34 report rather than smuggled in here.
    """

    if not pr.reference_name or not frappe.db.exists("Sales Order", pr.reference_name):
        return error_response(
            ORDER_NOT_FOUND,
            "The order for this payment no longer exists.",
            status_code=HTTP_NOT_FOUND,
        )

    so = frappe.get_doc("Sales Order", pr.reference_name)

    summary = {
        "source_doctype": "Sales Order",
        "source_name": so.name,
        "customer_name": so.customer_name or so.customer,
        "company": so.company,
        "transaction_date": so.transaction_date,
        "amount": pr.grand_total,
        "currency": pr.currency,
        "items": [
            {
                "item_code": row.item_code,
                "item_name": row.item_name,
                "quantity": row.qty,
                "uom": row.uom,
                "rate": row.rate,
                "amount": row.amount,
            }
            for row in so.items
        ],
        "net_total": so.net_total,
        "tax_total": flt(so.total_taxes_and_charges),
        "document_total": flt(so.rounded_total) or flt(so.grand_total),
        # Order status is display-safe and is what a payment page needs;
        # docstatus is included because Draft vs Submitted changes what the
        # buyer may still do.
        "order_status": so.status,
        "docstatus": so.docstatus,
    }

    if not strict:
        # The committed-cart page's existing keys. See the docstring.
        summary.update({
            "customer": so.customer,
            "billing_address": so.customer_address,
            "shipping_address": so.shipping_address_name,
            "contact_person": so.contact_person,
        })

    return summary


def _sales_invoice_summary(pr) -> dict:
    """Backend invoice view (Phase 34G).

    Strict projection, built field by field. Deliberately NOT
    `si.as_dict()`: an invoice carries income accounts, tax templates,
    `base_*` company-currency totals, the customer's docname and its whole
    accounting context, none of which a payment link holder needs.

    The CUSTOMER is published as a display NAME only. The invoice's own
    `outstanding_amount` is published because the payer is entitled to know what
    the document says -- but it is labelled as the invoice's accounting
    outstanding, and it is NOT what the link collects. What the link collects is
    the money block, which comes from YOB's own collection records.
    """

    if not pr.reference_name or not frappe.db.exists("Sales Invoice", pr.reference_name):
        return error_response(
            ORDER_NOT_FOUND,
            "The invoice for this payment no longer exists.",
            status_code=HTTP_NOT_FOUND,
        )

    si = frappe.get_doc("Sales Invoice", pr.reference_name)

    return {
        "source_doctype": "Sales Invoice",
        "source_name": si.name,
        "customer_name": si.customer_name or si.customer,
        "company": si.company,
        "posting_date": si.posting_date,
        "due_date": si.due_date,
        "amount": pr.grand_total,
        "currency": pr.currency,
        "items": [
            {
                "item_code": row.item_code,
                "item_name": row.item_name,
                "quantity": row.qty,
                "uom": row.uom,
                "rate": row.rate,
                "amount": row.amount,
            }
            for row in si.items
        ],
        "net_total": si.net_total,
        "tax_total": flt(si.total_taxes_and_charges),
        "document_total": flt(si.rounded_total) or flt(si.grand_total),
        # ACCOUNTING, clearly labelled and clearly separate from YOB collection.
        "invoice_accounting_outstanding": flt(si.outstanding_amount),
        "docstatus": si.docstatus,
    }


def source_kind(pr) -> str:
    """Which projection this obligation renders through.

    Provenance first, reference second. Since Phase 32C a storefront attempt
    also references a Sales Order, so branching on the reference alone would
    send every cart buyer down the backend path.
    """

    from yob_storefront.services.collection_service import is_cart_origin

    if is_cart_origin(pr):
        return SOURCE_CART

    if pr.reference_doctype == "Sales Invoice":
        return SOURCE_SALES_INVOICE

    return SOURCE_SALES_ORDER


def method_flags(pr) -> dict:
    """Which FAMILIES of payment method this obligation can support.

    Not an eligibility rule -- `payment_method_service` still owns those. These
    two flags say what the obligation itself can carry:

    * Pay Later (an internal method, recognised by having no gateway link) is
      offered only for a storefront cart. On a backend Sales Order or Sales
      Invoice the merchant already has the document; "pay later" would record
      nothing and change nothing.
    * A gateway method is withheld once a provider payment has settled against
      this obligation, because a Payment Request carries exactly ONE
      `custom_razorpay_order_id`. Collecting a remainder online would need a
      second provider order per request, which this architecture does not model.
    """

    from yob_storefront.services.collection_service import is_cart_origin

    return {
        "allow_internal": is_cart_origin(pr),
        "allow_gateway": not pr.get("custom_razorpay_payment_id"),
    }


def public_money_block(summary: dict) -> dict:
    """The money, in the four numbers a payer may be shown.

    Built from `collection_service.collection_summary`, so the page cannot
    disagree with the server about what is owed. `reference_payable_ceiling` is
    deliberately NOT published: it is an internal safety clamp derived from
    accounting state, and exposing it would invite a client to reason about it.
    """

    return {
        "currency": summary["currency"],
        "requested_amount": summary["requested_amount"],
        "collected_amount": summary["collected_amount"],
        "remaining_amount": summary["remaining_amount"],
        "payable_now": summary["payable_now"],
    }


def public_state_block(summary: dict) -> dict:
    """Status, and whether any payment action may be offered at all."""

    return {
        "collection_status": summary["collection_status"],
        "is_payable": summary["is_payable"],
    }


def public_receipt(pr) -> list:
    """Collection evidence a token holder may see. Never the raw provider data.

    The provider reference is TRUNCATED: enough for a payer to quote it to
    support, not enough to be used as a provider identifier elsewhere. The
    signature, the raw gateway response and the internal record name never
    appear.
    """

    from yob_storefront.services.collection_service import active_records, legacy_provider_collection

    rows = list(active_records(pr.name))

    legacy = legacy_provider_collection(pr)

    if legacy:
        rows.append(legacy)

    return [
        {
            "amount": flt(row["amount"]),
            "currency": row["currency"],
            "paid_on": row["paid_on"],
            "source": row["source"],
            "method": row.get("method"),
            "reference": _truncate_reference(row.get("reference")),
        }
        for row in rows
    ]


def _truncate_reference(reference) -> str | None:
    reference = (reference or "").strip()

    if not reference:
        return None

    if len(reference) <= 8:
        return reference

    return f"{reference[:4]}…{reference[-4:]}"
