import frappe


STORE_SETTINGS_CACHE_KEY = "yob_store_settings"


def get_store_settings():
    """
    Get store settings with caching
    """
    
    doc = frappe.get_single("YOB Store Settings")
    settings = doc.as_dict()
    return settings
        
    settings = frappe.cache().get_value(STORE_SETTINGS_CACHE_KEY)

    if not settings:
        doc = frappe.get_single("YOB Store Settings")
        settings = doc.as_dict()
        frappe.cache().set_value(STORE_SETTINGS_CACHE_KEY, settings)

    return settings


#: Frappe's own rule for a stored attachment URL (`File.validate_file_url`):
#: anything it accepts starts with one of these two prefixes. A value that does
#: not is not an attachment this site manages.
PUBLIC_FILE_PREFIX = "/files/"
PRIVATE_FILE_PREFIX = "/private/files/"


def public_logo_url(stored):
    """The storefront logo, but ONLY when it is provably a public attachment.

    WHY THIS EXISTS BESIDE THE SAVE-TIME GUARD
    ------------------------------------------
    `YOBStoreSettings.validate_store_logo()` refuses a private file when the
    document is SAVED, which is the right place to tell an administrator they
    picked the wrong attachment. It cannot help with a value that never passed
    through `validate` at all -- a row written before that guard existed, a Data
    Import, a `db.set_value` call, or a restored backup. Publication is a second,
    independent boundary, and it is the one that faces the internet.

    The rule is allow-list, not deny-list: the value is published only when this
    function can POSITIVELY establish it is a public attachment of this site.
    Anything it cannot establish -- a private path, a private `File` row, an
    attachment with no `File` row at all, an absolute or external URL, a
    filesystem path, a non-string -- answers ``None``, which the storefront
    already renders as "no custom logo" and falls back to its own wordmark. A
    broken logo is a cosmetic problem; publishing the path of a private
    attachment to anonymous visitors is not.

    Returns the stored site-relative URL unchanged, or ``None``.
    """

    if not stored or not isinstance(stored, str):
        return None

    url = stored.strip()

    if not url:
        return None

    # A private attachment, by its own path. Checked before anything else so a
    # value that never had a `File` row still cannot be published.
    if url.startswith(PRIVATE_FILE_PREFIX):
        return None

    # Not an attachment URL this site issued: an absolute/external URL, a
    # filesystem path, a traversal attempt, or a bare name. Frappe itself only
    # ever stores the two prefixes above.
    if not url.startswith(PUBLIC_FILE_PREFIX):
        return None

    # One URL can legitimately carry SEVERAL `File` rows -- the same upload
    # attached to more than one document -- so every row is consulted and any
    # private one disqualifies the URL. Reading one row with `get_value` would
    # decide by whichever the database returned first.
    rows = frappe.get_all("File", filters={"file_url": url},
                          fields=["is_private"], limit_page_length=0)

    if not rows:
        # Unverified: nothing on this site vouches for it. It may well be a
        # harmless orphan, but "probably fine" is not the standard for a value
        # published to unauthenticated visitors.
        return None

    if any(row.get("is_private") for row in rows):
        return None

    return url
