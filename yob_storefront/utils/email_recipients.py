# Copyright (c) 2026, YOB and Shayona
"""Parsing and validating operator-entered email address lists (Phase 37A).

One place, so the Store Settings validation and the reminder dispatch path can
never disagree about what a stored CC/BCC string means. Validation at save and
normalisation at send read the SAME function, so an address that was accepted
cannot later be silently dropped, and vice versa.
"""

import frappe
from frappe.utils import validate_email_address

#: Operators separate with commas, but semicolons and newlines arrive from
#: pasted address lists often enough to be worth accepting rather than
#: rejecting as invalid.
SEPARATORS = (";", "\n", "\r")


def split_email_list(value) -> list[str]:
    """Split a stored list into trimmed, de-duplicated addresses, in order.

    Case-insensitive de-duplication, because `A@x.com` and `a@x.com` are one
    mailbox and copying somebody twice is a visible mistake. The FIRST spelling
    is kept, so the operator's own capitalisation survives.
    """

    if not value:
        return []

    text = str(value)

    for separator in SEPARATORS:
        text = text.replace(separator, ",")

    seen = set()
    out = []

    for part in text.split(","):
        address = part.strip()

        if not address:
            continue

        key = address.lower()

        if key in seen:
            continue

        seen.add(key)
        out.append(address)

    return out


def normalize_email_list(value) -> tuple[list[str], list[str]]:
    """Return ``(valid_addresses, invalid_addresses)``.

    Uses Frappe's own `validate_email_address` rather than a local regex, so
    this agrees with whatever Frappe will accept when the mail is actually
    queued. Invalid entries are REPORTED, never quietly discarded: silently
    dropping a mistyped accounts address would mean nobody is copied and nobody
    knows.
    """

    valid = []
    invalid = []

    for address in split_email_list(value):
        try:
            parsed = validate_email_address(address, throw=True)
        except Exception:
            invalid.append(address)
            continue

        if parsed:
            valid.append(parsed)
        else:
            invalid.append(address)

    return valid, invalid


def valid_email_list(value) -> list[str]:
    """Just the usable addresses. For the send path, which must not throw.

    An address that somehow became invalid after it was saved is logged and
    skipped rather than allowed to fail the reminder: copying nobody is better
    than sending nothing, and the skip is visible in the Error Log.
    """

    valid, invalid = normalize_email_list(value)

    if invalid:
        frappe.log_error(
            f"Ignored invalid reminder recipients: {', '.join(invalid)}",
            "YOB Reminder Recipients")

    return valid
