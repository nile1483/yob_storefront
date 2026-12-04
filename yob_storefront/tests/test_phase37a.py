# Copyright (c) 2026, YOB and Shayona
"""Phase 37A: submitted-update fix, link validity, favicon, native email,
CC/BCC, PDF attachment and generated HTML.

NO REAL EMAIL IS SENT. `frappe.sendmail` is patched in `setUp`, before any
fixture exists, and records the call instead of performing it.
"""

import inspect
import unittest
from unittest.mock import patch

import frappe
from frappe.utils import add_days, get_datetime, now_datetime, today

from yob_storefront.api import cms
from yob_storefront.desk import payment_reminder as api
from yob_storefront.services import collection_service as cs
from yob_storefront.services import payment_request_service as prs
from yob_storefront.services import reminder_service as rs
from yob_storefront.tests import payment_fixtures as fx

SAVEPOINT = "yob_phase37a"


class Phase37ACase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not fx.seeded():
            raise unittest.SkipTest("requires seed_demo_data on the test site")

    def setUp(self):
        frappe.set_user("Administrator")

        self.sent = []
        self._mail = patch.object(frappe, "sendmail", side_effect=self._fake_sendmail)
        self._mail.start()
        self.commits = []
        self._commit = patch.object(frappe.db, "commit",
                                    side_effect=lambda: self.commits.append(True))
        self._commit.start()

        self.addCleanup(self._commit.stop)
        self.addCleanup(self._mail.stop)
        self.addCleanup(frappe.clear_cache)
        self.addCleanup(self._restore)

        frappe.db.savepoint(SAVEPOINT)
        fx.set_public_base_url()
        frappe.db.set_value("Customer", fx.CUSTOMER, "email_id",
                            "yob-demo-buyer@example.test")
        frappe.clear_document_cache("Customer", fx.CUSTOMER)

    def _restore(self):
        try:
            frappe.db.rollback(save_point=SAVEPOINT)
        except Exception:
            frappe.db.rollback()

    def _fake_sendmail(self, **kwargs):
        self.sent.append(kwargs)
        queue = frappe.get_doc({
            "doctype": "Email Queue", "status": "Not Sent", "priority": 1,
            "sender": "tests@example.test", "message": kwargs.get("message") or "",
            "recipients": [{"recipient": r, "status": "Not Sent"}
                           for r in (kwargs.get("recipients") or [])],
        })
        queue.insert(ignore_permissions=True)
        return queue

    def setting(self, **values):
        for key, value in values.items():
            frappe.db.set_single_value("YOB Store Settings", key, value)
        frappe.clear_document_cache("YOB Store Settings", "YOB Store Settings")

    def backend_pr(self, submit=True, qty=3):
        so = fx.make_sales_order(qty=qty)
        return fx.make_backend_payment_request(so, submit=submit)


# =========================================================
# 3. SUBMITTED PAYMENT REQUEST UPDATE
# =========================================================

class SubmittedUpdateCase(Phase37ACase):
    """The production error: changing an allowed field after submit."""

    def test_a_string_expiry_no_longer_breaks_the_status_calculation(self):
        pr = self.backend_pr()
        prs.issue_public_credential(pr)
        pr.reload()

        self.assertIsInstance(pr.get("custom_checkout_expiry"),
                              type(get_datetime(now_datetime())))

        # Exactly what Desk, `frappe.client.set_value` and the REST API hand
        # the controller: the value as a STRING.
        pr.custom_checkout_expiry = str(pr.custom_checkout_expiry)

        # Before the fix this raised
        #   TypeError: '<' not supported between 'str' and 'datetime.datetime'
        self.assertIn(cs.derived_status(pr), cs.PROJECTED_STATUSES + (cs.EXPIRED,))
        self.assertIsInstance(cs.is_link_expired(pr), bool)

    def test_stop_reminders_after_can_be_set_on_a_submitted_request(self):
        """The exact production reproduction."""

        pr = self.backend_pr()
        prs.issue_public_credential(pr)
        pr.reload()
        self.assertEqual(pr.docstatus, 1)

        pr.custom_checkout_expiry = str(pr.get("custom_checkout_expiry"))
        pr.custom_reminder_stop_after = add_days(today(), 30)
        pr.save()          # must not raise

        pr.reload()
        self.assertEqual(str(pr.custom_reminder_stop_after), add_days(today(), 30))

    def test_every_permitted_reminder_setting_survives_an_update_after_submit(self):
        pr = self.backend_pr()
        prs.issue_public_credential(pr)
        pr.reload()

        pr.custom_checkout_expiry = str(pr.get("custom_checkout_expiry"))
        pr.custom_reminders_enabled = 1
        pr.custom_reminder_due_date = add_days(today(), 10)
        pr.custom_reminder_pause_until = add_days(today(), 2)
        pr.custom_reminder_recipient = "ops@example.test"
        pr.custom_reminder_subject = "Subject"
        pr.custom_reminder_plain_message = "A note."
        pr.save()

        pr.reload()
        self.assertTrue(pr.custom_reminders_enabled)
        self.assertEqual(pr.custom_reminder_recipient, "ops@example.test")
        self.assertEqual(pr.custom_reminder_plain_message, "A note.")
        # And no cancellation or amendment was needed.
        self.assertEqual(pr.docstatus, 1)

    def test_no_payment_link_at_all_is_not_expired(self):
        """`get_datetime(None)` returns NOW, so blank must be checked first.

        Every other test in this class issues a credential before looking, so
        this case escaped the first implementation of `credential_expiry` and
        was caught by `test_payment_request_panel` instead -- an obligation that
        has never had a link read as `Expired`, which is a member of
        `UNCOLLECTIBLE_STATUSES`, so collection on it would have been REFUSED.
        """

        pr = self.backend_pr()

        self.assertFalse(pr.get("custom_checkout_expiry"),
                         "fixture already has a link; this test needs one without")

        self.assertIsNone(cs.credential_expiry(pr))
        self.assertFalse(cs.is_link_expired(pr))
        self.assertNotEqual(cs.derived_status(pr), cs.EXPIRED)
        self.assertTrue(cs.is_collectible(pr),
                        "a link-less obligation stopped being collectible")

    def test_an_empty_string_expiry_is_not_expired_either(self):
        """A cleared Desk field arrives as `''`, which is also not a datetime."""

        pr = self.backend_pr()
        pr.custom_checkout_expiry = ""

        self.assertIsNone(cs.credential_expiry(pr))
        self.assertFalse(cs.is_link_expired(pr))

    def test_an_expired_string_is_still_read_as_expired(self):
        """Normalising must not change expiry SEMANTICS, only the type."""

        pr = self.backend_pr()
        prs.issue_public_credential(pr)
        frappe.db.set_value("Payment Request", pr.name,
                            "custom_checkout_expiry", "2020-01-01 00:00:00")
        frappe.clear_document_cache("Payment Request", pr.name)
        pr.reload()

        pr.custom_checkout_expiry = str(pr.get("custom_checkout_expiry"))
        self.assertTrue(cs.is_link_expired(pr))

        pr.custom_checkout_expiry = str(add_days(now_datetime(), 5))
        self.assertFalse(cs.is_link_expired(pr))


# =========================================================
# 4. CONFIGURABLE PAYMENT LINK VALIDITY
# =========================================================

class LinkValidityCase(Phase37ACase):

    def test_the_default_is_120_days(self):
        self.setting(payment_link_validity_days=0)
        self.assertEqual(prs.public_link_ttl().days, 120)

    def test_the_configured_value_is_applied_to_a_staff_link(self):
        self.setting(payment_link_validity_days=45)
        pr = self.backend_pr()
        prs.issue_public_credential(pr)
        pr.reload()

        expiry = get_datetime(pr.custom_checkout_expiry)
        self.assertEqual((expiry.date() - now_datetime().date()).days, 45)

    def test_the_cart_checkout_expiry_stays_short(self):
        """A storefront cart credential is a live session, not a mailed link."""

        self.setting(payment_link_validity_days=120)
        self.assertEqual(prs.CHECKOUT_TOKEN_TTL.total_seconds(), 3600)

    def test_rotation_gives_a_staff_link_the_configured_validity(self):
        """It used to give every rotated link one hour, cart or not."""

        self.setting(payment_link_validity_days=60)
        pr = self.backend_pr()
        prs.issue_public_credential(pr)

        prs.rotate_credential(pr.name)
        pr.reload()

        expiry = get_datetime(pr.custom_checkout_expiry)
        self.assertEqual((expiry.date() - now_datetime().date()).days, 60,
                         "a rotated staff link did not get the configured validity")

    def test_an_invalid_validity_is_refused(self):
        settings = frappe.get_doc("YOB Store Settings")

        for bad in (-1, 4000):
            settings.payment_link_validity_days = bad
            with self.assertRaises(frappe.ValidationError):
                settings.validate_payment_link_validity()

    def test_a_blank_field_is_backfilled_from_the_legacy_site_config(self):
        """An existing deployment's lifetime survives a Store Settings save.

        `yob_public_link_ttl_days` was the only control before Phase 37A. If a
        blank field backfilled the 120-day constant, saving Store Settings for
        an unrelated reason would silently relengthen that deployment's payment
        links -- which is the upgrade surprise the fallback chain exists to
        prevent.
        """

        settings = frappe.get_doc("YOB Store Settings")

        original = frappe.conf.get("yob_public_link_ttl_days")
        frappe.conf["yob_public_link_ttl_days"] = 30

        def restore():
            if original is None:
                frappe.conf.pop("yob_public_link_ttl_days", None)
            else:
                frappe.conf["yob_public_link_ttl_days"] = original

        self.addCleanup(restore)

        settings.payment_link_validity_days = 0
        settings.validate_payment_link_validity()

        self.assertEqual(settings.payment_link_validity_days, 30)

    def test_a_blank_field_backfills_the_default_with_no_site_config(self):
        settings = frappe.get_doc("YOB Store Settings")

        original = frappe.conf.get("yob_public_link_ttl_days")
        frappe.conf.pop("yob_public_link_ttl_days", None)

        def restore():
            if original is not None:
                frappe.conf["yob_public_link_ttl_days"] = original

        self.addCleanup(restore)

        settings.payment_link_validity_days = 0
        settings.validate_payment_link_validity()

        self.assertEqual(settings.payment_link_validity_days, 120)

    def test_an_out_of_range_site_config_is_ignored_by_the_backfill(self):
        """A junk site-config value must not become the stored lifetime."""

        settings = frappe.get_doc("YOB Store Settings")

        original = frappe.conf.get("yob_public_link_ttl_days")

        def restore():
            if original is None:
                frappe.conf.pop("yob_public_link_ttl_days", None)
            else:
                frappe.conf["yob_public_link_ttl_days"] = original

        self.addCleanup(restore)

        for junk in (0, -5, 99999, "not a number"):
            frappe.conf["yob_public_link_ttl_days"] = junk
            settings.payment_link_validity_days = 0
            settings.validate_payment_link_validity()

            self.assertEqual(
                settings.payment_link_validity_days, 120,
                f"site config {junk!r} reached the stored lifetime")

    def test_the_site_config_is_honoured_while_the_field_is_still_unset(self):
        """Level 2 of `public_link_ttl`, i.e. the window before the first save."""

        original = frappe.conf.get("yob_public_link_ttl_days")
        frappe.conf["yob_public_link_ttl_days"] = 30

        def restore():
            if original is None:
                frappe.conf.pop("yob_public_link_ttl_days", None)
            else:
                frappe.conf["yob_public_link_ttl_days"] = original

        self.addCleanup(restore)
        self.setting(payment_link_validity_days=0)

        self.assertEqual(prs.public_link_ttl().days, 30)

    def test_the_field_beats_the_site_config(self):
        original = frappe.conf.get("yob_public_link_ttl_days")
        frappe.conf["yob_public_link_ttl_days"] = 30

        def restore():
            if original is None:
                frappe.conf.pop("yob_public_link_ttl_days", None)
            else:
                frappe.conf["yob_public_link_ttl_days"] = original

        self.addCleanup(restore)
        self.setting(payment_link_validity_days=45)

        self.assertEqual(prs.public_link_ttl().days, 45)

    def test_migration_does_not_touch_existing_links(self):
        """Changing the setting must not retro-extend a live credential."""

        self.setting(payment_link_validity_days=10)
        pr = self.backend_pr()
        prs.issue_public_credential(pr)
        pr.reload()
        before = str(pr.custom_checkout_expiry)

        self.setting(payment_link_validity_days=120)
        pr.reload()

        self.assertEqual(str(pr.custom_checkout_expiry), before)


# =========================================================
# 5. FAVICON
# =========================================================

class FaviconCase(Phase37ACase):

    def _public_file(self, name, private=0):
        doc = frappe.get_doc({
            "doctype": "File", "file_name": name, "is_private": private,
            "content": "x", "decode": False})
        doc.insert(ignore_permissions=True)
        return doc.file_url

    def test_a_public_favicon_is_published_to_both_configs(self):
        url = self._public_file("yob-test-favicon.ico")
        self.setting(store_favicon=url)

        public = inspect.unwrap(cms.get_public_config)()["data"]
        authed = inspect.unwrap(cms.get_config)(auth_context={})["data"]

        self.assertEqual(public["store_favicon"], url)
        self.assertEqual(authed["store_favicon"], url)

    def test_no_favicon_publishes_null_rather_than_blank(self):
        self.setting(store_favicon="")

        public = inspect.unwrap(cms.get_public_config)()["data"]
        authed = inspect.unwrap(cms.get_config)(auth_context={})["data"]

        self.assertIsNone(public["store_favicon"])
        self.assertIsNone(authed["store_favicon"])

    def test_a_private_favicon_is_never_published(self):
        """The Phase 35A.1 rule, reused rather than reinvented."""

        url = self._public_file("yob-secret-favicon.ico", private=1)
        # Bypass save-time validation the way a legacy row or direct write would.
        frappe.db.set_single_value("YOB Store Settings", "store_favicon", url)
        frappe.clear_document_cache("YOB Store Settings", "YOB Store Settings")

        public = inspect.unwrap(cms.get_public_config)()["data"]
        authed = inspect.unwrap(cms.get_config)(auth_context={})["data"]

        self.assertIsNone(public["store_favicon"], "a private favicon leaked")
        self.assertIsNone(authed["store_favicon"], "a private favicon leaked")

    def test_a_private_favicon_is_refused_at_save(self):
        url = self._public_file("yob-private-favicon.ico", private=1)
        settings = frappe.get_doc("YOB Store Settings")
        settings.store_favicon = url

        with self.assertRaises(frappe.ValidationError):
            settings.validate_store_favicon()


# =========================================================
# 7. NATIVE ERPNEXT EMAIL SUPPRESSION
# =========================================================

class NativeEmailCase(Phase37ACase):
    """`fx.make_backend_payment_request` sets `mute_email = 1` so the fixtures
    never mail. Asserting against that would test the fixture, not the hook, so
    every case here builds an explicitly UN-muted request and watches what the
    hook does to it. `frappe.sendmail` is patched throughout, so a request that
    stays un-muted still cannot send anything real.
    """

    def unmuted_pr(self, submit=False):
        so = fx.make_sales_order(qty=2)
        pr = fx.make_backend_payment_request(so, submit=False)
        pr.db_set("mute_email", 0, update_modified=False)
        pr.reload()
        self.assertFalse(pr.mute_email, "fixture precondition")

        if submit:
            pr.save()
            pr.submit()
            pr.reload()

        return pr

    def _company(self):
        return frappe.db.get_single_value("YOB Store Settings", "company")

    def test_off_by_default_leaves_mute_email_alone(self):
        self.setting(disable_native_payment_request_email=0)
        pr = self.unmuted_pr()

        pr.save()
        pr.reload()

        self.assertFalse(pr.mute_email,
                         "the native email was muted while the setting was off")

    def test_enabled_mutes_an_applicable_request(self):
        self.setting(disable_native_payment_request_email=1)
        pr = self.unmuted_pr()

        pr.save()
        pr.reload()

        self.assertTrue(pr.mute_email,
                        "an applicable request was not muted")

    def test_it_applies_before_submit_so_no_email_is_sent(self):
        self.setting(disable_native_payment_request_email=1)
        pr = self.unmuted_pr(submit=True)

        self.assertEqual(pr.docstatus, 1)
        self.assertTrue(pr.mute_email)
        self.assertEqual(self.sent, [],
                         "ERPNext still sent its submission email")

    def test_an_explicitly_muted_request_stays_muted_when_the_setting_is_off(self):
        self.setting(disable_native_payment_request_email=0)
        so = fx.make_sales_order(qty=2)
        pr = fx.make_backend_payment_request(so, submit=False)
        pr.mute_email = 1
        pr.save()
        pr.reload()

        self.assertTrue(pr.mute_email, "a hand-muted request was un-muted")

    def test_another_company_is_left_alone(self):
        self.setting(disable_native_payment_request_email=1)
        pr = self.unmuted_pr()
        pr.company = "__Not The Store Company__"

        from yob_storefront.payments import native_email
        native_email.suppress_native_email(pr)

        self.assertFalse(pr.mute_email,
                         "another company's request was muted")

    def test_an_outward_request_is_left_alone(self):
        self.setting(disable_native_payment_request_email=1)
        pr = self.unmuted_pr()
        pr.payment_request_type = "Outward"

        from yob_storefront.payments import native_email
        native_email.suppress_native_email(pr)

        self.assertFalse(pr.mute_email, "an Outward request was muted")

    def test_it_applies_without_a_yob_payment_link(self):
        self.setting(disable_native_payment_request_email=1)
        pr = self.unmuted_pr()

        pr.save()
        pr.reload()

        self.assertFalse(pr.get("custom_checkout_token"))
        self.assertTrue(pr.mute_email)


# =========================================================
# 8. CC AND BCC
# =========================================================

class CopiesCase(Phase37ACase):

    def _ready(self):
        self.setting(reminders_enabled=1)
        pr = self.backend_pr()
        policy = frappe.new_doc(rs.POLICY)
        policy.policy_name = f"P37 {frappe.generate_hash(length=6)}"
        policy.append("schedule", {"from_offset": -30, "to_offset": 30,
                                   "interval_days": 1})
        policy.insert()
        frappe.db.set_value("Payment Request", pr.name, {
            rs.F_ENABLED: 1, rs.F_POLICY: policy.name,
            rs.F_DUE: add_days(today(), 5)}, update_modified=False)
        frappe.clear_document_cache("Payment Request", pr.name)
        pr.reload()
        return pr

    def test_multiple_addresses_reach_the_mailer(self):
        self.setting(reminder_cc=" a@x.com , b@y.com ",
                     reminder_bcc="audit@z.com")
        pr = self._ready()

        api.send_reminder_now(payment_request=pr.name)

        mail = self.sent[0]
        self.assertEqual(mail["cc"], ["a@x.com", "b@y.com"])
        self.assertEqual(mail["bcc"], ["audit@z.com"])

    def test_duplicates_and_case_are_collapsed(self):
        settings = frappe.get_doc("YOB Store Settings")
        settings.reminder_cc = "A@x.com, a@X.com,  b@y.com"
        settings.validate_reminder_recipients()

        self.assertEqual(settings.reminder_cc, "A@x.com, b@y.com")

    def test_an_invalid_address_is_refused_at_save(self):
        settings = frappe.get_doc("YOB Store Settings")
        settings.reminder_cc = "good@x.com, not-an-address"

        with self.assertRaises(frappe.ValidationError):
            settings.validate_reminder_recipients()

    def test_the_preview_shows_the_resolved_copies(self):
        self.setting(reminder_cc="cc@x.com", reminder_bcc="bcc@y.com")
        pr = self._ready()

        preview = api.preview_reminder(payment_request=pr.name)

        self.assertEqual(preview["cc"], ["cc@x.com"])
        self.assertEqual(preview["bcc"], ["bcc@y.com"])

    def test_history_keeps_the_copies_used_at_the_time(self):
        self.setting(reminder_cc="first@x.com", reminder_bcc="hidden@y.com")
        pr = self._ready()
        result = api.send_reminder_now(payment_request=pr.name)

        log = frappe.get_doc(rs.LOG, result["log"])
        self.assertEqual(log.cc, "first@x.com")
        self.assertEqual(log.bcc, "hidden@y.com")

        # Editing the global setting must not rewrite the record.
        self.setting(reminder_cc="second@x.com", reminder_bcc="")
        log.reload()
        self.assertEqual(log.cc, "first@x.com")
        self.assertEqual(log.bcc, "hidden@y.com")

    def test_bcc_is_not_exposed_in_the_recipient_facing_fields(self):
        self.setting(reminder_bcc="hidden@y.com")
        pr = self._ready()
        api.send_reminder_now(payment_request=pr.name)

        mail = self.sent[0]
        self.assertNotIn("hidden@y.com", mail["recipients"])
        self.assertNotIn("hidden@y.com", str(mail.get("cc") or ""))
        self.assertNotIn("hidden@y.com", mail["message"])


# =========================================================
# 9. REFERENCE DOCUMENT ATTACHMENT
# =========================================================

class AttachmentCase(CopiesCase):

    def test_disabled_by_default(self):
        self.setting(attach_reference_pdf=0)
        pr = self._ready()

        plan = rs.attachment_plan(pr)

        self.assertFalse(plan["attach"])
        self.assertIn("switched off", plan["reason"])

    def test_a_sales_order_reference_is_planned(self):
        self.setting(attach_reference_pdf=1)
        pr = self._ready()

        plan = rs.attachment_plan(pr)

        self.assertTrue(plan["attach"])
        self.assertEqual(plan["doctype"], "Sales Order")
        self.assertEqual(plan["name"], pr.reference_name)

    def test_a_sales_invoice_reference_is_planned(self):
        self.setting(attach_reference_pdf=1, reminders_enabled=1)
        sinv = fx.make_sales_invoice(qty=2)
        pr = fx.make_backend_payment_request(sinv, submit=True)

        plan = rs.attachment_plan(pr)

        self.assertTrue(plan["attach"])
        self.assertEqual(plan["doctype"], "Sales Invoice")

    def test_a_storefront_attempt_order_is_never_attached(self):
        self.setting(attach_reference_pdf=1)
        pr = self._ready()
        frappe.db.set_value("Payment Request", pr.name, "custom_cart", "CART-TEST")
        frappe.clear_document_cache("Payment Request", pr.name)
        pr.reload()

        plan = rs.attachment_plan(pr)

        self.assertFalse(plan["attach"])
        self.assertIn("storefront attempt", plan["reason"])

    def test_an_unsubmitted_reference_is_not_attached(self):
        """A draft is not the document the customer agreed to."""

        self.setting(attach_reference_pdf=1)
        pr = self._ready()
        frappe.db.set_value("Sales Order", pr.reference_name, "docstatus", 0)
        frappe.clear_document_cache("Sales Order", pr.reference_name)

        plan = rs.attachment_plan(pr)

        self.assertFalse(plan["attach"])
        self.assertIn("not submitted", plan["reason"])

    def test_a_reference_belonging_to_another_customer_is_not_attached(self):
        """The privacy guard: never mail one customer another's order."""

        self.setting(attach_reference_pdf=1)
        pr = self._ready()
        frappe.db.set_value("Sales Order", pr.reference_name,
                            "customer", "__A Different Customer")
        frappe.clear_document_cache("Sales Order", pr.reference_name)

        plan = rs.attachment_plan(pr)

        self.assertFalse(plan["attach"])
        self.assertIn("different customer", plan["reason"])

    def test_a_reference_belonging_to_another_company_is_not_attached(self):
        self.setting(attach_reference_pdf=1)
        pr = self._ready()
        frappe.db.set_value("Sales Order", pr.reference_name,
                            "company", "__A Different Company")
        frappe.clear_document_cache("Sales Order", pr.reference_name)

        plan = rs.attachment_plan(pr)

        self.assertFalse(plan["attach"])
        self.assertIn("different company", plan["reason"])

    def test_a_missing_reference_is_not_attached(self):
        self.setting(attach_reference_pdf=1)
        pr = self._ready()
        pr.reference_name = "SO-DOES-NOT-EXIST"

        plan = rs.attachment_plan(pr)

        self.assertFalse(plan["attach"])
        self.assertIn("no longer exists", plan["reason"])

    def test_a_print_format_for_the_wrong_doctype_is_refused_at_save(self):
        fmt = frappe.get_all("Print Format", filters={"doc_type": "Sales Invoice"},
                             pluck="name", limit=1)

        if not fmt:
            self.skipTest("no Sales Invoice print format on this bench")

        settings = frappe.get_doc("YOB Store Settings")
        settings.sales_order_print_format = fmt[0]

        with self.assertRaises(frappe.ValidationError):
            settings.validate_reminder_print_formats()

    def test_the_preview_identifies_the_attachment(self):
        self.setting(attach_reference_pdf=1)
        pr = self._ready()

        preview = api.preview_reminder(payment_request=pr.name)

        self.assertIsNotNone(preview["attachment"])
        self.assertEqual(preview["attachment"]["doctype"], "Sales Order")

    def test_a_failed_pdf_reports_rather_than_sending_an_incomplete_reminder(self):
        self.setting(attach_reference_pdf=1)
        pr = self._ready()

        with patch.object(rs, "build_attachment",
                          side_effect=Exception("print format exploded")):
            log = rs.send(pr, trigger="Manual")

        self.assertEqual(log.status, "Failed")
        self.assertIn("could not be generated", log.failure_reason)
        self.assertEqual(self.sent, [], "an incomplete reminder was sent anyway")

    def test_html_is_never_attached_instead_of_a_pdf(self):
        """PDF printing off must FAIL, not silently attach HTML."""

        self.setting(attach_reference_pdf=1)
        pr = self._ready()

        with patch.object(rs, "pdf_printing_available", return_value=False):
            with self.assertRaises(Exception) as caught:
                rs.build_attachment(rs.attachment_plan(pr))

        self.assertIn("PDF", str(caught.exception))

    def test_a_non_pdf_render_is_refused_on_the_bytes(self):
        """The setting can be on while the backend returns something else."""

        self.setting(attach_reference_pdf=1)
        pr = self._ready()
        plan = rs.attachment_plan(pr)

        with patch.object(rs, "pdf_printing_available", return_value=True), \
                patch.object(frappe, "attach_print",
                             return_value={"fname": "SO.html",
                                           "fcontent": b"<html>no</html>"}):
            with self.assertRaises(Exception):
                rs.build_attachment(plan)

    def test_the_preview_warns_before_sending_when_pdf_is_off(self):
        self.setting(attach_reference_pdf=1)
        pr = self._ready()

        with patch.object(rs, "pdf_printing_available", return_value=False):
            plan = rs.attachment_plan(pr)

        self.assertTrue(plan["attach"],
                        "the plan stopped attaching, which would send silently "
                        "without the promised document")
        self.assertIn("PDF printing is switched off", plan["warning"])

    def test_nothing_is_sent_when_the_pdf_cannot_be_produced(self):
        """The whole point: a recorded failure, and no email."""

        self.setting(attach_reference_pdf=1, reminders_enabled=1)
        pr = self._ready()
        before = len(self.sent)

        with patch.object(rs, "pdf_printing_available", return_value=False):
            log = rs.send(pr, trigger="Manual")

        self.assertEqual(len(self.sent), before,
                         "a reminder was emailed despite the PDF failing")
        self.assertEqual(log.status, "Failed")
        self.assertIn("PDF", log.failure_reason or "",
                      "the history row does not say why nothing was sent")

    def test_global_print_settings_are_never_written(self):
        """Reporting on a site-wide setting is not licence to change it."""

        import pathlib

        source = (pathlib.Path(frappe.get_app_path("yob_storefront"))
                  / "services" / "reminder_service.py").read_text()

        normalised = source.replace("'", '"')

        for write in ('set_value("Print Settings"',
                      'set_single_value("Print Settings"',
                      'get_doc("Print Settings"'):
            self.assertNotIn(write, normalised,
                             f"reminder code writes global Print Settings ({write})")

        self.assertIn('get_single_value("Print Settings"', normalised,
                      "the read-only availability check disappeared")

    def test_history_records_the_attachment(self):
        self.setting(attach_reference_pdf=1)
        pr = self._ready()

        with patch.object(rs, "build_attachment",
                          return_value={"fname": "SO.pdf", "fcontent": b"%PDF-"}):
            result = api.send_reminder_now(payment_request=pr.name)

        log = frappe.get_doc(rs.LOG, result["log"])
        self.assertIn(pr.reference_name, log.attachment)
        self.assertEqual(self.sent[0]["attachments"][0]["fname"], "SO.pdf")


# =========================================================
# 10. GENERATE CUSTOM HTML MESSAGE
# =========================================================

LAYOUT = """<div style="font-family:Arial">
  <img src="/files/logo.png">
  <h2>{{ customer_name }}</h2>
  {{ reminder_message }}
  <table><tr><td>Payable</td><td>{{ payable_amount }}</td></tr></table>
  <a href="{{ payment_url }}">Pay Now</a>
  <p>{{ company_name }} &middot; {{ days_overdue }}</p>
</div>"""


class GenerateHtmlCase(CopiesCase):

    def layout(self, body=LAYOUT):
        doc = frappe.new_doc("Email Template")
        doc.name = f"YOB Layout {frappe.generate_hash(length=6)}"
        doc.subject = "Payment reminder"
        doc.use_html = 1
        doc.response_html = body
        doc.insert()
        self.setting(default_custom_message_layout=doc.name)
        return doc

    def test_the_note_is_inserted_and_other_placeholders_survive(self):
        """The core requirement: only the message is substituted."""

        self.layout()
        pr = self._ready()
        pr.db_set(rs.F_PLAIN_MESSAGE, "Please settle this week.",
                  update_modified=False)
        pr.reload()

        result = rs.generate_custom_html(pr)
        html = result["html"]

        self.assertIn("Please settle this week.", html)
        self.assertNotIn("{{ reminder_message }}", html)
        # Everything else must still be a live placeholder.
        for token in ("{{ customer_name }}", "{{ payable_amount }}",
                      "{{ payment_url }}", "{{ company_name }}",
                      "{{ days_overdue }}"):
            self.assertIn(token, html, f"{token} was resolved too early")

    def test_the_money_resolves_at_send_time_not_generation_time(self):
        """A part-payment after generation must change what the customer sees."""

        self.layout()
        pr = self._ready()
        pr.db_set(rs.F_PLAIN_MESSAGE, "Note.", update_modified=False)
        pr.reload()
        api.generate_custom_html(payment_request=pr.name)
        pr.reload()

        before = rs.compose(pr)["body"]

        cs.record_manual_collection(pr.name, amount=float(pr.grand_total) / 2,
                                    method="Cash")
        pr.reload()
        after = rs.compose(pr)["body"]

        self.assertNotEqual(before, after,
                            "the payable amount did not update after a payment")

    def test_plain_text_is_escaped_and_line_breaks_preserved(self):
        html = rs.plain_to_html("Hello <b>x</b>\nsecond line\n\nnew para")

        self.assertIn("&lt;b&gt;", html)
        self.assertNotIn("<b>", html)
        self.assertIn("<br>", html)
        self.assertEqual(html.count("<p>"), 2)

    def test_a_note_cannot_become_a_jinja_expression(self):
        """Escaping HTML is not enough -- the layout is rendered LATER."""

        self.layout()
        pr = self._ready()
        pr.db_set(rs.F_PLAIN_MESSAGE, "{{ 7*7 }} and {{ payment_url }}",
                  update_modified=False)
        pr.reload()

        html = rs.generate_custom_html(pr)["html"]
        pr.db_set(rs.F_MESSAGE, html, update_modified=False)
        pr.reload()

        rendered = rs.compose(pr)["body"]

        self.assertNotIn("49", rendered, "the note was evaluated as a template")
        self.assertIn("&#123;", html)

    def test_a_missing_layout_is_reported_clearly(self):
        self.setting(default_custom_message_layout="")
        pr = self._ready()
        pr.db_set(rs.F_PLAIN_MESSAGE, "Note.", update_modified=False)
        pr.reload()

        with self.assertRaises(frappe.ValidationError) as caught:
            rs.generate_custom_html(pr)

        self.assertIn("Layout", str(caught.exception))

    def test_a_layout_without_the_placeholder_is_refused(self):
        self.layout(body="<p>No placeholder here, {{ customer_name }}</p>")
        pr = self._ready()
        pr.db_set(rs.F_PLAIN_MESSAGE, "Note.", update_modified=False)
        pr.reload()

        with self.assertRaises(frappe.ValidationError):
            rs.generate_custom_html(pr)

    def test_an_existing_message_is_not_replaced_without_confirmation(self):
        self.layout()
        pr = self._ready()
        pr.db_set(rs.F_PLAIN_MESSAGE, "Note.", update_modified=False)
        pr.db_set(rs.F_MESSAGE, "<p>hand written</p>", update_modified=False)
        pr.reload()

        first = api.generate_custom_html(payment_request=pr.name)
        self.assertEqual(first["status"], "confirm_required")

        pr.reload()
        self.assertEqual(pr.get(rs.F_MESSAGE), "<p>hand written</p>",
                         "the existing message was overwritten without asking")

        second = api.generate_custom_html(payment_request=pr.name, overwrite=1)
        self.assertEqual(second["status"], "generated")

        pr.reload()
        self.assertIn("Note.", pr.get(rs.F_MESSAGE))

    def test_generation_sends_nothing_and_changes_no_schedule(self):
        self.layout()
        pr = self._ready()
        pr.db_set(rs.F_PLAIN_MESSAGE, "Note.", update_modified=False)
        pr.reload()
        token_before = pr.get("custom_checkout_token")
        next_before = pr.get(rs.F_NEXT_ON)
        subject_before = pr.get(rs.F_SUBJECT)

        api.generate_custom_html(payment_request=pr.name)
        pr.reload()

        self.assertEqual(self.sent, [], "generation sent an email")
        self.assertEqual(pr.get("custom_checkout_token"), token_before)
        self.assertEqual(pr.get(rs.F_NEXT_ON), next_before)
        self.assertEqual(pr.get(rs.F_SUBJECT), subject_before,
                         "generation overwrote the custom subject")
        self.assertEqual(int(pr.get(rs.F_COUNT) or 0), 0)

    def test_the_template_fallback_still_applies_when_no_custom_html_is_set(self):
        self.layout()
        pr = self._ready()

        chosen = rs.resolve_template(pr)

        self.assertNotIn("Payment Request custom message", chosen["source"])


if __name__ == "__main__":
    unittest.main()
