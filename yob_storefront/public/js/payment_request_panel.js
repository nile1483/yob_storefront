// Copyright (c) 2026, YOB and Shayona
//
// Payment Request > YOB Payment.
//
// WHAT THIS PANEL IS
// ------------------
// ERPNext's Payment Request stays the obligation. This panel adds the two
// things YOB owns: the public payment link, and YOB's COLLECTION view of what
// has been paid against the obligation.
//
// WHY AN HTML FIELD
// -----------------
// The link is `public_base_url + "/payment/" + token`. Storing the whole URL
// would duplicate the base URL into every row and go stale the day the domain
// changes, so only the token is stored and the URL is rendered. Everything else
// here -- requested, collected, remaining, status -- is DERIVED server-side and
// must never be recomputed in the browser.
//
// Nothing here is a security control. Every method re-checks permissions
// server-side; the gating below only avoids offering an action that would then
// be refused.
//
// COLLECTION IS NOT ACCOUNTING. The panel says so in words, because the absence
// of a Payment Entry is a deliberate decision rather than a gap to alarm anyone
// about.
//
// Follows the same `doctype_js` + HTML-field pattern as
// `customer_storefront_users.js`.

// SCOPE ISOLATION (Phase 36 hotfix). Frappe concatenates EVERY `doctype_js`
// file registered for one DocType into a SINGLE script -- see
// `frappe/desk/form/meta.py::Meta._add_code`, which does
// `self.set(fieldname, existing + comment + js + sourceURL)` -- so all of these
// files share one top-level scope in the browser.
//
// This file and `payment_request_reminders.js` both declared a top-level
// `const API`. In one scope that is a fatal
// `SyntaxError: Identifier 'API' has already been declared`: the ENTIRE
// combined script fails to parse, so neither file's `frappe.ui.form.on`
// registration runs and the Payment Request form renders blank. The two also
// share `money`, `draw` and `draw_history`, which silently overrode each other
// (the later file winning) even when parsing succeeded.
//
// The IIFE below makes every name in this file private to it.
// `frappe.ui.form.on(...)` still registers normally -- it is a function call,
// not a declaration, so scope does not affect it.
//
// The body is deliberately left at its original indentation: re-indenting
// ~360 lines would bury a one-line hotfix in a whole-file diff.
(function () {
	'use strict';

const API = 'yob_storefront.desk.payment_request';

const STATUS_STYLE = {
	Paid: 'green',
	'Partially Paid': 'orange',
	Processing: 'blue',
	'Awaiting Payment': 'blue',
	Unpaid: 'gray',
	Expired: 'orange',
	Failed: 'red',
	Cancelled: 'red',
};

frappe.ui.form.on('Payment Request', {
	refresh(frm) {
		render_yob_payment(frm);
	},
});

function can_view() {
	return frappe.perm && frappe.perm.has_perm('YOB Payment Record', 0, 'read');
}

function render_yob_payment(frm) {
	const field = frm.get_field('custom_yob_payment_panel');

	if (!field || !field.$wrapper) {
		return;
	}

	if (frm.is_new()) {
		field.$wrapper.html(
			`<div class="text-muted">${__('Save the Payment Request to manage its YOB payment link.')}</div>`
		);
		return;
	}

	if (!can_view()) {
		field.$wrapper.html(
			`<div class="text-muted">${__('You do not have access to YOB collection records.')}</div>`
		);
		return;
	}

	field.$wrapper.html(`<div class="text-muted">${__('Loading…')}</div>`);

	frappe
		.call({ method: `${API}.get_payment_panel`, args: { payment_request: frm.doc.name } })
		.then((r) => {
			if (!r || !r.message) {
				field.$wrapper.empty();
				return;
			}
			draw(frm, field.$wrapper, r.message);
		})
		.catch(() => {
			field.$wrapper.html(
				`<div class="text-muted">${__('The YOB payment panel could not be loaded.')}</div>`
			);
		});
}

function money(value, currency) {
	return format_currency(value || 0, currency);
}

function draw(frm, $wrapper, panel) {
	const colour = STATUS_STYLE[panel.collection_status] || 'gray';

	const rows = [
		[__('Reference'), reference_link(panel)],
		[__('Customer'), frappe.utils.escape_html(panel.customer_name || '—')],
		[__('Requested Amount'), money(panel.requested_amount, panel.currency)],
		[__('Collected'), money(panel.collected_amount, panel.currency)],
		[__('Remaining'), money(panel.remaining_amount, panel.currency)],
		[
			__('Document Status'),
			`${frappe.utils.escape_html(panel.document_status)} <span class="text-muted">(${__(
				'Frappe docstatus'
			)})</span>`,
		],
	];

	// Phase 37A requirement 9. The alert is computed SERVER-SIDE and sent in
	// the panel, so the form and the list formatter cannot disagree about
	// whether an obligation is overdue. A null alert means no due date, or
	// nothing left to chase -- the row is simply omitted rather than showing
	// a reassuring "not overdue" for an obligation that has no due date at all.
	if (panel.payment_due_date) {
		rows.push([
			__('Payment Due Date'),
			due_alert_html(panel),
		]);
	}

	if (panel.reference_accounting_outstanding !== null && panel.reference_accounting_outstanding !== undefined) {
		rows.push([
			__('Invoice accounting outstanding'),
			`${money(panel.reference_accounting_outstanding, panel.currency)} <span class="text-muted">(${__(
				'ERPNext accounting, separate from YOB collection'
			)})</span>`,
		]);
	}

	const $panel = $(`
		<div class="yob-payment-panel">
			<div style="margin-bottom:10px">
				<span class="indicator-pill ${colour}">${frappe.utils.escape_html(
					__(panel.collection_status)
				)}</span>
				<span class="text-muted" style="margin-left:8px">${__('YOB collection status')}</span>
			</div>
			<table class="table table-bordered" style="margin-bottom:12px">
				<tbody>
					${rows
						.map(
							([label, value]) =>
								`<tr><td style="width:240px" class="text-muted">${label}</td><td>${value}</td></tr>`
						)
						.join('')}
				</tbody>
			</table>
			<div class="yob-link-area" style="margin-bottom:12px"></div>
			<div class="yob-history-area"></div>
			<div class="text-muted" style="margin-top:10px">${frappe.utils.escape_html(
				panel.accounting_note
			)}</div>
			<div class="text-muted" style="margin-top:2px">${__(
				'YOB collection tracking is separate from accounting posting.'
			)}</div>
		</div>
	`);

	$wrapper.empty().append($panel);

	draw_link($panel.find('.yob-link-area'), frm, panel);
	draw_history($panel.find('.yob-history-area'), frm, panel);
	draw_actions(frm, panel);
}

// Colours mirror `payment_request_list.js`; both render the SERVER's state
// name, so neither invents a band of its own.
const DUE_ALERT_COLOUR = {
	not_due: '#198754',
	due_today: '#fd7e14',
	overdue_recent: '#e35d6a',
	overdue_medium: '#dc3545',
	overdue_severe: '#842029',
};

function due_alert_html(panel) {
	const shown = frappe.utils.escape_html(
		frappe.datetime.str_to_user(panel.payment_due_date)
	);

	if (!panel.due_alert) return shown;

	const colour = DUE_ALERT_COLOUR[panel.due_alert.state] || 'inherit';

	return `${shown} <span style="color:${colour};font-weight:600;margin-left:6px">${frappe.utils.escape_html(
		panel.due_alert.label
	)}</span>`;
}

function reference_link(panel) {
	if (!panel.reference_doctype || !panel.reference_name) {
		return '—';
	}

	const route = `/app/${frappe.router.slug(panel.reference_doctype)}/${encodeURIComponent(
		panel.reference_name
	)}`;

	return `<a href="${route}">${frappe.utils.escape_html(
		`${__(panel.reference_doctype)} ${panel.reference_name}`
	)}</a>`;
}

function draw_link($area, frm, panel) {
	if (panel.payment_link) {
		const $row = $(`
			<div>
				<div class="text-muted" style="margin-bottom:4px">${__('Public Payment Link')}</div>
				<code style="word-break:break-all">${frappe.utils.escape_html(panel.payment_link)}</code>
				<div style="margin-top:8px">
					<button class="btn btn-xs btn-default yob-copy">${__('Copy Link')}</button>
					<button class="btn btn-xs btn-default yob-open">${__('Open Payment Page')}</button>
				</div>
			</div>
		`);

		$row.find('.yob-copy').on('click', () => {
			frappe.utils.copy_to_clipboard(panel.payment_link);
		});

		$row.find('.yob-open').on('click', () => {
			window.open(panel.payment_link, '_blank', 'noopener');
		});

		$area.append($row);
		return;
	}

	if (!panel.public_base_url_configured) {
		$area.append(
			`<div class="text-muted">${__(
				'Set Public Base URL in YOB Store Settings before generating customer payment links.'
			)}</div>`
		);
		return;
	}

	if (panel.link_expired) {
		$area.append(
			`<div class="text-muted">${__('The previous payment link expired. Generate a new one to send the customer.')}</div>`
		);
	}

	if (panel.can_generate_link) {
		$area.append(`<div class="text-muted">${__('No public payment link has been generated yet.')}</div>`);
		return;
	}

	if (panel.generate_refusal) {
		$area.append(`<div class="text-muted">${frappe.utils.escape_html(panel.generate_refusal)}</div>`);
	}
}

function draw_history($area, frm, panel) {
	if (!panel.history || !panel.history.length) {
		$area.append(`<div class="text-muted">${__('No collections recorded yet.')}</div>`);
		return;
	}

	const header = [__('Date'), __('Amount'), __('Source'), __('Method'), __('Reference'), __('Status'), ''];

	const body = panel.history
		.map((row) => {
			const reversed = row.status === 'Reversed';
			const cells = [
				frappe.datetime.str_to_user(row.paid_on) || '—',
				money(row.amount, row.currency),
				frappe.utils.escape_html(row.source || '—'),
				frappe.utils.escape_html(row.method || '—'),
				frappe.utils.escape_html(row.reference || '—'),
				reversed
					? `<span class="indicator-pill red">${__('Reversed')}</span>`
					: `<span class="indicator-pill green">${__('Recorded')}</span>`,
				row.record && !reversed && panel.permissions.reverse
					? `<button class="btn btn-xs btn-default yob-reverse" data-record="${frappe.utils.escape_html(
							row.record
					  )}">${__('Reverse')}</button>`
					: '',
			];

			const style = reversed ? ' style="opacity:.6;text-decoration:line-through"' : '';

			return `<tr${style}>${cells.map((c) => `<td>${c}</td>`).join('')}</tr>`;
		})
		.join('');

	const $table = $(`
		<div>
			<div class="text-muted" style="margin-bottom:4px">${__('Collection History')}</div>
			<table class="table table-bordered">
				<thead><tr>${header.map((h) => `<th>${h}</th>`).join('')}</tr></thead>
				<tbody>${body}</tbody>
			</table>
		</div>
	`);

	$table.find('.yob-reverse').on('click', function () {
		reverse_dialog(frm, $(this).attr('data-record'));
	});

	$area.append($table);
}

function draw_actions(frm, panel) {
	if (panel.can_generate_link && panel.permissions.generate) {
		frm.add_custom_button(
			__('Generate YOB Payment Link'),
			() => {
				frappe
					.call({ method: `${API}.generate_payment_link`, args: { payment_request: frm.doc.name } })
					.then((r) => {
						if (r && r.message) {
							frappe.show_alert({ message: __('Payment link ready'), indicator: 'green' });
							frm.refresh();
						}
					});
			},
			__('YOB Payment')
		);
	}

	if (panel.can_collect && panel.permissions.collect) {
		frm.add_custom_button(__('Record Manual Payment'), () => manual_dialog(frm, panel), __('YOB Payment'));
	}
}

function manual_dialog(frm, panel) {
	frappe.call({ method: `${API}.get_manual_payment_methods` }).then((r) => {
		const methods = (r && r.message) || [];

		const dialog = new frappe.ui.Dialog({
			title: __('Record Manual Payment'),
			fields: [
				{
					fieldname: 'amount',
					label: __('Amount'),
					fieldtype: 'Currency',
					reqd: 1,
					default: panel.remaining_amount,
					description: __('At most {0} is still collectible.', [
						money(panel.remaining_amount, panel.currency),
					]),
				},
				{
					fieldname: 'paid_on',
					label: __('Payment Date/Time'),
					fieldtype: 'Datetime',
					reqd: 1,
					default: frappe.datetime.now_datetime(),
				},
				{
					fieldname: 'method',
					label: __('Method'),
					fieldtype: 'Select',
					options: [''].concat(methods).join('\n'),
				},
				{
					fieldname: 'reference',
					label: __('Reference / UTR / Cheque No.'),
					fieldtype: 'Data',
				},
				{ fieldname: 'notes', label: __('Notes'), fieldtype: 'Small Text' },
			],
			primary_action_label: __('Record Payment'),
			primary_action(values) {
				frappe
					.call({
						method: `${API}.record_manual_payment`,
						args: {
							payment_request: frm.doc.name,
							amount: values.amount,
							paid_on: values.paid_on,
							method: values.method,
							reference: values.reference,
							notes: values.notes,
						},
					})
					.then((r) => {
						if (r && r.message) {
							dialog.hide();
							frappe.show_alert({ message: __('Payment recorded'), indicator: 'green' });
							frm.refresh();
						}
					});
			},
		});

		dialog.show();
	});
}

function reverse_dialog(frm, record) {
	const dialog = new frappe.ui.Dialog({
		title: __('Reverse Payment Record'),
		fields: [
			{
				fieldname: 'reason',
				label: __('Reason'),
				fieldtype: 'Small Text',
				reqd: 1,
				description: __('The record is kept for audit and stops counting towards the collected amount.'),
			},
		],
		primary_action_label: __('Reverse'),
		primary_action(values) {
			frappe
				.call({ method: `${API}.reverse_payment`, args: { record, reason: values.reason } })
				.then((r) => {
					if (r && r.message) {
						dialog.hide();
						frappe.show_alert({ message: __('Payment record reversed'), indicator: 'orange' });
						frm.refresh();
					}
				});
		},
	});

	dialog.show();
}
})();
