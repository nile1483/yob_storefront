# Copyright (c) 2026, YOB and Shayona
"""Backfill the Phase 36A Collection Status projection onto existing requests.

Every Payment Request that predates the field has an empty projection, which
would read as "no collection status" in the very list this phase exists to make
trustworthy. This computes the same value the live code would and stores it.

WHAT IT DOES NOT DO
-------------------
It writes ONE field. It does not touch native `status` (historical values stay
exactly as they are, including the ones YOB wrote on settlement), does not post
accounting, does not resubmit or re-save any document, does not mint a payment
credential, and sends nothing. `db.set_value(update_modified=False)` means no
controller runs and no `modified` timestamp moves, so nothing downstream
mistakes a backfill for an edit.

Safe to re-run: the projection is derived, so a second run recomputes the same
answers, and `refresh_collection_status` skips the write when the value already
matches.
"""

import frappe

from yob_storefront.services.collection_service import (
    COLLECTION_STATUS_FIELD,
    refresh_collection_status,
)

#: Committed in batches so a large production table neither holds one enormous
#: transaction nor replays everything if it is interrupted.
BATCH_SIZE = 500


def execute():
    # The field is installed by `ensure_custom_fields()`, which runs on
    # `after_migrate` -- AFTER patches. A fresh site therefore reaches this
    # patch before the column exists, so install it here rather than assuming
    # the ordering. `create_custom_fields` is idempotent, and calling it now
    # means the later `after_migrate` run is a no-op.
    from yob_storefront.install import ensure_custom_fields

    ensure_custom_fields()

    if not frappe.db.has_column("Payment Request", COLLECTION_STATUS_FIELD):
        # Nothing to back-fill onto. Reported rather than passed over silently:
        # a missing column here means the projection is not installed at all.
        frappe.log_error(
            "Payment Request has no {0} column; collection status was not "
            "back-filled.".format(COLLECTION_STATUS_FIELD),
            "YOB Collection Status Backfill",
        )
        return

    names = frappe.get_all("Payment Request", pluck="name", order_by="creation asc")

    if not names:
        return

    done = failed = 0

    for index, name in enumerate(names, start=1):
        try:
            refresh_collection_status(name)
            done += 1
        except Exception:
            # One unreadable request must not strand the rest. It is logged with
            # its name so it can be looked at, and the patch still completes.
            failed += 1
            frappe.log_error(
                frappe.get_traceback(),
                f"YOB Collection Status Backfill: {name}",
            )

        if index % BATCH_SIZE == 0:
            frappe.db.commit()

    frappe.db.commit()

    # A partially initialised projection must never be silent.
    remaining = frappe.db.count(
        "Payment Request", {COLLECTION_STATUS_FIELD: ["in", (None, "")]})

    message = (f"Collection Status backfill: {done} projected, {failed} failed, "
               f"{remaining} still unset of {len(names)}.")

    print(message)

    if failed or remaining:
        # A partially initialised projection must never be mistaken for a
        # finished migration. Raising marks the patch as NOT executed, so the
        # next `bench migrate` runs it again -- which is safe, because the
        # backfill is idempotent and the rows already projected are skipped.
        # The individual failures are in the Error Log under this title.
        frappe.log_error(message, "YOB Collection Status Backfill")

        raise frappe.ValidationError(
            message + " See the Error Log entries titled 'YOB Collection Status"
            " Backfill'. Re-run `bench migrate` once the cause is fixed; the"
            " patch is idempotent.")
