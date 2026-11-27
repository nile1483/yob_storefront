// Copyright (c) 2026, YOB and Shayona
//
// Sales Order / Sales Invoice -> their Payment Requests (Phase 34K).
//
// WHY ONLY A BUTTON
// -----------------
// ERPNext ALREADY links Payment Request from both documents in its own
// dashboards, keyed on `reference_name`
// (`sales_order_dashboard.py`, `sales_invoice_dashboard.py`). Reverse
// visibility therefore exists natively, and `override_doctype_dashboards` would
// REPLACE ERPNext's whole connections panel to add nothing it does not already
// have -- the same reason the Customer target-management entry point is a
// toolbar button rather than a dashboard override.
//
// What this adds is one click to the FILTERED list, because a reference can
// carry several Payment Requests and the right public link lives on the right
// one. No public link is ever shown here: showing "the" link on a document with
// three requests is how the wrong link gets sent to a customer.

frappe.ui.form.on('Sales Order', {
	refresh(frm) {
		add_yob_payment_requests_button(frm);
	},
});

frappe.ui.form.on('Sales Invoice', {
	refresh(frm) {
		add_yob_payment_requests_button(frm);
	},
});

function add_yob_payment_requests_button(frm) {
	if (frm.is_new() || !frappe.perm || !frappe.perm.has_perm('Payment Request', 0, 'read')) {
		return;
	}

	frm.add_custom_button(
		__('Payment Requests'),
		() => {
			frappe.set_route('List', 'Payment Request', {
				reference_doctype: frm.doc.doctype,
				reference_name: frm.doc.name,
			});
		},
		__('YOB Payment')
	);
}
