# Copyright (c) 2026, YOB and Shayona
"""Remove the two retired legal-page values from YOB Store Settings (Phase 36C).

`default_terms_page` and `default_privacy_page` were deleted from the DocType,
but a Single DocType keeps its values in `tabSingles` rows rather than in table
columns -- and removing a field from the JSON does not remove its row. The
values therefore survived the schema sync, and because a Single document loads
every `tabSingles` row for its doctype regardless of the current meta, the
loaded document kept phantom attributes for fields that no longer exist.

Harmless in itself (both values are empty, and nothing reads either name any
more), but residue: `settings.get("default_terms_page")` would keep answering
instead of failing, which is exactly how a removed field quietly acquires a
second life.

This is a patch rather than a manual cleanup because a patch is the supported
Frappe mechanism, runs once per site, and is recorded. It drops NO database
column and deletes NO `Web Page` record -- merchant content stays where the
merchant put it.
"""

import frappe

DOCTYPE = "YOB Store Settings"
RETIRED = ("default_terms_page", "default_privacy_page")


def execute():
    if not frappe.db.exists("DocType", DOCTYPE):
        return

    meta = frappe.get_meta(DOCTYPE)

    for fieldname in RETIRED:
        # Refuse to delete a value whose field still exists. If a later phase
        # ever reinstates one of these names, this patch must not quietly eat
        # the merchant's setting -- better to leave the row and say so.
        if meta.get_field(fieldname):
            frappe.log_error(
                f"{DOCTYPE}.{fieldname} still exists; its stored value was "
                f"left alone.", "YOB Retired Legal Page Settings")
            continue

        frappe.db.delete("Singles", {"doctype": DOCTYPE, "field": fieldname})

    frappe.clear_document_cache(DOCTYPE, DOCTYPE)
