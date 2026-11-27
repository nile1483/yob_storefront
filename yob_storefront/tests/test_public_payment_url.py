# Copyright (c) 2026, YOB and Shayona
"""The canonical public payment URL (Phase 34A).

THE DEFECT THIS CLOSES
----------------------
ERPNext builds `Payment Request.payment_url` through the gateway controller and
`frappe.utils.get_url()`, whose host precedence is `conf.host_name` -> the
CURRENT REQUEST's host -> the site name. A payment link generated in Desk
therefore carried the Desk host, which is not where the customer's storefront
lives.

`utils.public_url` removes the request from the equation entirely. The decisive
test here is `test_the_url_ignores_the_request_host_and_conf_host_name`: it
installs a request whose Host header is a Desk host, sets `conf.host_name` to a
third value, and proves the generated link still comes from the configured
storefront origin.

`public_base_url` is a LINK setting. It is deliberately NOT derived from
`store_domain` (a scheme-less host, published through `cms.get_config`), from
`YOB Application.domains` or from `allowed_origins` -- those are access
controls, legitimately plural, and this bench's `allowed_origins` includes
`http://localhost:4200`, which must never be emailed to a customer.
"""

import unittest
from unittest.mock import patch

import frappe

from yob_storefront.utils import public_url
from yob_storefront.utils.public_url import (
    configured_public_base_url,
    is_insecure_public_host,
    normalize_public_base_url,
    public_payment_url,
)

SETTINGS = "YOB Store Settings"


class PublicBaseUrlValidationCase(unittest.TestCase):
    """`normalize_public_base_url` -- what is accepted, and what is refused."""

    def test_a_complete_https_origin_is_kept(self):
        self.assertEqual(
            normalize_public_base_url("https://order.shayona360.com"),
            "https://order.shayona360.com")

    def test_a_trailing_slash_is_normalised_away(self):
        """Administrators paste browser URLs; one trailing slash is not a mistake."""

        self.assertEqual(
            normalize_public_base_url("https://order.shayona360.com/"),
            "https://order.shayona360.com")
        self.assertEqual(
            normalize_public_base_url("https://order.shayona360.com///"),
            "https://order.shayona360.com")

    def test_scheme_and_host_are_lowercased_and_a_trailing_dot_dropped(self):
        self.assertEqual(
            normalize_public_base_url("HTTPS://Order.Shayona360.COM."),
            "https://order.shayona360.com")

    def test_an_explicit_port_is_preserved(self):
        self.assertEqual(normalize_public_base_url("http://localhost:4200"),
                         "http://localhost:4200")

    def test_http_on_localhost_is_accepted(self):
        self.assertEqual(normalize_public_base_url("http://localhost"),
                         "http://localhost")

    def test_blank_means_not_configured_rather_than_invalid(self):
        for value in (None, "", "   "):
            with self.subTest(value=value):
                self.assertEqual(normalize_public_base_url(value), "")

    # ------------------------------------------------------------- refusals

    def test_a_bare_host_is_refused(self):
        """The scheme is never guessed -- the same rule `is_origin_allowed` applies."""

        for value in ("order.shayona360.com", "storefront.local",
                      "order.shayona360.com:8080"):
            with self.subTest(value=value):
                with self.assertRaises(frappe.ValidationError):
                    normalize_public_base_url(value)

    def test_a_scheme_relative_url_is_refused(self):
        with self.assertRaises(frappe.ValidationError):
            normalize_public_base_url("//order.shayona360.com")

    def test_a_non_browser_scheme_is_refused(self):
        for value in ("ftp://order.shayona360.com", "javascript:alert(1)",
                      "file:///etc/passwd"):
            with self.subTest(value=value):
                with self.assertRaises(frappe.ValidationError):
                    normalize_public_base_url(value)

    def test_a_path_is_refused(self):
        """`https://host/shop` + `/payment/<token>` would silently drop `/shop`."""

        with self.assertRaises(frappe.ValidationError):
            normalize_public_base_url("https://order.shayona360.com/shop")

    def test_a_query_or_fragment_is_refused(self):
        for value in ("https://order.shayona360.com?a=1",
                      "https://order.shayona360.com#top"):
            with self.subTest(value=value):
                with self.assertRaises(frappe.ValidationError):
                    normalize_public_base_url(value)

    def test_embedded_credentials_are_refused(self):
        with self.assertRaises(frappe.ValidationError):
            normalize_public_base_url("https://user:pass@order.shayona360.com")

    def test_an_invalid_port_is_refused(self):
        with self.assertRaises(frappe.ValidationError):
            normalize_public_base_url("https://order.shayona360.com:notaport")

    def test_a_scheme_with_no_host_is_refused(self):
        with self.assertRaises(frappe.ValidationError):
            normalize_public_base_url("https://")

    # ------------------------------------------------------- https advisory

    def test_plain_http_off_localhost_is_flagged_but_not_refused(self):
        self.assertTrue(is_insecure_public_host("http://order.shayona360.com"))
        self.assertFalse(is_insecure_public_host("https://order.shayona360.com"))
        self.assertFalse(is_insecure_public_host("http://localhost:4200"))
        self.assertFalse(is_insecure_public_host("http://storefront.local"))
        self.assertFalse(is_insecure_public_host(""))


class PublicPaymentUrlCase(unittest.TestCase):
    """Resolution precedence and the one link builder."""

    BASE = "https://order.shayona360.com"
    TOKEN = "Qm9ndXNUb2tlbl9mb3JfdGVzdHNfb25seQ"

    def setUp(self):
        frappe.set_user("Administrator")
        self.addCleanup(frappe.db.rollback)
        self.addCleanup(frappe.clear_cache)
        self._set_stored(self.BASE)

    def _set_stored(self, value):
        frappe.db.set_single_value(SETTINGS, "public_base_url", value)
        frappe.clear_cache(doctype=SETTINGS)

    def test_the_stored_setting_is_used(self):
        self.assertEqual(configured_public_base_url(), self.BASE)

    def test_the_site_config_override_wins(self):
        with patch.dict(frappe.conf, {public_url.SITE_CONFIG_KEY:
                                      "https://staging.example.com"}):
            self.assertEqual(configured_public_base_url(),
                             "https://staging.example.com")

    def test_the_override_is_held_to_the_same_rule(self):
        with patch.dict(frappe.conf, {public_url.SITE_CONFIG_KEY: "not-a-url"}):
            with self.assertRaises(frappe.ValidationError):
                configured_public_base_url()

    def test_an_unconfigured_site_answers_blank(self):
        self._set_stored("")
        with patch.dict(frappe.conf, {public_url.SITE_CONFIG_KEY: ""}):
            self.assertEqual(configured_public_base_url(), "")

    def test_the_link_is_base_plus_payment_plus_token(self):
        self.assertEqual(public_payment_url(self.TOKEN),
                         f"{self.BASE}/payment/{self.TOKEN}")

    def test_a_link_cannot_be_built_without_configuration(self):
        """A half-built link would be copied and emailed; refusing is safer."""

        self._set_stored("")
        with patch.dict(frappe.conf, {public_url.SITE_CONFIG_KEY: ""}):
            with self.assertRaises(frappe.ValidationError):
                public_payment_url(self.TOKEN)

    def test_a_blank_token_is_refused(self):
        for token in (None, "", "  "):
            with self.subTest(token=token):
                with self.assertRaises(frappe.ValidationError):
                    public_payment_url(token)

    # ------------------------------------------------- THE regression test

    def test_the_url_ignores_the_request_host_and_conf_host_name(self):
        """Neither the Desk request nor Frappe's own host setting may leak in.

        This is the defect: `frappe.utils.get_url()` prefers `conf.host_name`
        and then the CURRENT REQUEST's host, which is why a Desk-created
        `Payment Request.payment_url` pointed at the Desk.
        """

        from werkzeug.test import EnvironBuilder
        from werkzeug.wrappers import Request

        original_request = getattr(frappe.local, "request", None)
        self.addCleanup(setattr, frappe.local, "request", original_request)

        frappe.local.request = Request(EnvironBuilder(
            path="/desk/payment-request/ACC-PRQ-2026-00001",
            headers={"Host": "erp-desk.internal.example"},
        ).get_environ())

        with patch.dict(frappe.conf, {"host_name": "https://conf-host.example"}):
            url = public_payment_url(self.TOKEN)

        self.assertEqual(url, f"{self.BASE}/payment/{self.TOKEN}")
        self.assertNotIn("erp-desk.internal.example", url)
        self.assertNotIn("conf-host.example", url)

    def test_the_builder_does_not_read_the_security_settings(self):
        """`domains` / `allowed_origins` / `store_domain` are different concerns.

        A source scan, because the risk is a future author reaching for the
        nearest host-shaped value rather than the configured one.
        """

        import inspect

        source = inspect.getsource(public_url)

        for forbidden in ("allowed_origins", "store_domain", "get_url(",
                          "request.host", "get_original_host"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source.split('"""')[-1])


class StoreSettingsValidationCase(unittest.TestCase):
    """The Single persists the canonical form, or refuses the value."""

    def setUp(self):
        frappe.set_user("Administrator")
        self.addCleanup(frappe.db.rollback)
        self.addCleanup(frappe.clear_cache)

    def test_saving_stores_the_canonical_form(self):
        settings = frappe.get_single(SETTINGS)
        settings.public_base_url = "HTTPS://Order.Example.com/"
        settings.save(ignore_permissions=True)

        self.assertEqual(
            frappe.db.get_single_value(SETTINGS, "public_base_url"),
            "https://order.example.com")

    def test_saving_an_invalid_value_is_refused(self):
        settings = frappe.get_single(SETTINGS)
        settings.public_base_url = "order.example.com"

        with self.assertRaises(frappe.ValidationError):
            settings.save(ignore_permissions=True)

    def test_the_field_exists_on_the_doctype(self):
        field = frappe.get_meta(SETTINGS).get_field("public_base_url")

        self.assertIsNotNone(field, "run bench migrate")
        self.assertEqual(field.fieldtype, "Data")


if __name__ == "__main__":
    unittest.main()
