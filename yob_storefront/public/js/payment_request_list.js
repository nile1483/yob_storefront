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
		...new Set([
			...(SETTINGS.add_fields || []),
			"custom_collection_status",
			"custom_payment_due_date",
			"docstatus",
		]),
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

	// =====================================================
	// DUE ALERT (Phase 37A requirement 9)
	// =====================================================
	//
	// A FORMATTER on the Payment Due Date column, NOT a second `get_indicator`.
	// A list row has exactly one indicator and ERPNext's native status already
	// lost it to the collection status above; taking it again would mean the
	// two YOB signals fought each other. A formatter colours its own column and
	// leaves every other list feature -- sorting, filtering, the indicator,
	// bulk actions -- exactly as it was.
	//
	// Computed in the browser from `frappe.datetime.get_today()`, which is the
	// SITE's today (Frappe seeds it from the system time zone at boot), not the
	// viewer's local clock. Nothing date-dependent is stored, so a row re-reads
	// correctly after midnight with no scheduler and no patch.
	//
	// THRESHOLDS MIRROR `services/payment_due_service.py`. They are duplicated
	// because the list cannot call the server per row;
	// `test_payment_due_date.ThresholdParityCase` parses this file and fails if
	// the numbers drift apart.
	const OVERDUE_RECENT_MAX = 7;
	const OVERDUE_MEDIUM_MAX = 30;

	// Explicit colours rather than Frappe indicator names: "light red" and
	// "dark red" have no indicator equivalents, and the five bands have to be
	// distinguishable at a glance in a dense list.
	const BANDS = {
		not_due: { colour: "#198754", weight: "normal" },
		due_today: { colour: "#fd7e14", weight: "600" },
		overdue_recent: { colour: "#e35d6a", weight: "600" },
		overdue_medium: { colour: "#dc3545", weight: "600" },
		overdue_severe: { colour: "#842029", weight: "700" },
	};

	// Collection states that owe nothing. `Partially Paid` is deliberately
	// absent: its remainder is still a live receivable and must keep warning.
	const SILENT = ["Paid", "Cancelled"];

	function classify(days_overdue) {
		if (days_overdue < 0) return ["not_due", __("Not Due")];
		if (days_overdue === 0) return ["due_today", __("Due Today")];

		const label =
			days_overdue === 1
				? __("Overdue 1 day")
				: __("Overdue {0} days", [days_overdue]);

		if (days_overdue <= OVERDUE_RECENT_MAX) return ["overdue_recent", label];
		if (days_overdue <= OVERDUE_MEDIUM_MAX) return ["overdue_medium", label];
		return ["overdue_severe", label];
	}

	SETTINGS.formatters = Object.assign({}, SETTINGS.formatters, {
		custom_payment_due_date(value, df, doc) {
			if (!value) return "";

			const shown = frappe.datetime.str_to_user(value);

			// A settled or cancelled obligation keeps its date visible -- the
			// fact is still true and still worth reading -- but carries no
			// alert, because there is nothing left to chase.
			if (doc && (doc.docstatus === 2 || SILENT.includes(doc.custom_collection_status))) {
				return `<span class="text-muted">${frappe.utils.escape_html(shown)}</span>`;
			}

			// Date-only arithmetic on both sides, so a Date field, a datetime
			// and a string all compare as calendar dates.
			const days_overdue = frappe.datetime.get_day_diff(
				frappe.datetime.get_today(),
				String(value).split(" ")[0]
			);

			const [state, label] = classify(days_overdue);
			const band = BANDS[state];

			return `<span style="color:${band.colour};font-weight:${band.weight}"
				title="${frappe.utils.escape_html(label)}">${frappe.utils.escape_html(shown)}
				<span style="font-weight:normal">&middot; ${frappe.utils.escape_html(label)}</span></span>`;
		},
	});

	// An "Overdue" one-click filter, offered from the menu rather than applied
	// as a default `SETTINGS.filters` entry -- a default would silently hide
	// every non-overdue request the first time anybody opened the list.
	//
	// "< today" is the whole definition, evaluated by the server at query time,
	// so it needs no stored flag and cannot go stale.
	const previous_onload = SETTINGS.onload;

	SETTINGS.onload = function (listview) {
		if (previous_onload) previous_onload(listview);

		listview.page.add_menu_item(__("Show Overdue Only"), () => {
			listview.filter_area.add([
				// A request with NO due date is not overdue. SQL already drops
				// it -- `NULL < '2026-12-04'` is NULL, never true -- but the
				// condition is stated rather than relied upon, so the filter
				// reads the way it behaves and a future edit cannot lose it by
				// accident.
				["Payment Request", "custom_payment_due_date", "is", "set"],
				[
					"Payment Request",
					"custom_payment_due_date",
					"<",
					frappe.datetime.get_today(),
				],
				// Paid and Cancelled owe nothing, so they are not overdue.
				["Payment Request", "custom_collection_status", "not in", SILENT],
				// A cancelled DOCUMENT is not a receivable either, whatever its
				// projection happens to say.
				["Payment Request", "docstatus", "!=", 2],
			]);
		});
	};
})();
