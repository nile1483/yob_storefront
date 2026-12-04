# Copyright (c) 2026, YOB and Shayona
"""Storefront branding, footer and public pages (Phase 35A).

WHAT THIS PHASE ACTUALLY ADDED, AND WHAT IT DELIBERATELY DID NOT
----------------------------------------------------------------
Three of the four objectives were already satisfied by existing facilities, and
the tests below pin that rather than re-implementing anything:

* the LOGO already existed as `YOB Store Settings.store_logo` and already
  reached clients through `cms.get_config`. Nothing was added but a private-file
  guard and the coverage that was missing;
* the FOOTER MENU reuses `YOB Storefront Menu` and `cms.get_menu` unchanged --
  the Menu autonames on `menu_key`, so a Link field names the public key
  directly and no footer-specific menu API exists;
* MENU -> PAGE linking already worked: `Storefront Page` is an existing Menu Item
  destination type.

What is new is `footer_copyright`, `footer_menu`, and ONE guest endpoint --
`cms.get_public_page` -- because `cms.get_page` requires storefront application
access AND a Customer profile, which a visitor reading a privacy policy does not
have and must not need.
"""

import inspect
import unittest

import frappe

SETTINGS = "YOB Store Settings"


class BrandingBase(unittest.TestCase):
    """No seed data: nothing here prices anything."""

    def setUp(self):
        frappe.set_user("Administrator")

        from yob_storefront.api import cms as cms_api

        self.cms = cms_api
        self.settings = frappe.get_single(SETTINGS)

    def tearDown(self):
        frappe.db.rollback()
        frappe.clear_cache()

    # ----------------------------------------------------------- fixtures

    def set_settings(self, **values):
        doc = frappe.get_single(SETTINGS)
        for field, value in values.items():
            doc.set(field, value)
        doc.flags.ignore_mandatory = True
        doc.save(ignore_permissions=True)
        frappe.clear_cache()
        return doc

    def attachment(self, name, private=0):
        """A REAL File row, because publication now verifies the attachment."""

        return frappe.get_doc({
            "doctype": "File", "file_name": name, "is_private": private,
            "content": "not-really-an-image",
        }).insert(ignore_permissions=True)

    def public_logo(self, name="p35-logo.png"):
        return self.attachment(name).file_url

    def make_menu(self, key, enabled=1):
        return frappe.get_doc({
            "doctype": "YOB Storefront Menu", "menu_key": key,
            "menu_name": key.replace("-", " ").title(), "enabled": enabled,
        }).insert(ignore_permissions=True)

    def make_node(self, menu, label, item_type, **kw):
        doc = {"doctype": "YOB Storefront Menu Item", "menu": menu,
               "label": label, "item_type": item_type}
        doc.update(kw)
        return frappe.get_doc(doc).insert(ignore_permissions=True)

    def make_block(self, block_type, **kw):
        doc = {"doctype": "YOB Storefront Block",
               "block_name": kw.pop("block_name", f"_P35 {block_type}"),
               "block_type": block_type}
        doc.update(kw)
        return frappe.get_doc(doc).insert(ignore_permissions=True)

    def make_page(self, slug, enabled=1, blocks=None, **kw):
        doc = {"doctype": "YOB Storefront Page", "slug": slug,
               "title": kw.pop("title", "Privacy Policy"), "enabled": enabled,
               "blocks": blocks or []}
        doc.update(kw)
        return frappe.get_doc(doc).insert(ignore_permissions=True)

    # ------------------------------------------------------------- the wire

    def config(self):
        frappe.clear_cache()
        return inspect.unwrap(self.cms.get_config)(auth_context={})

    def menu(self, key):
        frappe.clear_cache()
        return inspect.unwrap(self.cms.get_menu)(auth_context={}, menu_key=key)

    def public_page(self, slug):
        frappe.clear_cache()
        return inspect.unwrap(self.cms.get_public_page)(slug=slug)

    def public_config(self):
        frappe.clear_cache()
        return inspect.unwrap(self.cms.get_public_config)()

    def public_menu(self, key):
        frappe.clear_cache()
        return inspect.unwrap(self.cms.get_public_menu)(menu_key=key)

    @staticmethod
    def payload(response):
        return response["data"]

    @staticmethod
    def error_code(response):
        return response["errors"][0]["code"]


# =========================================================
# LOGO -- already supported; this is the coverage that was missing
# =========================================================

class StoreLogoCase(BrandingBase):
    def test_the_logo_field_already_exists_and_is_an_image_attachment(self):
        """No duplicate branding field was introduced."""

        meta = frappe.get_meta(SETTINGS)
        field = meta.get_field("store_logo")

        self.assertIsNotNone(field, "the pre-existing store_logo field disappeared")
        self.assertEqual(field.fieldtype, "Attach Image")

        self.assertIsNone(meta.get_field("storefront_logo"),
                          "a duplicate logo field was added beside store_logo")

    def test_the_configured_logo_reaches_clients_through_get_config(self):
        logo = self.public_logo()
        self.set_settings(store_logo=logo)

        self.assertEqual(self.payload(self.config())["store_logo"], logo)

    def test_the_published_logo_is_a_site_relative_path(self):
        """No absolute production host is stored or returned.

        A stored origin would be wrong the moment the storefront is served from
        another domain, and it is exactly what `public_base_url` exists for.
        """

        self.set_settings(store_logo=self.public_logo("p35-relative.png"))
        logo = self.payload(self.config())["store_logo"]

        self.assertTrue(logo.startswith("/"))
        self.assertNotIn("://", logo)

    def test_a_blank_logo_publishes_nothing_and_leaves_the_fallback_to_the_client(self):
        self.set_settings(store_logo=None)

        self.assertIsNone(self.payload(self.config())["store_logo"])

    def test_a_private_file_cannot_be_published_as_the_logo(self):
        """The storefront logo is shown to Guest; a private File never can be."""

        private = frappe.get_doc({
            "doctype": "File", "file_name": "p35-private-logo.png",
            "is_private": 1, "content": "not-really-an-image",
        }).insert(ignore_permissions=True)

        self.assertTrue(private.file_url.startswith("/private/"))

        with self.assertRaises(frappe.ValidationError):
            self.set_settings(store_logo=private.file_url)

    def test_a_public_file_is_accepted_as_the_logo(self):
        public = frappe.get_doc({
            "doctype": "File", "file_name": "p35-public-logo.png",
            "is_private": 0, "content": "not-really-an-image",
        }).insert(ignore_permissions=True)

        self.set_settings(store_logo=public.file_url)

        self.assertEqual(self.payload(self.config())["store_logo"], public.file_url)


# =========================================================
# FOOTER COPYRIGHT
# =========================================================

class FooterCopyrightCase(BrandingBase):
    TEXT = "© {year} Shayona Technology. All rights reserved."

    def test_the_configured_text_is_stored_and_published(self):
        self.set_settings(footer_copyright=self.TEXT)

        self.assertEqual(self.payload(self.config())["footer_copyright"], self.TEXT)

    def test_the_year_token_is_preserved_literally_for_the_frontend(self):
        """The server stores a string; it does not render a date.

        Resolving `{year}` here would bake the server's clock and timezone into
        a cached config, and the storefront already knows what year it is.
        """

        self.set_settings(footer_copyright=self.TEXT)
        published = self.payload(self.config())["footer_copyright"]

        self.assertIn("{year}", published)
        self.assertNotIn(str(frappe.utils.now_datetime().year), published)

    def test_a_blank_copyright_is_allowed_and_publishes_null(self):
        self.set_settings(footer_copyright=None)

        self.assertIsNone(self.payload(self.config())["footer_copyright"])


# =========================================================
# FOOTER MENU -- the existing menu model, nothing new
# =========================================================

class FooterMenuCase(BrandingBase):
    def test_the_setting_links_to_the_existing_menu_doctype(self):
        field = frappe.get_meta(SETTINGS).get_field("footer_menu")

        self.assertIsNotNone(field)
        self.assertEqual(field.fieldtype, "Link")
        self.assertEqual(field.options, "YOB Storefront Menu",
                         "the footer must reuse the one menu model")

    def test_the_published_value_is_the_key_the_existing_menu_api_takes(self):
        """`cms.get_menu(menu_key)` serves the footer with no new endpoint."""

        footer = self.make_menu("p35-footer")
        self.set_settings(footer_menu=footer.name)

        published = self.payload(self.config())["footer_menu"]

        self.assertEqual(published, "p35-footer")

        resolved = self.menu(published)
        self.assertEqual(self.payload(resolved)["key"], "p35-footer")

    def test_the_footer_menu_is_independent_of_the_header_menu(self):
        header = self.make_menu("p35-header")
        footer = self.make_menu("p35-footer")

        self.make_node(header.name, "Catalog", "Catalog")
        self.make_node(footer.name, "Privacy Policy", "Storefront Page",
                       storefront_page=self.make_page("privacy-policy").name)

        self.set_settings(footer_menu=footer.name)

        header_labels = [i["label"] for i in self.payload(self.menu("p35-header"))["items"]]
        footer_labels = [i["label"] for i in self.payload(self.menu("p35-footer"))["items"]]

        self.assertEqual(header_labels, ["Catalog"])
        self.assertEqual(footer_labels, ["Privacy Policy"])
        self.assertEqual(set(header_labels) & set(footer_labels), set())

    def test_menu_item_order_is_preserved(self):
        footer = self.make_menu("p35-footer")

        for sequence, label in enumerate(("Privacy Policy", "Terms & Conditions",
                                          "About Us", "Contact Us")):
            self.make_node(footer.name, label, "External URL",
                           external_url=f"/{sequence}", sequence=sequence)

        self.set_settings(footer_menu=footer.name)

        labels = [i["label"] for i in self.payload(self.menu("p35-footer"))["items"]]

        self.assertEqual(
            labels,
            ["Privacy Policy", "Terms & Conditions", "About Us", "Contact Us"])

    def test_a_blank_footer_menu_is_allowed(self):
        self.set_settings(footer_menu=None)

        self.assertIsNone(self.payload(self.config())["footer_menu"])

    def test_a_disabled_footer_menu_publishes_nothing_to_render(self):
        """Publishing stays the existing resolver's decision, not a new rule."""

        footer = self.make_menu("p35-footer", enabled=0)
        self.set_settings(footer_menu=footer.name)

        self.assertEqual(self.payload(self.config())["footer_menu"], "p35-footer")
        self.assertEqual(self.error_code(self.menu("p35-footer")), "menu_not_found")


# =========================================================
# MENU -> PUBLIC PAGE, on the existing destination model
# =========================================================

class FooterMenuLinksToLegalPageCase(BrandingBase):
    def test_storefront_page_is_an_existing_destination_type(self):
        """No new destination type was needed, so none was added."""

        options = frappe.get_meta("YOB Storefront Menu Item").get_field("item_type").options

        self.assertIn("Storefront Page", options.split("\n"))

    def test_a_footer_item_resolves_to_the_legal_page_slug(self):
        page = self.make_page("privacy-policy", title="Privacy Policy")
        footer = self.make_menu("p35-footer")
        self.make_node(footer.name, "Privacy Policy", "Storefront Page",
                       storefront_page=page.name)

        item = self.payload(self.menu("p35-footer"))["items"][0]
        destination = item["destination"]

        self.assertEqual(destination["type"], "storefront_page")
        self.assertEqual(destination["target"], "privacy-policy")
        self.assertFalse(destination["external"])

        # Database identity stays on the server: the client gets the public slug.
        self.assertNotIn("storefront_page", set(destination) - {"type"})
        self.assertEqual(set(destination), {"type", "target", "href", "external",
                                            "open_in_new_tab"})

    def test_an_unpublished_page_is_dropped_from_the_footer_menu(self):
        """A Menu Item must never be a way to advertise unpublished content."""

        page = self.make_page("draft-policy", enabled=0)
        footer = self.make_menu("p35-footer")
        self.make_node(footer.name, "Draft Policy", "Storefront Page",
                       storefront_page=page.name)

        self.assertEqual(self.payload(self.menu("p35-footer"))["items"], [])


# =========================================================
# PUBLIC PAGE ENDPOINT
# =========================================================

class PublicPageCase(BrandingBase):
    APPROVED_KEYS = {"slug", "title", "meta_title", "meta_description", "blocks"}

    def legal_page(self, slug="privacy-policy", enabled=1):
        block = self.make_block(
            "Rich Text", block_name=f"_P35 Policy {slug}",
            content_title="Privacy Policy", content="<p>We respect your data.</p>")

        return self.make_page(
            slug, enabled=enabled, title="Privacy Policy",
            meta_title="Privacy Policy | YOB", meta_description="How we handle data.",
            blocks=[{"block": block.name, "sequence": 0, "enabled": 1}])

    def test_a_published_page_resolves(self):
        self.legal_page()

        page = self.payload(self.public_page("privacy-policy"))

        self.assertEqual(page["slug"], "privacy-policy")
        self.assertEqual(page["title"], "Privacy Policy")
        self.assertEqual(page["meta_title"], "Privacy Policy | YOB")
        self.assertEqual(page["meta_description"], "How we handle data.")
        self.assertEqual(page["blocks"][0]["type"], "rich_text")
        self.assertIn("We respect your data.", page["blocks"][0]["html"])

    def test_the_dto_carries_only_approved_keys(self):
        """An explicit projection, never `doc.as_dict()`."""

        self.legal_page()

        page = self.payload(self.public_page("privacy-policy"))

        self.assertEqual(set(page), self.APPROVED_KEYS)

        for leaked in ("name", "owner", "creation", "modified", "modified_by",
                       "docstatus", "doctype", "idx", "enabled"):
            self.assertNotIn(leaked, page, f"Desk metadata {leaked} leaked")

    def test_an_unpublished_page_is_not_found(self):
        self.legal_page(slug="draft-policy", enabled=0)

        response = self.public_page("draft-policy")

        self.assertEqual(self.error_code(response), "page_not_found")

    def test_an_unknown_route_is_not_found(self):
        self.assertEqual(self.error_code(self.public_page("no-such-page")),
                         "page_not_found")

    def test_unpublished_and_unknown_are_indistinguishable(self):
        """Otherwise the endpoint enumerates which drafts exist."""

        self.legal_page(slug="draft-policy", enabled=0)

        draft = self.public_page("draft-policy")
        missing = self.public_page("no-such-page")

        self.assertEqual(self.error_code(draft), self.error_code(missing))
        self.assertEqual(draft["errors"][0]["detail"], missing["errors"][0]["detail"])

    def test_a_missing_slug_is_a_validation_error(self):
        self.assertEqual(self.error_code(self.public_page(None)), "validation_failed")

    def test_customer_scoped_blocks_are_never_published_to_a_visitor(self):
        """A Product Grid on a public page is dropped, not priced for nobody."""

        from yob_storefront.services import content_service

        self.assertIn("product_grid", content_service.CUSTOMER_SCOPED_BLOCK_TYPES)
        self.assertIn("target_progress", content_service.CUSTOMER_SCOPED_BLOCK_TYPES)
        self.assertNotIn("product_grid", content_service.PUBLIC_BLOCK_TYPES)
        self.assertNotIn("target_progress", content_service.PUBLIC_BLOCK_TYPES)

        category = frappe.get_doc({
            "doctype": "Category", "category_name": "p35-cat", "slug": "p35-cat",
            "is_group": 0, "is_active": 1}).insert(ignore_permissions=True)

        prose = self.make_block("Rich Text", block_name="_P35 Prose",
                                content="<p>Policy text.</p>")
        grid = self.make_block("Product Grid", block_name="_P35 Grid",
                               storefront_category=category.name, item_limit=4)

        self.make_page("mixed-policy", title="Mixed", blocks=[
            {"block": prose.name, "sequence": 0, "enabled": 1},
            {"block": grid.name, "sequence": 1, "enabled": 1},
        ])

        page = self.payload(self.public_page("mixed-policy"))
        types = [b["type"] for b in page["blocks"]]

        self.assertEqual(types, ["rich_text"],
                         "a customer-scoped block reached an anonymous visitor")

    def test_the_authenticated_page_endpoint_is_unchanged(self):
        """Phase 35A restricts the new route only; the old one keeps every type."""

        from yob_storefront.services import content_service

        self.assertEqual(
            inspect.signature(content_service.get_page).parameters["allowed_types"].default,
            None,
            "the authenticated projection started filtering block types")


class PublicPageBoundaryCase(BrandingBase):
    """Guest reaches content through this endpoint and nothing else."""

    def test_the_endpoint_is_guest_whitelisted_without_application_access(self):
        """Whitelisted for Guest, and carrying no application gate."""

        import ast
        import pathlib

        source = (pathlib.Path(frappe.get_app_path("yob_storefront"))
                  / "api" / "cms.py").read_text()

        node = next(n for n in ast.parse(source).body
                    if isinstance(n, ast.FunctionDef) and n.name == "get_public_page")

        decorators = [ast.unparse(d) for d in node.decorator_list]

        self.assertTrue(any("allow_guest=True" in d for d in decorators),
                        "the public page endpoint is not guest-accessible")
        self.assertFalse(any("require_application" in d for d in decorators),
                         "a guest endpoint cannot also demand application access")
        self.assertNotIn("auth_context", [a.arg for a in node.args.args],
                         "a guest endpoint takes no auth_context")

    def test_guest_gains_no_doctype_permission_from_this_phase(self):
        """The projection is the boundary; the DocTypes stay closed."""

        for doctype in ("YOB Store Settings", "YOB Storefront Page",
                        "YOB Storefront Page Block", "YOB Storefront Block",
                        "YOB Storefront Menu", "YOB Storefront Menu Item"):
            roles = {p.role for p in frappe.get_meta(doctype).permissions}
            self.assertNotIn("Guest", roles, f"Guest can read {doctype} directly")

    def test_a_guest_session_can_read_a_published_page(self):
        page_slug = "guest-visible-policy"
        block = self.make_block("Rich Text", block_name="_P35 Guest",
                                content="<p>Readable without a login.</p>")
        self.make_page(page_slug, title="Policy",
                       blocks=[{"block": block.name, "sequence": 0, "enabled": 1}])

        frappe.set_user("Guest")
        self.addCleanup(frappe.set_user, "Administrator")

        response = inspect.unwrap(self.cms.get_public_page)(slug=page_slug)

        self.assertEqual(self.payload(response)["slug"], page_slug)

    def test_a_guest_session_still_cannot_read_the_page_doctype_directly(self):
        self.make_page("blocked-direct-read", title="Policy")

        frappe.set_user("Guest")
        self.addCleanup(frappe.set_user, "Administrator")

        self.assertFalse(
            frappe.has_permission("YOB Storefront Page", "read"),
            "Guest gained generic read on storefront pages")


# =========================================================
# PUBLIC STOREFRONT SHELL (Phase 35B)
# =========================================================

class PublicConfigCase(BrandingBase):
    """The signed-out shell gets branding, and strictly nothing else."""

    #: The complete public key set, maintained BY HAND. Three tests compare the
    #: projection, the response and a blank-settings response against it, so a
    #: Store Settings field added for Desk reasons cannot reach signed-out
    #: visitors unnoticed -- which is exactly how `store_favicon` arrived in
    #: Phase 37A: these three failed first, and the key was added here only
    #: because publishing it is deliberate.
    APPROVED = {"store_name", "store_logo", "store_favicon",
                "footer_copyright", "footer_menu"}

    #: Everything the AUTHENTICATED config carries that a visitor must not see.
    #:
    #: `default_terms_page` / `default_privacy_page` left this tuple in Phase
    #: 36C because they left the authenticated config too -- asserting that a
    #: field which no longer exists anywhere does not leak would pass
    #: vacuously, which is worse than not asserting it.
    AUTHENTICATED_ONLY = ("company", "default_warehouse", "default_currency",
                          "default_price_list", "allow_guest_purchase",
                          "allowed_payment_modes", "store_domain")

    def test_a_guest_can_read_the_public_config(self):
        self.set_settings(store_name="Shayona Technology")

        frappe.set_user("Guest")
        self.addCleanup(frappe.set_user, "Administrator")

        response = inspect.unwrap(self.cms.get_public_config)()

        self.assertEqual(self.payload(response)["store_name"], "Shayona Technology")

    def test_a_guest_still_cannot_read_the_authenticated_config(self):
        """`get_config` keeps its application gate; this phase did not widen it."""

        import ast
        import pathlib

        source = (pathlib.Path(frappe.get_app_path("yob_storefront"))
                  / "api" / "cms.py").read_text()

        by_name = {n.name: n for n in ast.parse(source).body
                   if isinstance(n, ast.FunctionDef)}

        protected = [ast.unparse(d) for d in by_name["get_config"].decorator_list]

        self.assertTrue(any("require_application" in d for d in protected),
                        "the authenticated config lost its application gate")
        self.assertFalse(any("allow_guest" in d for d in protected),
                         "the authenticated config became guest-accessible")

        public = [ast.unparse(d) for d in by_name["get_public_config"].decorator_list]

        self.assertTrue(any("allow_guest=True" in d for d in public))
        self.assertFalse(any("require_application" in d for d in public))

    def test_the_key_set_is_exactly_the_approved_fields(self):
        self.set_settings(store_name="Shayona Technology",
                          footer_copyright="© {year} Shayona Technology.",
                          store_logo=self.public_logo("p35b-keyset.png"))

        self.assertEqual(set(self.payload(self.public_config())), self.APPROVED)

    def test_no_authenticated_only_field_leaks(self):
        """Named one by one, so adding a field to the DocType cannot slip out."""

        payload = self.payload(self.public_config())

        for field in self.AUTHENTICATED_ONLY:
            self.assertNotIn(field, payload,
                             f"{field} leaked to the public shell")

    def test_the_retired_legal_page_fields_are_gone(self):
        """Phase 36C removed two obsolete published fields.

        They linked Frappe `Web Page` records, were published by `get_config`,
        and were read by nothing -- the Angular contract mirror had already
        annotated them "Dead configuration". Merchant legal pages are
        `YOB Storefront Page` documents reached through the footer menu.

        Asserted on BOTH the DocType and the published response, because
        removing the field while leaving the projection would answer `None`
        for a key the contract no longer declares.
        """

        meta = frappe.get_meta("YOB Store Settings")
        payload = self.payload(self.config())

        for field in ("default_terms_page", "default_privacy_page"):
            self.assertIsNone(meta.get_field(field),
                              f"{field} is still a Store Settings field")
            self.assertNotIn(field, payload,
                             f"{field} is still published by get_config")

        # The section that held them held nothing else, so it went too.
        self.assertIsNone(meta.get_field("legal_and_pages_section"),
                          "the empty Legal and Pages section survived")

        # And the configuration that REPLACES them is untouched.
        self.assertIsNotNone(meta.get_field("footer_menu"))
        self.assertIn("footer_menu", payload)
        self.assertIn("footer_copyright", payload)

    def test_the_public_projection_is_explicit_not_a_doc_dump(self):
        """A new Store Settings field must not appear here by accident."""

        from yob_storefront.api import cms

        self.assertEqual(set(cms.PUBLIC_CONFIG_FIELDS), self.APPROVED)

        payload = self.payload(self.public_config())

        for leaked in ("name", "owner", "creation", "modified", "modified_by",
                       "doctype", "docstatus", "idx", "public_base_url",
                       "cart_expiry", "allowed_payment_methods"):
            self.assertNotIn(leaked, payload, f"Desk/internal field {leaked} leaked")

    def test_the_public_logo_matches_the_authenticated_one(self):
        self.set_settings(store_logo=self.public_logo("p35b-match.png"))

        self.assertEqual(self.payload(self.public_config())["store_logo"],
                         self.payload(self.config())["store_logo"])

    def test_a_private_logo_can_never_reach_the_public_shell(self):
        """Phase 35A refuses it at save, so it cannot be published here."""

        private = frappe.get_doc({
            "doctype": "File", "file_name": "p35b-private.png",
            "is_private": 1, "content": "not-really-an-image",
        }).insert(ignore_permissions=True)

        with self.assertRaises(frappe.ValidationError):
            self.set_settings(store_logo=private.file_url)

        self.assertIsNone(self.payload(self.public_config())["store_logo"])

    def test_blank_settings_publish_null_and_stay_safe(self):
        self.set_settings(store_logo=None, footer_copyright=None, footer_menu=None)

        payload = self.payload(self.public_config())

        self.assertEqual(set(payload), self.APPROVED)
        for field in ("store_logo", "footer_copyright", "footer_menu"):
            self.assertIsNone(payload[field])

    def test_guest_gains_no_permission_on_store_settings(self):
        roles = {p.role for p in frappe.get_meta(SETTINGS).permissions}

        self.assertNotIn("Guest", roles)
        self.assertEqual(roles, {"System Manager"},
                         "the Store Settings roles changed")


class PublicMenuCase(BrandingBase):
    """One designated menu, resolved by the existing projection."""

    def footer_with_items(self, key="p35b-footer"):
        menu = self.make_menu(key)
        page = self.make_page("privacy-policy", title="Privacy Policy")

        self.make_node(menu.name, "Privacy Policy", "Storefront Page",
                       storefront_page=page.name, sequence=0)
        self.make_node(menu.name, "About Us", "External URL",
                       external_url="/about", sequence=1)

        self.set_settings(footer_menu=menu.name)
        return menu

    def test_a_guest_can_resolve_the_designated_footer_menu(self):
        self.footer_with_items()

        frappe.set_user("Guest")
        self.addCleanup(frappe.set_user, "Administrator")

        response = inspect.unwrap(self.cms.get_public_menu)(menu_key="p35b-footer")
        data = self.payload(response)

        self.assertEqual(data["key"], "p35b-footer")
        self.assertEqual([i["label"] for i in data["items"]],
                         ["Privacy Policy", "About Us"])

    def test_item_order_is_the_merchants(self):
        menu = self.make_menu("p35b-footer")
        for sequence, label in enumerate(("Privacy Policy", "Terms & Conditions",
                                          "About Us", "Contact Us")):
            self.make_node(menu.name, label, "External URL",
                           external_url=f"/{sequence}", sequence=sequence)
        self.set_settings(footer_menu=menu.name)

        labels = [i["label"] for i in self.payload(self.public_menu("p35b-footer"))["items"]]

        self.assertEqual(
            labels,
            ["Privacy Policy", "Terms & Conditions", "About Us", "Contact Us"])

    def test_the_response_is_the_existing_menu_dto(self):
        """Same shape as `cms.get_menu`, so one renderer serves both shells."""

        self.footer_with_items()

        public = self.payload(self.public_menu("p35b-footer"))
        authenticated = self.payload(self.menu("p35b-footer"))

        self.assertEqual(public, authenticated)
        self.assertEqual(set(public), {"key", "label", "items"})

        destination = public["items"][0]["destination"]
        self.assertEqual(set(destination),
                         {"type", "target", "href", "external", "open_in_new_tab"})

    def test_no_raw_doctype_fields_are_published(self):
        self.footer_with_items()

        item = self.payload(self.public_menu("p35b-footer"))["items"][0]

        for leaked in ("name", "owner", "creation", "modified", "doctype", "parent",
                       "menu", "storefront_page", "link_page", "lft", "rgt",
                       "parent_yob_storefront_menu_item", "item_type"):
            self.assertNotIn(leaked, item, f"raw field {leaked} leaked")

    def test_an_unpublished_page_item_is_not_advertised(self):
        menu = self.make_menu("p35b-footer")
        draft = self.make_page("draft-policy", enabled=0)
        self.make_node(menu.name, "Draft Policy", "Storefront Page",
                       storefront_page=draft.name)
        self.set_settings(footer_menu=menu.name)

        self.assertEqual(self.payload(self.public_menu("p35b-footer"))["items"], [])

    def test_a_disabled_menu_fails_safely(self):
        menu = self.make_menu("p35b-footer", enabled=0)
        self.set_settings(footer_menu=menu.name)

        self.assertEqual(self.error_code(self.public_menu("p35b-footer")),
                         "menu_not_found")

    def test_an_unknown_menu_fails_safely(self):
        self.footer_with_items()

        self.assertEqual(self.error_code(self.public_menu("no-such-menu")),
                         "menu_not_found")

    def test_a_menu_the_merchant_did_not_publish_is_refused(self):
        """The header menu is not public merely because its key was guessed."""

        header = self.make_menu("p35b-header")
        self.make_node(header.name, "Catalog", "Catalog")
        self.footer_with_items()

        refusal = self.public_menu("p35b-header")

        self.assertEqual(self.error_code(refusal), "menu_not_found")

        # Indistinguishable from a menu that does not exist: this endpoint
        # cannot be used to discover which menus a merchant has.
        unknown = self.public_menu("no-such-menu")
        self.assertEqual(refusal["errors"][0]["detail"],
                         unknown["errors"][0]["detail"])

        # ...while the authenticated shell still resolves it normally.
        self.assertEqual(self.payload(self.menu("p35b-header"))["key"], "p35b-header")

    def test_a_missing_key_is_a_validation_error(self):
        self.assertEqual(self.error_code(self.public_menu(None)), "validation_failed")

    def test_no_guest_permission_on_menu_or_page_doctypes(self):
        for doctype in ("YOB Storefront Menu", "YOB Storefront Menu Item",
                        "YOB Storefront Page"):
            roles = {p.role for p in frappe.get_meta(doctype).permissions}
            self.assertNotIn("Guest", roles, f"Guest can read {doctype} directly")

    def test_the_authenticated_menu_endpoint_keeps_its_gate(self):
        import ast
        import pathlib

        source = (pathlib.Path(frappe.get_app_path("yob_storefront"))
                  / "api" / "cms.py").read_text()

        node = next(n for n in ast.parse(source).body
                    if isinstance(n, ast.FunctionDef) and n.name == "get_menu")

        decorators = [ast.unparse(d) for d in node.decorator_list]

        self.assertTrue(any("require_application" in d for d in decorators))
        self.assertFalse(any("allow_guest" in d for d in decorators))


# =========================================================
# PUBLICATION-TIME LOGO SAFETY (Phase 35A.1)
# =========================================================

class LogoPublicationCase(BrandingBase):
    """The save-time guard cannot see legacy data; publication can.

    `YOBStoreSettings.validate_store_logo()` runs on SAVE, so it never sees a
    value written straight to the table -- a row predating the guard, a Data
    Import, a `db.set_value`, or a restored backup. A real probe proved such a
    value was republished verbatim to anonymous visitors, disclosing the path of
    a private attachment. These tests pin the second boundary that closes it.
    """

    PRIVATE_PATH = "/private/files/p35-legacy-secret.png"

    def store_without_validation(self, value):
        """Write past the ORM, exactly as the legacy cases do."""

        frappe.db.set_value(SETTINGS, SETTINGS, "store_logo", value,
                            update_modified=False)
        frappe.clear_cache()
        self.addCleanup(self._restore_logo)

    def _restore_logo(self):
        frappe.db.set_value(SETTINGS, SETTINGS, "store_logo", None,
                            update_modified=False)
        frappe.clear_cache()

    def test_a_private_path_written_directly_is_not_published_publicly(self):
        self.store_without_validation(self.PRIVATE_PATH)

        self.assertIsNone(self.payload(self.public_config())["store_logo"])

    def test_the_same_private_path_is_not_published_to_authenticated_callers(self):
        """One rule, both shells -- they cannot disagree about what is safe."""

        self.store_without_validation(self.PRIVATE_PATH)

        self.assertIsNone(self.payload(self.config())["store_logo"])

    def test_a_private_file_is_rejected_even_when_its_url_looks_public(self):
        """The path is not the only evidence; the File row is consulted too.

        A `File` marked private whose `file_url` sits under `/files/` cannot be
        caught by a prefix check, so the row itself decides.
        """

        sneaky = self.attachment("p35-looks-public.png", private=1)
        frappe.db.set_value("File", sneaky.name, "file_url",
                            "/files/p35-looks-public.png", update_modified=False)
        frappe.clear_cache()

        self.store_without_validation("/files/p35-looks-public.png")

        self.assertIsNone(self.payload(self.public_config())["store_logo"])
        self.assertIsNone(self.payload(self.config())["store_logo"])

    def test_a_valid_public_attachment_is_returned_unchanged_by_both(self):
        logo = self.public_logo("p35-valid-public.png")
        self.set_settings(store_logo=logo)

        self.assertEqual(self.payload(self.public_config())["store_logo"], logo)
        self.assertEqual(self.payload(self.config())["store_logo"], logo)
        self.assertTrue(logo.startswith("/files/"))

    def test_blank_configuration_remains_supported(self):
        self.set_settings(store_logo=None)

        self.assertIsNone(self.payload(self.public_config())["store_logo"])
        self.assertIsNone(self.payload(self.config())["store_logo"])

    def test_the_helper_rejects_everything_it_cannot_verify(self):
        """Allow-list, not deny-list: unverifiable means not published."""

        from yob_storefront.utils.store import public_logo_url

        for value in (
            None, "", "   ",
            "/private/files/secret.png",            # private by path
            "/files/no-such-file-row.png",          # unverified: no File row
            "https://evil.example/logo.png",        # external URL
            "//evil.example/logo.png",              # scheme-relative
            "/home/frappe/sites/logo.png",          # filesystem path
            "../../private/files/secret.png",       # traversal
            "logo.png",                             # bare name
            12345,                                  # not a string
        ):
            with self.subTest(value=value):
                self.assertIsNone(public_logo_url(value))

    def test_the_save_time_guard_is_still_in_place(self):
        """Two boundaries, not one replacing the other."""

        from yob_storefront.yob_storefront.doctype.yob_store_settings import (
            yob_store_settings)

        self.assertTrue(
            hasattr(yob_store_settings.YOBStoreSettings, "validate_store_logo"),
            "the Phase 35A save-time guard was removed")

        private = self.attachment("p35-still-guarded.png", private=1)

        with self.assertRaises(frappe.ValidationError):
            self.set_settings(store_logo=private.file_url)
