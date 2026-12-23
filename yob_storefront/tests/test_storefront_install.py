# Copyright (c) 2026, YOB and Shayona
"""The app must install itself completely (Phase 25B).

THE DEFECT THIS CLOSES
----------------------
`Item.custom_slug` and `Item.custom_category` were created BY HAND on the
existing benches. The Custom Field fixture in `hooks.py` is commented out and
nothing else installed them, so a fresh `yob_storefront` install had no slug and
no category field -- and every Phase 22-24 catalog path silently depends on both
(`get_item` looks products up by `custom_slug`, the listing filters on
`custom_category`). Phase 25A found it; `install.ensure_custom_fields()` now owns
all of them, and this file proves it.

The installer must also be safe to run on a site that already has data, which is
the harder half: `create_custom_fields` updates a field DEFINITION but must never
touch stored VALUES.
"""

import pathlib
import re
import unittest

import frappe

EXPECTED_ITEM_FIELDS = {
    "custom_slug": "Data",
    "custom_category": "Link",
    "custom_storefront_tab": "Tab Break",
    "custom_storefront_filter_set": "Link",
    "custom_storefront_filters": "Table",
}

EXPECTED_DOCTYPES = (
    "YOB Storefront Filter",
    "YOB Storefront Filter Value",
    "YOB Storefront Filter Set",
    "YOB Storefront Filter Set Filter",
    "YOB Storefront Item Filter",
    "YOB Storefront Menu",
    "YOB Storefront Menu Item",
    "YOB Storefront Page",
    "YOB Storefront Page Block",
    "YOB Storefront Block",
    "YOB Storefront Block Slide",
    "YOB Storefront Block Promo Card",
)


class InstallCase(unittest.TestCase):
    def setUp(self):
        frappe.set_user("Administrator")

    def tearDown(self):
        frappe.db.rollback()
        frappe.clear_cache()

    def test_every_storefront_doctype_is_app_owned(self):
        for doctype in EXPECTED_DOCTYPES:
            with self.subTest(doctype=doctype):
                row = frappe.db.get_value(
                    "DocType", doctype, ["module", "custom"], as_dict=True)

                self.assertIsNotNone(row, f"{doctype} is missing after migrate")
                self.assertEqual(row.module, "yob_storefront")
                self.assertFalse(row.custom,
                                 f"{doctype} is a Customize-Form artefact, not app-owned")

    def test_item_custom_fields_exist(self):
        for fieldname, fieldtype in EXPECTED_ITEM_FIELDS.items():
            with self.subTest(field=fieldname):
                field = frappe.get_meta("Item").get_field(fieldname)

                self.assertIsNotNone(field, f"Item.{fieldname} was never installed")
                self.assertEqual(field.fieldtype, fieldtype)

    def test_the_public_slug_is_not_mandatory(self):
        """Phase 24B: a generated variant carries no slug, so `reqd` would block it."""

        self.assertFalse(frappe.get_meta("Item").get_field("custom_slug").reqd)

    def test_category_carries_its_own_filter_set(self):
        field = frappe.get_meta("Category").get_field("storefront_filter_set")

        self.assertIsNotNone(field)
        self.assertEqual(field.options, "YOB Storefront Filter Set")

    def test_the_installer_is_idempotent(self):
        """Running setup twice changes nothing a second time."""

        from yob_storefront.install import ensure_custom_fields

        before = frappe.db.get_all(
            "Custom Field", filters={"dt": "Item"},
            fields=["fieldname", "fieldtype", "options", "reqd", "insert_after"],
            order_by="fieldname")

        ensure_custom_fields()
        frappe.clear_cache(doctype="Item")

        after = frappe.db.get_all(
            "Custom Field", filters={"dt": "Item"},
            fields=["fieldname", "fieldtype", "options", "reqd", "insert_after"],
            order_by="fieldname")

        self.assertEqual(after, before, "a second run changed the field definitions")

    def test_reinstalling_preserves_stored_values(self):
        """The half that matters on a live site: data survives a re-run."""

        from yob_storefront.install import ensure_custom_fields

        item = frappe.db.get_value(
            "Item", {"custom_slug": ["!=", ""]}, ["name", "custom_slug", "custom_category"],
            as_dict=True)

        if not item:
            self.skipTest("no slugged item on this bench")

        ensure_custom_fields()

        self.assertEqual(
            frappe.db.get_value("Item", item.name, ["custom_slug", "custom_category"],
                                as_dict=True),
            {"custom_slug": item.custom_slug, "custom_category": item.custom_category},
            "the installer rewrote stored catalogue data")

    def test_desk_behaviour_ships_as_app_files_not_client_scripts(self):
        """A Client Script is mutable site data; these must be app-owned files."""

        import pathlib

        from yob_storefront import hooks

        self.assertIn("Item", hooks.doctype_js)
        self.assertIn("YOB Storefront Menu Item", hooks.doctype_tree_js)

        app_root = pathlib.Path(frappe.get_app_path("yob_storefront"))

        # A doctype_js value is a path OR a list of them -- Frappe accumulates
        # hook values and loads every file, and `Item` now carries two.
        declared = list(hooks.doctype_js.values()) + list(hooks.doctype_tree_js.values())
        paths = [p for value in declared
                 for p in ([value] if isinstance(value, str) else value)]

        for relative in paths:
            self.assertTrue((app_root / relative).exists(), f"{relative} is missing")

        self.assertFalse(
            frappe.db.exists("Client Script", {"dt": "Item", "enabled": 1}),
            "an Item Client Script exists; storefront Desk logic must ship as app files")

    #: The Phase 25 administration, as it must appear in BOTH Desk structures.
    PHASE_25_GROUPS = ("Catalog Filters", "Navigation", "Content")
    PHASE_25_DOCTYPES = (
        "YOB Storefront Filter", "YOB Storefront Filter Value",
        "YOB Storefront Filter Set", "YOB Storefront Menu",
        "YOB Storefront Menu Item", "YOB Storefront Page", "YOB Storefront Block",
        # Phase 25G. Added to BOTH structures at once, because 25B added it to
        # one and the omission was invisible for two phases.
        "YOB Storefront Content Placement",
    )

    def test_the_workspace_page_exposes_the_new_administration(self):
        """The CENTRE of the Workspace page: `Workspace Link` cards.

        This is only half of Desk. See the sidebar test below -- the two are
        different DocTypes fed by different files, and passing this one says
        nothing at all about the left sidebar.
        """

        links = frappe.get_all(
            "Workspace Link", filters={"parent": "YOB Storefront"},
            fields=["label", "type", "link_to"], order_by="idx")

        cards = {row.label for row in links if row.type == "Card Break"}
        targets = {row.link_to for row in links if row.type == "Link"}

        for card in self.PHASE_25_GROUPS:
            self.assertIn(card, cards, f"the workspace page has no {card} section")

        for doctype in self.PHASE_25_DOCTYPES:
            self.assertIn(doctype, targets,
                          f"{doctype} is not reachable from the workspace page")

    def test_the_left_sidebar_exposes_the_new_administration(self):
        """The LEFT DESK SIDEBAR: `Workspace Sidebar` / `Workspace Sidebar Item`.

        THE DEFECT THIS CLOSES
        ----------------------
        Phase 25B reported that "the existing Workspace gained Catalog Filters,
        Navigation and Content sections", and its test agreed -- but the test
        only ever read `Workspace Link`, the cards drawn in the MIDDLE of the
        workspace page. Frappe v16 draws the left sidebar from an entirely
        separate DocType, loaded from a separate app-level file
        (`yob_storefront/workspace_sidebar/yob_storefront.json`), which Phase 25B
        never touched. Both structures were internally consistent, so nothing
        failed; the sidebar simply never gained the three groups, and on
        `yob.localhost` it still showed the pre-Phase-25 list.

        Asserting the same labels against the OTHER DocType is the whole point.
        """

        items = frappe.get_all(
            "Workspace Sidebar Item", filters={"parent": "YOB Storefront"},
            fields=["label", "type", "link_to"], order_by="idx")

        self.assertTrue(items, "the storefront has no left sidebar at all")

        groups = {row.label for row in items if row.type == "Section Break"}
        targets = {row.link_to for row in items if row.type == "Link"}

        for group in self.PHASE_25_GROUPS:
            self.assertIn(group, groups, f"the LEFT SIDEBAR has no {group} group")

        for doctype in self.PHASE_25_DOCTYPES:
            self.assertIn(doctype, targets,
                          f"{doctype} is not reachable from the LEFT SIDEBAR")

    def test_the_sidebar_keeps_everything_it_had_before_phase_25(self):
        """Adding groups must not quietly drop the ones already there."""

        items = frappe.get_all(
            "Workspace Sidebar Item", filters={"parent": "YOB Storefront"},
            fields=["label", "type", "link_to"], order_by="idx")

        groups = {row.label for row in items if row.type == "Section Break"}
        targets = {row.link_to for row in items if row.type == "Link"}

        for group in ("Catalog", "Orders", "Payments"):
            self.assertIn(group, groups, f"the pre-existing {group} group was lost")

        for doctype in ("YOB Store Settings", "Category", "Item", "Item Price",
                        "Pricing Rule", "Cart", "Customer", "Payment Method",
                        "Payment Method Assignment", "Razorpay Payment Log"):
            self.assertIn(doctype, targets, f"the pre-existing {doctype} link was lost")

    def test_the_sidebar_source_is_app_owned_and_synchronises(self):
        """The sidebar ships from source, at the path Frappe 16.53 imports.

        Frappe 16.53 retired the app-level `workspace_sidebar/` folder: a sidebar
        belongs to a MODULE now and ships under `<app>/<module>/sidebar/`. An app
        that kept the old folder got a sidebar GENERATED from its module contents
        instead -- which is how `test.localhost` silently lost the whole Target
        Management group while the app still shipped it.

        The Phase 31 timestamp trap does not apply to this format: the export
        carries no `modified`, so there is no stale-timestamp skip to forget.
        What replaces that check is `standard = 1` -- proof the stored row came
        from app source rather than from a site-local merge.
        """

        import json
        import pathlib

        path = (pathlib.Path(frappe.get_app_path("yob_storefront"))
                / "yob_storefront" / "sidebar" / "yob_storefront"
                / "yob_storefront.json")

        self.assertTrue(path.exists(),
                        "the sidebar is not at the module path Frappe 16.53 imports")

        source = json.loads(path.read_text())

        self.assertEqual(source["doctype"], "Sidebar")
        self.assertEqual(source["name"], "YOB Storefront")
        self.assertEqual(source["module"], "yob_storefront")
        self.assertEqual(source["standard"], 1, "the shipped sidebar is not app-owned")

        source_groups = {i.get("label") for i in source["items"]
                         if i.get("type") == "Section Break"}

        for group in self.PHASE_25_GROUPS:
            self.assertIn(group, source_groups, f"the SOURCE file has no {group} group")

        self.assertIn("Target Management", source_groups,
                      "the Target Management group left the shipped sidebar")

        stored_standard = frappe.db.get_value("Sidebar", "YOB Storefront", "standard")

        if stored_standard is not None:
            self.assertEqual(
                stored_standard, 1,
                "the stored sidebar is site-local, so app changes will not reach it")

    def test_the_retired_sidebar_fixture_is_gone(self):
        """One navigation source, not two.

        Leaving `workspace_sidebar/` beside the module export would keep a second,
        silently-ignored definition in the tree for somebody to edit by mistake.
        """

        import pathlib

        legacy = (pathlib.Path(frappe.get_app_path("yob_storefront"))
                  / "workspace_sidebar")

        self.assertFalse(legacy.exists(),
                         "the retired workspace_sidebar fixture is still shipped")

    def test_only_one_storefront_workspace_exists(self):
        self.assertEqual(
            frappe.db.count("Workspace", {"module": "yob_storefront"}), 1,
            "a competing workspace appeared")


class ContentPlacementInstallCase(unittest.TestCase):
    """Phase 25G ships as ordinary app files, like everything before it."""

    DOCTYPE = "YOB Storefront Content Placement"

    def test_the_placement_doctype_is_app_owned(self):
        meta = frappe.get_meta(self.DOCTYPE)

        self.assertEqual(meta.module, "yob_storefront")
        self.assertFalse(meta.custom, "the placement DocType is a site customisation")

    def test_the_doctype_ships_as_a_file_in_this_app(self):
        import pathlib

        path = (pathlib.Path(frappe.get_app_path("yob_storefront")) / "yob_storefront"
                / "doctype" / "yob_storefront_content_placement"
                / "yob_storefront_content_placement.json")

        self.assertTrue(path.exists(), "the DocType is not in the app; migrate cannot install it")

    def test_desk_behaviour_ships_as_an_app_file(self):
        """The dependent Route -> Position picker, not a Client Script record."""

        import pathlib

        from yob_storefront import hooks

        self.assertIn(self.DOCTYPE, hooks.doctype_js)

        relative = hooks.doctype_js[self.DOCTYPE]
        path = pathlib.Path(frappe.get_app_path("yob_storefront")) / relative

        self.assertTrue(path.exists(), f"{relative} is missing")

        self.assertFalse(
            frappe.db.exists("Client Script", {"dt": self.DOCTYPE}),
            "a Client Script exists; storefront Desk logic must ship as app files")

    def test_the_desk_helpers_are_permission_guarded(self):
        """Whitelisted, so they must check permission rather than inherit one."""

        import inspect as py_inspect

        from yob_storefront.desk import content_slots

        for helper in (content_slots.get_route_options, content_slots.get_slot_options):
            source = py_inspect.getsource(helper)

            self.assertIn("has_permission", source,
                          f"{helper.__name__} is whitelisted but unguarded")
            self.assertIn("throw=True", source,
                          f"{helper.__name__} checks permission but does not enforce it")

    def test_the_placement_is_in_the_workspace_page(self):
        self.assertTrue(
            frappe.db.exists("Workspace Link", {
                "parent": "YOB Storefront", "link_to": self.DOCTYPE}),
            "Content Placements is missing from the workspace page")

    def test_the_placement_is_in_the_left_sidebar(self):
        """The structure Phase 25B forgot. Asserted against the sidebar DocType."""

        self.assertTrue(
            frappe.db.exists("Workspace Sidebar Item", {
                "parent": "YOB Storefront", "link_to": self.DOCTYPE}),
            "Content Placements is missing from the LEFT sidebar")

    def test_it_sits_under_Content_in_the_sidebar(self):
        """Not merely present -- present in the right group, after Content Blocks."""

        items = frappe.get_all(
            "Workspace Sidebar Item", filters={"parent": "YOB Storefront"},
            fields=["idx", "type", "label", "link_to"], order_by="idx")

        group = None
        seen_blocks = False

        for row in items:
            if row.type == "Section Break":
                group = row.label
            if row.link_to == "YOB Storefront Block":
                seen_blocks = True
            if row.link_to == self.DOCTYPE:
                self.assertEqual(group, "Content",
                                 f"Content Placements landed under {group!r}")
                self.assertTrue(seen_blocks, "it should follow Content Blocks")
                return

        self.fail("Content Placements is not in the sidebar at all")

    def test_no_second_workspace_or_sidebar_appeared(self):
        self.assertEqual(
            frappe.db.count("Workspace", {"module": "yob_storefront"}), 1)
        self.assertEqual(
            frappe.db.count("Workspace Sidebar", {"module": "yob_storefront"}), 1)


class CustomerStorefrontPanelFieldsCase(unittest.TestCase):
    """The Customer > YOB Storefront Users panel: the fields, and WHERE they are.

    WHY PLACEMENT IS TESTED AT ALL
    ------------------------------
    The panel is rendered into an HTML custom field, so its position is decided
    by `insert_after` and resolved by `frappe.model.meta.Meta.sort_fields`. That
    resolution walks FORWARD from the anchor looking for the end of the current
    section, and it stops only at a Section Break or at another field of the
    anchor's own fieldtype -- a **Tab Break is neither**. Anchoring the section
    on `portal_users` (the last field of the Portal Users tab) therefore walked
    straight into the next tab and the panel appeared under More Info; the
    anchor is the Tab Break itself for that reason.

    Nothing in YOB controls that algorithm. A Frappe or ERPNext upgrade that
    renames `portal_users_tab`, reorders the Customer DocType or changes the
    scan would move the panel silently -- the fields would still exist, the
    adapter would still work, and administrators would simply stop finding it.
    This is the test that fails instead.

    It asserts metadata, never rendering. Whether the panel DRAWS correctly
    stays a manual browser check.
    """

    SECTION = "custom_yob_storefront_users_section"
    HTML = "custom_yob_storefront_users_html"
    #: Phase 36B, fallback rung 2 of the payment reminder template chain: a
    #: customer who needs their own wording gets it once here rather than on
    #: every Payment Request issued to them.
    REMINDER_TEMPLATE = "custom_yob_reminder_email_template"
    #: Phase 38. Per-customer reminder recipient DEFAULTS, grouped with the
    #: template above under one section in ERPNext's own Settings tab.
    REMINDER_SECTION = "custom_yob_payment_reminder_section"
    REMINDER_RECIPIENTS = "custom_yob_reminder_recipients"
    REMINDER_CC = "custom_yob_reminder_cc"
    REMINDER_BCC = "custom_yob_reminder_bcc"
    #: Phase 38.1. Applies the three lists above to obligations already issued.
    REMINDER_SYNC = "custom_yob_update_reminder_recipients"
    SETTINGS_TAB = "settings_tab"
    TAB = "portal_users_tab"
    LABEL = "YOB Storefront Users"

    def setUp(self):
        frappe.set_user("Administrator")
        self.meta = frappe.get_meta("Customer")
        self.order = [field.fieldname for field in self.meta.fields]

    def test_both_fields_exist_on_customer(self):
        for fieldname in (self.SECTION, self.HTML):
            with self.subTest(field=fieldname):
                self.assertIsNotNone(
                    self.meta.get_field(fieldname),
                    f"Customer.{fieldname} was never installed; run bench migrate")

    def test_the_section_is_a_labelled_section_break(self):
        field = self.meta.get_field(self.SECTION)

        self.assertEqual(field.fieldtype, "Section Break")
        self.assertEqual(field.label, self.LABEL)

    def test_the_panel_is_an_html_field(self):
        field = self.meta.get_field(self.HTML)

        self.assertEqual(field.fieldtype, "HTML")
        self.assertEqual(field.label, self.LABEL)

    def test_the_section_sits_between_portal_users_and_more_info(self):
        self.assertLess(self.order.index("portal_users"),
                        self.order.index(self.SECTION),
                        "the YOB section moved ABOVE the ERPNext portal users grid")
        self.assertLess(self.order.index(self.SECTION),
                        self.order.index(self.HTML),
                        "the HTML panel is no longer inside its own section")
        self.assertLess(self.order.index(self.HTML),
                        self.order.index("more_info_tab"),
                        "the YOB panel has moved out of the Portal Users tab and "
                        "into the next tab; check Meta.sort_fields and the "
                        "`insert_after` anchor in install.ensure_custom_fields")

    def test_the_panel_is_inside_the_portal_users_tab(self):
        """The decisive check: the nearest PRECEDING Tab Break must be ours.

        Index comparisons alone would still pass if a new tab were inserted
        between `portal_users` and the YOB section.
        """

        tabs = [field.fieldname for field in self.meta.fields
                if field.fieldtype == "Tab Break"]
        self.assertIn(self.TAB, tabs,
                      "ERPNext no longer has a Portal Users tab; the panel's "
                      "anchor has to be reconsidered")

        preceding = [name for name in self.order[:self.order.index(self.SECTION)]
                     if name in tabs]

        self.assertEqual(preceding[-1], self.TAB,
                         f"the panel now renders under the {preceding[-1]!r} tab")

    def test_the_section_is_anchored_on_the_tab_break_itself(self):
        """Not on `portal_users`: see the class docstring for what that did."""

        self.assertEqual(
            frappe.db.get_value("Custom Field",
                                {"dt": "Customer", "fieldname": self.SECTION},
                                "insert_after"),
            self.TAB)

    # ------------------------------------------------------- no mirror table

    def test_yob_adds_exactly_these_fields_to_customer(self):
        """A FURTHER YOB field on Customer is a design change, not a detail.

        This assertion exists to make growth on a dependency DocType
        deliberate. It was two fields until Phase 36B added the reminder
        template, seven when Phase 38 grouped three recipient lists with it,
        and eight since Phase 38.1 added the button that applies them -- which
        is the kind of decision it is meant to surface, so the inventory is
        updated rather than loosened to a subset test.
        """

        yob_fields = frappe.get_all(
            "Custom Field",
            filters={"dt": "Customer", "fieldname": ["like", "custom_yob%"]},
            fields=["fieldname", "fieldtype"], order_by="fieldname")

        self.assertEqual(
            {row.fieldname: row.fieldtype for row in yob_fields},
            {self.SECTION: "Section Break",
             self.HTML: "HTML",
             self.REMINDER_SECTION: "Section Break",
             self.REMINDER_TEMPLATE: "Link",
             self.REMINDER_RECIPIENTS: "Small Text",
             self.REMINDER_CC: "Small Text",
             self.REMINDER_BCC: "Small Text",
             self.REMINDER_SYNC: "Button"})

    # --------------------------------------------- payment reminder settings

    def test_the_reminder_section_sits_in_the_erpnext_settings_tab(self):
        """Phase 38 put it there rather than in a YOB tab of its own.

        The nearest PRECEDING Tab Break must be ERPNext's `settings_tab`, which
        an index comparison alone would not prove: a new tab inserted between
        them would still satisfy one.
        """

        tabs = [field.fieldname for field in self.meta.fields
                if field.fieldtype == "Tab Break"]

        self.assertIn(self.SETTINGS_TAB, tabs,
                      "ERPNext no longer has a Settings tab on Customer; the "
                      "section's anchor has to be reconsidered")

        preceding = [name for name in
                     self.order[:self.order.index(self.REMINDER_SECTION)]
                     if name in tabs]

        self.assertEqual(preceding[-1], self.SETTINGS_TAB,
                         f"the reminder settings now render under the "
                         f"{preceding[-1]!r} tab")

    def test_every_reminder_setting_is_inside_that_section(self):
        """Including the template field, which Phase 38 MOVED here.

        It used to sit in the Portal Users tab beside the storefront users
        panel, which is a different concern entirely.
        """

        for fieldname in (self.REMINDER_TEMPLATE, self.REMINDER_RECIPIENTS,
                          self.REMINDER_CC, self.REMINDER_BCC,
                          self.REMINDER_SYNC):
            with self.subTest(field=fieldname):
                self.assertLess(self.order.index(self.REMINDER_SECTION),
                                self.order.index(fieldname),
                                f"{fieldname} is no longer inside the Payment "
                                "Reminder Settings section")

        self.assertLess(self.order.index(self.REMINDER_TEMPLATE),
                        self.order.index(self.HTML),
                        "the reminder template has moved back below the "
                        "storefront users panel")

        for fieldname in (self.REMINDER_RECIPIENTS, self.REMINDER_CC,
                          self.REMINDER_BCC):
            with self.subTest(field=fieldname):
                self.assertLess(self.order.index(fieldname),
                                self.order.index(self.REMINDER_SYNC),
                                "the Update button must sit BELOW the lists it "
                                "applies; an action above its own inputs reads "
                                "as applying to something else")

    def test_the_reminder_section_is_anchored_on_the_tab_break_itself(self):
        """Not on `is_frozen`: a Section Break anchored on the tab's last field
        makes `Meta.sort_fields` walk into the NEXT tab, which is the defect
        recorded in the class docstring for the storefront users section."""

        self.assertEqual(
            frappe.db.get_value("Custom Field",
                                {"dt": "Customer",
                                 "fieldname": self.REMINDER_SECTION},
                                "insert_after"),
            self.SETTINGS_TAB)

    def test_no_child_table_mirrors_the_access_records(self):
        """`YOB User Application Access` stays the single source of truth.

        A grid would be the obvious way to get a native Desk editing experience,
        and it is exactly what this design refused: a persisted child table on
        Customer would be a SECOND store of who may use the storefront, and the
        two would drift. The panel reads the access records live instead.
        """

        for field in frappe.get_all("Custom Field", filters={"dt": "Customer"},
                                    fields=["fieldname", "fieldtype", "options"]):
            with self.subTest(field=field.fieldname):
                self.assertNotIn(
                    field.fieldtype, ("Table", "Table MultiSelect"),
                    f"Customer.{field.fieldname} is a child table added by a "
                    "custom field; storefront access must not be mirrored")

    def test_no_storefront_owned_child_table_is_attached_to_customer(self):
        """The same claim from the other side: via the DocType, not the field."""

        for field in self.meta.fields:
            if field.fieldtype not in ("Table", "Table MultiSelect"):
                continue
            module = frappe.db.get_value("DocType", field.options, "module")
            with self.subTest(table=field.options):
                self.assertNotEqual(
                    module, "yob_storefront",
                    f"Customer.{field.fieldname} holds storefront-owned rows")


if __name__ == "__main__":
    unittest.main()


class PaymentRecordNavigationCase(unittest.TestCase):
    """Phase 34 operational cleanup: `YOB Payment Record` is reachable in Desk.

    The DocType shipped in Phase 34 as a primary operational record -- it is what
    an operator reads to answer "what has actually been collected against this
    obligation" -- but it was reachable only through the Payment Request panel.
    A main DocType with Desk permissions and no navigation entry is a gap: an
    operator who is not already looking at a Payment Request cannot find it.

    BOTH Desk structures are asserted, for the reason recorded on the Phase 25
    sidebar test above: the workspace CARDS and the left SIDEBAR are different
    DocTypes fed by different files, and passing one says nothing about the other.

    The sidebar read here is `Sidebar` / `Sidebar Item`, which is what Frappe
    16.53 renders (`workspace.py` resolves a module's shells out of `Sidebar`).
    The older `Workspace Sidebar` rows still present on long-lived sites are a
    pre-v16 leftover and are not what Desk draws.
    """

    DOCTYPE = "YOB Payment Record"
    GROUP = "Payments"

    #: The group must keep what it already had; a new entry may not displace one.
    ESTABLISHED_PAYMENT_LINKS = (
        "Payment Method",
        "Payment Method Assignment",
        "Razorpay Payment Log",
    )

    @staticmethod
    def _grouped(rows, break_type):
        """Fold an ordered link table into {group label: [link_to, ...]}.

        Grouping is what is actually being tested -- a link that exists but sits
        under `Catalog` is a wrong answer, and a flat `link_to` set cannot see
        the difference.
        """

        groups, current = {}, None

        for row in rows:
            if row.type == break_type:
                current = row.label
                groups.setdefault(current, [])
            elif row.type == "Link" and current:
                groups[current].append(row.link_to)

        return groups

    def test_the_workspace_card_lists_the_payment_record(self):
        rows = frappe.get_all(
            "Workspace Link", filters={"parent": "YOB Storefront"},
            fields=["label", "type", "link_to"], order_by="idx")

        groups = self._grouped(rows, "Card Break")

        self.assertIn(self.GROUP, groups, "the workspace page has no Payments card")
        self.assertIn(self.DOCTYPE, groups[self.GROUP],
                      f"{self.DOCTYPE} is not on the Payments card")

        for existing in self.ESTABLISHED_PAYMENT_LINKS:
            self.assertIn(existing, groups[self.GROUP],
                          f"the pre-existing {existing} link left the Payments card")

        # Grouping, not mere presence: a link filed under Catalog would satisfy
        # a flat membership check and still be wrong on screen.
        elsewhere = [name for name, links in groups.items()
                     if name != self.GROUP and self.DOCTYPE in links]
        self.assertEqual(elsewhere, [],
                         f"{self.DOCTYPE} also appears under {elsewhere}")

    def test_the_left_sidebar_lists_the_payment_record(self):
        rows = frappe.get_all(
            "Sidebar Item", filters={"parent": "YOB Storefront"},
            fields=["label", "type", "link_to"], order_by="idx")

        self.assertTrue(rows, "the storefront has no left sidebar at all")

        groups = self._grouped(rows, "Section Break")

        self.assertIn(self.GROUP, groups, "the LEFT SIDEBAR has no Payments group")
        self.assertIn(self.DOCTYPE, groups[self.GROUP],
                      f"{self.DOCTYPE} is not in the LEFT SIDEBAR Payments group")

        for existing in self.ESTABLISHED_PAYMENT_LINKS:
            self.assertIn(existing, groups[self.GROUP],
                          f"the pre-existing {existing} link left the sidebar group")

        elsewhere = [name for name, links in groups.items()
                     if name != self.GROUP and self.DOCTYPE in links]
        self.assertEqual(elsewhere, [],
                         f"{self.DOCTYPE} also appears under {elsewhere}")

    def test_the_entry_ships_from_app_source_in_both_files(self):
        """A site-local row would not survive a fresh install or reach a new site."""

        import json
        import pathlib

        app_root = pathlib.Path(frappe.get_app_path("yob_storefront"))

        workspace = json.loads(
            (app_root / "yob_storefront" / "workspace" / "yob_storefront"
             / "yob_storefront.json").read_text())

        sidebar = json.loads(
            (app_root / "yob_storefront" / "sidebar" / "yob_storefront"
             / "yob_storefront.json").read_text())

        self.assertIn(
            self.DOCTYPE,
            [l.get("link_to") for l in workspace["links"] if l.get("type") == "Link"],
            "the workspace SOURCE file does not ship the payment record link")

        self.assertIn(
            self.DOCTYPE,
            [i.get("link_to") for i in sidebar["items"] if i.get("type") == "Link"],
            "the sidebar SOURCE file does not ship the payment record link")

        # `link_count` is how Frappe decides how many links belong to the card;
        # inserting a link without raising it truncates the card at render time.
        links, counted = workspace["links"], None

        for index, row in enumerate(links):
            if row.get("type") == "Card Break" and row.get("label") == self.GROUP:
                counted = row.get("link_count")
                members = 0
                for following in links[index + 1:]:
                    if following.get("type") == "Card Break":
                        break
                    members += 1
                self.assertEqual(
                    counted, members,
                    "the Payments card break's link_count disagrees with its links")
                break

        self.assertIsNotNone(counted, "the workspace source has no Payments card")

    def test_navigation_did_not_broaden_permissions(self):
        """Navigation is not an authorisation decision.

        Phase 34 settled these roles deliberately; a link in Desk must not be
        accompanied by a quiet widening of who may read or write the records.
        """

        meta = frappe.get_meta(self.DOCTYPE)
        granted = {p.role: p for p in meta.permissions}

        self.assertEqual(
            set(granted), {"System Manager", "Accounts Manager"},
            "the payment record's roles changed")

        system_manager = granted["System Manager"]
        self.assertTrue(system_manager.read)
        self.assertTrue(system_manager.write)
        self.assertTrue(system_manager.create)

        accounts_manager = granted["Accounts Manager"]
        self.assertTrue(accounts_manager.read)
        self.assertFalse(accounts_manager.write, "Accounts Manager gained write")
        self.assertFalse(accounts_manager.create, "Accounts Manager gained create")

        for role in granted.values():
            self.assertFalse(role.delete, f"{role.role} may delete collection history")

        for forbidden in ("Guest", "YOB Storefront Buyer", "YOB Payment Processor"):
            self.assertNotIn(forbidden, granted,
                             f"{forbidden} gained access to collection records")


# =========================================================
# doctype_js SCOPE ISOLATION (Phase 36 hotfix)
# =========================================================

class DoctypeJsScopeIsolationCase(unittest.TestCase):
    """Two `doctype_js` files for one DocType share ONE browser scope.

    THE DEFECT THIS PREVENTS
    ------------------------
    `frappe/desk/form/meta.py::Meta._add_code` concatenates every `doctype_js`
    file registered for a DocType into a single `__js` string:

        self.set(fieldname, existing + comment + js + sourceURL)

    That blob is executed as ONE script, so two files declaring the same
    top-level name collide. Phase 36B added a second Payment Request script and
    both declared `const API`, which is a fatal
    `SyntaxError: Identifier 'API' has already been declared` -- the whole blob
    failed to parse, NEITHER file's `frappe.ui.form.on` registration ran, and
    the Payment Request form rendered blank in production.

    `function` declarations are worse than fatal, they are silent: `money`,
    `draw` and `draw_history` existed in both files and the later one simply
    won, so one panel would quietly render the other's markup.

    A pure-text check on purpose -- no Node, so it runs in the normal backend
    suite. It looks for declarations at column 0, which is exactly what an
    IIFE-wrapped file has none of.
    """

    #: Matches a declaration at column 0.
    #:
    #: Column position alone is NOT scope: these files are wrapped in an IIFE
    #: without re-indenting the body, so a one-line hotfix stays a one-line
    #: diff instead of a whole-file reformat. `_is_scope_isolated` therefore
    #: decides isolation structurally, and this pattern is only consulted for
    #: files that are NOT wrapped.
    DECL = re.compile(
        r"^(?:export\s+)?(?:async\s+)?(?:const|let|var|function|class)\s+"
        r"([A-Za-z_$][\w$]*)", re.MULTILINE)

    #: A file whose executable code is entirely inside an IIFE exposes nothing.
    IIFE_OPEN = re.compile(r"^\(\s*(?:async\s+)?function\s*\w*\s*\(", re.MULTILINE)

    @staticmethod
    def _hooked_doctype_js():
        """{doctype: [absolute path, ...]} exactly as the hook declares it."""

        app_root = pathlib.Path(frappe.get_app_path("yob_storefront"))
        hook = frappe.get_hooks("doctype_js", app_name="yob_storefront") or {}
        out = {}

        for doctype, value in hook.items():
            paths = value if isinstance(value, (list, tuple)) else [value]
            out[doctype] = [app_root / p for p in paths]

        return out

    def _is_scope_isolated(self, path):
        """Is every statement in this file inside one IIFE?

        Structural, not indentation-based: the first line of executable code
        opens an IIFE and the last closes it, so nothing in between can reach
        the shared scope regardless of how it is indented.
        """

        lines = []

        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()

            if not line or line.startswith("//"):
                continue

            lines.append(line)

        if not lines:
            return True

        return bool(self.IIFE_OPEN.match(lines[0])) and lines[-1] == "})();"

    def _exposed_names(self, path):
        """Names this file puts into the SHARED scope. Empty when isolated."""

        if self._is_scope_isolated(path):
            return set()

        return set(self.DECL.findall(path.read_text(encoding="utf-8")))

    def test_no_two_doctype_js_files_share_a_top_level_name(self):
        """The general invariant, for every DocType the hook registers."""

        collisions = []

        for doctype, paths in self._hooked_doctype_js().items():
            if len(paths) < 2:
                continue

            seen = {}

            for path in paths:
                for name in self._exposed_names(path):
                    if name in seen:
                        collisions.append(
                            f"{doctype}: '{name}' declared in both "
                            f"{seen[name].name} and {path.name}")
                    else:
                        seen[name] = path

        self.assertEqual(
            collisions, [],
            "doctype_js files for one DocType are concatenated into a single "
            "script, so a shared top-level name collides:\n"
            + "\n".join(collisions))

    def test_payment_request_scripts_are_scope_isolated(self):
        """Each Payment Request script must expose NOTHING at top level."""

        paths = self._hooked_doctype_js().get("Payment Request", [])

        self.assertGreaterEqual(len(paths), 2,
                                "expected the panel and reminder scripts")

        for path in paths:
            self.assertTrue(path.exists(), f"{path} is registered but missing")
            self.assertTrue(
                self._is_scope_isolated(path),
                f"{path.name} is not wrapped in an IIFE, so its declarations "
                f"reach the scope it shares with every other Payment Request "
                f"doctype_js file")
            self.assertEqual(self._exposed_names(path), set())

    def test_the_combined_payment_request_script_declares_nothing_globally(self):
        """Concatenated in the real hook order, as Frappe assembles it."""

        paths = self._hooked_doctype_js().get("Payment Request", [])
        blob = ""
        exposed = set()

        for path in paths:
            blob += (f"\n\n/* Adding {path.name} */\n\n"
                     + path.read_text(encoding="utf-8"))
            exposed |= self._exposed_names(path)

        self.assertEqual(
            exposed, set(),
            "the combined Payment Request script exposes names to the shared "
            "scope, so two files can collide in one browser scope")

        # Both must still register a form handler -- isolation must not have
        # hidden the registrations, which are calls rather than declarations.
        self.assertEqual(
            blob.count("frappe.ui.form.on('Payment Request'"), len(paths),
            "every Payment Request script must register its own form handler")
