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
        self.validate_store_logo()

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

    def validate_store_logo(self):
        """The storefront logo is published to unauthenticated visitors.

        `Attach Image` is happy to hold a PRIVATE File, and a private file URL
        looks identical in Desk -- but Frappe serves `/private/files/...` only to
        a session that may read the owning document. Published to Guest it is a
        broken image at best, and an invitation to probe private storage at
        worst. The storefront logo is branding on a public page, so a private
        attachment is refused at save rather than discovered in the browser.

        Only a file this site actually knows about is judged. An external URL,
        or a path with no `File` row behind it, is left alone: this check exists
        to catch the private-attachment mistake, not to become a URL policy.
        """

        logo = (self.store_logo or "").strip()

        if not logo:
            return

        is_private = frappe.db.get_value("File", {"file_url": logo}, "is_private")

        if is_private:
            frappe.throw(
                _("The Store Logo is a private file and cannot be shown to "
                  "storefront visitors. Upload it again with the Private option "
                  "switched off."),
                title=_("Private Store Logo"),
            )
