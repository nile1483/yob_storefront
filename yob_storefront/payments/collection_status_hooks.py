# Copyright (c) 2026, YOB and Shayona
"""Document events that keep the stored Collection Status projection fresh.

WHY THESE EXIST BESIDE THE EXPLICIT REFRESH CALLS
--------------------------------------------------
Most of what moves a collection status is a YOB operation -- a collection, a
reversal, a settlement, a commitment -- and those call
`refresh_collection_status()` directly, inside their own transaction.

What they cannot see is everything that happens to a Payment Request, or to the
document it is drawn against, through ORDINARY DESK USE: a request created by
ERPNext's own "Request Payment" button, submitted, cancelled or discarded, or a
Sales Order or Sales Invoice cancelled by accounts staff, which makes every
request against it uncollectible. None of those run YOB code otherwise, and a
projection that missed them would be stale exactly when an operator was looking
at it.

Every handler here is a projection refresh and nothing else. They create no
accounting document, send nothing, and write no field but the projection.
"""

import frappe

from yob_storefront.services.collection_service import (
    COLLECTION_STATUS_FIELD,
    projected_status,
    refresh_collection_status,
)

PAYMENT_REQUEST = "Payment Request"


def set_projection_before_write(doc, method=None):
    """Stamp the correct projection onto the document BEFORE it is written.

    THE DEFECT THIS CLOSES
    ----------------------
    `read_only` is a client-side courtesy, not a server rule: Frappe lets
    `doc.save()` and `frappe.client.set_value` write a read-only field, and
    verification confirmed a hand-supplied `custom_collection_status = "Paid"`
    SURVIVED an ordinary save on a submitted request. Correcting it afterwards
    in a post-save hook was not enough -- the document's own row write lands
    after that hook on the update-after-submit path, so the supplied value won.

    Assigning the computed value here, while the document is still in memory,
    means the row Frappe writes is already right whatever the caller supplied.
    The post-write handlers below remain for the paths that never build a
    document at all.
    """

    if not doc.get("name"):
        # Nothing to project against yet; `after_insert` covers the new row.
        return

    doc.set(COLLECTION_STATUS_FIELD, projected_status(doc))


def on_payment_request_change(doc, method=None):
    """Any Payment Request lifecycle event: insert, update, submit, cancel.

    `refresh_collection_status` writes with `db.set_value(update_modified=False)`
    rather than saving the document, so this cannot recurse: the write runs no
    controller and fires no further event.
    """

    refresh_collection_status(doc)


def on_payment_request_discarded(doc, method=None):
    """ERPNext's discard writes `status = "Cancelled"` with `db_set`.

    `db_set` runs no controller and fires no further event, so without this the
    projection would keep claiming a discarded request was still collectible.
    """

    refresh_collection_status(doc)


def on_reference_cancelled(doc, method=None):
    """A cancelled Sales Order or Sales Invoice cancels its obligations.

    `derived_status()` already treats a cancelled reference as `Cancelled`
    through `reference_cancelled()`; without this the stored projection would
    keep claiming the money was still collectible.

    Draft requests are included deliberately -- the cart population is draft,
    and those are precisely the ones an operator is chasing.
    """

    names = frappe.get_all(
        PAYMENT_REQUEST,
        filters={"reference_doctype": doc.doctype, "reference_name": doc.name},
        pluck="name",
    )

    for name in names:
        refresh_collection_status(name)
