# Copyright (c) 2026, YOB and Shayona
"""Install-time setup for yob_storefront."""

import frappe

from yob_storefront.permissions.storefront_role import ensure_role_and_permissions
from yob_storefront.utils.context import STOREFRONT_APP


def after_install():
    _ensure_storefront_application()
    ensure_role_and_permissions()
    ensure_custom_fields()
    ensure_payment_gateways()
    ensure_payment_processor_identity()


#: Dedicated identity for the internal Cart -> Sales Order commitment reached
#: from the PUBLIC /payment/<token> flow. Never a payer, never interactive.
PAYMENT_PROCESSOR_ROLE = "YOB Payment Processor"
PAYMENT_PROCESSOR_USER = "payment-processor@yob.internal"


def ensure_payment_processor_identity():
    """Create the internal payment-processor role and its disabled user.

    WHY THIS EXISTS. ``/payment/<token>`` is public: the payer is Frappe's
    ``Guest``. After the token has been resolved and every Payment Request,
    source, financial and eligibility check has passed, YOB still has to run
    ERPNext's Cart -> Sales Order work, and ERPNext performs nested permission
    checks against the CURRENT EXECUTION USER on documents YOB never touches --
    notably ``get_item_details``, which loads its own cached Item and calls
    ``item.check_permission()``. No document flag can reach that.

    Frappe 16.30.0 offers no request-local permission-bypass context: verified
    in ``frappe/permissions.py``, whose only user-level short-circuit is
    ``user == "Administrator"``. Controller ``has_permission`` hooks cannot help
    either -- ``permissions.py:495`` only honours a FALSY return, so a hook can
    deny but never grant.

    That leaves a dedicated execution identity. It is deliberately NOT
    Administrator and NOT ``YOB Storefront Buyer``.

    ``enabled = 0`` is intentional and verified on this version: a disabled user
    keeps its roles and permissions when entered through Frappe's
    execution-user switch,
    but cannot authenticate interactively and has no usable session. The
    identity is therefore reachable only from server code inside the trusted
    boundary.

    Permissions start at the MINIMUM actually demonstrated as necessary --
    Item read, the one gate proven to block a Guest payer. Customer, Address,
    Contact and Sales Order are deliberately NOT granted: the Sales Order's own
    ``flags.ignore_permissions`` already covers the party path. Anything more is
    added only when a test proves another nested document needs it.
    """

    from frappe.permissions import add_permission

    if not frappe.db.exists("Role", PAYMENT_PROCESSOR_ROLE):
        frappe.get_doc({
            "doctype": "Role",
            "role_name": PAYMENT_PROCESSOR_ROLE,
            # No Desk. This identity is never used by a human.
            "desk_access": 0,
            "is_custom": 1,
        }).insert(ignore_permissions=True)

    # Each entry was added ONLY after a test proved the commitment path needs
    # it -- never preemptively:
    #
    #   Item     get_item_details loads its own cached Item and calls
    #            item.check_permission(). Proven by the Guest endpoint test.
    #   Account  ERPNext tax/party resolution reads the tax Account
    #            ("User don't have permissions to select/read this account").
    #            Proven by the same test once the Item gate was cleared.
    #
    # Customer, Address, Contact and Sales Order are deliberately absent: the
    # Sales Order's own flags.ignore_permissions already covers the party path,
    # and the tests pass without them.
    #
    # `Sales Taxes and Charges Template` is granted SELECT below, separately,
    # because it needs `select` and not `read`.
    for doctype in ("Item", "Account"):
        if frappe.db.exists("Custom DocPerm",
                            {"parent": doctype, "role": PAYMENT_PROCESSOR_ROLE}):
            continue

        # setup_custom_perms first: inserting a Custom DocPerm without it makes
        # Frappe REPLACE the doctype's whole permission set, which once
        # destroyed every standard Item role on this bench.
        from frappe.permissions import setup_custom_perms

        setup_custom_perms(doctype)
        add_permission(doctype, PAYMENT_PROCESSOR_ROLE, 0)

        # add_permission grants read AND export by default. Export is not part
        # of the commitment path, so it is removed: this identity reads the two
        # documents ERPNext resolves internally, and does nothing else.
        frappe.db.set_value(
            "Custom DocPerm",
            {"parent": doctype, "role": PAYMENT_PROCESSOR_ROLE},
            {"read": 1, "export": 0, "write": 0, "create": 0, "delete": 0,
             "report": 0, "share": 0, "print": 0, "email": 0},
        )

    # SELECT, NOT READ -- the same gate Phase 32B cleared for the storefront
    # BUYER, reached again here as the processor (Phase 32J).
    #
    # ERPNext 16.52.1 added `erpnext.require_permission()`, and India
    # Compliance's regional address hook reaches it on a GST-registered company:
    #
    #   party.py:304 set_address_details -> get_regional_address_details
    #     -> india_compliance transaction.py:942 get_gst_details
    #        -> accounts_controller.py:3648 get_taxes_and_charges
    #           -> require_permission("Sales Taxes and Charges Template",
    #                                 <template>, "select")
    #
    # Phase 32C's commitment runs inside `trusted_execution()`, so the user at
    # that line is this identity, not the buyer -- and the buyer's own Phase 32B
    # grant does nothing for it. Proceed to Payment therefore answered
    # PermissionError for every real buyer on a GST-registered company.
    #
    # `select` is the minimum the gate asks for: ERPNext only has to resolve the
    # template link, and the processor never reads its rows or exports it.
    # Granting `read` instead would hand this identity the whole tax master for
    # no reason.
    for doctype in ("Sales Taxes and Charges Template",):
        from frappe.permissions import setup_custom_perms

        # setup_custom_perms FIRST, for the reason documented above: a single
        # Custom DocPerm replaces the DocType's entire permission set, so
        # inserting ours without copying the standard rows first would strip
        # Accounts Manager and every other built-in role off the tax master.
        setup_custom_perms(doctype)

        if frappe.db.exists("Custom DocPerm",
                            {"parent": doctype, "role": PAYMENT_PROCESSOR_ROLE}):
            continue

        frappe.get_doc({
            "doctype": "Custom DocPerm",
            "parent": doctype,
            "parenttype": "DocType",
            "parentfield": "permissions",
            "role": PAYMENT_PROCESSOR_ROLE,
            "permlevel": 0,
            "select": 1,
            "read": 0,
            "export": 0,
            "write": 0,
            "create": 0,
            "delete": 0,
            "report": 0,
            "share": 0,
            "print": 0,
            "email": 0,
        }).insert(ignore_permissions=True)

    if not frappe.db.exists("User", PAYMENT_PROCESSOR_USER):
        user = frappe.get_doc({
            "doctype": "User",
            "email": PAYMENT_PROCESSOR_USER,
            "first_name": "YOB Payment Processor",
            "user_type": "System User",
            "send_welcome_email": 0,
            "enabled": 0,                 # cannot authenticate; see docstring
        })
        user.append("roles", {"role": PAYMENT_PROCESSOR_ROLE})
        user.flags.ignore_permissions = True
        user.insert(ignore_permissions=True)

        print(f"yob_storefront: created internal identity {PAYMENT_PROCESSOR_USER}")

    # Re-assert on every migrate: the role must stay attached even if an
    # administrator edited the user.
    if not frappe.db.exists("Has Role", {"parent": PAYMENT_PROCESSOR_USER,
                                         "role": PAYMENT_PROCESSOR_ROLE}):
        user = frappe.get_doc("User", PAYMENT_PROCESSOR_USER)
        user.append("roles", {"role": PAYMENT_PROCESSOR_ROLE})
        user.flags.ignore_permissions = True
        user.save(ignore_permissions=True)


def ensure_payment_gateways():
    """Register the Frappe `Payment Gateway` records YOB has drivers for.

    Frappe Payments -- not YOB -- owns gateway configuration and credentials.
    This creates only the gateway REGISTRATION so a Payment Method can link to
    it and `get_payment_gateway_controller` can resolve. It writes no API key,
    no secret, and no `gateway_controller` override: an administrator supplies
    credentials in `Razorpay Settings`, and YOB never stores a copy.

    Idempotent, and safe on a site whose gateway is already configured.
    """

    for provider in ("Razorpay",):
        if frappe.db.exists("Payment Gateway", provider):
            continue

        doc = frappe.new_doc("Payment Gateway")
        doc.gateway = provider
        doc.insert(ignore_permissions=True)

        print(f"yob_storefront: registered Payment Gateway '{provider}'")


def ensure_custom_fields():
    """Register YOB-owned custom fields on dependency DocTypes. Idempotent.

    Added through create_custom_fields rather than by editing ERPNext's DocType
    JSON, which YOB must never modify. `create_custom_fields` also UPDATES an
    existing field and then runs the schema sync, so this is the supported way
    to add the unique constraint below to fields that already exist.

    The three checkout fields:

    * ``custom_checkout_token``  -- the bearer credential for the guest payment
      page. UNIQUE, because the security invariant is "one non-empty token ->
      at most one Payment Request", and a resolver that has to pick between two
      matching rows is picking which obligation somebody pays.
    * ``custom_checkout_expiry`` -- when that credential dies.
    * ``custom_source_fingerprint`` -- SHA-256 of the payment-source snapshot
      the Payment Request was ISSUED for. Immutable after issuance: it
      identifies the obligation, so refreshing it from a changed Cart would
      defeat its whole purpose.

    ``no_copy`` on all three: an amended or duplicated Payment Request must not
    inherit a live payment credential, and under the unique constraint a copied
    token would fail the insert outright.
    """

    from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

    create_custom_fields(
        {
            # ------------------------------------------------------------------
            # ITEM -- the storefront's own view of a product.
            #
            # These two predate this function and were created BY HAND on the
            # existing benches: the Custom Field fixture in hooks.py is commented
            # out and nothing else installed them. A fresh install therefore had
            # no slug and no category, which silently breaks every Phase 22-24
            # catalog path (`get_item` looks up by `custom_slug`, the listing
            # filters on `custom_category`). Phase 25A found it; this is the fix.
            #
            # `create_custom_fields` inserts when absent and UPDATES the field
            # definition when present, leaving stored VALUES untouched -- so this
            # is safe to run on the existing sites and repeatable by design.
            # ------------------------------------------------------------------
            "Item": [
                {
                    "fieldname": "custom_slug",
                    "label": "Slug",
                    "fieldtype": "Data",
                    "insert_after": "item_name",
                    # NOT required. A public slug addresses a simple Item or a
                    # variant FAMILY; generated variants deliberately have none
                    # (Phase 24B). Making it mandatory would block ERPNext from
                    # creating variants at all.
                    "reqd": 0,
                    "description": (
                        "Public storefront URL segment. Required in practice for "
                        "anything a buyer navigates to -- a simple Item or a "
                        "variant template -- and must be unique. Generated "
                        "variants are reached through their family page and carry "
                        "no slug of their own."
                    ),
                },
                {
                    "fieldname": "custom_category",
                    "label": "Storefront Category",
                    "fieldtype": "Link",
                    "options": "Category",
                    "insert_after": "custom_slug",
                    "description": (
                        "The storefront taxonomy this product is listed under. "
                        "ERPNext Item Group stays an internal ERP/pricing concept "
                        "and is never the storefront's taxonomy."
                    ),
                },
                # The tab was called "Storefront Filters" when filters were all it
                # held. It now carries three groups, so the LABEL changes and the
                # fieldname does not -- renaming the field would orphan nothing but
                # would rewrite layout on every existing site for no gain.
                {
                    "fieldname": "custom_storefront_tab",
                    "label": "Storefront",
                    "fieldtype": "Tab Break",
                    "insert_after": "dashboard_tab",
                },
                {
                    "fieldname": "custom_storefront_filters_section",
                    "label": "Filters",
                    "fieldtype": "Section Break",
                    "insert_after": "custom_storefront_tab",
                },
                {
                    "fieldname": "custom_storefront_filter_set",
                    "label": "Storefront Filter Set",
                    "fieldtype": "Link",
                    "options": "YOB Storefront Filter Set",
                    "insert_after": "custom_storefront_filters_section",
                    "description": (
                        "ADMIN SCOPE for this product's merchandising metadata: "
                        "the Filters below may only come from this set. It is NOT "
                        "the storefront's filter UI -- that is decided by the "
                        "Category's own Filter Set, and the two need not match."
                    ),
                },
                {
                    "fieldname": "custom_storefront_filters",
                    "label": "Storefront Filters",
                    "fieldtype": "Table",
                    "options": "YOB Storefront Item Filter",
                    "insert_after": "custom_storefront_filter_set",
                    "description": (
                        "Merchandising facets for catalog listing. Unrelated to "
                        "ERPNext variant attributes, which resolve an actual SKU."
                    ),
                },
                # ---------------- GALLERY (Phase 27A) ----------------
                {
                    "fieldname": "custom_storefront_gallery_section",
                    "label": "Gallery",
                    "fieldtype": "Section Break",
                    "insert_after": "custom_storefront_filters",
                },
                {
                    "fieldname": "custom_storefront_gallery",
                    "label": "Gallery Images",
                    "fieldtype": "Table",
                    "options": "YOB Storefront Product Gallery Image",
                    "insert_after": "custom_storefront_gallery_section",
                    "description": (
                        "Images for this product's page, lowest Sort Order first. "
                        "At most one may be primary; with none set the runtime "
                        "uses the first ordered image. A generated variant owns no "
                        "gallery -- the family template owns the whole family's."
                    ),
                },
                # ------------- PRODUCT CONTENT (Phase 27A) -------------
                #
                # Sections are standalone documents (Frappe has no nested child
                # table), so the Item shows a launcher rather than an inline grid.
                # The HTML field is replaced at runtime by `item_storefront.js`
                # with a live count and buttons scoped to THIS product.
                {
                    "fieldname": "custom_storefront_content_section",
                    "label": "Product Content",
                    "fieldtype": "Section Break",
                    "insert_after": "custom_storefront_gallery",
                },
                {
                    "fieldname": "custom_storefront_content_html",
                    "label": "Product Content",
                    "fieldtype": "HTML",
                    "insert_after": "custom_storefront_content_section",
                },
            ],
            # ------------------------------------------------------------------
            # ITEM PRICE -- storefront metadata on the price row itself
            # (Phase 29A).
            #
            # On Item Price rather than Item because all three are properties of
            # a PRICE, not of a product: a customer-specific price list may carry
            # a different minimum, a different step and a different MRP for the
            # same SKU. Putting them on Item would force one answer for every
            # customer.
            #
            # None of the three participates in any ERPNext calculation. MOQ and
            # the multiplier are storefront quantity GUIDANCE, published for the
            # buying area and never enforced by cart, checkout or Sales Order
            # validation. MRP is informational display only -- it is never passed
            # into pricing and no discount or saving is derived from it.
            # ------------------------------------------------------------------
            "Item Price": [
                {
                    "fieldname": "custom_storefront_section",
                    "label": "Storefront",
                    "fieldtype": "Section Break",
                    "insert_after": "price_list_rate",
                },
                {
                    "fieldname": "custom_moq",
                    "label": "MOQ",
                    "fieldtype": "Float",
                    "insert_after": "custom_storefront_section",
                    "non_negative": 1,
                    "description": (
                        "Minimum/starting storefront quantity. GUIDANCE ONLY: the "
                        "buying area opens at this quantity, and nothing in cart, "
                        "checkout or Sales Order rejects a smaller one. Blank or "
                        "0 means not configured."
                    ),
                },
                {
                    "fieldname": "custom_quantity_multiplier",
                    "label": "Quantity Multiplier",
                    "fieldtype": "Float",
                    "insert_after": "custom_moq",
                    "non_negative": 1,
                    "description": (
                        "Storefront quantity STEP, counted from the starting "
                        "quantity -- MOQ 10 with multiplier 6 offers 10, 16, 22, "
                        "not multiples of 6. Guidance only, never enforced, and "
                        "unrelated to UOM, conversion factor or pack size. Blank "
                        "or 0 means not configured."
                    ),
                },
                {
                    "fieldname": "custom_mrp",
                    "label": "MRP",
                    "fieldtype": "Currency",
                    # The Item Price's OWN currency field. There is deliberately
                    # no second currency here: two currency fields on one row can
                    # disagree, and this value is never converted or calculated
                    # with, only displayed.
                    "options": "currency",
                    "insert_after": "custom_quantity_multiplier",
                    "non_negative": 1,
                    "description": (
                        "Maximum Retail Price, INFORMATIONAL ONLY. Never used as "
                        "a base price, rate, discount or total, and no saving is "
                        "computed from it. Not validated against the selling "
                        "rate. Blank or 0 means not published."
                    ),
                },
            ],
            # ------------------------------------------------------------------
            # CUSTOMER -- the YOB Storefront Users panel inside ERPNext's own
            # Portal Users tab.
            #
            # `portal_users` is the LAST field of that tab, so inserting after it
            # places this section inside the tab without touching ERPNext's
            # `customer.json` -- which YOB must never edit.
            #
            # An HTML field, not a child table. A child table here would be a
            # second persisted copy of `YOB User Application Access` that
            # Customer saves and has to reconcile on every save, and two copies
            # of a security grant that can disagree is a security bug. The panel
            # is rendered by `customer_storefront_users.js`, reads the access
            # records live on every open, and writes only through
            # `desk.storefront_users`.
            #
            # ERPNext's own Portal Users table is untouched and keeps working as
            # it does today: it grants the ERPNext `Customer` portal role and
            # links Users to Contacts, neither of which creates storefront
            # access. The two sections are independent.
            # ------------------------------------------------------------------
            "Customer": [
                {
                    "fieldname": "custom_yob_storefront_users_section",
                    "label": "YOB Storefront Users",
                    "fieldtype": "Section Break",
                    # Anchored on the TAB, not on `portal_users`, and that is not
                    # a style choice. `Meta.sort_fields` resolves a Section Break
                    # custom field by scanning FORWARD from `insert_after` for the
                    # end of the current section -- and it stops only at a Section
                    # Break or at a field of the anchor's own fieldtype
                    # (frappe/model/meta.py:600-607). A Tab Break is neither, so
                    # anchoring on `portal_users` -- the LAST field of the Portal
                    # Users tab -- made the scan walk straight through
                    # `more_info_tab` and drop this section into the More Info
                    # tab. Verified on this bench before the fix.
                    #
                    # Anchoring on `portal_users_tab` makes the anchor's fieldtype
                    # Tab Break, so the same scan stops at the NEXT Tab Break and
                    # resolves to `portal_users` -- the position actually wanted.
                    "insert_after": "portal_users_tab",
                },
                {
                    "fieldname": "custom_yob_storefront_users_html",
                    "label": "YOB Storefront Users",
                    "fieldtype": "HTML",
                    "insert_after": "custom_yob_storefront_users_section",
                    "description": (
                        "Users with STOREFRONT access to this Customer. Stored in "
                        "YOB User Application Access, which stays the only source "
                        "of truth; the YOB Storefront Buyer role is granted and "
                        "revoked by its own hooks."
                    ),
                },

                # --------------------------------------------------------------
                # PAYMENT REMINDER SETTINGS -- Phase 38.
                #
                # In ERPNext's own `settings_tab`, not a YOB tab: these are
                # per-customer defaults an operator sets once beside the other
                # customer switches, and a tab of our own for four fields would
                # push a merchant's real tabs off the screen. The brief says so
                # explicitly.
                #
                # Anchored on the TAB, for the reason recorded above the
                # storefront-users section: `Meta.sort_fields` resolves a
                # Section Break custom field by scanning FORWARD from
                # `insert_after` and stops at a Section Break or at a field of
                # the ANCHOR'S OWN fieldtype. With a Tab Break anchor it stops
                # at the next Tab Break, which is the end of the Settings tab --
                # the position wanted. Anchoring on `is_frozen` (the tab's last
                # field) would instead walk into the Sales Team tab.
                # --------------------------------------------------------------
                {
                    "fieldname": "custom_yob_payment_reminder_section",
                    "label": "Payment Reminder Settings",
                    "fieldtype": "Section Break",
                    "insert_after": "settings_tab",
                },

                # Phase 36B. Rung 2 of the reminder template fallback: a
                # customer who needs their own wording gets it once here
                # instead of on every Payment Request issued to them.
                #
                # MOVED in Phase 38 from the Portal Users tab into the section
                # above, so every per-customer reminder setting is in one place.
                # `create_custom_fields` updates an existing field's definition
                # and leaves its stored VALUE untouched, so this relocation
                # carries each customer's configured template with it.
                {
                    "fieldname": "custom_yob_reminder_email_template",
                    "label": "YOB Reminder Email Template",
                    "fieldtype": "Link",
                    "options": "Email Template",
                    "insert_after": "custom_yob_payment_reminder_section",
                    "description": (
                        "Used for this customer's payment reminders when the "
                        "Payment Request itself does not specify one. Blank "
                        "falls back to the policy and store templates."
                    ),
                },

                # Phase 38. Per-customer reminder recipients. These are
                # DEFAULTS, seeded onto each new Payment Request and never read
                # at send time -- see `reminder_service.resolve_recipients`.
                # Reading them live would silently re-add an address staff had
                # deliberately removed from one obligation.
                #
                # Small Text, not a child table: an address list is text an
                # operator pastes, and a child table would need its own DocType,
                # its own permissions and a grid to type three addresses into.
                # Comma- and newline-separated, parsed by the SAME
                # `utils/email_recipients.py` the global Store Settings lists
                # use, so one definition of "a stored address list" serves both.
                {
                    "fieldname": "custom_yob_reminder_recipients",
                    "label": "Additional Reminder Recipients (TO)",
                    "fieldtype": "Small Text",
                    "insert_after": "custom_yob_reminder_email_template",
                    "description": (
                        "Comma- or newline-separated addresses added to the TO "
                        "list of every NEW Payment Request for this customer, "
                        "beside the customer's own email address. Changing this "
                        "does not alter Payment Requests that already exist."
                    ),
                },
                {
                    "fieldname": "custom_yob_reminder_cc",
                    "label": "Reminder CC",
                    "fieldtype": "Small Text",
                    "insert_after": "custom_yob_reminder_recipients",
                    "description": (
                        "Copied on reminders for this customer's NEW Payment "
                        "Requests. Applies beside the site-wide Reminder CC in "
                        "YOB Store Settings, which still applies to every "
                        "reminder."
                    ),
                },
                {
                    "fieldname": "custom_yob_reminder_bcc",
                    "label": "Reminder BCC",
                    "fieldtype": "Small Text",
                    "insert_after": "custom_yob_reminder_cc",
                    "description": (
                        "Blind-copied on reminders for this customer's NEW "
                        "Payment Requests. Never revealed to the recipient."
                    ),
                },

                # Phase 38.1. The three fields above are defaults for requests
                # issued FROM NOW ON; this button applies them to the ones
                # already open. An explicit operator action rather than a hook:
                # an automatic sync is precisely what
                # `reminder_service.apply_default_recipients` exists to prevent,
                # because it would re-add an address staff had removed from one
                # obligation.
                #
                # A Button FIELD rather than a toolbar button, so the action
                # sits with the settings it acts on. An operator reading the
                # three lists can act on them without hunting through a menu,
                # and the button cannot be mistaken for one that applies to
                # something else on the form.
                {
                    "fieldname": "custom_yob_update_reminder_recipients",
                    "label": "Update Existing Payment Requests",
                    "fieldtype": "Button",
                    "insert_after": "custom_yob_reminder_bcc",
                    "description": (
                        "Adds the three lists above to this customer's unpaid "
                        "and partially paid Payment Requests. Existing "
                        "recipients are kept; nothing is removed and no email "
                        "is sent."
                    ),
                },
            ],
            "Payment Request": [
                {
                    "fieldname": "custom_cart",
                    "label": "Source Cart",
                    "fieldtype": "Link",
                    "options": "Cart",
                    "insert_after": "reference_name",
                    "read_only": 1,
                    "no_copy": 1,
                    "description": (
                        "The Cart this payment attempt was issued for. Until "
                        "Phase 32C the Cart WAS the reference; ERPNext 16.52.1 "
                        "refuses a Payment Request against any DocType outside "
                        "ALLOWED_DOCTYPES_FOR_PAYMENT_REQUEST, so the reference "
                        "is now the attempt's Sales Order and the Cart link "
                        "lives here. Immutable after issuance."
                    ),
                },
                {
                    "fieldname": "custom_committed_at",
                    "label": "Committed At",
                    "fieldtype": "Datetime",
                    "read_only": 1,
                    "no_copy": 1,
                    "description": (
                        "When this attempt's Cart was closed against its Sales "
                        "Order. Before Phase 32C `reference_doctype` told the "
                        "two phases apart (Cart = uncommitted, Sales Order = "
                        "committed); the reference is now a Sales Order from "
                        "birth, so commitment needs its own marker. Unset = the "
                        "Cart may still move and supersede this attempt."
                    ),
                },
                {
                    "fieldname": "custom_checkout_token",
                    "label": "Checkout Token",
                    "fieldtype": "Data",
                    "insert_after": "custom_cart",
                    "read_only": 1,
                    "no_copy": 1,
                    # Frappe coerces a blank value on a unique field to NULL
                    # (base_document.py get_valid_dict), and MariaDB permits
                    # unlimited NULLs in a unique index -- so every superseded
                    # and every non-storefront Payment Request coexists freely,
                    # while two live credentials cannot collide.
                    "unique": 1,
                    "description": (
                        "Bearer credential for the guest checkout page. Cleared "
                        "when the obligation is superseded or paid."
                    ),
                },
                {
                    "fieldname": "custom_checkout_expiry",
                    "label": "Checkout Expiry",
                    "fieldtype": "Datetime",
                    "insert_after": "custom_checkout_token",
                    "read_only": 1,
                    "no_copy": 1,
                },
                {
                    "fieldname": "custom_provider_claim_at",
                    "label": "Provider Creation Claim",
                    "fieldtype": "Datetime",
                    "read_only": 1,
                    "no_copy": 1,
                    "description": (
                        "When this Payment Request claimed the right to create a "
                        "provider payment. Durable BEFORE the network call, so a "
                        "crashed or timed-out attempt is recovered rather than "
                        "repeated. Set = a create was or may have been issued."
                    ),
                },
                {
                    "fieldname": "custom_source_fingerprint",
                    "label": "Source Fingerprint",
                    "fieldtype": "Data",
                    "length": 64,
                    "read_only": 1,
                    "no_copy": 1,
                    "description": (
                        "SHA-256 of the payment-source snapshot this request was "
                        "issued for. Immutable after issuance."
                    ),
                },
                {
                    # Phase 34D. The amount, in provider minor units, that the
                    # provider order was actually created for. Stored because
                    # settlement must compare the captured payment against the
                    # amount WE asked for -- which is `payable_now` at dispatch
                    # and is not always `grand_total` once a manual collection
                    # has reduced the headroom. A legacy row has none, and
                    # settlement falls back to `grand_total` for those.
                    "fieldname": "custom_provider_amount_minor",
                    "label": "Provider Amount (minor units)",
                    "fieldtype": "Int",
                    "insert_after": "custom_provider_claim_at",
                    "read_only": 1,
                    "no_copy": 1,
                    "description": (
                        "Amount the provider order was created for, in the "
                        "provider's smallest currency unit. Set once, before the "
                        "provider call."
                    ),
                },
                {
                    # Phase 36A. A STORED PROJECTION of the collection status,
                    # so staff can find unpaid obligations in the standard
                    # Payment Request list. ERPNext's own `status` is hidden,
                    # speaks a different vocabulary, and for the cart population
                    # (draft requests) says only "Draft"; it stays ERPNext's and
                    # is never written from here.
                    #
                    # Display and filtering ONLY. The authority is
                    # `collection_service.derived_status()`, recalculated live,
                    # and no business decision reads this field.
                    #
                    # `Expired` is absent on purpose: expiry kills the
                    # credential, not the debt, and it is the one value that
                    # would change with no event to refresh it. See
                    # `collection_service.projected_status()`.
                    "fieldname": "custom_collection_status",
                    "label": "Collection Status",
                    "fieldtype": "Select",
                    "options": "\n".join((
                        "", "Unpaid", "Awaiting Payment", "Processing",
                        "Partially Paid", "Paid", "Failed", "Cancelled")),
                    "insert_after": "custom_provider_amount_minor",
                    "read_only": 1,
                    "no_copy": 1,
                    "allow_on_submit": 1,
                    "in_standard_filter": 1,
                    "in_list_view": 1,
                    "search_index": 1,
                    "description": (
                        "What YOB has actually collected against this request, "
                        "maintained automatically. Not an accounting status: "
                        "see the YOB Payment panel for the evidence."
                    ),
                },
                {
                    # The Desk panel. A Section Break anchored on the
                    # `transaction_details` Section Break lands immediately after
                    # the amount/currency/outstanding block -- money first, then
                    # YOB's collection view of it. See the note in the Customer
                    # panel about `Meta.sort_fields` and anchor choice.
                    "fieldname": "custom_yob_payment_section",
                    "label": "YOB Payment",
                    "fieldtype": "Section Break",
                    "insert_after": "transaction_details",
                    "collapsible": 0,
                },
                {
                    "fieldname": "custom_yob_payment_panel",
                    "label": "YOB Payment",
                    "fieldtype": "HTML",
                    "insert_after": "custom_yob_payment_section",
                    "description": (
                        "YOB collection status, payment link and collection "
                        "history. Rendered from the Payment Request and its YOB "
                        "Payment Records; stores nothing and posts no accounting."
                    ),
                },

                # ---------------------------------------------------------
                # PAYMENT REMINDERS (Phase 36B)
                # ---------------------------------------------------------
                #
                # `allow_on_submit` on every OPERATIONAL field, because the
                # whole point is that staff keep control after submission: an
                # obligation is chased for weeks after it is issued, and the
                # cadence, the wording and the pause have to be changeable
                # without amending an accounting document.
                #
                # `read_only` + NO `allow_on_submit` on every SYSTEM-MAINTAINED
                # field (status, counters, timestamps), so a counter cannot be
                # typed over. The service writes those with
                # `db.set_value(update_modified=False)`, which does not go
                # through the form.
                #
                # `custom_reminders_enabled` has NO default, so it is 0 for
                # every existing and future request: installing or migrating
                # this feature cannot start emailing anybody.
                {
                    "fieldname": "custom_reminder_section",
                    "label": "Payment Reminders",
                    "fieldtype": "Section Break",
                    "insert_after": "custom_yob_payment_panel",
                    "collapsible": 1,
                },
                {
                    "fieldname": "custom_reminders_enabled",
                    "label": "Enable Automatic Reminders",
                    "fieldtype": "Check",
                    "insert_after": "custom_reminder_section",
                    "allow_on_submit": 1,
                    "no_copy": 1,
                    "in_standard_filter": 1,
                    "description": (
                        "Off for every request unless somebody turns it on. The "
                        "site-wide switch in YOB Store Settings must be on too."
                    ),
                },
                {
                    "fieldname": "custom_reminder_policy",
                    "label": "Reminder Policy",
                    "fieldtype": "Link",
                    "options": "YOB Payment Reminder Policy",
                    "insert_after": "custom_reminders_enabled",
                    "allow_on_submit": 1,
                    "no_copy": 1,
                    "depends_on": "custom_reminders_enabled",
                    "description": "How often to remind, relative to the date below.",
                },
                {
                    # Phase 37A requirement 9. WHEN THE MONEY IS DUE -- an
                    # ordinary receivable fact, deliberately separate from the
                    # reminder anchor below. A renewal or expiry date is what a
                    # reminder POLICY measures from; it is not necessarily the
                    # date the payment became overdue, and forcing one field to
                    # be both would misstate one of them.
                    #
                    # Seeded on insert from the reference document when that
                    # yields an unambiguous date, then owned by staff.
                    "fieldname": "custom_payment_due_date",
                    "label": "Payment Due Date",
                    "fieldtype": "Date",
                    "insert_after": "custom_reminder_policy",
                    "allow_on_submit": 1,
                    "no_copy": 1,
                    "in_list_view": 1,
                    "in_standard_filter": 1,
                    "search_index": 1,
                    "description": (
                        "The date this payment is due. Filled automatically "
                        "from a Sales Invoice due date, or from a Sales Order "
                        "whose payment schedule gives one unambiguous date. "
                        "Editable at any time, including after submission."
                    ),
                },
                {
                    "fieldname": "custom_reminder_due_date",
                    "label": "Due / Renewal / Expiry Date",
                    "fieldtype": "Date",
                    "insert_after": "custom_payment_due_date",
                    "allow_on_submit": 1,
                    "no_copy": 1,
                    "description": (
                        "The date the policy measures from. An invoice due date, "
                        "a domain or subscription expiry, a contract renewal. "
                        "Without it no schedule applies."
                    ),
                },
                {
                    "fieldname": "custom_reminder_column_1",
                    "fieldtype": "Column Break",
                    "insert_after": "custom_reminder_due_date",
                },
                {
                    "fieldname": "custom_reminder_status",
                    "label": "Reminder Status",
                    "fieldtype": "Select",
                    "options": "\nInactive\nActive\nPaused\nStopped\nCompleted",
                    "insert_after": "custom_reminder_column_1",
                    "read_only": 1,
                    "no_copy": 1,
                    "in_standard_filter": 1,
                    "search_index": 1,
                    "description": (
                        "Maintained automatically, and separate from collection "
                        "status. Completed means fully collected; Stopped stops "
                        "MESSAGES and leaves the obligation and its link intact."
                    ),
                },
                {
                    "fieldname": "custom_reminder_pause_until",
                    "label": "Pause Until",
                    "fieldtype": "Date",
                    "insert_after": "custom_reminder_status",
                    "allow_on_submit": 1,
                    "no_copy": 1,
                    "description": (
                        "No reminders on or before this date. Resuming never "
                        "releases the reminders missed while paused."
                    ),
                },
                {
                    "fieldname": "custom_reminder_stop_after",
                    "label": "Stop Reminders After",
                    "fieldtype": "Date",
                    "insert_after": "custom_reminder_pause_until",
                    "allow_on_submit": 1,
                    "no_copy": 1,
                    "description": "Nothing is sent after this date, whatever the policy says.",
                },
                {
                    "fieldname": "custom_reminder_message_section",
                    "label": "Reminder Message",
                    "fieldtype": "Section Break",
                    "insert_after": "custom_reminder_stop_after",
                    "collapsible": 1,
                    "depends_on": "custom_reminders_enabled",
                },
                {
                    "fieldname": "custom_reminder_channel",
                    "label": "Communication Channel",
                    "fieldtype": "Select",
                    "options": "Email\nWhatsApp",
                    "default": "Email",
                    "insert_after": "custom_reminder_message_section",
                    "allow_on_submit": 1,
                    "no_copy": 1,
                    "description": "Email is the only channel implemented in this phase.",
                },
                # Phase 38 WIDENED this field from one address to a list.
                #
                # The same fieldname deliberately, not a new one beside it: it
                # already held "who this reminder goes to", every existing value
                # is a single valid entry in a comma-separated list, and
                # `create_custom_fields` updates the definition while leaving
                # stored values untouched -- so an existing override survives
                # the widening and keeps working with no patch. A second field
                # would have left two answers to one question and a precedence
                # rule to invent.
                #
                # `options` is cleared explicitly: `create_custom_fields` merges
                # only the keys given, so the old `Email` option would otherwise
                # survive on a fieldtype that has no use for it.
                {
                    "fieldname": "custom_reminder_recipient",
                    "label": "Reminder Recipients (TO)",
                    "fieldtype": "Small Text",
                    "options": "",
                    "insert_after": "custom_reminder_channel",
                    "allow_on_submit": 1,
                    "no_copy": 1,
                    "description": (
                        "Comma- or newline-separated. Seeded on creation from "
                        "the customer's email address plus their Additional "
                        "Reminder Recipients, and editable here afterwards. "
                        "Blank falls back to the customer's own email address."
                    ),
                },
                # Phase 38. Per-obligation CC and BCC, seeded from the Customer
                # and then owned by this request. They ADD to the site-wide
                # Reminder CC/BCC in YOB Store Settings rather than replacing
                # them, so a merchant copying their accounts mailbox on
                # everything keeps that guarantee.
                {
                    "fieldname": "custom_reminder_cc",
                    "label": "Reminder CC",
                    "fieldtype": "Small Text",
                    "insert_after": "custom_reminder_recipient",
                    "allow_on_submit": 1,
                    "no_copy": 1,
                    "description": (
                        "Comma- or newline-separated. Added to the site-wide "
                        "Reminder CC, which still applies."
                    ),
                },
                {
                    "fieldname": "custom_reminder_bcc",
                    "label": "Reminder BCC",
                    "fieldtype": "Small Text",
                    "insert_after": "custom_reminder_cc",
                    "allow_on_submit": 1,
                    "no_copy": 1,
                    "description": (
                        "Comma- or newline-separated. Never revealed to the "
                        "recipient. Added to the site-wide Reminder BCC."
                    ),
                },
                {
                    "fieldname": "custom_reminder_email_template",
                    "label": "Email Template",
                    "fieldtype": "Link",
                    "options": "Email Template",
                    "insert_after": "custom_reminder_bcc",
                    "allow_on_submit": 1,
                    "no_copy": 1,
                    "description": (
                        "Overrides the Customer, policy and store templates for "
                        "this request only. Blank falls back through them."
                    ),
                },
                {
                    "fieldname": "custom_reminder_column_2",
                    "fieldtype": "Column Break",
                    "insert_after": "custom_reminder_email_template",
                },
                {
                    "fieldname": "custom_reminder_subject",
                    "label": "Custom Email Subject",
                    "fieldtype": "Data",
                    "insert_after": "custom_reminder_column_2",
                    "allow_on_submit": 1,
                    "no_copy": 1,
                    "description": (
                        "Supports the same variables as the message. Blank uses "
                        "the resolved template's own subject."
                    ),
                },
                {
                    "fieldname": "custom_reminder_plain_message",
                    "label": "Reminder Message",
                    "fieldtype": "Small Text",
                    "insert_after": "custom_reminder_subject",
                    "allow_on_submit": 1,
                    "no_copy": 1,
                    "description": (
                        "A short personalised note in PLAIN TEXT. Use Generate "
                        "Custom HTML Message to drop it into the branded layout "
                        "configured in YOB Store Settings; the payment figures "
                        "in that layout still resolve when the reminder is sent."
                    ),
                },
                {
                    "fieldname": "custom_reminder_message",
                    "label": "Custom HTML Message",
                    "fieldtype": "Text Editor",
                    "insert_after": "custom_reminder_plain_message",
                    "allow_on_submit": 1,
                    "no_copy": 1,
                    "description": (
                        "A one-off message for this request, in rich text or raw "
                        "HTML (use the editor's HTML view). Highest priority of "
                        "all; clearing it falls back to the templates."
                    ),
                },
                {
                    "fieldname": "custom_reminder_summary_section",
                    "label": "Reminder Activity",
                    "fieldtype": "Section Break",
                    "insert_after": "custom_reminder_message",
                    "collapsible": 1,
                },
                {
                    "fieldname": "custom_reminder_last_sent",
                    "label": "Last Reminder",
                    "fieldtype": "Datetime",
                    "insert_after": "custom_reminder_summary_section",
                    "read_only": 1,
                    "no_copy": 1,
                },
                {
                    "fieldname": "custom_reminder_count",
                    "label": "Reminder Count",
                    "fieldtype": "Int",
                    "insert_after": "custom_reminder_last_sent",
                    "read_only": 1,
                    "no_copy": 1,
                },
                {
                    "fieldname": "custom_reminder_column_3",
                    "fieldtype": "Column Break",
                    "insert_after": "custom_reminder_count",
                },
                {
                    "fieldname": "custom_reminder_next_on",
                    "label": "Next Reminder",
                    "fieldtype": "Date",
                    "insert_after": "custom_reminder_column_3",
                    "read_only": 1,
                    "no_copy": 1,
                    "in_standard_filter": 1,
                    "search_index": 1,
                    "description": (
                        "Maintained automatically. The scheduler uses it only to "
                        "FIND candidates; it re-derives eligibility before "
                        "sending, so a stale value cannot cause a message."
                    ),
                },
                {
                    "fieldname": "custom_reminder_panel",
                    "label": "Reminder History",
                    "fieldtype": "HTML",
                    "insert_after": "custom_reminder_next_on",
                    "description": (
                        "Reminder schedule and dispatch history, rendered from "
                        "YOB Payment Reminder Log. Stores nothing."
                    ),
                },
            ]
        },
        ignore_validate=True,
    )


def ensure_target_constraints():
    """The composite UNIQUE index behind one Customer Target per customer+rule.

    Frappe has no DocType-level composite unique declaration, so the constraint
    is applied through its own `db.add_unique()` -- which checks
    information_schema first and is therefore safe on every migrate.

    It is a real database constraint rather than a lookup-then-insert because
    two scheduler workers reaching the same customer/rule pair would both pass an
    existence check and both insert. The index makes one of them fail, and
    `target_service.upsert_customer_target()` turns that failure into the update
    it meant to be.
    """

    if not frappe.db.table_exists("YOB Customer Target"):
        # First install: the table arrives later in the same migrate, and the
        # next one applies the constraint.
        return

    frappe.db.add_unique(
        "YOB Customer Target", ["customer", "target_rule"],
        constraint_name="unique_customer_target_rule")


def after_migrate():
    """Re-assert the YOB-managed role and its DocPerms on every migrate.

    Idempotent, and cheap. Without it an upgraded site would keep pricing broken
    for existing buyers until someone reinstalled, and an upgraded site would
    lack custom_source_fingerprint.
    """

    ensure_role_and_permissions()
    ensure_custom_fields()
    ensure_payment_gateways()
    # Added in Phase 32J. This was the only provisioning function missing from
    # `after_migrate`, which is why the processor's tax-template `select` grant
    # could not reach a site that already existed -- exactly the failure mode
    # this docstring describes for the buyer role one line above. It is
    # idempotent: every block inside guards on existence, so a site that already
    # has the identity, the role, the DocPerms and the Has Role does no work.
    ensure_payment_processor_identity()
    ensure_target_constraints()


def _ensure_storefront_application():
    """Register the STOREFRONT application in yob_auth.

    Without this record every storefront endpoint returns 403, because
    ``require_application("STOREFRONT", ...)`` cannot resolve the application.
    Creating it here makes a fresh install functional out of the box.

    This registers the application *definition* only. It grants nobody access:
    a user still needs an explicit ``YOB User Application Access`` record, which
    is deliberately NOT created by code -- access grants must be an
    administrator's conscious act.

    ``domains`` is intentionally left empty because the allowed host is
    site-specific, and because domain validation requires the edge proxy to send
    ``X-YOB-Original-Host``. See docs/yob_storefront_deployment.md.
    """

    if frappe.db.exists("YOB Application", STOREFRONT_APP):
        return

    doc = frappe.new_doc("YOB Application")
    doc.application_code = STOREFRONT_APP
    doc.application_name = "YOB Storefront"
    doc.enabled = 1
    doc.domains = ""
    # Enforced centrally: every access grant for this application must resolve
    # to a Customer, which is what the storefront endpoints require.
    doc.required_profile_doctype = "Customer"
    doc.allow_password_login = 1
    doc.allow_email_otp = 0
    doc.allow_mobile_otp = 0
    doc.insert(ignore_permissions=True)

    print(f"yob_storefront: created YOB Application '{STOREFRONT_APP}'")
