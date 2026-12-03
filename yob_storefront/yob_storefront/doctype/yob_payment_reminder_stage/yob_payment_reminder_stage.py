# Copyright (c) 2026, YOB and Shayona
"""One period of a reminder policy. Validated by its parent, not alone.

A stage in isolation cannot be checked for the thing that actually matters --
whether it overlaps another period -- so the rules live in
`YOBPaymentReminderPolicy.validate`. This controller exists so the child table
has one, as every Frappe child DocType does.
"""

from frappe.model.document import Document


class YOBPaymentReminderStage(Document):
    pass
