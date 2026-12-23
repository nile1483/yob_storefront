// Copyright (c) 2026, YOB and Shayona
//
// Customer > Settings > Payment Reminder Settings > Update Existing Payment
// Requests (Phase 38.1).
//
// Phase 38 seeds the three recipient lists onto a NEW Payment Request and then
// never reads the Customer again -- which is what makes a recipient staff
// removed stay removed. The cost is that configuring a customer does nothing
// for obligations already issued to them. This button closes that gap as an
// explicit action, and deliberately not as a hook.
//
// WHAT THIS FILE DOES NOT DO: it decides nothing. The eligible count, the
// lists shown in the confirmation and the merge itself all come from the
// server, and pressing Update re-plans there rather than sending anything back
// from this dialog -- a number in a browser is information, never authority.
//
// Wrapped in an IIFE because Frappe concatenates every `doctype_js` file for
// one DocType into ONE script: this app already has two other files on
// Customer, and a bare `const` here would collide with theirs.
(() => {

function esc(value) {
	return frappe.utils.escape_html(String(value == null ? '' : value));
}

// A list of addresses, or an explicit statement that there are none. Never an
// empty cell: "nothing configured" is the thing an operator most needs to see
// before pressing a button that would then do nothing.
function list_row(label, addresses) {
	const body = (addresses && addresses.length)
		? esc(addresses.join(', '))
		: `<span class="text-muted">${__('None configured')}</span>`;

	return `<tr>
		<td style="width:38%"><b>${esc(label)}</b></td>
		<td>${body}</td>
	</tr>`;
}

function confirmation_html(plan) {
	return `
		<p>${__('This will add the recipients below to {0} open Payment Request(s) for this customer.',
			[`<b>${esc(plan.to_update)}</b>`])}</p>
		<table class="table table-bordered" style="font-size:12px">
			${list_row(__('Additional Reminder Recipients (TO)'), plan.recipients)}
			${list_row(__('Reminder CC'), plan.cc)}
			${list_row(__('Reminder BCC'), plan.bcc)}
			<tr>
				<td><b>${__('Eligible requests')}</b></td>
				<td>${esc(plan.eligible)} <span class="text-muted">${
					__('unpaid or partially paid; paid and cancelled are excluded')
				}</span></td>
			</tr>
			<tr>
				<td><b>${__('Already up to date')}</b></td>
				<td>${esc(plan.unchanged)}</td>
			</tr>
		</table>
		<p class="text-muted small">${
			__('Existing recipients on each Payment Request are PRESERVED -- these addresses are added to them. Nothing is removed, duplicates are ignored, and no email is sent.')
		}</p>`;
}

function report(result) {
	const lines = [
		__('{0} Payment Request(s) updated.', [result.updated]),
		__('{0} already up to date.', [result.skipped]),
	];

	if (result.failed) {
		// Named, never folded into the skipped count: an operator reading
		// "12 updated, 3 skipped" must not be looking at three that refused.
		lines.push(`<b class="text-danger">${
			__('{0} failed and were NOT updated:', [result.failed])
		}</b>`);

		result.failures.forEach((failure) => {
			lines.push(`&nbsp;&nbsp;${esc(failure.payment_request)} &mdash; ${esc(failure.reason)}`);
		});
	}

	frappe.msgprint({
		title: result.failed ? __('Completed with failures') : __('Recipients updated'),
		indicator: result.failed ? 'orange' : 'green',
		message: lines.join('<br>'),
	});
}

function apply(frm) {
	frappe.call({
		method: 'yob_storefront.desk.payment_reminder.apply_recipient_update',
		args: { customer: frm.doc.name },
		freeze: true,
		freeze_message: __('Updating Payment Requests...'),
		callback(response) {
			if (!response || !response.message) {
				return;
			}

			report(response.message);
		},
	});
}

function start(frm) {
	// The button acts on SAVED configuration: the server reads the three lists
	// from the database, so an unsaved edit would be invisible to it and the
	// operator would see an action that ignored what is on their screen.
	if (frm.is_new() || frm.is_dirty()) {
		frappe.msgprint({
			title: __('Save first'),
			indicator: 'orange',
			message: __('Save the Customer before updating its Payment Requests. This action uses the saved Payment Reminder Settings.'),
		});
		return;
	}

	frappe.call({
		method: 'yob_storefront.desk.payment_reminder.preview_recipient_update',
		args: { customer: frm.doc.name },
		freeze: true,
		callback(response) {
			const plan = response && response.message;

			if (!plan) {
				return;
			}

			if (!plan.configured) {
				frappe.msgprint({
					title: __('Nothing to apply'),
					indicator: 'orange',
					message: __('This customer has no Additional Reminder Recipients, Reminder CC or Reminder BCC configured. Fill one of them in and save first.'),
				});
				return;
			}

			if (!plan.to_update) {
				frappe.msgprint({
					title: __('Nothing to apply'),
					indicator: 'green',
					message: __('All {0} eligible Payment Request(s) already carry these recipients.',
						[plan.eligible]),
				});
				return;
			}

			const dialog = new frappe.ui.Dialog({
				title: __('Update Existing Payment Requests'),
				fields: [{ fieldname: 'info', fieldtype: 'HTML', options: confirmation_html(plan) }],
				primary_action_label: __('Update'),
				primary_action() {
					dialog.hide();
					apply(frm);
				},
			});

			dialog.show();
		},
	});
}

frappe.ui.form.on('Customer', {
	custom_yob_update_reminder_recipients(frm) {
		start(frm);
	},
});

})();
