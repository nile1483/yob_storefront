# Copyright (c) 2026, YOB and Shayona
"""The stored Collection Status projection (Phase 36A).

WHAT IS BEING ASSERTED
----------------------
That `Payment Request.custom_collection_status` always agrees with the live
authority, `collection_service.derived_status()`, after every event that can
move it -- and that it is only ever a PROJECTION.

The distinction matters more than the arithmetic. A stored status is the
easiest thing in a system like this to leave stale, and the second easiest to
start trusting. So two different kinds of test live here: transition tests, and
a guard asserting that no production code branches on the stored field.

`Expired` is deliberately NOT a stored value. Expiry kills the credential, not
the debt; an expired link on an unpaid obligation is still `Unpaid`.
"""

import ast
import pathlib
import unittest
from unittest.mock import patch

import frappe

from yob_storefront.services import collection_service as cs
from yob_storefront.tests import payment_fixtures as fx

FIELD = cs.COLLECTION_STATUS_FIELD
APP = pathlib.Path(frappe.get_app_path("yob_storefront"))

#: Per-test savepoint name, so a cleanup cannot collide with a nested one.
SAVEPOINT = "yob_projection_case"


def stored(pr_name):
    return frappe.db.get_value("Payment Request", pr_name, FIELD)


class ProjectionBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not fx.seeded():
            raise unittest.SkipTest("requires seed_demo_data on the test site")

    def setUp(self):
        frappe.set_user("Administrator")

        # COMMIT GUARD (Phase 36A.2), and not a theoretical one. `BackfillCase`
        # executes a real migration patch, and a migration legitimately calls
        # `frappe.db.commit()` -- twice, per batch and once at the end. A real
        # commit inside a test ENDS the transaction, which left the rollback
        # below with nothing to undo and leaked this suite's fixtures into the
        # test site: a SUBMITTED Sales Order, its Payment Request and any
        # collection record, four times per run, accumulating until an unrelated
        # customer-target assertion started failing.
        #
        # This is the same guard `LifecycleCase` already applies for the
        # deliberate commit in the Razorpay path, and for the same reason: no
        # test here needs durability, every one needs isolation. Recording
        # rather than suppressing keeps the commit OBSERVABLE, so a test can
        # still prove the patch reached its commit boundary -- see
        # `BackfillCase.test_the_backfill_commits_its_work`. The production
        # patch is NOT modified to suit the tests.
        #
        # Installed before any fixture exists, so nothing created in this
        # setUp can escape either.
        self.commits = []
        self._commit_patch = patch.object(
            frappe.db, "commit", side_effect=lambda: self.commits.append(True))
        self._commit_patch.start()

        # LIFO: _restore runs first, then clear_cache, and the patch is lifted
        # LAST so nothing can commit while the transaction is being unwound.
        self.addCleanup(self._commit_patch.stop)
        self.addCleanup(frappe.clear_cache)
        self.addCleanup(self._restore)

        frappe.db.savepoint(SAVEPOINT)

        self.so = fx.make_sales_order(qty=4)
        self.pr = fx.make_backend_payment_request(self.so)

    def _restore(self):
        """Roll back to the savepoint, or the whole transaction if it is gone.

        A full rollback is the STRONGER cleanup here, not a weaker one: commit
        is a recorder for the life of the test, so nothing this suite does is
        ever durable and unwinding everything returns the database to its
        pre-test state. The fallback exists because a code path that calls
        `frappe.db.rollback()` itself destroys the savepoint, after which asking
        for it again raises and every later test fails in teardown instead of on
        its own merits.
        """

        try:
            frappe.db.rollback(save_point=SAVEPOINT)
        except Exception:
            frappe.db.rollback()

    def assertProjected(self, expected, pr=None):
        """The stored value, AND agreement with the live authority."""

        name = (pr or self.pr).name

        self.assertEqual(stored(name), expected)
        self.assertEqual(cs.projected_status(name), expected)


# =========================================================
# TRANSITIONS
# =========================================================

class CollectionTransitionCase(ProjectionBase):
    def test_a_new_request_projects_unpaid(self):
        self.assertProjected("Unpaid")

    def test_manual_partial_then_full_collection(self):
        total = self.pr.grand_total

        cs.record_manual_collection(self.pr, amount=total / 4, method="Cash")
        self.assertProjected("Partially Paid")

        cs.record_manual_collection(self.pr, amount=total * 3 / 4, method="Cash")
        self.assertProjected("Paid")

    def test_provider_collection_projects_paid(self):
        cs.record_provider_collection(
            self.pr, amount=self.pr.grand_total, method="card",
            provider_order_id="order_P36A", provider_payment_id="pay_P36A")

        self.assertProjected("Paid")

    def test_mixed_manual_and_online_collection_reaches_paid(self):
        total = self.pr.grand_total

        cs.record_manual_collection(self.pr, amount=total / 2, method="Cash")
        self.assertProjected("Partially Paid")

        cs.record_provider_collection(
            self.pr, amount=total / 2, method="card",
            provider_order_id="order_MIX", provider_payment_id="pay_MIX")

        self.assertProjected("Paid")

    def test_a_reversal_reopens_the_obligation(self):
        total = self.pr.grand_total

        first = cs.record_manual_collection(self.pr, amount=total / 2, method="Cash")
        cs.record_manual_collection(self.pr, amount=total / 2, method="Cash")
        self.assertProjected("Paid")

        cs.reverse_collection(first.name, reason="recorded in error")
        self.assertProjected("Partially Paid")

    def test_reversing_everything_returns_to_unpaid(self):
        record = cs.record_manual_collection(
            self.pr, amount=self.pr.grand_total, method="Cash")
        self.assertProjected("Paid")

        cs.reverse_collection(record.name, reason="duplicate")
        self.assertProjected("Unpaid")

    def test_cancelling_the_request_projects_cancelled(self):
        pr = fx.make_backend_payment_request(self.so, submit=True)
        self.assertProjected("Unpaid", pr=pr)

        frappe.get_doc("Payment Request", pr.name).cancel()

        self.assertProjected("Cancelled", pr=pr)

    def test_cancelling_the_reference_projects_cancelled(self):
        """Accounts staff cancelling the Sales Order runs no other YOB code."""

        so = fx.make_sales_order(qty=2)
        pr = fx.make_backend_payment_request(so)

        self.assertProjected("Unpaid", pr=pr)

        frappe.get_doc("Sales Order", so.name).cancel()

        self.assertProjected("Cancelled", pr=pr)

    def test_submission_keeps_the_projection(self):
        """`before_submit` rewrites native status; the projection must survive."""

        pr = fx.make_backend_payment_request(self.so)
        cs.record_manual_collection(pr, amount=pr.grand_total / 2, method="Cash")

        self.assertProjected("Partially Paid", pr=pr)

        doc = frappe.get_doc("Payment Request", pr.name)
        doc.submit()

        self.assertEqual(doc.status, "Requested", "ERPNext no longer owns status")
        self.assertProjected("Partially Paid", pr=pr)


# =========================================================
# EXPIRY IS NOT A COLLECTION STATUS
# =========================================================

class ExpiryIsNotCollectionCase(ProjectionBase):
    def test_an_expired_credential_still_projects_unpaid(self):
        frappe.db.set_value("Payment Request", self.pr.name,
                            "custom_checkout_expiry", "2020-01-01 00:00:00")
        frappe.clear_document_cache("Payment Request", self.pr.name)

        self.assertEqual(cs.derived_status(self.pr.name), "Expired")

        cs.refresh_collection_status(self.pr.name)

        self.assertProjected("Unpaid")

    def test_expired_is_not_a_storable_value(self):
        self.assertNotIn("Expired", cs.PROJECTED_STATUSES)

        options = frappe.get_meta("Payment Request").get_field(FIELD).options

        self.assertNotIn("Expired", options.split("\n"))

    def test_an_expired_credential_on_a_paid_obligation_still_projects_paid(self):
        cs.record_manual_collection(
            self.pr, amount=self.pr.grand_total, method="Cash")

        frappe.db.set_value("Payment Request", self.pr.name,
                            "custom_checkout_expiry", "2020-01-01 00:00:00")
        frappe.clear_document_cache("Payment Request", self.pr.name)

        cs.refresh_collection_status(self.pr.name)

        self.assertProjected("Paid")


# =========================================================
# IT IS A PROJECTION, NOT AN AUTHORITY
# =========================================================

class ProjectionIsNotAuthorityCase(ProjectionBase):
    #: Where the stored field may legitimately be mentioned: the code that
    #: maintains it, installs it, back-fills it or renders it.
    ALLOWED = {
        "services/collection_service.py",
        "payments/collection_status_hooks.py",
        "install.py",
        "patches/v1_0/backfill_collection_status.py",
    }

    def test_no_production_code_reads_the_stored_field_for_a_decision(self):
        """The authority is `derived_status()`; this field is for humans.

        A business rule that branched on the projection would be trusting a
        cached value to decide whether money may be taken -- which is exactly
        the failure mode a stored status invites.
        """

        offenders = []

        for path in APP.rglob("*.py"):
            relative = str(path.relative_to(APP))

            if relative.startswith("tests/") or relative in self.ALLOWED:
                continue

            if FIELD in path.read_text(encoding="utf-8"):
                offenders.append(relative)

        self.assertEqual(
            offenders, [],
            "the stored projection is read outside its own maintenance code:\n"
            + "\n".join(offenders))

    def test_the_payable_decision_ignores_a_tampered_projection(self):
        """Corrupt the cache; the authority must be unmoved."""

        frappe.db.set_value("Payment Request", self.pr.name, FIELD, "Paid",
                            update_modified=False)
        frappe.clear_document_cache("Payment Request", self.pr.name)

        self.assertTrue(cs.is_collectible(self.pr.name))
        self.assertEqual(cs.remaining_amount(self.pr.name), self.pr.grand_total)
        self.assertEqual(cs.derived_status(self.pr.name), "Unpaid")

    def test_refreshing_restores_a_tampered_projection(self):
        frappe.db.set_value("Payment Request", self.pr.name, FIELD, "Paid",
                            update_modified=False)
        frappe.clear_document_cache("Payment Request", self.pr.name)

        cs.refresh_collection_status(self.pr.name)

        self.assertProjected("Unpaid")


# =========================================================
# FIELD AND LIST BEHAVIOUR
# =========================================================

class TamperResistanceCase(ProjectionBase):
    """`read_only` is a client courtesy; the server must not rely on it.

    THE DEFECT THESE CLOSE
    ----------------------
    Frappe lets `doc.save()` and `frappe.client.set_value` write a read-only
    field. Verification found a hand-supplied `"Paid"` SURVIVING an ordinary
    save on a submitted request: correcting it in a post-save hook was too late,
    because the document's own row write lands after those hooks on the
    update-after-submit path. The projection is now stamped on before the write.
    """

    def test_a_tampered_value_cannot_survive_an_ordinary_save(self):
        doc = frappe.get_doc("Payment Request", self.pr.name)
        doc.set(FIELD, "Paid")
        doc.save()

        self.assertProjected("Unpaid")

    def test_a_tampered_value_cannot_survive_the_document_api(self):
        frappe.client.set_value("Payment Request", self.pr.name, FIELD, "Paid")

        self.assertProjected("Unpaid")

    def test_a_tampered_value_cannot_survive_on_a_submitted_request(self):
        pr = fx.make_backend_payment_request(self.so, submit=True)
        cs.record_manual_collection(pr, amount=pr.grand_total / 2, method="Cash")

        doc = frappe.get_doc("Payment Request", pr.name)
        doc.set(FIELD, "Paid")
        doc.save()

        self.assertProjected("Partially Paid", pr=pr)

    def test_a_discarded_request_projects_cancelled(self):
        """ERPNext discards with `db_set`, which fires no other event."""

        doc = frappe.get_doc("Payment Request", self.pr.name)
        doc.run_method("on_discard")

        cs.refresh_collection_status(self.pr.name)

        self.assertEqual(
            frappe.db.get_value("Payment Request", self.pr.name, "status"),
            "Cancelled")
        self.assertProjected("Cancelled")


class FieldBehaviourCase(ProjectionBase):
    def test_the_field_is_read_only_and_not_copied(self):
        field = frappe.get_meta("Payment Request").get_field(FIELD)

        self.assertEqual(field.fieldtype, "Select")
        self.assertTrue(field.read_only, "the projection is user-editable")
        self.assertTrue(field.no_copy, "an amended request would inherit a status")
        self.assertTrue(field.in_standard_filter, "not available as a list filter")
        self.assertTrue(field.in_list_view, "not visible in the list")
        self.assertTrue(field.allow_on_submit,
                        "a submitted request could not be maintained")

    def test_the_options_are_exactly_the_approved_vocabulary(self):
        options = frappe.get_meta("Payment Request").get_field(FIELD).options

        self.assertEqual(
            [o for o in options.split("\n") if o],
            ["Unpaid", "Awaiting Payment", "Processing", "Partially Paid",
             "Paid", "Failed", "Cancelled"])

    def test_standard_list_filtering_returns_the_right_records(self):
        paid = fx.make_backend_payment_request(self.so)
        cs.record_manual_collection(paid, amount=paid.grand_total, method="Cash")

        unpaid = self.pr.name

        found = frappe.get_all("Payment Request", filters={FIELD: "Paid"},
                               pluck="name")

        self.assertIn(paid.name, found)
        self.assertNotIn(unpaid, found)

        found_unpaid = frappe.get_all("Payment Request", filters={FIELD: "Unpaid"},
                                      pluck="name")

        self.assertIn(unpaid, found_unpaid)
        self.assertNotIn(paid.name, found_unpaid)

    def test_the_list_script_extends_rather_than_replaces_erpnexts(self):
        source = (APP / "public" / "js" / "payment_request_list.js").read_text()

        self.assertNotIn(
            'frappe.listview_settings["Payment Request"] = {', source,
            "reassigning the settings object drops ERPNext's own configuration")
        self.assertIn("add_fields", source)
        self.assertIn("custom_collection_status", source)


# =========================================================
# REFRESH MECHANICS
# =========================================================

class RefreshMechanicsCase(ProjectionBase):
    def test_a_refresh_does_not_touch_the_modified_timestamp(self):
        before = frappe.db.get_value("Payment Request", self.pr.name, "modified")

        frappe.db.set_value("Payment Request", self.pr.name, FIELD, "Paid",
                            update_modified=False)
        frappe.clear_document_cache("Payment Request", self.pr.name)
        cs.refresh_collection_status(self.pr.name)

        after = frappe.db.get_value("Payment Request", self.pr.name, "modified")

        self.assertEqual(before, after, "the projection moved `modified`")

    def test_an_unchanged_projection_writes_nothing(self):
        cs.refresh_collection_status(self.pr.name)

        calls = []
        original = frappe.db.set_value

        def spy(*args, **kwargs):
            calls.append(args)
            return original(*args, **kwargs)

        frappe.db.set_value = spy
        self.addCleanup(lambda: setattr(frappe.db, "set_value", original))

        cs.refresh_collection_status(self.pr.name)

        self.assertEqual(calls, [], "an unchanged projection still wrote")

    def test_the_projection_is_idempotent(self):
        for _ in range(3):
            cs.refresh_collection_status(self.pr.name)

        self.assertProjected("Unpaid")


# =========================================================
# BACKFILL
# =========================================================

class BackfillCase(ProjectionBase):
    def test_the_backfill_commits_its_work(self):
        """The commit guard must not make the commit invisible.

        A migration SHOULD commit -- `backfill_collection_status` does so per
        batch and once at the end, so a large production table neither holds
        one enormous transaction nor replays everything if interrupted. The
        Phase 36A.2 guard records those calls instead of executing them, which
        is what keeps the suite isolated; this test is what stops the guard
        from quietly becoming a licence for the patch to stop committing at all.

        Asserting the RECORD, not durability. Durability is the one property a
        test must not demand, because demanding it is what leaked fixtures.
        """

        from yob_storefront.patches.v1_0 import backfill_collection_status

        self.assertEqual(self.commits, [],
                         "something committed before the patch ran")

        backfill_collection_status.execute()

        self.assertTrue(
            self.commits,
            "the backfill no longer commits; a large table would run in one "
            "transaction and replay entirely if interrupted")

    def test_an_incomplete_backfill_still_commits_before_it_raises(self):
        """The partial-commit behaviour stays OBSERVABLE under the guard.

        This is the transaction-related property the guard could most easily
        have concealed. The patch commits completed batches and only then
        raises, so an interrupted migration leaves the rows it managed
        projected and is re-run safely -- that is deliberate, and documented as
        idempotent. If the guard had hidden it, a later change could have moved
        the raise before the commit without any test noticing.
        """

        from yob_storefront.patches.v1_0 import backfill_collection_status as bf

        original = bf.refresh_collection_status
        seen = []

        def fail_after_first(name):
            seen.append(name)
            if len(seen) > 1:
                raise RuntimeError("simulated projection failure")
            return original(name)

        bf.refresh_collection_status = fail_after_first
        self.addCleanup(
            lambda: setattr(bf, "refresh_collection_status", original))

        with self.assertRaises(frappe.ValidationError):
            bf.execute()

        self.assertGreater(len(seen), 1, "the patch stopped after one row")
        self.assertTrue(
            self.commits,
            "an interrupted backfill did not commit the work it completed")

    def test_the_backfill_projects_and_is_rerunnable(self):
        from yob_storefront.patches.v1_0 import backfill_collection_status

        cs.record_manual_collection(
            self.pr, amount=self.pr.grand_total / 2, method="Cash")

        # Wipe the projection, as a pre-Phase-36A row would be.
        frappe.db.set_value("Payment Request", self.pr.name, FIELD, None,
                            update_modified=False)
        frappe.clear_document_cache("Payment Request", self.pr.name)
        self.assertIsNone(stored(self.pr.name))

        backfill_collection_status.execute()
        self.assertEqual(stored(self.pr.name), "Partially Paid")

        backfill_collection_status.execute()
        self.assertEqual(stored(self.pr.name), "Partially Paid")

    def test_an_incomplete_backfill_raises_rather_than_passing_quietly(self):
        """A half-initialised projection must never look like a finished one."""

        from yob_storefront.patches.v1_0 import backfill_collection_status as bf

        original = bf.refresh_collection_status

        def refuse(name):
            raise RuntimeError("simulated projection failure")

        bf.refresh_collection_status = refuse
        self.addCleanup(
            lambda: setattr(bf, "refresh_collection_status", original))

        with self.assertRaises(frappe.ValidationError):
            bf.execute()

    def test_the_backfill_does_not_rewrite_native_status(self):
        from yob_storefront.patches.v1_0 import backfill_collection_status

        before = frappe.db.get_value("Payment Request", self.pr.name, "status")

        backfill_collection_status.execute()

        self.assertEqual(
            frappe.db.get_value("Payment Request", self.pr.name, "status"), before,
            "the backfill rewrote historical native status")

    def test_the_backfill_creates_no_accounting_documents(self):
        from yob_storefront.patches.v1_0 import backfill_collection_status

        before = fx.accounting_snapshot()

        backfill_collection_status.execute()

        self.assertEqual(fx.accounting_snapshot(), before)
