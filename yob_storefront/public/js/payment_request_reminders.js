// Copyright (c) 2026, YOB and Shayona
//
// Payment Request > Payment Reminders (Phase 36B).
//
// Renders the reminder summary and dispatch history into the
// `custom_reminder_panel` HTML field, and adds the Preview Message and Send
// Reminder Now actions.
//
// It stores nothing. Every value shown is computed server-side by
// `desk.payment_reminder`, and every rule -- eligibility, template fallback,
// link handling -- lives in `services.reminder_service`, so this file cannot
// drift away from what the scheduler would actually do.
//
// Deliberately NOT a Client Script fixture: a script is mutable site data that
// can be edited or deleted in production and cannot be reviewed in a pull
// request. This file migrates with the app.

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

const API = 'yob_storefront.desk.payment_reminder';

frappe.ui.form.on('Payment Request', {
	refresh(frm) {
		render_reminders(frm);
	},
});

function render_reminders(frm) {
	const field = frm.get_field('custom_reminder_panel');

	if (!field || !field.$wrapper || frm.is_new()) {
		return;
	}

	frappe.call({
		method: `${API}.get_reminder_panel`,
		args: { payment_request: frm.doc.name },
	}).then((r) => {
		if (!r || !r.message) {
			return;
		}

		draw(frm, field.$wrapper, r.message);
		actions(frm, r.message);
	}).catch(() => {
		// A panel that cannot load must not break the rest of the form.
		field.$wrapper.html(
			`<div class="text-muted">${__('Reminder details are unavailable.')}</div>`);
	});
}

function esc(value) {
	return frappe.utils.escape_html(value == null ? '' : String(value));
}

function money(value, currency) {
	return format_currency(flt(value), currency);
}

const PILL = {
	Active: 'green', Paused: 'orange', Stopped: 'red',
	Completed: 'blue', Inactive: 'gray',
};

const STATUS_PILL = {
	Sent: 'green', Queued: 'blue', Failed: 'red', Skipped: 'gray',
};

function draw(frm, $wrapper, panel) {
	const rows = [];

	rows.push(row(__('Reminder Status'),
		`<span class="indicator-pill ${PILL[panel.reminder_status] || 'gray'}">${esc(panel.reminder_status)}</span>`));

	if (panel.policy) {
		rows.push(row(__('Policy'), link('YOB Payment Reminder Policy', panel.policy)));
	}

	if (panel.due_date) {
		const when = panel.days_overdue
			? __('{0} days overdue', [panel.days_overdue])
			: __('{0} days remaining', [panel.days_remaining]);
		rows.push(row(__('Due / Expiry'), `${esc(frappe.datetime.str_to_user(panel.due_date))} &middot; <span class="text-muted">${esc(when)}</span>`));
	}

	if (panel.stage_label) {
		rows.push(row(__('Current Stage'),
			`${esc(panel.stage_label)} &middot; <span class="text-muted">${__('every {0} day(s)', [panel.stage_interval])}</span>`));
	}

	rows.push(row(__('Next Reminder'), panel.next_reminder
		? esc(frappe.datetime.str_to_user(panel.next_reminder))
		: `<span class="text-muted">${__('None scheduled')}</span>`));

	rows.push(row(__('Last Reminder'), panel.last_reminder
		? `${esc(frappe.datetime.str_to_user(panel.last_reminder))} &middot; <span class="text-muted">${__('{0} sent', [panel.reminder_count])}</span>`
		: `<span class="text-muted">${__('Never')}</span>`));

	rows.push(row(__('Recipients'), addresses(panel.recipients, panel.recipient,
		__('No email address resolved'))));

	rows.push(row(__('Remaining'),
		`${esc(money(panel.remaining_amount, panel.currency))} &middot; <span class="text-muted">${__('payable now')} ${esc(money(panel.payable_now, panel.currency))}</span>`));

	let notices = '';

	if (!panel.dispatch_enabled) {
		notices += notice('orange', __(
			'Automatic reminder dispatch is switched off for this site. Enable it in YOB Store Settings; nothing is sent until then.'));
	} else {
		notices += `<div class="text-muted small" style="margin-top:6px">${__('Daily dispatch at {0}:00 site time.', [panel.dispatch_hour])}</div>`;
	}

	if (panel.blocked_reason) {
		notices += notice('gray', `${__('Not sending right now')}: ${esc(panel.blocked_reason)}`);
	}

	$wrapper.html(`
		<div class="yob-reminder-panel">
			<table class="table table-bordered" style="margin-bottom:8px">${rows.join('')}</table>
			${notices}
			<div class="yob-reminder-history"></div>
		</div>
	`);

	draw_history($wrapper.find('.yob-reminder-history'), panel);
}

function row(label, value) {
	return `<tr><td style="width:190px;color:var(--text-muted)">${label}</td><td>${value}</td></tr>`;
}

function link(doctype, name) {
	return `<a href="/app/${frappe.router.slug(doctype)}/${encodeURIComponent(name)}">${esc(name)}</a>`;
}

function notice(colour, html) {
	return `<div class="indicator-pill ${colour}" style="display:block;margin-top:6px;white-space:normal">${html}</div>`;
}

function draw_history($area, panel) {
	if (!panel.history || !panel.history.length) {
		$area.html(`<div class="text-muted">${__('No reminders have been attempted yet.')}</div>`);
		return;
	}

	const body = panel.history.map((h) => `
		<tr>
			<td>${esc(frappe.datetime.str_to_user(h.attempted_on))}</td>
			<td><span class="indicator-pill ${STATUS_PILL[h.status] || 'gray'}">${esc(h.status)}</span></td>
			<td>${esc(h.trigger)}</td>
			<td>${esc(h.recipient || '')}</td>
			<td>${esc(h.subject || '')}</td>
			<td>${esc(h.template_source || '')}</td>
			<td>${h.failure_reason ? esc(h.failure_reason) : ''}</td>
			<td><button class="btn btn-xs btn-default yob-show-message" data-log="${esc(h.name)}">${__('View')}</button></td>
		</tr>
	`).join('');

	$area.html(`
		<div class="text-muted small" style="margin:10px 0 4px">${__('Reminder History')}</div>
		<table class="table table-bordered" style="font-size:12px">
			<thead><tr>
				<th>${__('Attempted')}</th><th>${__('Status')}</th><th>${__('Trigger')}</th>
				<th>${__('Recipient')}</th><th>${__('Subject')}</th>
				<th>${__('Template')}</th><th>${__('Reason')}</th><th></th>
			</tr></thead>
			<tbody>${body}</tbody>
		</table>
		<div class="text-muted small">${__('Queued means handed to the email queue. It is not a confirmation of delivery or reading.')}</div>
	`);

	$area.find('.yob-show-message').on('click', function () {
		show_message($(this).data('log'));
	});
}

// The exact snapshot of a past reminder. Rendered into a sandboxed iframe with
// scripts disabled: the stored HTML is operator-authored content, and a
// historical message must be shown faithfully without being allowed to run.
function show_message(log) {
	frappe.call({
		method: `${API}.get_logged_message`,
		args: { log },
	}).then((r) => {
		const m = r.message;

		const dialog = new frappe.ui.Dialog({
			title: __('Reminder sent {0}', [frappe.datetime.str_to_user(m.attempted_on)]),
			size: 'large',
			fields: [{ fieldname: 'view', fieldtype: 'HTML' }],
		});

		dialog.fields_dict.view.$wrapper.html(meta_then_iframe(m));
		fill_iframe(dialog.fields_dict.view.$wrapper, m.message);
		dialog.show();
	});
}

// Phase 38: a reminder now has a LIST of TO addresses. `fallback` keeps an
// older server answer (one `recipient` string) rendering correctly.
function addresses(list, fallback, empty_text) {
	const all = (list && list.length) ? list : (fallback ? [fallback] : []);

	if (!all.length) {
		return `<span class="text-muted">${esc(empty_text)}</span>`;
	}

	const shown = esc(all.join(', '));

	return all.length > 1
		? `${shown} <span class="text-muted">${__('({0} recipients)', [all.length])}</span>`
		: shown;
}

function meta_then_iframe(m) {
	return `
		<table class="table table-bordered" style="font-size:12px">
			${row(__('Status'), esc(m.status))}
			${row(__('To'), esc(m.recipient || ''))}
			${row(__('Subject'), esc(m.subject || ''))}
			${row(__('Template'), esc(m.template_source || ''))}
			${m.payment_link ? row(__('Payment Link'), esc(m.payment_link)) : ''}
			${m.failure_reason ? row(__('Reason'), esc(m.failure_reason)) : ''}
		</table>
		<iframe class="yob-message-frame" sandbox="" style="width:100%;height:420px;border:1px solid var(--border-color);background:#fff"></iframe>
	`;
}

function fill_iframe($wrapper, html) {
	const frame = $wrapper.find('.yob-message-frame').get(0);

	if (!frame) {
		return;
	}

	// `srcdoc` with an empty sandbox: the message renders exactly as stored,
	// with scripts, forms and same-origin access all disabled.
	frame.setAttribute('srcdoc', html || '');
}

function actions(frm, panel) {
	if (!panel.can_manage) {
		return;
	}

	const group = __('Payment Reminders');

	frm.add_custom_button(__('Generate Custom HTML Message'),
		() => generate_html(frm), group);

	frm.add_custom_button(__('Preview Message'), () => preview(frm), group);

	frm.add_custom_button(__('Send Reminder Now'), () => confirm_send(frm, panel), group);

	if (panel.enabled && panel.reminder_status !== 'Completed') {
		if (panel.reminder_status === 'Paused') {
			frm.add_custom_button(__('Resume Reminders'),
				() => set_state(frm, 'resume'), group);
		} else {
			frm.add_custom_button(__('Pause Reminders'),
				() => pause_dialog(frm), group);
		}

		frm.add_custom_button(__('Stop Reminders'), () => {
			frappe.confirm(
				__('Stop automatic reminders for this request? The obligation and its payment link are unaffected.'),
				() => set_state(frm, 'stop'));
		}, group);
	}
}

// Builds the branded HTML from the plain-text note. Confirms before replacing
// an existing message, and never touches the subject -- the server enforces
// both, this only asks the question in the right order.
function generate_html(frm, overwrite) {
	frappe.call({
		method: `${API}.generate_custom_html`,
		args: { payment_request: frm.doc.name, overwrite: overwrite ? 1 : 0 },
		freeze: true,
		freeze_message: __('Generating...'),
	}).then((r) => {
		const m = r.message || {};

		if (m.status === 'confirm_required') {
			frappe.confirm(esc(m.message), () => generate_html(frm, true));
			return;
		}

		frappe.show_alert({ message: esc(m.message), indicator: 'green' });
		frm.reload_doc();
	});
}

function preview(frm) {
	frappe.call({
		method: `${API}.preview_reminder`,
		args: { payment_request: frm.doc.name },
		freeze: true,
		freeze_message: __('Rendering preview...'),
	}).then((r) => {
		const p = r.message;

		const dialog = new frappe.ui.Dialog({
			title: __('Reminder Preview'),
			size: 'large',
			fields: [{ fieldname: 'view', fieldtype: 'HTML' }],
			primary_action_label: __('Send Now'),
			primary_action: () => {
				dialog.hide();
				confirm_send(frm, p);
			},
		});

		const warn = p.blocked_reason
			? notice('orange', `${__('This would NOT be sent automatically')}: ${esc(p.blocked_reason)}`)
			: '';

		const linkline = p.payment_url
			? esc(p.payment_url)
			: `<span class="text-muted">${esc(p.link_note)}</span>`;

		dialog.fields_dict.view.$wrapper.html(`
			<table class="table table-bordered" style="font-size:12px">
				${row(__('To'), addresses(p.recipients, p.recipient, __('No recipient resolved')))}
				${p.cc && p.cc.length ? row(__('CC'), esc(p.cc.join(', '))) : ''}
				${p.bcc && p.bcc.length ? row(__('BCC'), `${esc(p.bcc.join(', '))} <span class="text-muted">${__('(hidden from the recipient)')}</span>`) : ''}
				${p.attachment_warning
					? notice('orange', esc(p.attachment_warning))
					: ''}
				${row(__('Attachment'), p.attachment
					? `${esc(p.attachment.doctype)} ${esc(p.attachment.name)}${p.attachment.print_format ? ` &middot; ${esc(p.attachment.print_format)}` : ` &middot; <span class="text-muted">${__('default print format')}</span>`}`
					: `<span class="text-muted">${esc(p.attachment_note || __('None'))}</span>`)}
				${row(__('Subject'), esc(p.subject))}
				${row(__('Template'), esc(p.template_source))}
				${row(__('Payment Link'), linkline)}
				${row(__('Payable Now'), esc(money(p.payable_now, p.currency)))}
				${row(__('Collection Status'), esc(p.collection_status))}
			</table>
			${warn}
			<iframe class="yob-message-frame" sandbox="" style="width:100%;height:420px;border:1px solid var(--border-color);background:#fff"></iframe>
			<div class="text-muted small" style="margin-top:6px">${__('Previewing sends nothing and does not change the reminder schedule or the payment link.')}</div>
		`);

		fill_iframe(dialog.fields_dict.view.$wrapper, p.message);
		dialog.show();
	});
}

// Confirmation plus a disabled primary action, so a double-click cannot send
// twice from the browser. The server enforces the same thing independently
// with a cooldown, which is the check that actually counts.
function confirm_send(frm, panel) {
	const dialog = new frappe.ui.Dialog({
		title: __('Send Reminder Now'),
		fields: [{
			fieldname: 'info', fieldtype: 'HTML',
			options: `<p>${__('Send a payment reminder to {0} now?',
				[`<b>${addresses(panel.recipients, panel.recipient,
					__('the resolved recipient'))}</b>`])}</p>
				<p class="text-muted small">${__('It is recorded in the reminder history and counts as the latest reminder for this obligation, which defers the next automatic one by one interval.')}</p>`,
		}],
		primary_action_label: __('Send'),
		primary_action: () => {
			dialog.get_primary_btn().prop('disabled', true);

			frappe.call({
				method: `${API}.send_reminder_now`,
				args: { payment_request: frm.doc.name },
				freeze: true,
				freeze_message: __('Sending...'),
			}).then((r) => {
				dialog.hide();
				const m = r.message || {};

				if (m.status === 'Queued') {
					frappe.show_alert({
						message: __('Reminder queued to {0}', [m.recipient]),
						indicator: 'green',
					});
				} else {
					frappe.msgprint({
						title: __('Not sent'),
						indicator: 'orange',
						message: `${esc(m.status)}: ${esc(m.reason || '')}`,
					});
				}

				frm.reload_doc();
			}).catch(() => {
				dialog.get_primary_btn().prop('disabled', false);
			});
		},
	});

	dialog.show();
}

function pause_dialog(frm) {
	frappe.prompt({
		fieldname: 'pause_until',
		fieldtype: 'Date',
		label: __('Pause Until'),
		reqd: 1,
		description: __('No reminders on or before this date. Resuming never releases the reminders missed while paused.'),
	}, (values) => {
		set_state(frm, 'pause', values.pause_until);
	}, __('Pause Reminders'), __('Pause'));
}

function set_state(frm, action, pause_until) {
	frappe.call({
		method: `${API}.set_reminder_state`,
		args: { payment_request: frm.doc.name, action, pause_until },
		freeze: true,
	}).then(() => frm.reload_doc());
}
})();
