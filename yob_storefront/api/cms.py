import frappe
from yob_core.api.boundary import yob_api
from frappe.utils import get_url
from yob_auth.security.decorators import require_application
from yob_storefront.api.response import (
    CONTENT_ROUTE_UNKNOWN,
    HTTP_NOT_FOUND,
    HTTP_UNPROCESSABLE,
    MENU_NOT_FOUND,
    PAGE_NOT_FOUND,
    VALIDATION_FAILED,
    error_response,
    server_error,
    success_response,
)
from yob_storefront.utils.context import STOREFRONT_APP, get_storefront_customer
from yob_storefront.utils.store import get_store_settings, public_logo_url
from yob_storefront.utils.cache import STORE_CONFIG_CACHE


#: The ONLY `YOB Store Settings` fields an unauthenticated visitor may see.
#:
#: Each is merchant branding that is already published on every page the
#: storefront renders -- a logo, a shop name, a footer line, and the KEY of the
#: menu the merchant chose to put in the footer. Nothing here describes a
#: customer, a price, a warehouse, a company's accounting setup or a payment
#: capability, which is why the authenticated `get_config` keeps the rest.
#:
#: Adding a field here publishes it to the whole internet. That is the decision
#: this tuple exists to make explicit, and a test pins the set.
PUBLIC_CONFIG_FIELDS = ("store_name", "store_logo", "store_favicon",
                        "footer_copyright", "footer_menu")

#: Branding attachments. Each is re-verified through `public_logo_url` at
#: publication, because both responses can reach somebody who must never be
#: handed a private file path.
PUBLIC_FILE_FIELDS = ("store_logo", "store_favicon")


# ---------------- CONFIG ----------------

@frappe.whitelist(methods=["GET"])
@yob_api
@require_application(STOREFRONT_APP)
def get_config(auth_context=None):
    cache_key = STORE_CONFIG_CACHE
    frappe.cache().delete_value(cache_key)
    cached = frappe.cache().get_value(cache_key)

    if cached:
        return success_response(cached, notice="Store config loaded (cached)")

    try:
        settings = get_store_settings()

        # Published through the SHARED rule, so the authenticated and public
        # shells cannot disagree about which logo is safe to show. A stored
        # value that never passed document validation -- a legacy row, a Data
        # Import, a direct database write -- is dropped here rather than
        # trusted. Blank stays blank, and the client falls back to its own
        # wordmark either way.
        logo_url = public_logo_url(settings.get("store_logo"))

        # Phase 37A. Same rule as the logo, and deliberately the same helper:
        # a favicon is branding published to signed-out visitors too, so it
        # must never be able to disclose a private file path.
        favicon_url = public_logo_url(settings.get("store_favicon"))

        data = {
            "company": settings.get("company"),
            "store_name": settings.get("store_name"),
            "store_domain": settings.get("store_domain"),
            "store_logo": logo_url,
            "store_favicon": favicon_url,
            "default_warehouse": settings.get("default_warehouse"),
            "default_currency": settings.get("default_currency"),
            "default_price_list": settings.get("default_price_list"),
            # `default_terms_page` / `default_privacy_page` were REMOVED in
            # Phase 36C (OpenAPI 3.18.0). They linked Frappe `Web Page` records,
            # were published here, and were consumed by nothing -- the Angular
            # contract mirror had already annotated them "Dead configuration".
            #
            # Merchant legal and informational pages are `YOB Storefront Page`
            # documents, reached through the footer menu
            # (`YOB Store Settings.footer_menu`) and the public `/pages/:slug`
            # route. Two mechanisms for one job confused administrators about
            # which one the storefront actually read; now there is one.
            # Existing `Web Page` records are untouched.
            # Phase 35A, both optional and both blank on an unconfigured site.
            # `footer_copyright` is returned EXACTLY as typed -- a `{year}`
            # token is the storefront's to resolve, not the server's, so no
            # formatting happens here.
            "footer_copyright": settings.get("footer_copyright") or None,
            # The Menu DocType autonames on `menu_key`, so the stored Link value
            # IS the public key `cms.get_menu` takes. The footer therefore needs
            # no menu API of its own: this names which menu to ask for, and
            # publishing stays the existing resolver's decision -- a disabled or
            # deleted menu answers `menu_not_found` there and the storefront
            # renders no footer menu.
            "footer_menu": settings.get("footer_menu") or None,
            "allow_guest_purchase": settings.get("allow_guest_purchase"),
            "allowed_payment_modes": [
                {"mode_of_payment": row.get("mode_of_payment")}
                for row in settings.get("allowed_payment_modes", [])
            ]
        }

        # cache for 1 hour
        frappe.cache().set_value(cache_key, data, expires_in_sec=3600)

        return success_response(data, notice="Store config loaded")

    except Exception:
        return server_error("Get Store Config API", "Failed to load store config")


# ---------------- NAVIGATION ----------------

@frappe.whitelist(methods=["GET"])
@yob_api
@require_application(STOREFRONT_APP)
def get_menu(menu_key=None, auth_context=None):
    """One published navigation menu, ready to render.

    Publishing is decided entirely here: an enabled Menu, enabled items, enabled
    parents, and destinations that still resolve. A merchant's disabled category
    or unpublished page silently drops the item rather than shipping a dead link,
    and a Group whose children all dropped goes with them.

    Returns a normalised destination per item -- a semantic type and a public
    slug -- never `link_category`/`link_page`/`link_item`, which are database
    identity and stay on the server.
    """

    if not menu_key:
        return error_response(
            VALIDATION_FAILED, "Menu key is required.", field="menu_key",
            status_code=HTTP_UNPROCESSABLE)

    try:
        from yob_storefront.services.navigation_service import get_menu_tree

        menu, items = get_menu_tree(menu_key)

        if not menu:
            # A disabled menu answers exactly like a missing one: the storefront
            # has nothing to render either way.
            return error_response(
                MENU_NOT_FOUND, "Menu not found.", field="menu_key",
                status_code=HTTP_NOT_FOUND)

        return success_response(
            {"key": menu.menu_key, "label": menu.menu_name, "items": items},
            notice="Menu loaded")

    except Exception:
        return server_error("Get Menu Error", "Failed to load the menu")


# ---------------- CONTENT PAGES ----------------

@frappe.whitelist(methods=["GET"])
@yob_api
@require_application(STOREFRONT_APP, profile_doctype="Customer")
def get_page(slug=None, auth_context=None):
    """A published storefront page and its ordered, discriminated blocks.

    Requires the storefront Customer because a page may hold Product Grids, and a
    grid is priced through the buyer's own `SellingContext`. That is also why the
    hydrated response must never be cached across customers.
    """

    if not slug:
        return error_response(
            VALIDATION_FAILED, "Page slug is required.", field="slug",
            status_code=HTTP_UNPROCESSABLE)

    try:
        from yob_storefront.services.content_service import get_page as project_page

        customer = get_storefront_customer(auth_context)
        page = project_page(slug, customer)

        if not page:
            return error_response(
                PAGE_NOT_FOUND, "Page not found.", field="slug",
                status_code=HTTP_NOT_FOUND)

        return success_response(page, notice="Page loaded")

    except Exception:
        return server_error("Get Page Error", "Failed to load the page")


# ---------------- PUBLIC STOREFRONT SHELL ----------------

@frappe.whitelist(allow_guest=True, methods=["GET"])
@yob_api
def get_public_config():
    """Merchant branding for the SIGNED-OUT storefront shell (Phase 35B).

    WHY THIS EXISTS
    ---------------
    `cms.get_config` is gated by `require_application(STOREFRONT_APP)` and must
    stay that way: it carries the company, the default warehouse, the price
    list, the currency and the payment configuration, none of which belongs to
    an anonymous visitor. But a public page -- `/pages/privacy-policy`, and the
    sign-in screen -- still has to render the merchant's own shell, and before
    this endpoint it could not, so those pages lost the logo, the footer line
    and the footer navigation.

    So the authenticated contract is untouched and this is a SEPARATE, strictly
    smaller projection: the four branding fields in `PUBLIC_CONFIG_FIELDS` and
    nothing else, built key by key rather than from `as_dict()`, so a field
    added to the DocType later cannot appear here by accident.

    `footer_menu` is a menu KEY, not a tree. Resolving it is
    `cms.get_public_menu`'s job, exactly as the authenticated shell resolves
    `get_config`'s key through `cms.get_menu`.
    """

    try:
        settings = get_store_settings()

        data = {field: (settings.get(field) or None)
                for field in PUBLIC_CONFIG_FIELDS}

        # The fields that are attachments rather than text. Re-checked at
        # publication because this response is read by anyone on the internet.
        for field in PUBLIC_FILE_FIELDS:
            data[field] = public_logo_url(data.get(field))

        return success_response(data, notice="Public store config loaded")

    except Exception:
        return server_error("Get Public Store Config API",
                            "Failed to load store config")


@frappe.whitelist(allow_guest=True, methods=["GET"])
@yob_api
def get_public_menu(menu_key=None):
    """One menu the merchant has PUBLISHED TO THE PUBLIC, for the signed-out shell.

    WHY NOT JUST OPEN `cms.get_menu`
    --------------------------------
    `cms.get_menu` is application-gated and answers for ANY enabled menu. Taking
    its authorisation away would publish the header menu -- the merchant's whole
    category navigation -- to anyone who guessed a key, which is a larger change
    than the footer needs.

    So this endpoint reuses the same resolver and the same DTO, and narrows WHICH
    menus it will answer for: only a menu the merchant has explicitly designated
    public, which today means the one selected as `YOB Store Settings.footer_menu`.
    The caller still passes a key -- the client proposes, the server authorises --
    and anything else is refused.

    Everything else is the existing projection, unchanged: enabled menu, enabled
    items, enabled parents, destinations that still resolve, merchant ordering,
    public slugs only, and an unpublished Storefront Page silently dropped rather
    than advertised. A key that is not public, a disabled menu and a menu that
    does not exist all answer the same `menu_not_found`, so this cannot be used
    to enumerate which menus a merchant has.
    """

    if not menu_key:
        return error_response(
            VALIDATION_FAILED, "Menu key is required.", field="menu_key",
            status_code=HTTP_UNPROCESSABLE)

    try:
        from yob_storefront.services.navigation_service import get_menu_tree

        if menu_key not in public_menu_keys():
            # Deliberately the same refusal a disabled or missing menu gets.
            return error_response(
                MENU_NOT_FOUND, "Menu not found.", field="menu_key",
                status_code=HTTP_NOT_FOUND)

        menu, items = get_menu_tree(menu_key)

        if not menu:
            return error_response(
                MENU_NOT_FOUND, "Menu not found.", field="menu_key",
                status_code=HTTP_NOT_FOUND)

        return success_response(
            {"key": menu.menu_key, "label": menu.menu_name, "items": items},
            notice="Menu loaded")

    except Exception:
        return server_error("Get Public Menu Error", "Failed to load the menu")


def public_menu_keys() -> set:
    """Which menus an anonymous visitor may resolve.

    One rule, in one place: a menu is public because the merchant PUT IT IN THE
    PUBLIC SHELL, never because a client asked for it. Today the storefront has
    exactly one such slot, so this is the configured footer menu; a second
    public slot becomes one more entry here and nothing else changes.
    """

    settings = get_store_settings()

    return {key for key in (settings.get("footer_menu"),) if key}


# ---------------- PUBLIC PAGES ----------------

@frappe.whitelist(allow_guest=True, methods=["GET"])
@yob_api
def get_public_page(slug=None):
    """A published storefront page for an UNAUTHENTICATED visitor (Phase 35A).

    WHY A SECOND ENDPOINT, AND NOT `get_page`
    -----------------------------------------
    `get_page` is gated by `require_application(STOREFRONT_APP,
    profile_doctype="Customer")` -- it answers for a signed-in buyer and prices
    Product Grids for them. Privacy Policy and Terms & Conditions must be
    readable by somebody who has never logged in, which that endpoint cannot do
    and must not be weakened to do. So the authenticated contract is untouched
    and this one is deliberately narrower in every direction:

    * no application access, no Customer, no `auth_context`;
    * published pages only, exactly as before -- an unpublished page and an
      unknown slug are one answer, `page_not_found`, so a Guest cannot use the
      difference to discover which drafts exist;
    * customer-scoped blocks are dropped by type before projection;
    * the projection is an explicit DTO (`slug`, `title`, `meta_title`,
      `meta_description`, `blocks`) built by `content_service`, never a
      `doc.as_dict()`, so no Desk metadata, owner, timestamp or docname leaves.

    Guest gains NO DocType permission from this. The server reads the page on
    the caller's behalf and hands back a projection, which is the same boundary
    the public payment page uses.
    """

    if not slug:
        return error_response(
            VALIDATION_FAILED, "Page slug is required.", field="slug",
            status_code=HTTP_UNPROCESSABLE)

    try:
        from yob_storefront.services.content_service import public_page

        page = public_page(slug)

        if not page:
            return error_response(
                PAGE_NOT_FOUND, "Page not found.", field="slug",
                status_code=HTTP_NOT_FOUND)

        return success_response(page, notice="Page loaded")

    except Exception:
        return server_error("Get Public Page Error", "Failed to load the page")


# ---------------- SYSTEM ROUTE CONTENT ----------------

@frappe.whitelist(methods=["GET"])
@yob_api
@require_application(STOREFRONT_APP, profile_doctype="Customer")
def get_route_content(route_key=None, auth_context=None):
    """Merchant content for ONE application page, every slot in one request.

    Angular asks once per route and distributes the answer to its own
    `<yob-content-slot>`s. A request per slot would multiply round trips by the
    number of positions on the page and would price a Product Grid in isolation,
    losing the per-route grid budget that keeps the response bounded.

    Every declared slot is returned, empty ones included, so a client can render
    `slots` without first asking whether a key exists.

    Requires the storefront Customer for the same reason `get_page` does: a slot
    may hold a Product Grid, and a grid is priced through the buyer's own
    `SellingContext`. The hydrated response is therefore customer-specific and
    must never be cached across customers.
    """

    if not route_key:
        return error_response(
            VALIDATION_FAILED, "Route is required.", field="route_key",
            status_code=HTTP_UNPROCESSABLE)

    try:
        from yob_storefront.services.content_service import route_content
        from yob_storefront.utils.system_slots import is_route

        if not is_route(route_key):
            # Deliberately NOT resolved to a neighbouring route: silently serving
            # `catalog` content to a client that asked for `catalouge` would hide
            # the client's bug and merchandise the wrong page.
            return error_response(
                CONTENT_ROUTE_UNKNOWN,
                "That is not an application route that can hold content.",
                field="route_key", status_code=HTTP_UNPROCESSABLE)

        customer = get_storefront_customer(auth_context)

        return success_response(route_content(route_key, customer),
                                notice="Route content loaded")

    except Exception:
        return server_error("Get Route Content Error", "Failed to load route content")
