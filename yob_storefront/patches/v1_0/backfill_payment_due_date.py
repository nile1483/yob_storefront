# Copyright (c) 2026, YOB and Shayona
"""Backfill Payment Due Date onto existing requests (Phase 37A requirement 9).

The field is seeded on INSERT, so every Payment Request that predates it is
blank and would show no due date and no overdue alert -- in the very list the
feature exists to make useful. This fills in the ones whose reference document
answers the question unambiguously.

WHAT IT WILL NOT DO
-------------------
* **It never overwrites.** Only a BLANK `custom_payment_due_date` is touched.
  A date somebody typed, including one typed to correct an earlier automatic
  value, is left exactly as it is.
* **It never invents a date.** A Sales Order whose payment schedule holds two
  different due dates, a reference of any other type, and a missing reference
  all leave the field blank for a human to decide. Guessing from a transaction
  date plus an assumed credit period would put a fabricated date in front of a
  customer in a reminder.
* **It writes ONE field.** No native status, no accounting, no resubmission, no
  credential, no reminder, no notification. `db.set_value(update_modified=False)`
  means no controller runs and no `modified` timestamp moves, so nothing
  downstream mistakes a backfill for an edit.

A BLANK FIELD IS NOT RE-VISITED ON A SECOND RUN in any meaningful sense: the
resolver is deterministic, so re-running recomputes the same answers and skips
the same rows. Safe to re-run.
"""

import frappe

from yob_storefront.services.payment_due_service import (
    F_PAYMENT_DUE,
    RESOLVABLE_REFERENCES,
    resolve_payment_due_date,
)

#: Committed in batches so a large table neither holds one enormous transaction
#: nor replays everything if it is interrupted.
BATCH_SIZE = 500


def execute():
    # `ensure_custom_fields()` runs on `after_migrate`, i.e. AFTER patches, so
    # a fresh site would otherwise reach this patch before the column exists.
    # `create_custom_fields` is idempotent, so the later run becomes a no-op.
    from yob_storefront.install import ensure_custom_fields

    ensure_custom_fields()

    if not frappe.db.has_column("Payment Request", F_PAYMENT_DUE):
        frappe.log_error(
            "Payment Due Date column missing after ensure_custom_fields()",
            "YOB Payment Due Backfill")
        return

    rows = frappe.get_all(
        "Payment Request",
        filters={
            F_PAYMENT_DUE: ["in", (None, "")],
            "reference_doctype": ["in", RESOLVABLE_REFERENCES],
        },
        fields=["name", "reference_doctype", "reference_name"],
        order_by="creation asc",
    )

    filled = skipped = failed = 0

    for index, row in enumerate(rows, start=1):
        try:
            due = resolve_payment_due_date(row)

            if due:
                frappe.db.set_value("Payment Request", row.name,
                                    F_PAYMENT_DUE, due, update_modified=False)
                filled += 1
            else:
                # Ambiguous or unavailable. A deliberate blank, not a failure.
                skipped += 1
        except Exception:
            failed += 1
            frappe.log_error(
                frappe.get_traceback(),
                f"YOB Payment Due Backfill: {row.name}")

        if index % BATCH_SIZE == 0:
            frappe.db.commit()

    frappe.db.commit()

    print(f"Payment Due Date backfill: {filled} filled, {skipped} left blank "
          f"(no unambiguous date), {failed} failed, {len(rows)} examined")

    if failed:
        # Reported rather than swallowed: a silent partial backfill is worse
        # than a loud one, and the Error Log holds each traceback.
        frappe.log_error(
            f"{failed} of {len(rows)} Payment Requests could not be projected; "
            "see the individual YOB Payment Due Backfill entries.",
            "YOB Payment Due Backfill")
