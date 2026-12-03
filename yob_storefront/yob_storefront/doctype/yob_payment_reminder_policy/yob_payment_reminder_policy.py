# Copyright (c) 2026, YOB and Shayona
"""A reusable reminder cadence, expressed on one signed day axis.

THE AXIS
--------
Every period is measured in days from the obligation's due/renewal/expiry date:

    -30 .. -16    thirty to sixteen days BEFORE
      0           the due date itself
      1 .. 10     one to ten days AFTER

One signed scale rather than separate "before" and "after" tables, because the
question asked at send time is a single one -- "how far is today from the due
date, and what is the interval there?" -- and two tables would make the boundary
at the due date a special case in both the validation and the lookup.

A date outside every period produces no reminder. That is how a policy stops:
by running out of schedule, not by a flag.
"""

import frappe
from frappe import _
from frappe.model.document import Document


class YOBPaymentReminderPolicy(Document):
    def validate(self):
        self.validate_schedule()
        self.validate_stopping()

    # ----------------------------------------------------------- schedule

    def validate_schedule(self):
        """Every period well-formed, and no two periods covering one day.

        Overlap is refused rather than resolved by precedence. A policy whose
        rows disagree about a day has no single correct answer, and silently
        preferring the first row would make the cadence depend on the order
        somebody happened to type the rows in.
        """

        if not self.schedule:
            frappe.throw(_("A reminder policy needs at least one schedule row."),
                         frappe.ValidationError)

        rows = []

        for row in self.schedule:
            frm, to = int(row.from_offset or 0), int(row.to_offset or 0)

            if to < frm:
                frappe.throw(
                    _("Row {0}: To ({1}) is before From ({2}). A period runs "
                      "from the earlier day to the later one, on a scale where "
                      "negative is before the due date.").format(row.idx, to, frm),
                    frappe.ValidationError)

            if int(row.interval_days or 0) < 1:
                frappe.throw(
                    _("Row {0}: Every (days) must be 1 or more. 1 means daily.")
                    .format(row.idx),
                    frappe.ValidationError)

            # An interval wider than its own period is NOT an error: a 7-day
            # interval inside a 4-day window simply fires once, on entry. The
            # scheduler handles that naturally, so nothing is refused here.
            rows.append((frm, to, row))

        rows.sort(key=lambda r: r[0])

        for (a_from, a_to, a), (b_from, b_to, b) in zip(rows, rows[1:]):
            if b_from <= a_to:
                frappe.throw(
                    _("Rows {0} and {1} overlap: {2}..{3} and {4}..{5} both "
                      "cover day {6}. Periods must not overlap.").format(
                        a.idx, b.idx, a_from, a_to, b_from, b_to, b_from),
                    frappe.ValidationError)

    # ---------------------------------------------------------- stopping

    def validate_stopping(self):
        if int(self.stop_after_days or 0) < 0:
            frappe.throw(_("Stop After (days past due) cannot be negative."),
                         frappe.ValidationError)

        if int(self.max_reminders or 0) < 0:
            frappe.throw(_("Maximum Reminders cannot be negative."),
                         frappe.ValidationError)

    # ------------------------------------------------------------ lookup

    def stage_for(self, offset: int):
        """The schedule row covering this day offset, or None.

        None is a complete answer: it means this policy has nothing to say
        about that day, so no reminder is due.
        """

        for row in self.schedule:
            if int(row.from_offset) <= offset <= int(row.to_offset):
                return row

        return None

    def bounds(self):
        """The first and last day the schedule covers, or (None, None)."""

        if not self.schedule:
            return None, None

        return (min(int(r.from_offset) for r in self.schedule),
                max(int(r.to_offset) for r in self.schedule))
