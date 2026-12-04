# Copyright (c) 2026, YOB and Shayona
"""Phase 37A requirement 9: Payment Due Date and the derived Due Alert.

NO REAL EMAIL IS SENT. `frappe.sendmail` is patched in `setUp`, before any
fixture exists, for the reminder-anchor cases.

Every date comparison here is DATE-ONLY. The Phase 37A production defect was a
datetime/str comparison, so these tests deliberately feed `on_date` explicitly
rather than depending on the clock.
"""

import inspect
import pathlib
import re
import unittest
from unittest.mock import patch

import frappe
from frappe.utils import add_days, getdate, today

from yob_storefront.services import collection_service as cs
from yob_storefront.services import payment_due_service as ds
from yob_storefront.services import reminder_service as rs
from yob_storefront.tests import payment_fixtures as fx

SAVEPOINT = "yob_due_date"


class DueDateCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not fx.seeded():
            raise unittest.SkipTest("requires seed_demo_data on the test site")

    def setUp(self):
        frappe.set_user("Administrator")

        self._mail = patch.object(frappe, "sendmail", return_value=None)
        self._mail.start()
        self.addCleanup(self._mail.stop)
        self.addCleanup(frappe.clear_cache)
        self.addCleanup(self._restore)

        frappe.db.savepoint(SAVEPOINT)

    def _restore(self):
        try:
            frappe.db.rollback(save_point=SAVEPOINT)
        except Exception:
            frappe.db.rollback()

    def invoice_pr(self, due_in=15, submit=True):
        si = fx.make_sales_invoice(qty=1)
        frappe.db.set_value("Sales Invoice", si.name, "due_date",
                            add_days(today(), due_in))
        frappe.clear_document_cache("Sales Invoice", si.name)
        return fx.make_backend_payment_request(si.reload(), submit=submit)

    def order_pr(self, submit=True):
        so = fx.make_sales_order(qty=2)
        return fx.make_backend_payment_request(so, submit=submit)

    def set_schedule(self, sales_order, *due_dates):
        """Replace a submitted Sales Order's payment schedule rows directly.

        `db` writes rather than a save: the order is submitted and the schedule
        is not an `allow_on_submit` table, and this test is about how the
        RESOLVER reads a schedule, not about ERPNext's amendment rules.
        """

        frappe.db.delete("Payment Schedule",
                         {"parent": sales_order, "parenttype": "Sales Order"})

        for idx, due in enumerate(due_dates, start=1):
            frappe.get_doc({
                "doctype": "Payment Schedule",
                "parent": sales_order,
                "parenttype": "Sales Order",
                "parentfield": "payment_schedule",
                "idx": idx,
                "due_date": due,
                "invoice_portion": 100 / len(due_dates),
                "payment_amount": 100,
            }).insert(ignore_permissions=True)

        frappe.clear_document_cache("Sales Order", sales_order)


# =========================================================
# 1. THE FIELD
# =========================================================

class FieldCase(DueDateCase):

    def test_the_field_exists_and_is_a_date(self):
        field = frappe.get_meta("Payment Request").get_field(ds.F_PAYMENT_DUE)

        self.assertIsNotNone(field, "Payment Due Date was not installed")
        self.assertEqual(field.fieldtype, "Date")
        self.assertEqual(field.label, "Payment Due Date")

    def test_it_is_editable_after_submission(self):
        field = frappe.get_meta("Payment Request").get_field(ds.F_PAYMENT_DUE)

        self.assertTrue(field.allow_on_submit,
                        "the due date cannot be corrected after submission")

    def test_it_is_listable_and_filterable(self):
        field = frappe.get_meta("Payment Request").get_field(ds.F_PAYMENT_DUE)

        self.assertTrue(field.in_list_view, "not shown in the list")
        self.assertTrue(field.in_standard_filter, "not offered as a filter")
        self.assertTrue(field.search_index, "filtering it would table-scan")

    def test_it_is_separate_from_the_reminder_date(self):
        """Two fields, two questions. Collapsing them would misstate one."""

        meta = frappe.get_meta("Payment Request")

        self.assertIsNotNone(meta.get_field("custom_reminder_due_date"))
        self.assertNotEqual(ds.F_PAYMENT_DUE, "custom_reminder_due_date")


# =========================================================
# 2. AUTOMATIC RESOLUTION
# =========================================================

class ResolutionCase(DueDateCase):

    def test_a_sales_invoice_populates_from_its_due_date(self):
        pr = self.invoice_pr(due_in=15)

        self.assertEqual(getdate(pr.get(ds.F_PAYMENT_DUE)),
                         getdate(add_days(today(), 15)))

    def test_a_sales_order_with_one_scheduled_date_populates(self):
        so = fx.make_sales_order(qty=2)
        self.set_schedule(so.name, add_days(today(), 20))

        pr = fx.make_backend_payment_request(frappe.get_doc("Sales Order", so.name),
                                             submit=True)

        self.assertEqual(getdate(pr.get(ds.F_PAYMENT_DUE)),
                         getdate(add_days(today(), 20)))

    def test_rows_sharing_one_date_are_not_ambiguous(self):
        """One deadline split across terms is still one deadline."""

        so = fx.make_sales_order(qty=2)
        same = add_days(today(), 12)
        self.set_schedule(so.name, same, same)

        self.assertEqual(ds._sales_order_due_date(so.name), getdate(same))

    def test_an_ambiguous_schedule_populates_nothing(self):
        """Two different instalment dates have no single correct answer."""

        so = fx.make_sales_order(qty=2)
        self.set_schedule(so.name, add_days(today(), 10), add_days(today(), 40))

        self.assertIsNone(ds._sales_order_due_date(so.name))

        pr = fx.make_backend_payment_request(frappe.get_doc("Sales Order", so.name),
                                             submit=True)

        self.assertFalse(pr.get(ds.F_PAYMENT_DUE),
                         "a date was invented from an ambiguous schedule")

    def test_an_empty_schedule_populates_nothing(self):
        so = fx.make_sales_order(qty=2)
        frappe.db.delete("Payment Schedule",
                         {"parent": so.name, "parenttype": "Sales Order"})
        frappe.clear_document_cache("Sales Order", so.name)

        self.assertIsNone(ds._sales_order_due_date(so.name))

    def test_an_unresolvable_reference_populates_nothing(self):
        pr = self.order_pr()
        pr.reference_doctype = "Quotation"

        self.assertIsNone(ds.resolve_payment_due_date(pr))

    def test_a_missing_reference_populates_nothing(self):
        pr = self.order_pr()
        pr.reference_name = "SO-DOES-NOT-EXIST"

        self.assertIsNone(ds.resolve_payment_due_date(pr))


# =========================================================
# 3. MANUAL VALUES ARE NEVER OVERWRITTEN
# =========================================================

class ManualValueCase(DueDateCase):

    def test_a_manual_date_survives_insert(self):
        si = fx.make_sales_invoice(qty=1)
        chosen = add_days(today(), 3)

        pr = fx.make_backend_payment_request(si, submit=False)
        pr.set(ds.F_PAYMENT_DUE, chosen)
        pr.save()
        pr.reload()

        self.assertEqual(getdate(pr.get(ds.F_PAYMENT_DUE)), getdate(chosen),
                         "the automatic value overwrote a typed one")

    def test_the_date_can_be_changed_after_submission(self):
        """`allow_on_submit`, i.e. the date stays correctable.

        This does NOT exercise the overwrite guard: Frappe runs
        `before_update_after_submit` instead of `validate` on a submitted save
        (`frappe/model/document.py:1663`), so the seeding hook cannot fire here
        at all. The DRAFT cases below are what prove the guard.
        """

        pr = self.invoice_pr(due_in=15)
        self.assertEqual(pr.docstatus, 1)

        moved = add_days(today(), 45)
        pr.set(ds.F_PAYMENT_DUE, moved)
        pr.save()          # must not raise
        pr.reload()

        self.assertEqual(getdate(pr.get(ds.F_PAYMENT_DUE)), getdate(moved))

    def test_clearing_the_date_on_a_draft_keeps_it_cleared(self):
        """"Never overwrite a manual value" has to include the value BLANK.

        A DRAFT, deliberately: a draft save runs `validate`, so this is the one
        path where the seeding hook could undo a staff decision. ERPNext leaves
        Payment Requests in Draft whenever
        `Accounts Settings.create_pr_in_draft_status` is on, so it is the
        ordinary case rather than an edge one.

        Without the `is_new()` guard the hook would re-resolve the invoice's
        due date here and a cleared field could never stay cleared.
        """

        si = fx.make_sales_invoice(qty=1)
        pr = fx.make_backend_payment_request(si, submit=False)

        self.assertEqual(pr.docstatus, 0)
        self.assertTrue(pr.get(ds.F_PAYMENT_DUE),
                        "fixture did not seed a date; this test needs one to clear")

        pr.set(ds.F_PAYMENT_DUE, None)
        pr.save()
        pr.reload()

        self.assertFalse(pr.get(ds.F_PAYMENT_DUE),
                         "a deliberately cleared due date came back")

    def test_an_unrelated_draft_save_does_not_reseed_the_date(self):
        si = fx.make_sales_invoice(qty=1)
        pr = fx.make_backend_payment_request(si, submit=False)

        pr.set(ds.F_PAYMENT_DUE, None)
        pr.save()
        pr.reload()

        pr.custom_reminder_subject = "Unrelated edit"
        pr.save()
        pr.reload()

        self.assertFalse(pr.get(ds.F_PAYMENT_DUE),
                         "an unrelated edit re-seeded a cleared due date")

    def test_a_changed_draft_date_is_not_reverted_to_the_invoice_date(self):
        """A corrected date must survive later draft saves."""

        si = fx.make_sales_invoice(qty=1)
        pr = fx.make_backend_payment_request(si, submit=False)

        corrected = add_days(today(), 2)
        pr.set(ds.F_PAYMENT_DUE, corrected)
        pr.save()

        pr.reload()
        pr.custom_reminder_subject = "Another edit"
        pr.save()
        pr.reload()

        self.assertEqual(getdate(pr.get(ds.F_PAYMENT_DUE)), getdate(corrected),
                         "the invoice date overwrote a corrected one")


# =========================================================
# 4. THE FIVE COLOUR BANDS
# =========================================================

class ThresholdCase(DueDateCase):

    def alert(self, days_overdue, pr=None):
        """An alert computed as if today were `days_overdue` past the due date."""

        pr = pr or self.invoice_pr(due_in=15)
        due = getdate(add_days(today(), 15))
        pr.set(ds.F_PAYMENT_DUE, due)

        return ds.due_alert(pr, on_date=add_days(due, days_overdue))

    def test_a_future_date_is_not_due(self):
        alert = self.alert(-1)

        self.assertEqual(alert["state"], ds.NOT_DUE)
        self.assertEqual(alert["label"], "Not Due")
        self.assertEqual(alert["days_overdue"], -1)

    def test_the_due_date_itself_is_due_today(self):
        alert = self.alert(0)

        self.assertEqual(alert["state"], ds.DUE_TODAY)
        self.assertEqual(alert["label"], "Due Today")
        self.assertEqual(alert["days_overdue"], 0)

    def test_one_to_seven_days_is_the_recent_band(self):
        for days in (1, 4, 7):
            with self.subTest(days=days):
                self.assertEqual(self.alert(days)["state"], ds.OVERDUE_RECENT)

    def test_eight_to_thirty_days_is_the_medium_band(self):
        for days in (8, 18, 30):
            with self.subTest(days=days):
                self.assertEqual(self.alert(days)["state"], ds.OVERDUE_MEDIUM)

    def test_beyond_thirty_days_is_the_severe_band(self):
        for days in (31, 90, 400):
            with self.subTest(days=days):
                self.assertEqual(self.alert(days)["state"], ds.OVERDUE_SEVERE)

    def test_the_boundaries_land_in_the_expected_bands(self):
        """The off-by-one cases, pinned explicitly."""

        self.assertEqual(self.alert(ds.OVERDUE_RECENT_MAX)["state"],
                         ds.OVERDUE_RECENT)
        self.assertEqual(self.alert(ds.OVERDUE_RECENT_MAX + 1)["state"],
                         ds.OVERDUE_MEDIUM)
        self.assertEqual(self.alert(ds.OVERDUE_MEDIUM_MAX)["state"],
                         ds.OVERDUE_MEDIUM)
        self.assertEqual(self.alert(ds.OVERDUE_MEDIUM_MAX + 1)["state"],
                         ds.OVERDUE_SEVERE)

    def test_the_overdue_duration_is_shown(self):
        self.assertEqual(self.alert(18)["label"], "Overdue 18 days")

    def test_one_day_overdue_is_singular(self):
        self.assertEqual(self.alert(1)["label"], "Overdue 1 day")

    def test_no_due_date_means_no_alert(self):
        pr = self.order_pr()
        pr.set(ds.F_PAYMENT_DUE, None)

        self.assertIsNone(ds.due_alert(pr))


# =========================================================
# 5. EXCLUSIONS
# =========================================================

class ExclusionCase(DueDateCase):

    def overdue_pr(self):
        pr = self.invoice_pr(due_in=15)
        pr.set(ds.F_PAYMENT_DUE, add_days(today(), -20))
        return pr

    def test_an_unpaid_overdue_request_warns(self):
        alert = ds.due_alert(self.overdue_pr())

        self.assertIsNotNone(alert)
        self.assertEqual(alert["state"], ds.OVERDUE_MEDIUM)

    def test_a_paid_request_shows_no_overdue_warning(self):
        pr = self.overdue_pr()
        pr.save()
        cs.record_manual_collection(pr.name, amount=pr.grand_total)
        pr.reload()

        self.assertEqual(cs.derived_status(pr), cs.PAID)
        self.assertIsNone(ds.due_alert(pr),
                          "a settled obligation is being chased as overdue")

    def test_a_cancelled_document_shows_no_overdue_warning(self):
        pr = self.overdue_pr()
        pr.docstatus = 2

        self.assertIsNone(ds.due_alert(pr))

    def test_a_partially_paid_request_still_warns(self):
        """Its remainder is a live receivable; hiding it would hide a debt."""

        pr = self.overdue_pr()
        pr.save()
        cs.record_manual_collection(pr.name, amount=pr.grand_total / 4)
        pr.reload()
        pr.set(ds.F_PAYMENT_DUE, add_days(today(), -20))

        self.assertEqual(cs.derived_status(pr), cs.PARTIALLY_PAID)

        alert = ds.due_alert(pr)
        self.assertIsNotNone(alert, "a part-paid overdue balance stopped warning")
        self.assertEqual(alert["state"], ds.OVERDUE_MEDIUM)

    def test_partially_paid_is_not_in_the_silent_list(self):
        self.assertNotIn(cs.PARTIALLY_PAID, ds.SILENT_STATUSES)


# =========================================================
# 6. NOTHING DATE-DEPENDENT IS STORED
# =========================================================

class RolloverCase(DueDateCase):

    def test_the_alert_rolls_over_without_a_scheduler(self):
        """The same stored row answers differently as the date advances.

        Proves the overdue state is derived, not persisted: no job runs here
        and nothing is re-saved between the three reads.
        """

        pr = self.invoice_pr(due_in=15)
        due = getdate(add_days(today(), 15))
        pr.set(ds.F_PAYMENT_DUE, due)

        before = ds.due_alert(pr, on_date=add_days(due, -1))
        on_day = ds.due_alert(pr, on_date=due)
        after = ds.due_alert(pr, on_date=add_days(due, 1))

        self.assertEqual(
            [before["state"], on_day["state"], after["state"]],
            [ds.NOT_DUE, ds.DUE_TODAY, ds.OVERDUE_RECENT])

    def test_no_overdue_state_is_stored_on_the_request(self):
        fields = {f.fieldname for f in frappe.get_meta("Payment Request").fields}

        for forbidden in ("custom_overdue", "custom_overdue_status",
                          "custom_due_alert", "custom_days_overdue"):
            self.assertNotIn(forbidden, fields,
                             f"{forbidden} would go stale at midnight")

    def test_a_date_only_comparison_survives_a_datetime(self):
        """A `str` or `datetime` must compare as a calendar date.

        This is the Phase 37A production defect's shape, applied to the new
        field before it can happen again.
        """

        pr = self.invoice_pr(due_in=15)
        due = getdate(add_days(today(), 15))

        for value in (due, str(due), f"{due} 00:00:00"):
            with self.subTest(value=repr(value)):
                pr.set(ds.F_PAYMENT_DUE, value)
                alert = ds.due_alert(pr, on_date=add_days(due, 3))

                self.assertEqual(alert["days_overdue"], 3)


# =========================================================
# 7. LIST BEHAVIOUR
# =========================================================

LIST_JS = (pathlib.Path(frappe.get_app_path("yob_storefront"))
           / "public" / "js" / "payment_request_list.js")


class ListCase(DueDateCase):

    def test_the_due_date_is_filterable_in_the_list(self):
        pr = self.invoice_pr(due_in=15)
        pr.set(ds.F_PAYMENT_DUE, add_days(today(), -5))
        pr.save()

        overdue = frappe.get_all(
            "Payment Request",
            filters={ds.F_PAYMENT_DUE: ["<", today()], "name": pr.name},
            pluck="name")

        self.assertIn(pr.name, overdue, "the due date is not queryable")

    def test_a_future_date_is_excluded_by_the_overdue_filter(self):
        pr = self.invoice_pr(due_in=15)
        pr.save()

        overdue = frappe.get_all(
            "Payment Request",
            filters={ds.F_PAYMENT_DUE: ["<", today()], "name": pr.name},
            pluck="name")

        self.assertEqual(overdue, [])

    def test_the_collection_status_indicator_is_untouched(self):
        """The Due Alert is a formatter; it must not take the indicator."""

        source = LIST_JS.read_text()

        self.assertIn("SETTINGS.formatters", source,
                      "the Due Alert is not a formatter")
        self.assertEqual(
            source.count("SETTINGS.get_indicator ="), 1,
            "the Due Alert added a second get_indicator")
        self.assertIn("custom_collection_status", source)

    def test_erpnext_list_settings_are_extended_not_replaced(self):
        source = LIST_JS.read_text()

        self.assertIn(
            'frappe.listview_settings["Payment Request"] =\n\t\tfrappe.listview_settings["Payment Request"] || {}',
            source.replace("\r\n", "\n"),
            "the list settings object is being replaced, not extended")

    def test_the_due_date_is_requested_by_the_list(self):
        source = LIST_JS.read_text()

        self.assertIn("custom_payment_due_date", source)
        self.assertIn("add_fields", source)

    def test_the_overdue_filter_is_not_applied_by_default(self):
        """A default filter would silently hide most of the list."""

        source = LIST_JS.read_text()

        self.assertNotIn("SETTINGS.filters =", source,
                         "an Overdue default filter would hide ordinary rows")
        self.assertIn("add_menu_item", source,
                      "the Overdue quick filter is not offered anywhere")


class OverdueFilterCase(DueDateCase):
    """The Overdue quick filter, exercised as a QUERY rather than as source text.

    The menu item builds these conditions; running them against the database
    is what proves the three exclusions actually exclude.
    """

    #: The exact conditions `payment_request_list.js` applies.
    def overdue_names(self):
        return frappe.get_all(
            "Payment Request",
            filters=[
                ["custom_payment_due_date", "is", "set"],
                ["custom_payment_due_date", "<", today()],
                ["custom_collection_status", "not in", list(ds.SILENT_STATUSES)],
                ["docstatus", "!=", 2],
            ],
            pluck="name")

    def overdue_pr(self, days=20):
        pr = self.invoice_pr(due_in=15)
        frappe.db.set_value("Payment Request", pr.name,
                            ds.F_PAYMENT_DUE, add_days(today(), -days),
                            update_modified=False)
        frappe.clear_document_cache("Payment Request", pr.name)
        return pr

    def test_an_overdue_unpaid_request_is_included(self):
        pr = self.overdue_pr()

        self.assertIn(pr.name, self.overdue_names())

    def test_a_request_with_no_due_date_is_excluded(self):
        pr = self.overdue_pr()
        frappe.db.set_value("Payment Request", pr.name, ds.F_PAYMENT_DUE, None,
                            update_modified=False)
        frappe.clear_document_cache("Payment Request", pr.name)

        self.assertNotIn(pr.name, self.overdue_names(),
                         "a request with no due date showed as overdue")

    def test_a_future_due_date_is_excluded(self):
        pr = self.overdue_pr(days=-30)

        self.assertNotIn(pr.name, self.overdue_names())

    def test_a_paid_request_is_excluded(self):
        pr = self.overdue_pr()
        pr.reload()
        cs.record_manual_collection(pr.name, amount=pr.grand_total)

        self.assertEqual(
            frappe.db.get_value("Payment Request", pr.name,
                                "custom_collection_status"), cs.PAID)
        self.assertNotIn(pr.name, self.overdue_names(),
                         "a fully collected request showed as overdue")

    def test_a_cancelled_request_is_excluded(self):
        pr = self.overdue_pr()
        frappe.db.set_value("Payment Request", pr.name,
                            "custom_collection_status", cs.CANCELLED,
                            update_modified=False)
        frappe.clear_document_cache("Payment Request", pr.name)

        self.assertNotIn(pr.name, self.overdue_names())

    def test_a_cancelled_document_is_excluded_whatever_its_projection(self):
        pr = self.overdue_pr()
        frappe.db.set_value("Payment Request", pr.name,
                            {"docstatus": 2,
                             "custom_collection_status": cs.UNPAID},
                            update_modified=False)
        frappe.clear_document_cache("Payment Request", pr.name)

        self.assertNotIn(pr.name, self.overdue_names(),
                         "a cancelled document showed as overdue")

    def test_a_partially_paid_request_is_still_included(self):
        pr = self.overdue_pr()
        pr.reload()
        cs.record_manual_collection(pr.name, amount=pr.grand_total / 4)

        self.assertEqual(
            frappe.db.get_value("Payment Request", pr.name,
                                "custom_collection_status"), cs.PARTIALLY_PAID)
        self.assertIn(pr.name, self.overdue_names(),
                      "a part-paid overdue balance dropped out of the filter")

    def test_the_filter_in_the_list_js_matches_the_one_tested_here(self):
        """Source and test must apply the same four conditions."""

        source = LIST_JS.read_text()
        menu = source[source.index("Show Overdue Only"):]
        menu = menu[:menu.index("]);")]

        # Whitespace-insensitive: the menu block is multi-line and formatted.
        condensed = " ".join(menu.split())

        self.assertIn('"custom_payment_due_date", "is", "set"', condensed,
                      "the is-set condition is missing from the quick filter")
        self.assertIn('"custom_payment_due_date", "<"', condensed,
                      "the overdue comparison is missing")
        self.assertIn('"custom_collection_status", "not in", SILENT', condensed,
                      "Paid/Cancelled are no longer excluded")
        self.assertIn('"docstatus", "!=", 2', condensed,
                      "cancelled documents are no longer excluded")


class ThresholdParityCase(unittest.TestCase):
    """The browser classifies rows without a server call, so the thresholds
    are duplicated in JavaScript. This fails if the two ever disagree."""

    def test_the_js_thresholds_match_the_python_ones(self):
        source = LIST_JS.read_text()

        found = {
            name: int(match.group(1))
            for name, match in (
                (n, re.search(rf"const {n} = (\d+);", source))
                for n in ("OVERDUE_RECENT_MAX", "OVERDUE_MEDIUM_MAX"))
            if match
        }

        self.assertEqual(found,
                         {"OVERDUE_RECENT_MAX": ds.OVERDUE_RECENT_MAX,
                          "OVERDUE_MEDIUM_MAX": ds.OVERDUE_MEDIUM_MAX},
                         "the list formatter's bands drifted from the server's")

    def test_the_js_silent_statuses_match_the_python_ones(self):
        source = LIST_JS.read_text()
        match = re.search(r"const SILENT = \[([^\]]*)\]", source)

        self.assertIsNotNone(match, "the JS silent-status list was renamed")

        js_silent = tuple(v.strip().strip('"\'')
                          for v in match.group(1).split(",") if v.strip())

        self.assertEqual(js_silent, ds.SILENT_STATUSES,
                         "the list and the server disagree about which "
                         "obligations show no overdue warning")


# =========================================================
# 8. THE DESK FORM PANEL
# =========================================================

class PanelCase(DueDateCase):
    """The form and the list must not disagree about overdue-ness.

    The panel carries the SERVER's alert, so the form renders the same answer
    `due_alert()` gives rather than recomputing a second one in JavaScript.
    """

    def panel(self, pr):
        from yob_storefront.desk import payment_request as desk

        return inspect.unwrap(desk.get_payment_panel)(payment_request=pr.name)

    def test_the_panel_carries_the_due_date_and_alert(self):
        pr = self.invoice_pr(due_in=15)
        frappe.db.set_value("Payment Request", pr.name,
                            ds.F_PAYMENT_DUE, add_days(today(), -10),
                            update_modified=False)
        frappe.clear_document_cache("Payment Request", pr.name)

        panel = self.panel(pr)
        data = panel.get("data", panel)

        self.assertTrue(data["payment_due_date"])
        self.assertEqual(data["due_alert"]["state"], ds.OVERDUE_MEDIUM)
        self.assertEqual(data["due_alert"]["days_overdue"], 10)

    def test_the_panel_alert_is_none_without_a_due_date(self):
        pr = self.order_pr()
        frappe.db.set_value("Payment Request", pr.name, ds.F_PAYMENT_DUE, None,
                            update_modified=False)
        frappe.clear_document_cache("Payment Request", pr.name)

        data = self.panel(pr)
        data = data.get("data", data)

        self.assertIsNone(data["due_alert"])

    def test_the_panel_alert_matches_the_service(self):
        """One authority, not two."""

        pr = self.invoice_pr(due_in=15)
        frappe.db.set_value("Payment Request", pr.name,
                            ds.F_PAYMENT_DUE, add_days(today(), -3),
                            update_modified=False)
        frappe.clear_document_cache("Payment Request", pr.name)

        data = self.panel(pr)
        data = data.get("data", data)
        direct = ds.due_alert(frappe.get_doc("Payment Request", pr.name))

        self.assertEqual(data["due_alert"]["state"], direct["state"])
        self.assertEqual(data["due_alert"]["label"], direct["label"])

    def test_the_form_renderer_does_not_reclassify(self):
        """The panel JS renders the server's state; it must not band dates."""

        source = (pathlib.Path(frappe.get_app_path("yob_storefront"))
                  / "public" / "js" / "payment_request_panel.js").read_text()

        self.assertIn("panel.due_alert.state", source,
                      "the form is not using the server's state")
        for forbidden in ("OVERDUE_RECENT_MAX", "get_day_diff"):
            self.assertNotIn(
                forbidden, source,
                f"the form panel is recomputing overdue-ness ({forbidden})")


# =========================================================
# 8. REMINDER INTEGRATION
# =========================================================

class ReminderAnchorCase(DueDateCase):

    def test_an_explicit_reminder_date_wins(self):
        pr = self.invoice_pr(due_in=15)
        pr.set(ds.F_PAYMENT_DUE, add_days(today(), 10))
        pr.set(rs.F_DUE, add_days(today(), 60))

        self.assertEqual(getdate(rs.schedule_anchor(pr)),
                         getdate(add_days(today(), 60)))

    def test_the_payment_due_date_is_the_fallback(self):
        pr = self.invoice_pr(due_in=15)
        pr.set(ds.F_PAYMENT_DUE, add_days(today(), 10))
        pr.set(rs.F_DUE, None)

        self.assertEqual(getdate(rs.schedule_anchor(pr)),
                         getdate(add_days(today(), 10)))

    def test_neither_date_means_no_anchor(self):
        pr = self.order_pr()
        pr.set(ds.F_PAYMENT_DUE, None)
        pr.set(rs.F_DUE, None)

        self.assertIsNone(rs.schedule_anchor(pr))

    def test_the_day_offset_uses_the_fallback(self):
        pr = self.invoice_pr(due_in=15)
        pr.set(ds.F_PAYMENT_DUE, add_days(today(), -5))
        pr.set(rs.F_DUE, None)

        self.assertEqual(rs.day_offset(pr), 5)

    def test_the_renewal_date_is_not_treated_as_a_payment_due_date(self):
        """The fallback is deliberately one-directional.

        A renewal or expiry date must never become the date money was owed --
        they are different facts, and only one of them is a receivable.
        """

        pr = self.invoice_pr(due_in=15)
        pr.set(ds.F_PAYMENT_DUE, None)
        pr.set(rs.F_DUE, add_days(today(), -40))

        self.assertIsNone(ds.due_alert(pr),
                          "a renewal date produced an overdue payment warning")

    def test_subscription_behaviour_is_unchanged_when_both_are_set(self):
        """A renewal obligation keeps measuring from its renewal date."""

        pr = self.invoice_pr(due_in=15)
        renewal = add_days(today(), -3)
        pr.set(rs.F_DUE, renewal)
        pr.set(ds.F_PAYMENT_DUE, add_days(today(), -30))

        self.assertEqual(rs.day_offset(pr), 3)
