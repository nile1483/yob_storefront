// Copyright (c) 2026, YOB and Shayona
//
// EXTENDS ERPNext's Payment Request list settings; it does not replace them.
//
// Frappe appends hook-provided `doctype_list_js` to the same buffer the
// DocType's own `payment_request_list.js` was loaded into (see
// `frappe/desk/form/meta.py`: the doctype file first, then the hook files), so
// this script runs AFTER ERPNext's. Reassigning
// `frappe.listview_settings["Payment Request"]` would therefore silently drop
// ERPNext's `add_fields` and its native-status indicator, so the existing
// object is extended in place and the previous `get_indicator` is kept and
// called as a fallback.

(() => {
	const SETTINGS = (frappe.listview_settings["Payment Request"] =
		frappe.listview_settings["Payment Request"] || {});

	// What YOB has actually collected. Deliberately different colours from the
	// native statuses so the two are never mistaken for each other.
	const COLLECTION_INDICATORS = {
		Paid: "green",
		"Partially Paid": "orange",
		"Awaiting Payment": "yellow",
		Processing: "blue",
		Unpaid: "gray",
		Failed: "red",
		Cancelled: "darkgrey",
	};

	// Keep every field ERPNext already asked for.
	SETTINGS.add_fields = [
		...new Set([...(SETTINGS.add_fields || []), "custom_collection_status"]),
	];

	const native_indicator = SETTINGS.get_indicator;

	SETTINGS.get_indicator = function (doc) {
		const collection = doc.custom_collection_status;

		if (collection && COLLECTION_INDICATORS[collection]) {
			// Clicking the indicator filters by collection status, which is the
			// question staff are actually asking of this list.
			return [
				__(collection),
				COLLECTION_INDICATORS[collection],
				`custom_collection_status,=,${collection}`,
			];
		}

		// Not projected yet (a request created before the backfill ran): fall
		// back to ERPNext's own native-status indicator rather than showing none.
		return native_indicator ? native_indicator(doc) : undefined;
	};
})();
