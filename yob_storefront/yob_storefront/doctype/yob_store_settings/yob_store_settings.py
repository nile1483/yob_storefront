# Copyright (c) 2026, shayona and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from yob_storefront.utils.public_url import (
    is_insecure_public_host,
    normalize_public_base_url,
)


class YOBStoreSettings(Document):
    def validate(self):
        self.validate_public_base_url()

    def validate_public_base_url(self):
        """Canonicalise the public origin, or refuse it.

        Validation lives in `utils.public_url` so the stored value and a
        site-config override are held to exactly the same rule.
        """

        canonical = normalize_public_base_url(self.public_base_url)

        if canonical != (self.public_base_url or "").strip():
            self.public_base_url = canonical

        if is_insecure_public_host(canonical):
            frappe.msgprint(
                _("Public Base URL {0} is not HTTPS. Customer payment links will "
                  "be sent over plain http.").format(canonical),
                title=_("Insecure Payment Links"),
                indicator="orange",
            )
