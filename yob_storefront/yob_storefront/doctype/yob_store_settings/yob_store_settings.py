# Copyright (c) 2026, shayona and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from frappe.utils import cint

from yob_storefront.utils.email_recipients import normalize_email_list
from yob_storefront.utils.public_url import (
    is_insecure_public_host,
    normalize_public_base_url,
)

#: Default lifetime of a STAFF-generated payment link, in days (Phase 37A).
#: Was 30 and site-config only; 120 is the approved default and the field is now
#: the merchant-facing control.
DEFAULT_LINK_VALIDITY_DAYS = 120

#: Ten years. Far beyond any real collection cycle, so a value above it is a
#: typo rather than an intention.
MAX_LINK_VALIDITY_DAYS = 3650


class YOBStoreSettings(Document):
    def validate(self):
        self.validate_public_base_url()
        self.validate_store_logo()
        self.validate_store_favicon()
        self.validate_payment_link_validity()
        self.validate_reminder_recipients()
        self.validate_reminder_print_formats()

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

        self._refuse_private_file(self.store_logo, _("Store Logo"))

    def validate_store_favicon(self):
        """Same rule as the logo: a favicon is published to signed-out visitors.

        Phase 37A. Held to the branding rule that already exists rather than a
        second one, so the two cannot drift apart -- and `Attach` is used rather
        than `Attach Image` because a favicon is legitimately an `.ico`, which
        `Attach Image` refuses.
        """

        self._refuse_private_file(self.store_favicon, _("Store Favicon"))

    @staticmethod
    def _refuse_private_file(value, label):
        """Refuse a PRIVATE attachment on a field published to the public.

        `Attach` is happy to hold a private File, and a private URL looks
        identical in Desk -- but Frappe serves `/private/files/...` only to a
        session that may read the owning document. Published to Guest it is a
        broken image at best, and an invitation to probe private storage at
        worst.

        Only a file this site actually knows about is judged. An external URL,
        or a path with no `File` row behind it, is left alone: this check exists
        to catch the private-attachment mistake, not to become a URL policy.
        """

        value = (value or "").strip()

        if not value:
            return

        if frappe.db.get_value("File", {"file_url": value}, "is_private"):
            frappe.throw(
                _("The {0} is a private file and cannot be shown to storefront "
                  "visitors. Upload it again with the Private option switched "
                  "off.").format(label),
                title=_("Private {0}").format(label),
            )

    def validate_payment_link_validity(self):
        """A staff payment link's lifetime, in whole days (Phase 37A).

        Bounded rather than merely positive: 0 would mint links that are already
        dead, and a mistyped 36500 would hand out a credential valid for a
        century. Ten years is far beyond any real collection cycle and still
        catches the typo.
        """

        days = cint(self.payment_link_validity_days)

        if not days:
            # Blank means "use the default" rather than "zero days", and the
            # backfilled value is written to the field so the merchant-facing
            # control shows the number that is actually in force.
            #
            # It is seeded from `site_config.yob_public_link_ttl_days` when that
            # is set and sane, because that key was this setting's only control
            # before Phase 37A. Backfilling the constant instead would silently
            # change an existing deployment's link lifetime the first time
            # anybody saved Store Settings for an unrelated reason -- which is
            # exactly the upgrade surprise `public_link_ttl()` level 2 exists to
            # prevent. After this one save the field is authoritative and the
            # site config is no longer consulted, so the effective value is
            # visible and editable in Desk rather than hidden in a JSON file.
            self.payment_link_validity_days = self._inherited_link_validity()
            return

        if days < 1 or days > MAX_LINK_VALIDITY_DAYS:
            frappe.throw(
                _("Payment Link Validity must be between 1 and {0} days.").format(
                    MAX_LINK_VALIDITY_DAYS),
                title=_("Invalid Payment Link Validity"),
            )

    @staticmethod
    def _inherited_link_validity() -> int:
        """The legacy site-config lifetime, if it is set and in range."""

        configured = cint(frappe.conf.get("yob_public_link_ttl_days"))

        if 1 <= configured <= MAX_LINK_VALIDITY_DAYS:
            return configured

        return DEFAULT_LINK_VALIDITY_DAYS

    def validate_reminder_recipients(self):
        """Normalise and check the global reminder CC and BCC lists.

        Stored back in canonical form -- trimmed, de-duplicated, order
        preserved -- so what an operator sees is exactly what will be used, and
        so the reminder path never has to re-clean it.
        """

        for fieldname, label in (("reminder_cc", _("Reminder CC")),
                                 ("reminder_bcc", _("Reminder BCC"))):
            cleaned, invalid = normalize_email_list(self.get(fieldname))

            if invalid:
                frappe.throw(
                    _("{0} contains invalid email addresses: {1}").format(
                        label, ", ".join(invalid)),
                    title=_("Invalid Reminder Recipients"),
                )

            self.set(fieldname, ", ".join(cleaned))

    def validate_reminder_print_formats(self):
        """A print format must belong to the DocType it will be used to print."""

        for fieldname, doctype in (("sales_order_print_format", "Sales Order"),
                                   ("sales_invoice_print_format", "Sales Invoice")):
            name = self.get(fieldname)

            if not name:
                continue

            belongs_to = frappe.db.get_value("Print Format", name, "doc_type")

            if belongs_to != doctype:
                frappe.throw(
                    _("Print Format {0} belongs to {1}, not {2}.").format(
                        name, belongs_to or _("no DocType"), doctype),
                    title=_("Wrong Print Format"),
                )
