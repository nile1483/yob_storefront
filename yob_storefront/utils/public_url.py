# Copyright (c) 2026, YOB and Shayona
"""The canonical customer-facing storefront origin, and the ONE place a public
payment link is built.

WHY THIS EXISTS
---------------
A payment link emailed to a customer must point at the storefront, not at
whichever host happened to create the Payment Request. ERPNext's own
`Payment Request.payment_url` is built by the gateway controller with
`frappe.utils.get_url()`, whose precedence is

    conf.host_name -> the CURRENT REQUEST's host -> protocol + site name

so a link generated in Desk carries the Desk host. That is the defect this
module removes, and it is why nothing here may ever consult the request.

WHAT THIS IS NOT
----------------
`public_base_url` is a LINK setting, not a security setting. The access
controls stay exactly where they are:

    YOB Application.domains          which Host a request may arrive through
    YOB Application.allowed_origins  which browser Origin may call the API

Those are legitimately plural -- this bench lists three dev origins including
`http://localhost:4200` -- so "the first allowed origin" is not a canonical
public URL and must never be used as one. `YOB Store Settings.store_domain` is
not it either: it is a scheme-less host published through `cms.get_config`, and
inferring `https://` from a bare host is precisely the guess
`is_origin_allowed` refuses by design.

PRECEDENCE
----------
    site_config.json  "yob_public_base_url"      (per-deployment override)
    YOB Store Settings.public_base_url           (the configured value)

The site-config override exists for the same reason `yob_auth_otp_secret` and
`yob_auth_original_host_header` do: a staging clone of a production database
must be able to send its own links without editing shared document data.
"""

from urllib.parse import urlsplit

import frappe
from frappe import _

#: site_config.json key that overrides the stored setting.
SITE_CONFIG_KEY = "yob_public_base_url"

#: The public payment route. Angular owns the route; this is the one place the
#: backend names it, so a change is a single edit rather than a grep.
PAYMENT_PATH = "payment"

#: Schemes a browser can be sent to.
ALLOWED_SCHEMES = ("http", "https")

#: Hosts for which plain http is unremarkable. Anything else gets a warning on
#: save -- a warning, not a refusal, because a private network deployment may
#: legitimately terminate TLS elsewhere.
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1", "0.0.0.0")


def normalize_public_base_url(value: str | None) -> str:
    """Validate and canonicalise a configured public base URL.

    Returns the canonical form (no trailing slash), or "" when nothing is
    configured. Raises ``frappe.ValidationError`` for anything that is not a
    complete, path-less http(s) origin.

    Deliberately strict. A value that is *almost* a URL is the dangerous case:
    a bare host would have to be given a scheme, a path would be silently
    concatenated with `/payment/<token>`, and a query or fragment would break
    the link in a way that only shows up in a customer's browser.
    """

    value = (value or "").strip()

    if not value:
        return ""

    # A scheme-relative `//host` is not an absolute URL: a browser resolves it
    # against the current page, so it is exactly as unusable as a bare host.
    if value.startswith("//"):
        frappe.throw(
            _("Public Base URL must include a scheme, for example https://order.example.com"),
            frappe.ValidationError,
        )

    try:
        parts = urlsplit(value)
    except ValueError:
        frappe.throw(_("Public Base URL is not a valid URL."), frappe.ValidationError)

    scheme = (parts.scheme or "").lower()

    if not scheme:
        frappe.throw(
            _("Public Base URL must include a scheme, for example https://order.example.com"),
            frappe.ValidationError,
        )

    if scheme not in ALLOWED_SCHEMES:
        frappe.throw(
            _("Public Base URL must use http or https, not {0}.").format(scheme),
            frappe.ValidationError,
        )

    if parts.username or parts.password:
        frappe.throw(
            _("Public Base URL must not contain credentials."), frappe.ValidationError
        )

    if parts.query:
        frappe.throw(_("Public Base URL must not contain a query string."), frappe.ValidationError)

    if parts.fragment:
        frappe.throw(_("Public Base URL must not contain a fragment."), frappe.ValidationError)

    # A single trailing slash is how administrators paste a browser URL, so it
    # is normalised away rather than refused. Any other path is a mistake:
    # `https://host/shop` + `/payment/<token>` would drop the `/shop`.
    path = (parts.path or "").rstrip("/")

    if path:
        frappe.throw(
            _("Public Base URL must not contain a path. Found {0}.").format(parts.path),
            frappe.ValidationError,
        )

    try:
        port = parts.port
    except ValueError:
        frappe.throw(_("Public Base URL has an invalid port."), frappe.ValidationError)

    host = (parts.hostname or "").lower().rstrip(".")

    if not host:
        frappe.throw(_("Public Base URL must include a host."), frappe.ValidationError)

    return f"{scheme}://{host}:{port}" if port else f"{scheme}://{host}"


def is_insecure_public_host(url: str) -> bool:
    """True when an http URL points somewhere that is not obviously local.

    Used to warn on save. Not an error: TLS may terminate at a load balancer,
    and a private deployment may have its own reasons.
    """

    if not url:
        return False

    parts = urlsplit(url)

    if (parts.scheme or "").lower() != "http":
        return False

    host = (parts.hostname or "").lower()

    return not (host in LOCAL_HOSTS or host.endswith(".localhost") or host.endswith(".local"))


def configured_public_base_url() -> str:
    """The canonical public origin for this site, or "" when unset.

    Never reads the current request, `frappe.conf.host_name`,
    `YOB Application.domains`, `allowed_origins` or `store_domain`. A Desk-created
    link and a storefront-created link must be byte-identical.
    """

    override = str(frappe.conf.get(SITE_CONFIG_KEY) or "").strip()

    if override:
        return normalize_public_base_url(override)

    stored = frappe.db.get_single_value("YOB Store Settings", "public_base_url")

    return normalize_public_base_url(stored)


def public_payment_url(token: str) -> str:
    """``<public_base_url>/payment/<token>`` -- the only public link builder.

    Raises when the origin is not configured, because a half-built link is
    worse than a refusal: it would be copied, sent to a customer and fail
    silently in their browser.
    """

    token = (token or "").strip()

    if not token:
        frappe.throw(_("A payment token is required to build a payment link."),
                     frappe.ValidationError)

    base = configured_public_base_url()

    if not base:
        frappe.throw(
            _("Set Public Base URL in YOB Store Settings before generating a payment link."),
            frappe.ValidationError,
        )

    return f"{base}/{PAYMENT_PATH}/{token}"
