# Copyright (c) 2026, YOB and Shayona
"""Automatic payment reminders (Phase 36B).

NO REAL EMAIL IS EVER SENT. `frappe.sendmail` is patched for every test in this
module -- in `setUp`, before any fixture exists -- and the patch records the
call instead of performing it. A test that reached SMTP would be mailing a real
address from a developer's bench.

The site-wide dispatch switch is also forced ON inside each test's savepoint,
because it is deliberately OFF by default and nothing here should pass by
accident of the feature being disabled.
"""

import unittest
from unittest.mock import patch

import frappe
from frappe.utils import add_days, getdate, now_datetime, today

from yob_storefront.desk import payment_reminder as api
from yob_storefront.services import collection_service as cs
from yob_storefront.services import reminder_service as rs
from yob_storefront.tests import payment_fixtures as fx

SAVEPOINT = "yob_reminder_case"

#: The illustrative subscription cadence from the Phase 36B brief. Used as a
#: realistic shape, not as a hardcoded policy -- other tests build their own.
SUBSCRIPTION = [
    ("Early", -30, -16, 7),
    ("Approaching", -15, -8, 3),
    ("Close", -7, -4, 2),
    ("Final", -3, 0, 1),
    ("Overdue", 1, 10, 2),
]


class ReminderCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not fx.seeded():
            raise unittest.SkipTest("requires seed_demo_data on the test site")

    def setUp(self):
        frappe.set_user("Administrator")

        # No real mail, and no real commit. Installed before any fixture, so
        # nothing this suite creates can escape its savepoint either.
        self.sent = []
        self._mail_patch = patch.object(
            frappe, "sendmail", side_effect=self._fake_sendmail)
        self._mail_patch.start()

        self.commits = []
        self._commit_patch = patch.object(
            frappe.db, "commit", side_effect=lambda: self.commits.append(True))
        self._commit_patch.start()

        self.addCleanup(self._commit_patch.stop)
        self.addCleanup(self._mail_patch.stop)
        self.addCleanup(frappe.clear_cache)
        self.addCleanup(self._restore)

        frappe.db.savepoint(SAVEPOINT)

        # The site switch is off by default; these tests are about what happens
        # once an operator has turned it on.
        frappe.db.set_single_value("YOB Store Settings", "reminders_enabled", 1)
        frappe.clear_document_cache("YOB Store Settings", "YOB Store Settings")

        fx.set_public_base_url()

        # The seeded demo Customer has no `email_id` on this bench, which would
        # make every dispatch test skip with "No recipient" and pass the
        # recipient tests vacuously. Set inside the savepoint, so it is rolled
        # back with everything else.
        self.customer_email = "yob-demo-buyer@example.test"
        frappe.db.set_value("Customer", fx.CUSTOMER, "email_id",
                            self.customer_email)
        frappe.clear_document_cache("Customer", fx.CUSTOMER)

    def _restore(self):
        try:
            frappe.db.rollback(save_point=SAVEPOINT)
        except Exception:
            frappe.db.rollback()

    def _fake_sendmail(self, **kwargs):
        """Record the call and return a REAL Email Queue row.

        A real row, not a stub: the reminder log's `email_queue` is a Link, so a
        fabricated name fails link validation -- and `sync_queued_reminders`
        reads the queue entry's own status back, which needs something to read.
        No SMTP is involved either way; the row is created `Not Sent` and rolled
        back with the test.
        """

        self.sent.append(kwargs)

        queue = frappe.get_doc({
            "doctype": "Email Queue",
            "status": "Not Sent",
            "priority": 1,
            "sender": "tests@example.test",
            "message": kwargs.get("message") or "",
            "recipients": [{"recipient": r, "status": "Not Sent"}
                           for r in (kwargs.get("recipients") or [])],
        })
        queue.insert(ignore_permissions=True)

        return queue

    # ----------------------------------------------------------- fixtures

    def policy(self, rows=None, **kwargs):
        doc = frappe.new_doc(rs.POLICY)
        doc.policy_name = kwargs.pop("policy_name", f"Test Policy {frappe.generate_hash(length=6)}")
        doc.enabled = kwargs.pop("enabled", 1)

        for label, frm, to, every in (rows or SUBSCRIPTION):
            doc.append("schedule", {"stage_label": label, "from_offset": frm,
                                    "to_offset": to, "interval_days": every})

        for key, value in kwargs.items():
            doc.set(key, value)

        doc.insert()
        return doc

    def obligation(self, *, qty=4, due_in=20, policy=None, enabled=1,
                   submit=True, **fields):
        """A backend Payment Request with reminders configured.

        `due_in` is DAYS FROM TODAY UNTIL THE DUE DATE, so `due_in=20` puts
        today at policy offset -20 (twenty days before due) and `due_in=-5`
        puts it at +5 (five days overdue). Stated explicitly because the policy
        axis and "days until due" have opposite signs, and conflating them is
        exactly the mistake these fixtures existed to make.
        """

        so = fx.make_sales_order(qty=qty)
        pr = fx.make_backend_payment_request(so, submit=submit)
        pol = policy or self.policy()

        values = {
            rs.F_ENABLED: enabled,
            rs.F_POLICY: pol.name,
            rs.F_DUE: add_days(today(), due_in),
        }
        values.update(fields)

        frappe.db.set_value("Payment Request", pr.name, values, update_modified=False)
        frappe.clear_document_cache("Payment Request", pr.name)
        pr.reload()
        rs.refresh_schedule(pr)
        pr.reload()

        return pr, pol

    def template(self, body, subject="Due: {{ payment_request }}", use_html=1):
        doc = frappe.new_doc("Email Template")
        doc.name = f"YOB Test Template {frappe.generate_hash(length=6)}"
        doc.subject = subject
        doc.use_html = use_html

        if use_html:
            doc.response_html = body
        else:
            doc.response = body

        doc.insert()
        return doc


# =========================================================
# 1. POLICY VALIDATION AND SCHEDULING
# =========================================================

class PolicyCase(ReminderCase):

    def test_a_policy_needs_a_schedule(self):
        doc = frappe.new_doc(rs.POLICY)
        doc.policy_name = "Empty Policy"

        with self.assertRaises(frappe.ValidationError):
            doc.insert()

    def test_overlapping_periods_are_refused(self):
        with self.assertRaises(frappe.ValidationError) as caught:
            self.policy(rows=[("A", -10, -5, 2), ("B", -6, -1, 1)])

        self.assertIn("overlap", str(caught.exception).lower())

    def test_a_backwards_period_is_refused(self):
        with self.assertRaises(frappe.ValidationError):
            self.policy(rows=[("Backwards", -5, -10, 2)])

    def test_a_zero_interval_is_refused(self):
        with self.assertRaises(frappe.ValidationError):
            self.policy(rows=[("Zero", -10, -5, 0)])

    def test_adjacent_periods_are_allowed(self):
        """-10..-6 and -5..-1 touch without overlapping."""

        pol = self.policy(rows=[("A", -10, -6, 2), ("B", -5, -1, 1)])
        self.assertEqual(len(pol.schedule), 2)

    def test_the_stage_lookup_uses_the_signed_axis(self):
        pol = self.policy()

        self.assertEqual(pol.stage_for(-30).stage_label, "Early")
        self.assertEqual(pol.stage_for(-16).stage_label, "Early")
        self.assertEqual(pol.stage_for(-15).stage_label, "Approaching")
        self.assertEqual(pol.stage_for(-7).stage_label, "Close")
        self.assertEqual(pol.stage_for(0).stage_label, "Final")
        self.assertEqual(pol.stage_for(5).stage_label, "Overdue")
        # Outside every period: nothing to say, which is how a policy stops.
        self.assertIsNone(pol.stage_for(-31))
        self.assertIsNone(pol.stage_for(11))

    def test_the_frequency_increases_as_the_due_date_approaches(self):
        """The business requirement, asserted as a monotonic property."""

        pol = self.policy()
        intervals = [pol.stage_for(o).interval_days
                     for o in (-30, -20, -15, -10, -7, -5, -3, 0)]

        self.assertEqual(intervals, [7, 7, 3, 3, 2, 2, 1, 1])

        for earlier, later in zip(intervals, intervals[1:]):
            self.assertLessEqual(later, earlier,
                                 "reminders got less frequent closer to the due date")


# =========================================================
# 2. FORWARD-ONLY SCHEDULING -- NO FLOOD
# =========================================================

class SchedulingCase(ReminderCase):

    def test_the_next_reminder_is_inside_the_current_stage(self):
        pr, pol = self.obligation(due_in=20)

        # Day -20 is in Early (every 7). Nothing sent yet, so the next reminder
        # is today -- the stage is active now.
        self.assertEqual(getdate(rs.next_due_date(pr)), getdate(today()))

    def test_a_policy_enabled_late_produces_one_reminder_not_a_backlog(self):
        """The anti-flood property, which is the whole point of forward-only.

        An obligation whose due date passed 5 days ago, with reminders only just
        switched on, must schedule ONE next reminder -- not every reminder the
        policy would have sent over the preceding 35 days.
        """

        pr, pol = self.obligation(due_in=5)

        first = rs.next_due_date(pr)

        self.assertEqual(getdate(first), getdate(today()),
                         "a late-enabled policy did not start from today")
        self.assertGreaterEqual(getdate(first), getdate(today()),
                                "a reminder was scheduled in the past")

    def test_the_next_reminder_respects_the_stage_interval(self):
        pr, pol = self.obligation(due_in=20)

        # Pretend one went out today. Early is every 7 days.
        frappe.db.set_value("Payment Request", pr.name,
                            rs.F_LAST_SENT, now_datetime(), update_modified=False)
        frappe.clear_document_cache("Payment Request", pr.name)
        pr.reload()

        self.assertEqual(getdate(rs.next_due_date(pr)),
                         getdate(add_days(today(), 7)))

    def test_a_pause_pushes_the_next_reminder_past_the_pause(self):
        pr, pol = self.obligation(due_in=20,
                                  **{rs.F_PAUSE_UNTIL: add_days(today(), 10)})

        nxt = rs.next_due_date(pr)

        self.assertGreater(getdate(nxt), getdate(add_days(today(), 10)))

    def test_resuming_does_not_release_missed_reminders(self):
        pr, pol = self.obligation(due_in=25,
                                  **{rs.F_PAUSE_UNTIL: add_days(today(), -1)})

        # The pause has just lapsed; a month of Early reminders was "missed".
        self.assertEqual(rs.reminder_state(pr), rs.ACTIVE)
        self.assertEqual(getdate(rs.next_due_date(pr)), getdate(today()),
                         "resuming scheduled something other than the next one")

    def test_a_schedule_that_has_run_out_stops(self):
        pr, pol = self.obligation(due_in=40)   # earlier than -30

        # Before the schedule opens: the first reminder waits for day -30.
        self.assertEqual(getdate(rs.next_due_date(pr)),
                         getdate(add_days(pr.get(rs.F_DUE), -30)))

        pr2, _ = self.obligation(due_in=-15, policy=pol)   # past day +10
        self.assertIsNone(rs.next_due_date(pr2),
                          "a policy past its last period still scheduled a reminder")

    def test_stop_after_days_truncates_the_schedule(self):
        pol = self.policy(stop_after_days=3)
        pr, _ = self.obligation(due_in=-5, policy=pol)

        self.assertIsNone(rs.next_due_date(pr),
                          "stop_after_days did not stop the schedule")

    def test_the_stop_date_on_the_request_overrides_the_policy(self):
        pr, pol = self.obligation(
            due_in=20, **{rs.F_STOP_AFTER: add_days(today(), -1)})

        self.assertEqual(rs.reminder_state(pr), rs.STOPPED)
        self.assertIsNone(rs.next_due_date(pr))


# =========================================================
# 3. LIFECYCLE
# =========================================================

class LifecycleCase(ReminderCase):

    def test_reminders_are_off_by_default(self):
        """Nothing about installing the feature may start emailing anybody."""

        so = fx.make_sales_order(qty=3)
        pr = fx.make_backend_payment_request(so, submit=True)

        self.assertFalse(pr.get(rs.F_ENABLED))
        self.assertEqual(rs.reminder_state(pr), rs.INACTIVE)
        self.assertIsNone(rs.next_due_date(pr))

    def test_the_site_switch_is_off_by_default(self):
        """Asserted against the REAL setting, outside this suite's override."""

        frappe.db.set_single_value("YOB Store Settings", "reminders_enabled", 0)
        frappe.clear_document_cache("YOB Store Settings", "YOB Store Settings")

        self.assertFalse(rs.dispatch_enabled())
        self.assertEqual(rs.dispatch_hour(), rs.DEFAULT_DISPATCH_HOUR)

    def test_full_collection_completes_the_reminder_lifecycle(self):
        pr, pol = self.obligation(due_in=5)

        cs.record_manual_collection(pr.name, amount=float(pr.grand_total),
                                    method="Cash")
        pr.reload()

        self.assertEqual(cs.derived_status(pr), cs.PAID)
        self.assertEqual(rs.reminder_state(pr), rs.COMPLETED)

    def test_a_cancelled_reference_completes_the_lifecycle(self):
        pr, pol = self.obligation(due_in=5)

        frappe.db.set_value("Sales Order", pr.reference_name, "docstatus", 2,
                            update_modified=False)
        frappe.clear_document_cache("Sales Order", pr.reference_name)
        pr.reload()

        self.assertEqual(rs.reminder_state(pr), rs.COMPLETED)

    def test_a_disabled_policy_stops_without_changing_the_request(self):
        pol = self.policy()
        pr, _ = self.obligation(due_in=5, policy=pol)

        self.assertEqual(rs.reminder_state(pr), rs.ACTIVE)

        pol.enabled = 0
        pol.save()
        frappe.clear_document_cache(rs.POLICY, pol.name)
        pr.reload()

        self.assertEqual(rs.reminder_state(pr), rs.STOPPED)
        # The request's own configuration is untouched.
        self.assertTrue(pr.get(rs.F_ENABLED))
        self.assertEqual(pr.get(rs.F_POLICY), pol.name)

    def test_max_reminders_stops_the_cadence(self):
        pol = self.policy(max_reminders=2)
        pr, _ = self.obligation(due_in=5, policy=pol,
                                **{rs.F_COUNT: 2})

        self.assertEqual(rs.reminder_state(pr), rs.STOPPED)

    def test_stopping_reminders_leaves_the_obligation_collectible(self):
        """The rule that matters most: a stop stops MESSAGES, nothing else."""

        pr, pol = self.obligation(due_in=5)
        token_before = pr.get("custom_checkout_token")
        remaining_before = cs.remaining_amount(pr)

        api.set_reminder_state(payment_request=pr.name, action="stop")
        pr.reload()

        self.assertFalse(pr.get(rs.F_ENABLED))
        self.assertEqual(pr.docstatus, 1, "stopping reminders cancelled the request")
        self.assertEqual(cs.remaining_amount(pr), remaining_before)
        self.assertTrue(cs.is_collectible(pr),
                        "stopping reminders made the obligation uncollectible")
        self.assertEqual(pr.get("custom_checkout_token"), token_before,
                         "stopping reminders changed the payment credential")

    def test_settings_remain_editable_after_submission(self):
        """Operational control after submit is the point of allow_on_submit."""

        pr, pol = self.obligation(due_in=20, submit=True)
        self.assertEqual(pr.docstatus, 1)

        meta = frappe.get_meta("Payment Request")

        for field in (rs.F_ENABLED, rs.F_POLICY, rs.F_DUE, rs.F_PAUSE_UNTIL,
                      rs.F_STOP_AFTER, rs.F_CHANNEL, rs.F_RECIPIENT,
                      rs.F_TEMPLATE, rs.F_SUBJECT, rs.F_MESSAGE):
            self.assertTrue(meta.get_field(field).allow_on_submit,
                            f"{field} cannot be edited after submission")

        # And a real update-after-submit actually works.
        pr.db_set(rs.F_PAUSE_UNTIL, add_days(today(), 3))
        pr.reload()
        self.assertEqual(rs.reminder_state(pr), rs.PAUSED)

    def test_system_maintained_fields_are_not_editable(self):
        meta = frappe.get_meta("Payment Request")

        for field in (rs.F_STATUS, rs.F_LAST_SENT, rs.F_NEXT_ON, rs.F_COUNT):
            f = meta.get_field(field)
            self.assertTrue(f.read_only, f"{field} is not read-only")
            self.assertFalse(f.allow_on_submit,
                             f"{field} is editable after submission")


# =========================================================
# 4. TEMPLATE RESOLUTION AND FALLBACK
# =========================================================

class TemplateCase(ReminderCase):

    def test_the_request_custom_message_wins(self):
        tpl = self.template("<p>policy</p>")
        pol = self.policy(default_email_template=tpl.name)
        pr, _ = self.obligation(due_in=5, policy=pol,
                                **{rs.F_MESSAGE: "<p>one-off</p>"})

        chosen = rs.resolve_template(pr)

        self.assertIn("one-off", chosen["body"])
        self.assertIn("custom message", chosen["source"])

    def test_a_blank_override_falls_through(self):
        """Clearing a one-off message restores the policy wording."""

        tpl = self.template("<p>policy wording</p>")
        pol = self.policy(default_email_template=tpl.name)
        pr, _ = self.obligation(due_in=5, policy=pol,
                                **{rs.F_MESSAGE: "   "})

        chosen = rs.resolve_template(pr)

        self.assertIn("policy wording", chosen["body"])
        self.assertIn("Policy default", chosen["source"])

    def test_the_full_priority_order(self):
        req_tpl = self.template("<p>request</p>")
        cust_tpl = self.template("<p>customer</p>")
        stage_tpl = self.template("<p>stage</p>")
        pol_tpl = self.template("<p>policy</p>")
        store_tpl = self.template("<p>store</p>")

        frappe.db.set_single_value("YOB Store Settings",
                                   "default_reminder_email_template", store_tpl.name)
        frappe.clear_document_cache("YOB Store Settings", "YOB Store Settings")

        # Start with NOTHING but the store default: rung 4.
        pol = self.policy()
        pr, _ = self.obligation(due_in=5, policy=pol)

        self.assertIn("store", rs.resolve_template(pr)["body"],
                      "the store default is not the last rung")

        # Rung 3b -- the policy default now outranks the store.
        pol.default_email_template = pol_tpl.name
        pol.save()
        frappe.clear_document_cache(rs.POLICY, pol.name)
        pr.reload()
        self.assertIn("policy", rs.resolve_template(pr)["body"])

        # Rung 3a -- the stage covering day -5 ("Close") outranks the policy.
        for row in pol.schedule:
            if row.stage_label == "Close":
                row.email_template = stage_tpl.name
        pol.save()
        frappe.clear_document_cache(rs.POLICY, pol.name)
        pr.reload()
        self.assertIn("stage", rs.resolve_template(pr)["body"])

        # 2 -- the Customer's own template outranks the policy.
        frappe.db.set_value("Customer", pr.party, rs.CUSTOMER_TEMPLATE,
                            cust_tpl.name)
        frappe.clear_document_cache("Customer", pr.party)
        self.assertIn("customer", rs.resolve_template(pr)["body"])

        # 1 -- the request's own template outranks everything but a custom body.
        frappe.db.set_value("Payment Request", pr.name, rs.F_TEMPLATE,
                            req_tpl.name, update_modified=False)
        frappe.clear_document_cache("Payment Request", pr.name)
        pr.reload()
        self.assertIn("request", rs.resolve_template(pr)["body"])

    def test_a_missing_template_falls_through_instead_of_failing(self):
        pr, pol = self.obligation(due_in=5,
                                  **{rs.F_TEMPLATE: "No Such Template"})

        chosen = rs.resolve_template(pr)

        self.assertTrue(chosen["body"], "a dangling template link produced no message")
        self.assertIn("Built-in fallback", chosen["source"])

    def test_the_builtin_fallback_renders_without_any_configuration(self):
        pr, pol = self.obligation(due_in=5)

        composed = rs.compose(pr)

        self.assertIn("Built-in fallback", composed["template_source"])
        self.assertIn("Remaining", composed["body"])
        self.assertIn(pr.party and "Dear" or "Dear", composed["body"])

        # The Pay Now button appears only once a link exists -- the fallback
        # guards it with `{% if payment_url %}` rather than emailing a dead
        # button. `create_link=True` is the send path, which resolves one.
        with_link = rs.compose(pr, create_link=True)
        self.assertTrue(with_link["payment_url"])
        self.assertIn("Pay Now", with_link["body"])


# =========================================================
# 5. RENDERING, CONTEXT SAFETY AND PREVIEW
# =========================================================

class RenderCase(ReminderCase):

    def test_custom_html_survives_rendering(self):
        html = ('<table style="border-collapse:collapse"><tr>'
                '<td><img src="https://example.test/logo.png"></td>'
                '<td><h2 style="color:#123456">{{ customer_name }}</h2></td>'
                '</tr></table>')
        pr, pol = self.obligation(due_in=5, **{rs.F_MESSAGE: html})

        composed = rs.compose(pr)

        self.assertIn("<table", composed["body"])
        self.assertIn("<img", composed["body"])
        self.assertIn("color:#123456", composed["body"])
        self.assertNotIn("{{", composed["body"], "a variable was left unrendered")

    def test_every_documented_variable_is_available(self):
        pr, pol = self.obligation(due_in=5)
        context = rs.build_context(pr)

        for name in rs.TEMPLATE_VARIABLES:
            self.assertIn(name, context, f"{name} is documented but not provided")

    def test_money_is_formatted_for_a_customer(self):
        pr, pol = self.obligation(due_in=5)
        context = rs.build_context(pr)

        from frappe.utils import fmt_money

        self.assertEqual(context["remaining_amount"],
                         fmt_money(cs.remaining_amount(pr), currency=pr.currency))
        # Formatted for a human: separators and a symbol, not a bare float.
        self.assertNotEqual(context["remaining_amount"],
                            str(cs.remaining_amount(pr)))
        # And the raw number is available beside it for template arithmetic.
        self.assertIsInstance(context["remaining_amount_value"], float)
        self.assertGreater(context["remaining_amount_value"], 0)

    def test_days_remaining_and_overdue_are_both_positive(self):
        before, _ = self.obligation(due_in=6)
        after, _ = self.obligation(due_in=-4)

        self.assertEqual(rs.build_context(before)["days_remaining"], 6)
        self.assertEqual(rs.build_context(before)["days_overdue"], 0)
        self.assertEqual(rs.build_context(after)["days_overdue"], 4)
        self.assertEqual(rs.build_context(after)["days_remaining"], 0)

    def test_the_context_cannot_reach_the_document_or_the_token(self):
        """The security rule: a template is operator content, not an API.

        A reminder template ends up in a customer's inbox. If the renderer were
        handed the Payment Request, a template could interpolate
        `custom_checkout_token` -- a live bearer credential for somebody else's
        obligation -- or walk to `frappe`. The context is an allowlist of
        strings and numbers, so there is nothing to walk.
        """

        pr, pol = self.obligation(due_in=5)
        context = rs.build_context(pr)

        self.assertNotIn("custom_checkout_token", context)
        self.assertNotIn("doc", context)
        self.assertNotIn("frappe", context)

        for key, value in context.items():
            self.assertIsInstance(
                value, (str, int, float, type(None), type(getdate(today()))),
                f"{key} exposes a {type(value).__name__} to templates")

        # And an attempt to reach them renders EMPTY rather than succeeding.
        #
        # `frappe.render_template` would NOT do this: verified on this bench, it
        # injects `frappe`, `frappe.db` and `frappe.get_doc` as Jinja globals,
        # so a template could read any row in the database and mail it to a
        # customer. That is why `render` uses a Jinja sandbox seeded only with
        # the allowlist.
        # Reading something outside the allowlist yields EMPTY, so a typo in a
        # template degrades the message rather than failing the reminder.
        rendered = rs.render(
            "[{{ custom_checkout_token }}][{{ doc.party }}][{{ frappe.session.user }}]",
            context)

        self.assertEqual(rendered, "[][][]",
                         "a template read outside the allowlist")

        token = pr.get("custom_checkout_token")

        if token:
            self.assertNotIn(token, rendered)

        # CALLING something outside it raises, which is the stronger and
        # correct outcome -- and the reason this matters is that
        # `frappe.render_template` would have ANSWERED this. Verified on this
        # bench: through Frappe's own environment the same expression returns
        # the customer's name, because it injects `frappe.db` as a Jinja
        # global. The sandbox has nothing to call.
        from jinja2.exceptions import UndefinedError

        with self.assertRaises(UndefinedError):
            rs.render(
                "{{ frappe.db.get_value('Customer', 'YOB Demo Buyer', 'customer_name') }}",
                context)

    def test_a_broken_template_is_recorded_as_a_failure(self):
        """It must not escape silently: an operator needs to see the reason."""

        pr, pol = self.obligation(
            due_in=5,
            **{rs.F_MESSAGE: "{{ frappe.db.get_value('Customer', 'x', 'y') }}"})

        log = rs.send(pr, trigger="Manual")

        self.assertEqual(log.status, "Failed")
        self.assertIn("could not be built", log.failure_reason)
        self.assertEqual(self.sent, [], "a broken template still sent mail")

    def test_preview_sends_nothing_and_rotates_no_credential(self):
        pr, pol = self.obligation(due_in=5)
        token_before = pr.get("custom_checkout_token")
        next_before = pr.get(rs.F_NEXT_ON)

        preview = api.preview_reminder(payment_request=pr.name)
        pr.reload()

        self.assertEqual(self.sent, [], "previewing sent an email")
        self.assertEqual(pr.get("custom_checkout_token"), token_before,
                         "previewing rotated the payment credential")
        self.assertEqual(pr.get(rs.F_NEXT_ON), next_before,
                         "previewing moved the reminder schedule")
        self.assertEqual(
            frappe.db.count(rs.LOG, {"payment_request": pr.name}), 0,
            "previewing wrote a history record")
        self.assertTrue(preview["subject"])
        self.assertTrue(preview["message"])

    def test_preview_explains_how_a_missing_link_will_be_resolved(self):
        pr, pol = self.obligation(due_in=5)
        frappe.db.set_value("Payment Request", pr.name,
                            {"custom_checkout_token": None,
                             "custom_checkout_expiry": None},
                            update_modified=False)
        frappe.clear_document_cache("Payment Request", pr.name)

        preview = api.preview_reminder(payment_request=pr.name)

        self.assertIsNone(preview["payment_url"])
        self.assertIn("when the reminder is actually sent", preview["link_note"])

    def test_preview_reports_why_it_would_not_be_sent(self):
        pr, pol = self.obligation(due_in=5)
        cs.record_manual_collection(pr.name, amount=float(pr.grand_total),
                                    method="Cash")

        preview = api.preview_reminder(payment_request=pr.name)

        self.assertFalse(preview["would_send"])
        self.assertIn("fully collected", preview["blocked_reason"])


# =========================================================
# 6. DISPATCH
# =========================================================

class DispatchCase(ReminderCase):

    def test_a_manual_send_queues_one_email_and_logs_it(self):
        pr, pol = self.obligation(due_in=5)

        result = api.send_reminder_now(payment_request=pr.name)
        pr.reload()

        self.assertEqual(result["status"], "Queued")
        self.assertEqual(len(self.sent), 1)

        mail = self.sent[0]
        self.assertEqual(mail["recipients"], [result["recipient"]])
        self.assertTrue(mail["raw_html"], "the template was wrapped in Frappe's layout")
        self.assertEqual(mail["reference_doctype"], "Payment Request")
        self.assertEqual(mail["reference_name"], pr.name)
        self.assertFalse(mail["add_unsubscribe_link"])

        log = frappe.get_doc(rs.LOG, result["log"])
        self.assertEqual(log.trigger, "Manual")
        self.assertEqual(log.status, "Queued")
        self.assertEqual(log.payment_request, pr.name)
        self.assertEqual(log.customer, pr.party)
        self.assertTrue(log.message)
        self.assertTrue(log.email_queue)
        self.assertEqual(log.channel, "Email")

    def test_a_manual_send_defers_the_next_automatic_reminder(self):
        """The documented decision, pinned so it cannot change silently."""

        pr, pol = self.obligation(due_in=20)   # Early, every 7 days
        self.assertEqual(getdate(rs.next_due_date(pr)), getdate(today()))

        api.send_reminder_now(payment_request=pr.name)
        pr.reload()

        self.assertEqual(int(pr.get(rs.F_COUNT)), 1)
        self.assertEqual(getdate(pr.get(rs.F_NEXT_ON)),
                         getdate(add_days(today(), 7)),
                         "a manual send did not defer the next automatic reminder")

    def test_a_manual_send_is_refused_while_the_site_switch_is_off(self):
        pr, pol = self.obligation(due_in=5)
        frappe.db.set_single_value("YOB Store Settings", "reminders_enabled", 0)
        frappe.clear_document_cache("YOB Store Settings", "YOB Store Settings")

        with self.assertRaises(frappe.ValidationError):
            api.send_reminder_now(payment_request=pr.name)

        self.assertEqual(self.sent, [])

    def test_a_double_click_cannot_send_twice(self):
        pr, pol = self.obligation(due_in=5)

        api.send_reminder_now(payment_request=pr.name)
        second = api.send_reminder_now(payment_request=pr.name)

        self.assertEqual(len(self.sent), 1, "a second manual reminder was sent")
        self.assertEqual(second["status"], "Skipped")
        self.assertIn("seconds ago", second["reason"])

    def test_the_sweep_sends_once_however_often_it_runs(self):
        pr, pol = self.obligation(due_in=20)

        with patch.object(rs, "dispatch_hour", return_value=now_datetime().hour):
            rs.dispatch_due_reminders()
            rs.dispatch_due_reminders()
            rs.dispatch_due_reminders()

        self.assertEqual(len(self.sent), 1, "a repeated sweep sent twice")
        self.assertEqual(
            frappe.db.count(rs.LOG, {"payment_request": pr.name,
                                     "trigger": "Automatic",
                                     "status": ["in", ("Queued", "Sent")]}), 1)

    def test_the_sweep_does_nothing_while_the_site_switch_is_off(self):
        pr, pol = self.obligation(due_in=20)
        frappe.db.set_single_value("YOB Store Settings", "reminders_enabled", 0)
        frappe.clear_document_cache("YOB Store Settings", "YOB Store Settings")

        with patch.object(rs, "dispatch_hour", return_value=now_datetime().hour):
            rs.dispatch_due_reminders()

        self.assertEqual(self.sent, [])
        self.assertEqual(frappe.db.count(rs.LOG, {"payment_request": pr.name}), 0)

    def test_the_sweep_does_nothing_outside_the_dispatch_hour(self):
        pr, pol = self.obligation(due_in=20)
        other_hour = (now_datetime().hour + 1) % 24

        with patch.object(rs, "dispatch_hour", return_value=other_hour):
            rs.dispatch_due_reminders()

        self.assertEqual(self.sent, [])

    def test_a_missing_recipient_is_skipped_and_recorded(self):
        """A customer with no email address at all, so nothing is addressable.

        PHASE 38 CHANGED WHEN THIS CASE ARISES, and the change is the point of
        that phase rather than a regression here. The email address is cleared
        BEFORE the obligation exists, because a Payment Request created while
        the Customer still had one now stores that address in its own
        `Reminder Recipients (TO)` list -- and keeps sending to it afterwards.
        Clearing the Customer no longer silently redirects or stops reminders on
        requests already issued, which is exactly what
        "changes to a Payment Request must not modify the Customer master", and
        its converse, require.

        The assertion itself is unchanged: an obligation with no resolvable
        recipient is SKIPPED and says so, and nothing is mailed.
        """

        customer = fx.CUSTOMER
        original = frappe.db.get_value("Customer", customer, "email_id")
        frappe.db.set_value("Customer", customer, "email_id", None)
        frappe.clear_document_cache("Customer", customer)
        self.addCleanup(lambda: frappe.db.set_value(
            "Customer", customer, "email_id", original))

        pr, pol = self.obligation(due_in=5)

        self.assertFalse(
            pr.get(rs.F_RECIPIENT),
            "nothing should have been seeded onto the request")

        log = rs.send(pr, trigger="Manual")

        self.assertEqual(log.status, "Skipped")
        self.assertIn("No recipient", log.failure_reason)
        self.assertEqual(self.sent, [])

    def test_a_recipient_override_is_used(self):
        pr, pol = self.obligation(
            due_in=5, **{rs.F_RECIPIENT: "override@example.test"})

        api.send_reminder_now(payment_request=pr.name)

        self.assertEqual(self.sent[0]["recipients"], ["override@example.test"])


# =========================================================
# 7. PAYMENT SAFETY
# =========================================================

class PaymentSafetyCase(ReminderCase):

    def _skip_reason(self, pr):
        try:
            rs.assert_sendable(pr)
        except rs.Skip as skip:
            return str(skip.reason)

        return None

    def test_a_fully_collected_obligation_is_never_reminded(self):
        pr, pol = self.obligation(due_in=5)
        cs.record_manual_collection(pr.name, amount=float(pr.grand_total),
                                    method="Cash")
        pr.reload()

        self.assertIn("fully collected", self._skip_reason(pr))

        log = rs.send(pr, trigger="Automatic")
        self.assertEqual(log.status, "Skipped")
        self.assertEqual(self.sent, [])

    def test_a_partial_payment_communicates_only_the_remainder(self):
        pr, pol = self.obligation(due_in=5)
        half = float(pr.grand_total) / 2
        cs.record_manual_collection(pr.name, amount=half, method="Cash")
        pr.reload()

        self.assertIsNone(self._skip_reason(pr))

        api.send_reminder_now(payment_request=pr.name)
        log = frappe.get_last_doc(rs.LOG, filters={"payment_request": pr.name})

        self.assertAlmostEqual(float(log.remaining_amount), half, places=2)
        self.assertAlmostEqual(float(log.collected_amount), half, places=2)
        self.assertAlmostEqual(float(log.payable_amount), half, places=2)
        # And the message says the remainder, not the original total.
        from frappe.utils import fmt_money

        self.assertIn(fmt_money(half, currency=pr.currency), log.message)

    def test_a_cancelled_request_is_never_reminded(self):
        pr, pol = self.obligation(due_in=5)
        pr.reload()
        pr.cancel()
        pr.reload()

        reason = self._skip_reason(pr)
        self.assertTrue(reason)
        self.assertIn("cancelled", reason.lower())

    def test_an_accounting_settled_reference_is_never_reminded(self):
        """The accounting ceiling, not just YOB's own remainder."""

        sinv = fx.make_sales_invoice(qty=2)
        pr = fx.make_backend_payment_request(sinv, submit=True)
        pol = self.policy()
        frappe.db.set_value("Payment Request", pr.name, {
            rs.F_ENABLED: 1, rs.F_POLICY: pol.name,
            rs.F_DUE: add_days(today(), -5)}, update_modified=False)
        frappe.db.set_value("Sales Invoice", sinv.name, "outstanding_amount", 0)
        frappe.clear_document_cache("Payment Request", pr.name)
        frappe.clear_document_cache("Sales Invoice", sinv.name)
        pr.reload()

        self.assertIn("currently collectible", self._skip_reason(pr))

    def test_an_expired_link_is_rotated_rather_than_treated_as_closed(self):
        """Expiry kills the credential, not the debt."""

        pr, pol = self.obligation(due_in=5)
        frappe.db.set_value("Payment Request", pr.name,
                            "custom_checkout_expiry", "2020-01-01 00:00:00",
                            update_modified=False)
        frappe.clear_document_cache("Payment Request", pr.name)
        pr.reload()

        old_token = pr.get("custom_checkout_token")

        self.assertIsNone(self._skip_reason(pr),
                          "an expired link was treated as a closed obligation")

        api.send_reminder_now(payment_request=pr.name)
        pr.reload()

        self.assertTrue(pr.get("custom_checkout_token"))
        self.assertNotEqual(pr.get("custom_checkout_token"), old_token,
                            "the expired credential was not rotated")

        log = frappe.get_last_doc(rs.LOG, filters={"payment_request": pr.name})
        self.assertIn(pr.get("custom_checkout_token"), log.payment_link)

    def test_the_stored_projection_is_not_what_decides(self):
        """Forge the cached collection status; eligibility must be unmoved."""

        pr, pol = self.obligation(due_in=5)
        cs.record_manual_collection(pr.name, amount=float(pr.grand_total),
                                    method="Cash")

        # Lie to the projection: say it is still unpaid.
        frappe.db.set_value("Payment Request", pr.name,
                            cs.COLLECTION_STATUS_FIELD, cs.UNPAID,
                            update_modified=False)
        frappe.clear_document_cache("Payment Request", pr.name)
        pr.reload()

        self.assertIn("fully collected", self._skip_reason(pr),
                      "a tampered projection authorised a reminder")
        self.assertEqual(self.sent, [])

    def test_no_accounting_or_stock_document_is_ever_created(self):
        before = fx.accounting_snapshot()
        pr, pol = self.obligation(due_in=5)

        api.preview_reminder(payment_request=pr.name)
        api.send_reminder_now(payment_request=pr.name)

        self.assertEqual(fx.accounting_snapshot(), before,
                         "the reminder feature created an accounting document")


# =========================================================
# 8. UNRESOLVED PROVIDER ATTEMPTS
# =========================================================

class ProcessingCase(ReminderCase):
    """`Processing` is decided by asking the provider, never by the clock."""

    def _processing(self, due_in=5):
        pr, pol = self.obligation(due_in=due_in)
        frappe.db.set_value("Payment Request", pr.name,
                            "custom_razorpay_order_id", "order_reminder_test",
                            update_modified=False)
        frappe.clear_document_cache("Payment Request", pr.name)
        pr.reload()
        self.assertEqual(cs.derived_status(pr), cs.PROCESSING)
        return pr

    def _reason(self, pr):
        try:
            rs.assert_sendable(pr)
        except rs.Skip as skip:
            return str(skip.reason)

        return None

    def test_an_abandoned_attempt_is_still_reminded(self):
        """Nothing captured at the provider: the money really is still owed."""

        pr = self._processing()

        with patch("yob_storefront.integrations.razorpay.client.is_configured",
                   return_value=True), \
             patch("yob_storefront.integrations.razorpay.client.fetch_order_payments",
                   return_value={"items": []}):
            self.assertIsNone(self._reason(pr),
                              "an abandoned attempt was permanently excluded")

    def test_a_captured_but_unrecorded_payment_is_never_reminded(self):
        """The customer has paid. Reminding them would be wrong and alarming."""

        pr = self._processing()

        with patch("yob_storefront.integrations.razorpay.client.is_configured",
                   return_value=True), \
             patch("yob_storefront.integrations.razorpay.client.fetch_order_payments",
                   return_value={"items": [{"status": "captured"}]}):
            reason = self._reason(pr)

        self.assertIn("captured", reason)

        with patch("yob_storefront.integrations.razorpay.client.is_configured",
                   return_value=True), \
             patch("yob_storefront.integrations.razorpay.client.fetch_order_payments",
                   return_value={"items": [{"status": "authorized"}]}):
            self.assertIn("authorized", self._reason(pr))

    def test_an_inconclusive_verification_skips_safely_and_says_why(self):
        pr = self._processing()

        with patch("yob_storefront.integrations.razorpay.client.is_configured",
                   return_value=True), \
             patch("yob_storefront.integrations.razorpay.client.fetch_order_payments",
                   side_effect=Exception("provider timeout")):
            reason = self._reason(pr)

        self.assertIn("could not be verified", reason)

        log = rs.send(pr, trigger="Automatic")
        self.assertEqual(log.status, "Skipped")
        self.assertIn("could not be verified", log.failure_reason)
        self.assertEqual(self.sent, [])

    def test_an_unconfigured_provider_skips_rather_than_guessing(self):
        pr = self._processing()

        with patch("yob_storefront.integrations.razorpay.client.is_configured",
                   return_value=False):
            self.assertIn("not configured", self._reason(pr))

    def test_a_skip_is_not_permanent(self):
        """The next sweep asks the provider again."""

        pr = self._processing()

        with patch("yob_storefront.integrations.razorpay.client.is_configured",
                   return_value=True), \
             patch("yob_storefront.integrations.razorpay.client.fetch_order_payments",
                   side_effect=Exception("timeout")):
            self.assertIsNotNone(self._reason(pr))

        with patch("yob_storefront.integrations.razorpay.client.is_configured",
                   return_value=True), \
             patch("yob_storefront.integrations.razorpay.client.fetch_order_payments",
                   return_value={"items": []}):
            self.assertIsNone(self._reason(pr),
                              "an inconclusive verification excluded the "
                              "obligation permanently")

    def test_age_alone_never_authorises_a_reminder(self):
        """A months-old attempt still has to be verified, not assumed dead."""

        pr = self._processing(due_in=-200)

        with patch("yob_storefront.integrations.razorpay.client.is_configured",
                   return_value=True), \
             patch("yob_storefront.integrations.razorpay.client.fetch_order_payments",
                   return_value={"items": [{"status": "captured"}]}) as fetch:
            reason = self._reason(pr)

        self.assertTrue(fetch.called, "the provider was not consulted at all")
        self.assertIn("captured", reason)


# =========================================================
# 9. HISTORY
# =========================================================

class HistoryCase(ReminderCase):

    def test_the_snapshot_survives_the_template_being_edited(self):
        tpl = self.template("<p>original wording {{ customer_name }}</p>")
        pol = self.policy(default_email_template=tpl.name)
        pr, _ = self.obligation(due_in=5, policy=pol)

        result = api.send_reminder_now(payment_request=pr.name)
        sent_html = frappe.db.get_value(rs.LOG, result["log"], "message")
        self.assertIn("original wording", sent_html)

        tpl.response_html = "<p>rewritten entirely</p>"
        tpl.save()
        frappe.clear_document_cache("Email Template", tpl.name)

        self.assertEqual(frappe.db.get_value(rs.LOG, result["log"], "message"),
                         sent_html,
                         "editing the template rewrote history")

    def test_the_snapshot_cannot_be_edited(self):
        pr, pol = self.obligation(due_in=5)
        result = api.send_reminder_now(payment_request=pr.name)

        log = frappe.get_doc(rs.LOG, result["log"])
        log.message = "<p>tampered</p>"

        with self.assertRaises(frappe.ValidationError):
            log.save()

    def test_the_delivery_outcome_may_still_be_updated(self):
        pr, pol = self.obligation(due_in=5)
        result = api.send_reminder_now(payment_request=pr.name)

        log = frappe.get_doc(rs.LOG, result["log"])
        log.status = "Sent"
        log.sent_on = now_datetime()
        log.save()

        self.assertEqual(frappe.db.get_value(rs.LOG, result["log"], "status"), "Sent")

    def test_queued_is_not_a_claim_of_delivery(self):
        pr, pol = self.obligation(due_in=5)
        result = api.send_reminder_now(payment_request=pr.name)

        log = frappe.get_doc(rs.LOG, result["log"])

        self.assertEqual(log.status, "Queued")
        self.assertIsNone(log.sent_on,
                          "a queued reminder claimed a send time")

    def test_the_history_is_reachable_from_the_payment_request(self):
        pr, pol = self.obligation(due_in=5)
        api.send_reminder_now(payment_request=pr.name)

        panel = api.get_reminder_panel(payment_request=pr.name)

        self.assertEqual(len(panel["history"]), 1)
        row = panel["history"][0]
        self.assertEqual(row["trigger"], "Manual")
        self.assertEqual(row["status"], "Queued")

        full = api.get_logged_message(log=row["name"])
        self.assertTrue(full["message"])
        self.assertEqual(full["subject"], row["subject"])

    def test_both_skips_and_sends_appear_in_the_history(self):
        pr, pol = self.obligation(due_in=5)
        cs.record_manual_collection(pr.name, amount=float(pr.grand_total),
                                    method="Cash")

        rs.send(pr, trigger="Automatic")

        rows = api.history(payment_request=pr.name)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "Skipped")
        self.assertTrue(rows[0]["failure_reason"])

    def test_history_is_not_readable_without_access_to_the_obligation(self):
        meta = frappe.get_meta(rs.LOG)
        roles = {p.role for p in meta.permissions}

        self.assertNotIn("YOB Storefront Buyer", roles)
        self.assertNotIn("Guest", roles)
        self.assertNotIn("All", roles)
        # And nobody may delete history.
        self.assertFalse(any(p.delete for p in meta.permissions),
                         "reminder history can be deleted")


if __name__ == "__main__":
    unittest.main()
