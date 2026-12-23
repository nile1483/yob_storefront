# Copyright (c) 2026, YOB and Shayona
"""Automatic payment reminders (Phase 36B).

WHAT THIS MODULE IS
-------------------
The single place that decides whether a Payment Request should be reminded
about, what the message says, and when the next reminder is due. Every surface
-- the Desk buttons, the preview, the scheduler -- comes through here, so none
of them can drift to weaker rules.

WHAT IT IS NOT
--------------
It is not a subscription manager and it owns no money. It reads the
authoritative collection calculation (`collection_service`) and never writes to
it, never posts accounting, and never changes payment authorization. A reminder
is a message; the obligation it describes is unchanged by having been mentioned.

THE TWO AXES, KEPT SEPARATE
---------------------------
* COLLECTION state answers "how much is owed?" and belongs to
  `collection_service.derived_status()`.
* REMINDER state answers "are we still chasing this?" and is `Inactive`,
  `Active`, `Paused`, `Stopped` or `Completed`.

They are deliberately not the same field. Stopping reminders must leave the
obligation collectible and its payment link alive, and a fully collected
obligation must stop reminding without anybody having cancelled anything.

SCHEDULING SEMANTICS -- NO FLOOD, EVER
--------------------------------------
`next_due_date()` is computed FORWARD from the later of (last reminder, today),
never by replaying the schedule from the due date. So editing a policy, resuming
a paused reminder, or enabling reminders on a months-old obligation produces AT
MOST ONE reminder -- the next one -- instead of every reminder that would have
been sent had the policy existed all along. That property is the reason the
function takes a `base` date at all.
"""

import frappe
from frappe import _
from jinja2 import ChainableUndefined
from jinja2.sandbox import SandboxedEnvironment
from frappe.utils import (
    add_days,
    flt,
    fmt_money,
    get_datetime,
    getdate,
    now_datetime,
    today,
)

from yob_storefront.services import collection_service as cs
from yob_storefront.utils.email_recipients import (
    normalize_email_list,
    valid_email_list,
)

POLICY = "YOB Payment Reminder Policy"
LOG = "YOB Payment Reminder Log"

#: Reminder lifecycle. Deliberately distinct from collection status.
INACTIVE = "Inactive"
ACTIVE = "Active"
PAUSED = "Paused"
STOPPED = "Stopped"
COMPLETED = "Completed"

#: Payment Request fields this feature owns.
F_ENABLED = "custom_reminders_enabled"
F_POLICY = "custom_reminder_policy"
F_DUE = "custom_reminder_due_date"

#: Phase 37A requirement 9. The ordinary-receivable due date, used as the
#: reminder anchor only when no explicit reminder date is set.
F_PAYMENT_DUE = "custom_payment_due_date"
F_STOP_AFTER = "custom_reminder_stop_after"
F_PAUSE_UNTIL = "custom_reminder_pause_until"
F_STATUS = "custom_reminder_status"
F_CHANNEL = "custom_reminder_channel"
#: Phase 38 widened this from one address to a comma/newline list.
F_RECIPIENT = "custom_reminder_recipient"
F_CC = "custom_reminder_cc"
F_BCC = "custom_reminder_bcc"
F_TEMPLATE = "custom_reminder_email_template"
F_SUBJECT = "custom_reminder_subject"
F_MESSAGE = "custom_reminder_message"
#: Phase 37A. The personalised plain-text note staff type; the branded layout
#: is generated from it into `F_MESSAGE`.
F_PLAIN_MESSAGE = "custom_reminder_plain_message"
F_LAST_SENT = "custom_reminder_last_sent"
F_NEXT_ON = "custom_reminder_next_on"
F_COUNT = "custom_reminder_count"

#: Customer-level template override.
CUSTOMER_TEMPLATE = "custom_yob_reminder_email_template"

#: Phase 38. Customer-level recipient DEFAULTS, copied onto a new Payment
#: Request and never consulted again -- see `apply_default_recipients`.
CUSTOMER_RECIPIENTS = "custom_yob_reminder_recipients"
CUSTOMER_CC = "custom_yob_reminder_cc"
CUSTOMER_BCC = "custom_yob_reminder_bcc"

#: The three obligation fields and the Customer field each is seeded from.
RECIPIENT_FIELDS = (
    (F_RECIPIENT, CUSTOMER_RECIPIENTS),
    (F_CC, CUSTOMER_CC),
    (F_BCC, CUSTOMER_BCC),
)

#: Minimum gap between two MANUAL sends, so a double-click cannot send twice.
MANUAL_COOLDOWN_SECONDS = 60

#: The one placeholder a Default Custom Message Layout must contain. Documented
#: and fixed: the layout is merchant-authored, so the contract between it and
#: the generator has to be a single named token rather than a convention.
MESSAGE_PLACEHOLDER = "reminder_message"


def _pr(payment_request):
    if isinstance(payment_request, str):
        return frappe.get_doc("Payment Request", payment_request)

    return payment_request


def settings():
    return frappe.get_cached_doc("YOB Store Settings")


# =========================================================
# MASTER SWITCH
# =========================================================

#: Hour used when nothing has been configured. Not the field's `default`: an
#: unsaved Single has no `tabSingles` row at all, and `get_single_value` answers
#: `0` for an unset Int -- which is indistinguishable from a deliberate
#: midnight. Reading the cached document instead gives `None` when unset, so the
#: two cases stay apart.
DEFAULT_DISPATCH_HOUR = 9


def dispatch_enabled() -> bool:
    """Is automatic dispatch turned on for this SITE at all?

    Off by default, and installing or migrating never turns it on. Two
    independent switches have to be deliberately set before a single real
    customer email can leave: this one, site-wide, and
    `custom_reminders_enabled` on the individual obligation.

    The reason is blunt: a migration that started emailing a merchant's whole
    receivables ledger would be unrecoverable. Nothing about shipping code
    should be able to cause it.
    """

    return bool(settings().get("reminders_enabled"))


def dispatch_hour() -> int:
    """Site-local hour at which the daily sweep is allowed to send.

    An explicit 0 means midnight and is honoured; an UNSET field falls back to
    `DEFAULT_DISPATCH_HOUR`. Telling those apart is why this reads the document
    rather than `get_single_value` -- see the note on that constant.
    """

    hour = settings().get("reminder_dispatch_hour")

    if hour in (None, ""):
        return DEFAULT_DISPATCH_HOUR

    try:
        hour = int(hour)
    except (TypeError, ValueError):
        return DEFAULT_DISPATCH_HOUR

    return min(23, max(0, hour))


# =========================================================
# REMINDER STATE
# =========================================================

def reminder_state(pr) -> str:
    """The reminder lifecycle value, CALCULATED from configuration and money.

    Stored on the obligation as `custom_reminder_status` for filtering, by the
    same projection discipline Phase 36A established for collection status: the
    stored copy is for humans and list views, this function is the authority,
    and nothing decides whether to send by reading the stored value.
    """

    pr = _pr(pr)

    if not pr.get(F_ENABLED):
        return INACTIVE

    # Fully collected, or otherwise uncollectible, finishes the job. Checked
    # against the authoritative calculation, not the stored projection.
    if cs.derived_status(pr) in cs.UNCOLLECTIBLE_STATUSES:
        return COMPLETED

    stop_after = pr.get(F_STOP_AFTER)

    if stop_after and getdate(stop_after) < getdate(today()):
        return STOPPED

    policy = _policy(pr)

    if policy and not policy.enabled:
        return STOPPED

    if policy and int(policy.max_reminders or 0):
        if int(pr.get(F_COUNT) or 0) >= int(policy.max_reminders):
            return STOPPED

    pause_until = pr.get(F_PAUSE_UNTIL)

    if pause_until and getdate(pause_until) >= getdate(today()):
        return PAUSED

    return ACTIVE


def _policy(pr):
    name = pr.get(F_POLICY)

    if not name or not frappe.db.exists(POLICY, name):
        return None

    return frappe.get_cached_doc(POLICY, name)


def refresh_reminder_status(pr) -> str:
    """Bring the stored reminder status into step with the calculation.

    Written with `db.set_value(update_modified=False)` for the same reasons the
    collection projection is: no controller runs, no `modified` moves, and it
    joins the caller's transaction instead of committing on its behalf.
    """

    pr = _pr(pr)
    state = reminder_state(pr)

    if pr.get(F_STATUS) == state:
        return state

    frappe.db.set_value("Payment Request", pr.name, F_STATUS, state,
                        update_modified=False)
    pr.set(F_STATUS, state)
    frappe.clear_document_cache("Payment Request", pr.name)

    return state


# =========================================================
# SCHEDULING
# =========================================================

def schedule_anchor(pr):
    """The date the reminder schedule measures from, or None.

    PRECEDENCE, stated once so every caller agrees:

    1. `custom_reminder_due_date` -- the EXPLICIT reminder anchor. A renewal,
       an expiry, a contract date. If staff set it, it wins outright.
    2. `custom_payment_due_date` -- the ordinary receivable due date, used as
       the fallback so a plain invoice needs no second date typed by hand.

    Added in Phase 37A requirement 9. Before it, an obligation with a payment
    due date but no reminder date had no schedule at all, which meant staff had
    to type the same date twice to get reminders on a normal invoice.

    The fallback deliberately does NOT work the other way round: a renewal date
    must never be taken as the date money became overdue, because the two are
    different facts and only one of them is a receivable.
    """

    return pr.get(F_DUE) or pr.get(F_PAYMENT_DUE)


def day_offset(pr, on_date=None) -> int | None:
    """Days from the obligation's due date to `on_date`. Negative is before."""

    due = schedule_anchor(pr)

    if not due:
        return None

    return (getdate(on_date or today()) - getdate(due)).days


def stage_for(pr, on_date=None):
    """The policy schedule row covering `on_date`, or None."""

    policy = _policy(pr)
    offset = day_offset(pr, on_date)

    if not policy or offset is None:
        return None

    return policy.stage_for(offset)


def next_due_date(pr, base=None):
    """The next date a reminder should go out, or None if none ever should.

    FORWARD-ONLY, which is the whole design. `base` is the later of the last
    reminder and today, so the search starts from now rather than from the due
    date. A policy enabled late, edited, or resumed after a pause therefore
    yields the NEXT reminder and never a backlog.

    The walk is bounded by the schedule's own last day, so a policy that has run
    out of periods answers None -- which is how reminders stop.
    """

    pr = _pr(pr)
    policy = _policy(pr)
    due = schedule_anchor(pr)

    if not policy or not due:
        return None

    first_offset, last_offset = policy.bounds()

    if first_offset is None:
        return None

    stop_offset = last_offset

    if int(policy.stop_after_days or 0):
        stop_offset = min(stop_offset, int(policy.stop_after_days))

    due = getdate(due)
    last_sent = pr.get(F_LAST_SENT)

    # Where to start looking. Never earlier than today: the past is not resent.
    start = getdate(base or today())

    if last_sent:
        stage = stage_for(pr, getdate(last_sent))
        interval = int(stage.interval_days) if stage else 1
        earliest = add_days(getdate(last_sent), interval)
        start = max(start, getdate(earliest))

    # Never earlier than the schedule's own first day.
    start = max(start, add_days(due, first_offset))

    cursor = getdate(start)
    limit = add_days(due, stop_offset)

    while cursor <= getdate(limit):
        offset = (cursor - due).days

        if policy.stage_for(offset):
            stop_date = pr.get(F_STOP_AFTER)

            if stop_date and cursor > getdate(stop_date):
                return None

            pause_until = pr.get(F_PAUSE_UNTIL)

            if pause_until and cursor <= getdate(pause_until):
                cursor = add_days(getdate(pause_until), 1)
                continue

            return cursor

        cursor = add_days(cursor, 1)

    return None


def refresh_schedule(pr) -> None:
    """Recompute and store the next reminder date and the reminder status.

    Stored for list views and for the scheduler's own cheap SQL filter. The
    scheduler still re-derives everything before sending, so a stale value can
    only ever cause a candidate to be reconsidered, never a message to go out.
    """

    pr = _pr(pr)
    refresh_reminder_status(pr)

    nxt = next_due_date(pr) if pr.get(F_ENABLED) else None
    current = pr.get(F_NEXT_ON)

    if (getdate(current) if current else None) == (getdate(nxt) if nxt else None):
        return

    frappe.db.set_value("Payment Request", pr.name, F_NEXT_ON, nxt,
                        update_modified=False)
    pr.set(F_NEXT_ON, nxt)
    frappe.clear_document_cache("Payment Request", pr.name)


# =========================================================
# ELIGIBILITY
# =========================================================

class Skip(Exception):
    """Not an error: a reason this obligation must not be reminded about now."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def assert_sendable(pr, *, manual=False) -> dict:
    """Raise `Skip` unless a reminder may be sent for this obligation right now.

    Returns the collection summary, because deciding this requires computing it
    and the caller needs the same numbers for the message.

    AUTHORITATIVE THROUGHOUT. Every money question here goes to
    `collection_service`; neither the stored Desk projection of the collection
    status nor the stored reminder status is ever consulted. A reminder that
    went out because a cached value was stale would be a message to a real
    customer about money they had already paid.

    (The collection projection's field is not named here on purpose: a Phase
    36A guard scans the source for it, so that only its own maintenance code
    mentions it.)
    """

    pr = _pr(pr)

    if not pr.get(F_ENABLED):
        raise Skip(_("Automatic reminders are not enabled for this request."))

    if pr.docstatus == 2:
        raise Skip(_("The Payment Request is cancelled."))

    status = cs.derived_status(pr)

    if status == cs.PAID:
        raise Skip(_("The obligation is fully collected."))

    if status == cs.CANCELLED:
        raise Skip(_("The Payment Request or its reference document is cancelled."))

    summary = cs.collection_summary(pr)

    if flt(summary["remaining_amount"]) <= cs.TOLERANCE:
        raise Skip(_("Nothing remains to be collected."))

    # The ACCOUNTING ceiling, not just YOB's remainder: if the reference has
    # been settled elsewhere there is nothing to ask for, whatever YOB holds.
    if cs.payable_now(pr) <= cs.TOLERANCE:
        raise Skip(_("Nothing is currently collectible against this request."))

    state = reminder_state(pr)

    if state == PAUSED:
        raise Skip(_("Reminders are paused until {0}.").format(pr.get(F_PAUSE_UNTIL)))

    if state == STOPPED:
        raise Skip(_("Reminders are stopped for this request."))

    if state == COMPLETED:
        raise Skip(_("The obligation is complete."))

    if not schedule_anchor(pr):
        raise Skip(_("No Payment Due Date and no Due / Renewal / Expiry Date is "
                     "set, so no schedule applies."))

    if not _policy(pr):
        raise Skip(_("No usable reminder policy is selected."))

    # A live provider attempt needs the provider's opinion before we chase.
    if status == cs.PROCESSING:
        _assert_attempt_abandoned(pr)

    if manual:
        _assert_manual_cooldown(pr)

    return summary


def _assert_manual_cooldown(pr) -> None:
    """A double-clicked button must not send twice."""

    last = frappe.db.get_value(
        LOG, {"payment_request": pr.name, "trigger": "Manual",
              "status": ["in", ("Queued", "Sent")]},
        "attempted_on", order_by="attempted_on desc")

    if not last:
        return

    elapsed = (now_datetime() - get_datetime(last)).total_seconds()

    if elapsed < MANUAL_COOLDOWN_SECONDS:
        raise Skip(
            _("A reminder was sent manually {0} seconds ago. Wait {1} seconds "
              "before sending another.").format(
                int(elapsed), int(MANUAL_COOLDOWN_SECONDS - elapsed)))


def _assert_attempt_abandoned(pr) -> None:
    """`Processing` means a provider order is open. Ask the provider, not the clock.

    THE RULE THIS ENFORCES. A buyer who abandoned the Razorpay screen should be
    reminded; a buyer whose payment Razorpay has already captured, but whose
    settlement callback has not landed yet, must NOT be -- they have paid, and
    a reminder would be both wrong and alarming.

    Age cannot tell those apart, so it is not used as evidence. The provider is
    asked, through the SAME read-only client functions the gateway driver
    already uses. Nothing is written, no provider order is created or mutated,
    and no provider-attempt lifecycle semantics change: this is a read.

    An inconclusive answer -- unconfigured credentials, a network failure, an
    unexpected shape -- SKIPS the reminder and records why. Failing closed is
    the only safe direction: not sending a reminder costs a day, sending one to
    somebody who just paid costs their trust. The obligation is not excluded
    permanently either; the next sweep asks again.
    """

    from yob_storefront.integrations.razorpay import client as razorpay_client

    order_id = pr.get("custom_razorpay_order_id")

    if not order_id:
        return

    if not razorpay_client.is_configured():
        raise Skip(_("A provider payment attempt is open and the provider is not "
                     "configured, so it cannot be verified. Skipped."))

    try:
        payments = razorpay_client.fetch_order_payments(order_id)
        items = payments.get("items")

        if items is None:
            raise ValueError("no items in provider response")

    except Exception as exc:
        frappe.log_error(
            f"{pr.name}: provider verification failed before a reminder: {exc}",
            "YOB Payment Reminder Verification")
        raise Skip(_("A provider payment attempt is open and could not be "
                     "verified. Skipped rather than risk reminding a customer "
                     "who has already paid."))

    for payment in items:
        if payment.get("status") in ("captured", "authorized"):
            raise Skip(
                _("The provider holds a {0} payment for this request that YOB "
                  "has not recorded yet. Not reminding; settlement will record "
                  "it.").format(payment.get("status")))

    # Nothing captured or authorised: the attempt really was abandoned, and the
    # obligation is still owed. Reminding is correct.


# =========================================================
# TEMPLATE RESOLUTION
# =========================================================

def resolve_template(pr) -> dict:
    """Pick the message, in the documented priority order.

    1. the Payment Request's own custom subject/HTML, then its chosen template;
    2. the Customer's reminder template;
    3. the policy stage's template, then the policy's default;
    4. the global default on YOB Store Settings.

    A BLANK override falls through. That is what makes the fields usable: an
    operator clearing a one-off message gets the policy's wording back rather
    than an empty email.

    Returns ``{"subject": str, "body": str, "source": str, "template": name|None}``
    with the RAW (unrendered) strings, so the caller renders once against one
    context and the preview and the send cannot differ.
    """

    pr = _pr(pr)

    subject = (pr.get(F_SUBJECT) or "").strip()
    body = (pr.get(F_MESSAGE) or "").strip()

    if body:
        return {"subject": subject or _default_subject(), "body": body,
                "source": "Payment Request custom message", "template": None}

    # 1b -- a template chosen on the obligation itself.
    chosen = pr.get(F_TEMPLATE)

    if chosen:
        found = _from_template(chosen, subject)

        if found:
            found["source"] = f"Payment Request template ({chosen})"
            return found

    # 2 -- the Customer's own template.
    if pr.party_type == "Customer" and pr.party:
        customer_template = frappe.db.get_value("Customer", pr.party, CUSTOMER_TEMPLATE)

        if customer_template:
            found = _from_template(customer_template, subject)

            if found:
                found["source"] = f"Customer template ({customer_template})"
                return found

    policy = _policy(pr)

    # 3 -- the stage's template, then the policy default.
    if policy:
        stage = stage_for(pr)

        if stage and stage.email_template:
            found = _from_template(stage.email_template, subject)

            if found:
                found["source"] = (f"Policy stage template "
                                   f"({stage.stage_label or stage.idx}: {stage.email_template})")
                return found

        if policy.default_email_template:
            found = _from_template(policy.default_email_template, subject)

            if found:
                found["source"] = f"Policy default template ({policy.default_email_template})"
                return found

    # 4 -- the global default.
    global_template = settings().get("default_reminder_email_template")

    if global_template:
        found = _from_template(global_template, subject)

        if found:
            found["source"] = f"Store default template ({global_template})"
            return found

    # Nothing configured anywhere. A built-in fallback, so enabling the feature
    # before designing a template produces a correct plain message rather than
    # an error -- and says plainly where it came from.
    return {"subject": subject or _default_subject(),
            "body": BUILTIN_BODY,
            "source": "Built-in fallback (no template configured)",
            "template": None}


def _from_template(name, subject_override):
    if not frappe.db.exists("Email Template", name):
        return None

    tpl = frappe.get_cached_doc("Email Template", name)
    body = (tpl.response_html if tpl.use_html else tpl.response) or ""

    if not body.strip():
        return None

    return {"subject": subject_override or tpl.subject or _default_subject(),
            "body": body, "source": None, "template": name}


def _default_subject():
    return "Payment reminder: {{ payment_request }}"


#: Deliberately simple, deliberately NOT the house style. It exists so the
#: feature works before anybody designs a template, and its wording says so in
#: the log's `template_source`. Real branding belongs in an Email Template.
BUILTIN_BODY = """<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;color:#1f272e">
  <p>Dear {{ customer_name }},</p>
  <p>This is a reminder that <b>{{ remaining_amount }}</b> remains payable
     against {{ reference_label }}.</p>
  <table cellpadding="6" cellspacing="0" style="border-collapse:collapse;margin:16px 0">
    <tr><td style="color:#6b7785">Requested</td><td><b>{{ requested_amount }}</b></td></tr>
    <tr><td style="color:#6b7785">Collected</td><td>{{ collected_amount }}</td></tr>
    <tr><td style="color:#6b7785">Remaining</td><td><b>{{ remaining_amount }}</b></td></tr>
    {% if due_date %}<tr><td style="color:#6b7785">Due</td><td>{{ due_date }}</td></tr>{% endif %}
  </table>
  {% if payment_url %}
  <p><a href="{{ payment_url }}"
        style="background:#171717;color:#ffffff;padding:10px 18px;border-radius:6px;
               text-decoration:none;display:inline-block">Pay Now</a></p>
  {% endif %}
  <p style="color:#6b7785;font-size:12px">{{ company_name }}</p>
</div>"""


# =========================================================
# TEMPLATE CONTEXT
# =========================================================

#: Every variable a reminder template may use. An ALLOWLIST, and the only thing
#: passed to the renderer.
#:
#: Why an explicit dict rather than the Payment Request document: a template is
#: operator-editable content that ends up in a customer's inbox. Handing it the
#: document would expose `custom_checkout_token` -- a live bearer credential --
#: along with every other field, and `frappe.render_template` would happily
#: interpolate any of them. Everything below is a formatted string or a plain
#: number, so there is no object to walk, no `frappe` to reach, and no query to
#: run from inside a template.
TEMPLATE_VARIABLES = (
    "customer_name", "company_name", "payment_request", "reference_doctype",
    "reference_name", "reference_label", "currency", "requested_amount",
    "collected_amount", "remaining_amount", "payable_amount",
    "requested_amount_value", "collected_amount_value", "remaining_amount_value",
    "payable_amount_value", "due_date", "due_date_raw", "days_remaining",
    "days_overdue", "payment_url", "store_name", "store_logo",
)


def build_context(pr, summary=None, payment_url=None) -> dict:
    """The restricted context a reminder template is rendered against.

    Money arrives twice on purpose: `*_amount` formatted for a customer to read
    (currency symbol, thousands separators, the obligation's own currency) and
    `*_amount_value` as a bare number for a template that wants to do its own
    arithmetic or comparison.
    """

    pr = _pr(pr)
    summary = summary or cs.collection_summary(pr)

    currency = pr.currency
    offset = day_offset(pr)
    due = schedule_anchor(pr)

    def money(value):
        # `fmt_money`, not `frappe.format_value`: the latter routes a Currency
        # fieldtype through `Meta.get_field_currency`, which needs a real
        # document to resolve `options` against. This is a plain number plus a
        # currency code, which is exactly what `fmt_money` takes.
        return fmt_money(flt(value), currency=currency)

    customer_name = None

    if pr.party_type == "Customer" and pr.party:
        customer_name = frappe.db.get_value("Customer", pr.party, "customer_name")

    store = settings()

    return {
        "customer_name": customer_name or pr.party or "",
        "company_name": pr.company or "",
        "payment_request": pr.name,
        "reference_doctype": pr.reference_doctype or "",
        "reference_name": pr.reference_name or "",
        "reference_label": (f"{pr.reference_doctype} {pr.reference_name}"
                            if pr.reference_doctype and pr.reference_name else pr.name),
        "currency": currency or "",
        "requested_amount": money(summary["requested_amount"]),
        "collected_amount": money(summary["collected_amount"]),
        "remaining_amount": money(summary["remaining_amount"]),
        "payable_amount": money(summary["payable_now"]),
        "requested_amount_value": flt(summary["requested_amount"]),
        "collected_amount_value": flt(summary["collected_amount"]),
        "remaining_amount_value": flt(summary["remaining_amount"]),
        "payable_amount_value": flt(summary["payable_now"]),
        "due_date": frappe.format_value(getdate(due), {"fieldtype": "Date"}) if due else "",
        "due_date_raw": getdate(due) if due else None,
        # Both directions, so a template never has to negate a number itself.
        "days_remaining": (-offset if offset is not None and offset < 0 else 0),
        "days_overdue": (offset if offset is not None and offset > 0 else 0),
        "payment_url": payment_url or "",
        "store_name": store.get("store_name") or "",
        "store_logo": store.get("store_logo") or "",
    }


#: The renderer. Jinja's own sandbox, seeded ONLY with the allowlist above.
#:
#: WHY NOT `frappe.render_template`
#: --------------------------------
#: Because it is not restricted. Verified on this bench: a template rendered
#: through it can evaluate
#:
#:     {{ frappe.db.get_value('Customer', 'X', 'customer_name') }}   -> works
#:     {{ frappe.session.user }}                                     -> works
#:
#: Frappe's Jinja environment injects `frappe`, `frappe.db`, `frappe.get_doc`
#: and more as globals, on top of whatever context it is given. That is
#: appropriate for print formats and Notifications, which are authored by
#: System Managers for internal output -- but a reminder body is
#: operator-editable content whose rendered result is MAILED TO A CUSTOMER, and
#: arbitrary read access to the database is the one thing it must not have.
#:
#: `SandboxedEnvironment` is the established answer and is what Frappe's own
#: `safe_exec` builds on. With no `frappe` in the context there is nothing to
#: reach, and the sandbox additionally refuses `__class__`-style escapes.
#:
#: `ChainableUndefined` makes an unknown variable -- or an attribute walk such
#: as `{{ doc.party }}` -- render as empty rather than raise, so a typo in a
#: template degrades the message instead of failing the reminder.
#:
#: `autoescape=False` is deliberate: these templates ARE HTML, and escaping
#: them would email customers their own markup as text. The values interpolated
#: into them are server-formatted strings and numbers, not caller input.
_JINJA = SandboxedEnvironment(autoescape=False, undefined=ChainableUndefined)


def render(raw: str, context: dict) -> str:
    """Render one template string against the restricted context."""

    if not raw:
        return ""

    allowed = {k: context.get(k) for k in TEMPLATE_VARIABLES}

    try:
        return _JINJA.from_string(raw).render(allowed)
    except Exception as exc:
        # A broken template must not take the reminder down silently, and must
        # not email half a message either. Reported, and the caller's
        # `assert_sendable` has already run -- so this surfaces as a Failed log.
        frappe.log_error(f"Reminder template failed to render: {exc}",
                         "YOB Payment Reminder Template")
        raise


# =========================================================
# RECIPIENT AND LINK
# =========================================================

def resolve_copies() -> dict:
    """The global CC and BCC lists, as addresses (Phase 37A).

    Read at SEND time from Store Settings, not stored on the obligation, so
    changing them affects future reminders only -- and the history keeps what
    was actually used, so editing the setting never rewrites the past.
    """

    store = settings()

    return {
        "cc": valid_email_list(store.get("reminder_cc")),
        "bcc": valid_email_list(store.get("reminder_bcc")),
    }


def customer_email(pr) -> str | None:
    """The Customer's own email address, or None.

    The ORIGINAL primary recipient, and still the fallback for an obligation
    whose TO list is blank -- which is every Payment Request that predates
    Phase 38. Resolved live rather than stored, so a customer who corrects
    their email address fixes their existing reminders too.
    """

    pr = _pr(pr)

    if pr.party_type == "Customer" and pr.party:
        return frappe.db.get_value("Customer", pr.party, "email_id") or None

    return None


def customer_recipient_defaults(customer) -> dict:
    """The three per-customer recipient lists, as addresses (Phase 38).

    Read ONLY when a Payment Request is created. They are defaults, not live
    inputs: resolving them at send time would silently re-add an address that
    staff had deliberately removed from one obligation, which the brief forbids.
    """

    if not customer:
        return {"to": [], "cc": [], "bcc": []}

    row = frappe.db.get_value(
        "Customer", customer,
        [CUSTOMER_RECIPIENTS, CUSTOMER_CC, CUSTOMER_BCC], as_dict=True) or {}

    return {
        "to": valid_email_list(row.get(CUSTOMER_RECIPIENTS)),
        "cc": valid_email_list(row.get(CUSTOMER_CC)),
        "bcc": valid_email_list(row.get(CUSTOMER_BCC)),
    }


def deduplicate_recipients(to, cc, bcc) -> dict:
    """One address, one copy, in the most visible group it appears in.

    Case-insensitive, because `A@x.com` and `a@x.com` are one mailbox. The
    precedence is TO over CC over BCC, stated by the brief and correct on its
    own merits: an address promoted to TO is MORE visible, so a duplicate can
    only ever be dropped from the quieter group. Demoting instead -- keeping
    the BCC copy and dropping the TO -- would hide a recipient the customer is
    supposed to see, which is a disclosure decision, not a de-duplication.

    Order inside each group is preserved, so the list an operator typed is the
    list the log records.
    """

    seen = set()
    out = {}

    for key, group in (("to", to), ("cc", cc), ("bcc", bcc)):
        kept = []

        for address in group:
            fold = address.lower()

            if fold in seen:
                continue

            seen.add(fold)
            kept.append(address)

        out[key] = kept

    return out


def resolve_recipients(pr) -> dict:
    """Everyone this reminder goes to: ``{"to": [], "cc": [], "bcc": []}``.

    THE ONE RESOLVER. The scheduler, the manual send, the Desk preview and the
    panel all call it, so they cannot disagree about who would be written to.

    Composition:

    * **TO** -- the obligation's own list. Blank falls back to the Customer's
      email address, which is what every pre-Phase-38 request stores and what
      requirement 5 keeps working. A NON-blank list is taken exactly as it is:
      nothing is added to it, so an operator who removed the customer's own
      address from one obligation keeps that decision.
    * **CC / BCC** -- the obligation's own lists FIRST, then the site-wide
      lists from `YOB Store Settings`, which still apply to every reminder.
      Additive rather than overriding: a merchant copying their accounts
      mailbox on everything configured that once, site-wide, and a
      per-obligation list must not quietly switch it off.

    Then de-duplicated across all three groups.
    """

    pr = _pr(pr)
    copies = resolve_copies()

    to = valid_email_list(pr.get(F_RECIPIENT))

    if not to:
        fallback = customer_email(pr)
        to = [fallback] if fallback else []

    cc = valid_email_list(pr.get(F_CC)) + copies["cc"]
    bcc = valid_email_list(pr.get(F_BCC)) + copies["bcc"]

    return deduplicate_recipients(to, cc, bcc)


def resolve_recipient(pr) -> str | None:
    """The FIRST address a reminder goes to, or None.

    Kept because a single address is still what one history column, one panel
    row and the "no recipient" skip reason talk about. It is derived from
    `resolve_recipients` rather than resolving anything itself, so it can never
    name somebody the send would not write to.
    """

    to = resolve_recipients(pr)["to"]

    return to[0] if to else None


# ---------------------------------------------------------
# RECIPIENT DEFAULTS AND VALIDATION (Phase 38)
# ---------------------------------------------------------

def apply_default_recipients(doc, method=None):
    """Seed a NEW Payment Request's recipient lists from its Customer.

    ON INSERT ONLY, exactly like `payment_due_service.apply_default_due_date`
    and for the same reason: these are DEFAULTS. If this ran on every save,
    an address staff removed would be back after the next one, and removing the
    customer's own address -- which the brief requires -- would be impossible.
    "Never overwrite a manually maintained value" has to include the value
    `blank`.

    That `is_new()` guard IS the "once initialized, preserve" rule. There is no
    separate initialised flag, because a field this function has already filled
    is indistinguishable from one an operator filled, and both must be left
    alone.

    An existing request is therefore untouched, and no patch backfills one:
    its blank TO list still resolves to the Customer's email address at send
    time, which is precisely the behaviour it had before this phase.
    """

    if doc.doctype != "Payment Request" or not doc.is_new():
        return

    if doc.party_type != "Customer" or not doc.party:
        return

    # Nothing to seed onto a request that already carries its own lists -- an
    # amended or API-created document may arrive with them filled in.
    if any(doc.get(field) for field, _customer_field in RECIPIENT_FIELDS):
        return

    defaults = customer_recipient_defaults(doc.party)

    # The primary recipient leads the TO list, then the customer's additions.
    # Seeded rather than left implicit so that staff can SEE and remove it --
    # an empty field with an invisible fallback cannot be edited.
    primary = customer_email(doc)
    to = ([primary] if primary else []) + defaults["to"]

    groups = deduplicate_recipients(to, defaults["cc"], defaults["bcc"])

    for field, key in ((F_RECIPIENT, "to"), (F_CC, "cc"), (F_BCC, "bcc")):
        if groups[key]:
            doc.set(field, ", ".join(groups[key]))


def _validate_address_field(doc, fieldname, label):
    """Normalise one stored list, or refuse the save naming what was wrong."""

    raw = doc.get(fieldname)

    if not raw:
        return

    cleaned, invalid = normalize_email_list(raw)

    if invalid:
        frappe.throw(
            _("{0} contains invalid email addresses: {1}").format(
                label, ", ".join(invalid)),
            title=_("Invalid Reminder Recipients"),
        )

    doc.set(fieldname, ", ".join(cleaned))


def validate_recipients(doc, method=None):
    """Check and canonicalise a Payment Request's recipient lists on save.

    Registered on `validate` AND on `before_update_after_submit`: all three
    fields are `allow_on_submit`, and Frappe runs `before_update_after_submit`
    rather than `validate` on a submitted save
    (`frappe/model/document.py`), so validating only on `validate` would let
    an edit made after submission -- the ordinary case for these fields --
    store an address the dispatch would then silently drop.

    Stored back in canonical form, so what an operator sees in the field is
    exactly the list that will be written to.
    """

    if doc.doctype != "Payment Request":
        return

    _validate_address_field(doc, F_RECIPIENT, _("Reminder Recipients (TO)"))
    _validate_address_field(doc, F_CC, _("Reminder CC"))
    _validate_address_field(doc, F_BCC, _("Reminder BCC"))


def validate_customer_recipients(doc, method=None):
    """Check and canonicalise a Customer's reminder recipient defaults.

    The same three checks as the obligation's own lists and as
    `YOB Store Settings.validate_reminder_recipients`, through the same
    `utils/email_recipients.py` functions -- so an address accepted in one
    place cannot be rejected or silently dropped in another.
    """

    if doc.doctype != "Customer":
        return

    _validate_address_field(doc, CUSTOMER_RECIPIENTS,
                            _("Additional Reminder Recipients (TO)"))
    _validate_address_field(doc, CUSTOMER_CC, _("Reminder CC"))
    _validate_address_field(doc, CUSTOMER_BCC, _("Reminder BCC"))


# ---------------------------------------------------------
# APPLYING CUSTOMER DEFAULTS TO EXISTING OBLIGATIONS (Phase 38.1)
# ---------------------------------------------------------
#
# Phase 38 seeds a NEW Payment Request and then never looks at the Customer
# again, which is what makes a removed recipient stay removed. The cost of that
# rule is that configuring a customer does nothing for the obligations already
# issued to them. This is the OPERATOR ACTION that closes the gap: additive,
# idempotent, explicitly invoked, and never a hook -- an automatic sync would
# be the very re-assertion `apply_default_recipients` exists to prevent.

#: The savepoint each obligation's update runs inside, so one failure neither
#: rolls back the obligations already updated nor stops the ones after it --
#: the same reason `send()` records a skip instead of raising.
SYNC_SAVEPOINT = "yob_recipient_sync"


def merge_customer_recipients(pr, defaults) -> dict | None:
    """What this obligation's three lists BECOME, or None if nothing changes.

    Purely additive. Existing addresses are kept whatever the Customer now
    says, so an address staff added by hand survives, and one REMOVED from the
    Customer master is not removed from obligations that already carry it --
    this operation adds recipients and never takes one away.

    The global `YOB Store Settings` CC/BCC are deliberately NOT merged in.
    `resolve_recipients` adds them at send time, to every reminder; copying
    them into each obligation would freeze today's site-wide list onto each
    one, so a merchant who later changed their accounts mailbox would keep
    copying the old one forever. That is why this function composes from the
    primitives rather than calling `resolve_recipients`.
    """

    to = valid_email_list(pr.get(F_RECIPIENT))

    # A BLANK TO list means "the Customer's own address" (the Phase 38
    # fallback). Merging additions into it would make the list non-blank, and a
    # non-blank list is taken exactly as it is -- so the primary has to be
    # written down here or the merge would SILENTLY DROP the customer.
    #
    # Only when something actually joins the list, though. Materialising the
    # primary on an obligation that gains no TO addresses would freeze the
    # customer's current email onto it for nothing, which is exactly the
    # backfill Phase 38 refused: a customer who later corrects their address
    # would stop receiving reminders about it.
    if not to and defaults["to"]:
        primary = customer_email(pr)

        if primary:
            to = [primary]

    groups = deduplicate_recipients(
        to + defaults["to"],
        valid_email_list(pr.get(F_CC)) + defaults["cc"],
        valid_email_list(pr.get(F_BCC)) + defaults["bcc"],
    )

    proposed = {}
    changed = False

    for field, key in ((F_RECIPIENT, "to"), (F_CC, "cc"), (F_BCC, "bcc")):
        value = ", ".join(groups[key]) or None
        proposed[field] = value

        if value != (pr.get(field) or None):
            changed = True

    # IDEMPOTENCE, stated as a return value: a second run finds every address
    # already present, proposes exactly what is stored, and reports no change.
    return proposed if changed else None


def requests_open_for(customer) -> list[str]:
    """Every obligation of this customer that still owes money.

    ELIGIBILITY, exactly: `party_type` is Customer and `party` is this one, the
    document is a draft or submitted (`docstatus` 0 or 1, so a cancelled
    document is excluded by the query), and its live collection status is not
    in `collection_service.UNCOLLECTIBLE_STATUSES` -- which is `Paid` and
    `Cancelled`, the two the brief excludes.

    `derived_status()` is the authority, recalculated per row. The stored
    projection is never consulted; it is display and filtering only, and a
    stale one must not decide which obligations an operator's action reaches.

    So `Awaiting Payment`, `Processing`, `Failed` and `Expired` are all
    INCLUDED. Each still owes the money -- expiry kills the credential and not
    the debt -- and each can still be reminded about, so each needs its
    recipients configured. A paused or stopped obligation is included for the
    same reason: reminders may be resumed, and the recipient list is not the
    switch that decides whether they are.

    `frappe.get_list`, not `get_all`: this runs for a Desk user, so the listing
    must be permission-filtered. An operator restricted to some customers can
    neither see nor touch another's obligations here.
    """

    names = frappe.get_list(
        "Payment Request",
        filters={
            "party_type": "Customer",
            "party": customer,
            "docstatus": ["in", [0, 1]],
        },
        pluck="name",
        order_by="name asc",
        limit_page_length=0,
    )

    return [name for name in names
            if cs.derived_status(name) not in cs.UNCOLLECTIBLE_STATUSES]


def plan_recipient_update(customer) -> dict:
    """What applying this Customer's recipient lists WOULD do. Reads only.

    The confirmation an operator approves is built from this, and `apply` calls
    it again server-side rather than trusting anything the browser sends back --
    the count in a dialog is information, never authority.
    """

    customer = (customer or "").strip()
    defaults = customer_recipient_defaults(customer)
    names = requests_open_for(customer)

    changes = []

    for name in names:
        proposed = merge_customer_recipients(
            frappe.get_doc("Payment Request", name), defaults)

        if proposed:
            changes.append({"payment_request": name, "values": proposed})

    return {
        "customer": customer,
        "defaults": defaults,
        "configured": bool(defaults["to"] or defaults["cc"] or defaults["bcc"]),
        "eligible": len(names),
        "changes": changes,
        "unchanged": len(names) - len(changes),
    }


def apply_recipient_update(customer) -> dict:
    """Add this Customer's recipient lists to its open obligations.

    WRITES THE THREE FIELDS AND NOTHING ELSE, with
    `db.set_value(..., update_modified=False)` -- which is how
    `desk.payment_reminder.generate_custom_html` already writes an
    `allow_on_submit` reminder field on an ISSUED request, for the reason
    recorded there: a full save of a submitted Payment Request is a mutation
    the payment phases exist to prevent. One UPDATE per obligation, no
    controller, no `on_change`, no `modified` move, no Version row.

    That matters here more than anywhere, because this runs over a whole
    receivables ledger at once. Requirement 5 forbids touching reminder
    schedules, policies, templates, payment links, collection status or
    amounts; a `save()` would fire `before_update_after_submit` and
    `on_update_after_submit`, which refresh the stored collection projection
    and the reminder schedule. Both are idempotent, so nothing would in fact
    change -- but "nothing changed because every recomputation happened to
    agree" is a weaker guarantee than "nothing else was written", and the
    second is the one an operator is owed when they press this on 200 rows.

    Validation is not skipped, it has already happened: every address in
    `change["values"]` came out of `merge_customer_recipients`, which composes
    through the same `utils/email_recipients.py` functions and the same
    `deduplicate_recipients` that `validate_recipients` would apply -- so what
    is stored is already canonical. An address that is invalid in STORED data
    is dropped and logged by `valid_email_list` rather than raised, which is
    right for a sweep: one legacy typo on one obligation must not refuse the
    operator's whole action.

    Each obligation is written inside its own savepoint. A sweep must not lose
    the work it has already done because one row refused, and a refusal must be
    REPORTED rather than counted as an update.

    Sends nothing. No reminder is composed, queued or logged, and no history
    row is written -- this changes configuration, not correspondence.
    """

    plan = plan_recipient_update(customer)

    updated = []
    failures = []

    for change in plan["changes"]:
        name = change["payment_request"]

        frappe.db.savepoint(SYNC_SAVEPOINT)

        try:
            # Per-document, because the listing proved READ access and this is
            # a WRITE. A list condition and a document check must agree, and
            # hiding a row is not the same as protecting it. `db.set_value`
            # performs no permission check of its own, so this IS the check.
            frappe.get_doc("Payment Request", name).check_permission("write")

            frappe.db.set_value("Payment Request", name, change["values"],
                                update_modified=False)
            frappe.clear_document_cache("Payment Request", name)
            updated.append(name)

        except Exception as exc:
            frappe.db.rollback(save_point=SYNC_SAVEPOINT)
            failures.append({"payment_request": name, "reason": str(exc)})
            frappe.log_error(
                f"{name}: {exc}",
                "YOB Reminder Recipient Bulk Update")

    return {
        "customer": plan["customer"],
        "defaults": plan["defaults"],
        "eligible": plan["eligible"],
        # SKIPPED means "needed nothing" -- an obligation already carrying every
        # address. A FAILURE is counted and named separately, never folded in
        # here, because an operator reading "12 updated, 3 skipped" must not be
        # looking at three obligations that actually refused.
        "skipped": plan["unchanged"],
        "updated": len(updated),
        "updated_requests": updated,
        "failed": len(failures),
        "failures": failures,
    }


def resolve_payment_url(pr, *, create=False) -> tuple[str | None, str]:
    """The payment link to put in the message, and a note about how it was got.

    `create=False` -- the PREVIEW case -- never mints or rotates a credential.
    A preview is a read, and rotating a token because somebody looked at a
    message would invalidate a link the customer may already be holding.

    `create=True` -- the SEND case -- uses the existing credential lifecycle
    (`issue_public_credential` / `rotate_credential`), which is the same
    machinery the Desk "Generate Payment Link" action uses. An expired link is
    ROTATED rather than treated as a closed obligation, exactly as Phase 34
    established: expiry kills the credential, not the debt.
    """

    from yob_storefront.services import payment_request_service as prs

    pr = _pr(pr)
    base = (settings().get("public_base_url") or "").rstrip("/")
    token = pr.get("custom_checkout_token")
    expiry = pr.get("custom_checkout_expiry")
    expired = bool(expiry) and get_datetime(expiry) < now_datetime()

    if not base:
        return None, _("Public Base URL is not configured in YOB Store Settings, "
                       "so no payment link can be built.")

    if token and not expired:
        return f"{base}/payment/{token}", _("Existing payment link.")

    if not create:
        if token and expired:
            return None, _("The existing payment link has expired. A fresh link "
                           "will be issued when the reminder is actually sent.")

        return None, _("No payment link exists yet. One will be issued when the "
                       "reminder is actually sent.")

    if cs.is_cart_origin(pr):
        # A storefront obligation's credential is rotated, never re-issued: the
        # backend issuer deliberately refuses cart-origin requests.
        token = prs.rotate_credential(pr.name)
    elif token:
        token = prs.rotate_credential(pr.name)
    else:
        refusal = prs.backend_link_refusal(pr)

        if refusal:
            return None, refusal

        token = prs.issue_public_credential(pr)["token"]

    if not token:
        return None, _("A payment link could not be issued.")

    return f"{base}/payment/{token}", _("Payment link issued for this reminder.")


# =========================================================
# GENERATE CUSTOM HTML MESSAGE (Phase 37A)
# =========================================================

def plain_to_html(text: str) -> str:
    """A typed note as safe HTML: escaped, with line breaks preserved.

    TWO distinct protections, and both matter:

    * `escape_html` stops the note becoming MARKUP. Staff type plain text; a
      stray `<` must render as a `<`, and a pasted `<script>` must never
      execute in a customer's mail client.
    * `{`/`}` are then neutralised, because the escaped note is inserted into a
      layout that is rendered by Jinja AFTERWARDS. Without this, a note
      containing `{{ 7*7 }}` -- or something far less innocent -- would be
      evaluated as a template expression at send time. Escaping HTML alone
      does not prevent that, because Jinja does not care about HTML entities.

    Blank lines become paragraph breaks and single newlines become `<br>`, so
    a note typed as prose arrives looking like prose.
    """

    escaped = frappe.utils.escape_html(text or "")

    # Jinja delimiters, defanged. HTML entities render as the original
    # character in a mail client but are inert to the template engine.
    escaped = escaped.replace("{", "&#123;").replace("}", "&#125;")

    paragraphs = [block.strip() for block in escaped.split("\n\n") if block.strip()]

    return "".join(
        "<p>{0}</p>".format(block.replace("\n", "<br>")) for block in paragraphs)


def generate_custom_html(pr) -> dict:
    """Insert the personalised note into the merchant's branded layout.

    WHAT IS AND IS NOT SUBSTITUTED
    ------------------------------
    ONLY `{{ reminder_message }}`. Every other placeholder in the layout --
    `{{ customer_name }}`, `{{ payable_amount }}`, `{{ payment_url }}` and the
    rest -- is left verbatim in the generated HTML, so it still resolves at
    PREVIEW and SEND time against live data.

    That distinction is the whole point: a customer who part-pays after the
    HTML was generated must still receive the updated payable amount. Baking
    the numbers in at generation time would email stale money.

    Generation is inert: no mail, no payment link, no schedule change, no
    counter. It returns the HTML and the caller decides whether to store it.
    """

    pr = _pr(pr)
    layout_name = settings().get("default_custom_message_layout")

    if not layout_name:
        frappe.throw(
            _("No Default Custom Message Layout is configured. Set one in YOB "
              "Store Settings before generating a message."),
            title=_("Layout Not Configured"))

    if not frappe.db.exists("Email Template", layout_name):
        frappe.throw(
            _("The configured layout {0} no longer exists.").format(layout_name),
            title=_("Layout Not Configured"))

    template = frappe.get_cached_doc("Email Template", layout_name)
    body = (template.response_html if template.use_html else template.response) or ""

    if not body.strip():
        frappe.throw(
            _("The layout {0} is empty.").format(layout_name),
            title=_("Layout Not Configured"))

    token = "{{ %s }}" % MESSAGE_PLACEHOLDER

    # Accept the documented spelling and the unspaced one; operators type both.
    present = token in body or ("{{%s}}" % MESSAGE_PLACEHOLDER) in body

    if not present:
        frappe.throw(
            _("The layout {0} does not contain the {1} placeholder, so there is "
              "nowhere to put the message.").format(layout_name, token),
            title=_("Layout Missing Placeholder"))

    note = (pr.get(F_PLAIN_MESSAGE) or "").strip()

    if not note:
        frappe.throw(
            _("Enter a Reminder Message first."),
            title=_("Nothing To Generate"))

    rendered_note = plain_to_html(note)

    html = body.replace(token, rendered_note)
    html = html.replace("{{%s}}" % MESSAGE_PLACEHOLDER, rendered_note)

    return {"html": html, "layout": layout_name,
            "placeholder": token,
            # What the caller should warn about before overwriting.
            "replaces_existing": bool((pr.get(F_MESSAGE) or "").strip())}


# =========================================================
# REFERENCE DOCUMENT ATTACHMENT (Phase 37A)
# =========================================================

def attachment_plan(pr) -> dict:
    """Should this reminder carry the reference document as a PDF, and which?

    Returns ``{"attach": bool, "doctype", "name", "print_format", "reason"}``.
    `reason` always explains a `False`, because the preview has to be able to
    tell an operator WHY no attachment is proposed.

    Deliberately conservative. A storefront cart attempt's Sales Order is a
    DRAFT snapshot of one payment attempt, not a document a customer should
    receive, so it is never attached -- `is_cart_origin` decides that, the same
    test the rest of the app uses.
    """

    pr = _pr(pr)
    store = settings()

    if not store.get("attach_reference_pdf"):
        return {"attach": False, "reason": _("Attachments are switched off.")}

    doctype = pr.reference_doctype
    name = pr.reference_name

    if doctype not in ("Sales Order", "Sales Invoice"):
        return {"attach": False,
                "reason": _("Only a Sales Order or Sales Invoice can be attached.")}

    if not name or not frappe.db.exists(doctype, name):
        return {"attach": False,
                "reason": _("{0} {1} no longer exists.").format(doctype, name)}

    if cs.is_cart_origin(pr):
        return {"attach": False,
                "reason": _("A storefront attempt order is not sent to customers.")}

    ref = frappe.db.get_value(doctype, name, ["docstatus", "customer", "company"],
                              as_dict=True)

    if ref.docstatus != 1:
        return {"attach": False,
                "reason": _("{0} {1} is not submitted.").format(doctype, name)}

    # The attachment must be the customer's OWN document. A reference pointing
    # at another party would mail one customer another's order.
    if pr.party_type == "Customer" and ref.customer != pr.party:
        return {"attach": False,
                "reason": _("{0} {1} belongs to a different customer.").format(
                    doctype, name)}

    if pr.company and ref.company != pr.company:
        return {"attach": False,
                "reason": _("{0} {1} belongs to a different company.").format(
                    doctype, name)}

    field = ("sales_order_print_format" if doctype == "Sales Order"
             else "sales_invoice_print_format")
    print_format = store.get(field) or None

    # Re-checked at send time, not only at save: a print format can be
    # retargeted or deleted after it was chosen.
    if print_format:
        belongs = frappe.db.get_value("Print Format", print_format, "doc_type")

        if belongs != doctype:
            print_format = None

    # The plan still ATTACHES when PDF printing is off, and `build_attachment`
    # then refuses. Planning `attach: False` instead would send the reminder
    # quietly without the document it promised, which is the silent outcome
    # this is meant to avoid -- so the warning rides along for the preview and
    # the send fails loudly.
    warning = None

    if not pdf_printing_available():
        warning = _("PDF printing is switched off (Print Settings > Send Print "
                    "as PDF). Sending will FAIL rather than attach HTML.")

    return {"attach": True, "doctype": doctype, "name": name,
            "print_format": print_format,
            "warning": warning,
            "reason": None}


def pdf_printing_available() -> bool:
    """Will Frappe's print machinery actually produce a PDF?

    `Print Settings.send_print_as_pdf` is the switch. With it OFF,
    `frappe.attach_print` quietly returns an `.html` attachment instead
    (`frappe/utils/print_utils.py`, the `else: ext = ".html"` branch) -- the
    same call, a different file type.

    Read, never written. A merchant's print configuration is a site-wide
    setting that affects every print and email in the system, so this code
    reports on it and refuses; it does not change it.

    A FAILURE TO READ IT IS NOT AN ANSWER OF "OFF". This deliberately does not
    catch, for two reasons. An unexpected fault reported as a business outcome
    is exactly what `test_response_contract` forbids in a scanned service. And
    the message would be a MISDIAGNOSIS: a database error announced as "PDF
    printing is switched off" sends an operator to toggle a setting that was
    never the problem.

    Both callers already handle it honestly. `build_attachment` runs inside
    `send()`'s handler, which logs the traceback and records a `Failed` row
    carrying the real reason; `attachment_plan` runs under the Desk preview's
    API boundary, where an unexpected fault becomes a generic 500 with a
    correlation identifier. Either way the operator sees the actual error and
    no customer is emailed an HTML file.
    """

    return bool(frappe.db.get_single_value("Print Settings",
                                           "send_print_as_pdf"))


def build_attachment(plan) -> dict:
    """Render the planned PDF. Raises on failure -- never sends a silent half.

    Frappe's own print machinery, so the output is exactly what Print would
    produce for that document and format; no second renderer.

    IT MUST BE A PDF, AND THIS CHECKS. `attach_print` silently degrades to HTML
    when `send_print_as_pdf` is off, so a reminder promising "the invoice
    attached" would carry a file the customer's mail client may not render and
    that no accounts department expects. Raising here turns that into a
    recorded `Failed` attempt with the reason -- the caller in `send()` catches
    it, writes the history row and sends NOTHING -- which is the one honest
    outcome: the operator is told, and the customer is not emailed something
    wrong.
    """

    if not pdf_printing_available():
        raise ValueError(
            _("PDF printing is switched off for this site "
              "(Print Settings > Send Print as PDF), so the {0} could only be "
              "attached as HTML. Nothing was sent. Enable that setting, or "
              "switch off Attach Reference Document to Reminder.")
            .format(plan["doctype"]))

    pdf = frappe.attach_print(
        plan["doctype"], plan["name"],
        print_format=plan["print_format"],
        doc=None,
    )

    if not pdf or not pdf.get("fcontent"):
        raise ValueError(f"empty PDF for {plan['doctype']} {plan['name']}")

    # Belt and braces: the setting can be on while the PDF backend is broken or
    # returns something that is not a PDF. Judged on the bytes and the name,
    # because only the bytes prove what was actually produced.
    content = pdf.get("fcontent")
    fname = (pdf.get("fname") or "").lower()

    is_pdf_bytes = isinstance(content, bytes) and content[:4] == b"%PDF"

    if not is_pdf_bytes or not fname.endswith(".pdf"):
        raise ValueError(
            _("The {0} print did not produce a PDF file, so nothing was sent. "
              "Check the site's PDF backend and the selected Print Format.")
            .format(plan["doctype"]))

    return pdf


# =========================================================
# COMPOSE
# =========================================================

def compose(pr, *, create_link=False, summary=None) -> dict:
    """Everything a reminder needs, rendered once.

    Used by BOTH the preview and the send, which is what makes the preview
    honest: the only difference between them is `create_link`, and the preview
    says in `link_note` how the link will be resolved when sending.
    """

    pr = _pr(pr)
    summary = summary or cs.collection_summary(pr)
    url, link_note = resolve_payment_url(pr, create=create_link)
    chosen = resolve_template(pr)
    context = build_context(pr, summary, url)
    stage = stage_for(pr)

    groups = resolve_recipients(pr)
    plan = attachment_plan(pr)

    return {
        "payment_request": pr.name,
        # The whole TO list, plus its first address under the name the panel,
        # the history column and the "no recipient" skip have always used.
        "recipients": groups["to"],
        "recipient": groups["to"][0] if groups["to"] else None,
        "cc": groups["cc"],
        "bcc": groups["bcc"],
        "attachment": plan,
        "subject": render(chosen["subject"], context),
        "body": render(chosen["body"], context),
        "template_source": chosen["source"],
        "template": chosen["template"],
        "payment_url": url,
        "link_note": link_note,
        "channel": pr.get(F_CHANNEL) or "Email",
        "summary": summary,
        "stage_label": (stage.stage_label or f"Row {stage.idx}") if stage else None,
        "policy": pr.get(F_POLICY),
        "due_date": schedule_anchor(pr),
        "context": context,
    }


# =========================================================
# DISPATCH
# =========================================================

def _log(pr, *, status, trigger, scheduled_on, composed=None, reason=None,
         email_queue=None):
    """Write one history row. Always written, including for a skip."""

    pr = _pr(pr)
    summary = (composed or {}).get("summary") or {}

    doc = frappe.new_doc(LOG)
    doc.payment_request = pr.name
    doc.status = status
    doc.trigger = trigger
    doc.channel = (composed or {}).get("channel") or pr.get(F_CHANNEL) or "Email"
    doc.scheduled_on = scheduled_on
    doc.attempted_on = now_datetime()
    # The ACTUAL list written to, not just its first address: requirement 4
    # asks the history to record who was really written to.
    doc.recipient = ", ".join((composed or {}).get("recipients") or []) or None
    doc.subject = (composed or {}).get("subject")
    doc.message = (composed or {}).get("body")
    doc.template_source = (composed or {}).get("template_source")
    doc.payment_link = (composed or {}).get("payment_url")
    doc.policy = (composed or {}).get("policy") or pr.get(F_POLICY)
    doc.stage_label = (composed or {}).get("stage_label")
    doc.due_date = (composed or {}).get("due_date") or schedule_anchor(pr)
    doc.currency = pr.currency
    doc.requested_amount = summary.get("requested_amount")
    doc.collected_amount = summary.get("collected_amount")
    doc.remaining_amount = summary.get("remaining_amount")
    doc.payable_amount = summary.get("payable_now")
    doc.cc = ", ".join((composed or {}).get("cc") or [])
    doc.bcc = ", ".join((composed or {}).get("bcc") or [])

    plan = (composed or {}).get("attachment") or {}

    if plan.get("attach"):
        doc.attachment = f"{plan['doctype']} {plan['name']}"
        doc.attachment_print_format = plan.get("print_format")

    doc.failure_reason = reason
    doc.email_queue = email_queue
    doc.insert(ignore_permissions=True)

    return doc


def _fail(pr, trigger, scheduled_on, composed, reason):
    """Record a failed attempt and bring the schedule up to date.

    One place, reached by falling out of a handler rather than returning from
    inside it -- see the note in `send`.
    """

    log = _log(pr, status="Failed", trigger=trigger, scheduled_on=scheduled_on,
               composed=composed, reason=reason)
    refresh_schedule(pr)

    return log


def already_logged(pr_name, scheduled_on) -> bool:
    """Has an automatic reminder already been attempted for this date?

    The idempotency key is (obligation, scheduled date). It makes a repeated
    scheduler run, a retry after a worker died, and two workers racing all
    converge on one message -- the second finds the first's row. Checked again
    under a row lock in `send`, because this read on its own is a race.
    """

    return bool(frappe.db.exists(LOG, {
        "payment_request": pr_name,
        "scheduled_on": scheduled_on,
        "trigger": "Automatic",
        "status": ["in", ("Queued", "Sent")],
    }))


def send(pr, *, trigger="Automatic", scheduled_on=None):
    """Send one reminder, or record why it was not sent. Returns the log row.

    Never raises for an ineligible obligation: a skip is a recorded outcome, not
    a failure, because the scheduler sweeps many obligations and one that should
    not be reminded must not stop the rest.
    """

    pr = _pr(pr)
    scheduled_on = getdate(scheduled_on or today())

    # SERIALISE on the obligation. Everything below -- the duplicate check, the
    # eligibility re-read and the insert -- happens while this row is locked, so
    # two concurrent sweeps cannot both get past the duplicate check.
    frappe.db.get_value("Payment Request", pr.name, "name", for_update=True)
    pr.reload()

    if trigger == "Automatic" and already_logged(pr.name, scheduled_on):
        return None

    try:
        summary = assert_sendable(pr, manual=(trigger == "Manual"))
    except Skip as skip:
        log = _log(pr, status="Skipped", trigger=trigger,
                   scheduled_on=scheduled_on, reason=str(skip.reason))
        refresh_schedule(pr)
        return log

    # A template that cannot render -- a syntax error, or a call to something
    # outside the allowlist, which the sandbox refuses -- must leave a HISTORY
    # ROW saying so. Letting it escape would mean an operator sees no reminder
    # and no reason anywhere.
    composed = None
    failure = None

    try:
        composed = compose(pr, create_link=True, summary=summary)
    except Exception as exc:
        frappe.log_error(frappe.get_traceback(), "YOB Payment Reminder Compose")
        failure = _("The reminder message could not be built: {0}").format(
            str(exc)[:300])

    if failure is not None:
        return _fail(pr, trigger, scheduled_on, composed, failure)

    if not composed["recipients"]:
        log = _log(pr, status="Skipped", trigger=trigger, scheduled_on=scheduled_on,
                   composed=composed,
                   reason=_("No recipient: the reminder recipient list is empty "
                            "and the Customer has no email address."))
        refresh_schedule(pr)
        return log

    # The PDF is rendered BEFORE the mail is queued, so a print failure
    # becomes a recorded `Failed` attempt instead of a reminder that silently
    # arrives without the document it promised.
    attachments = None
    plan = composed.get("attachment") or {}

    # RECORD-AND-FALL-THROUGH, not `return` from inside the handler: the shared
    # `test_response_contract` guard requires a generic `except Exception` to
    # answer through the standard path rather than return its own result, and
    # the compose and sendmail handlers above and below use the same shape.
    if plan.get("attach"):
        try:
            attachments = [build_attachment(plan)]
        except Exception as exc:
            frappe.log_error(frappe.get_traceback(),
                             "YOB Payment Reminder Attachment")
            failure = _(
                "The {0} PDF could not be generated, so nothing was sent: {1}"
            ).format(plan.get("doctype"), str(exc)[:200])

    # Before the mail, deliberately: a promised attachment that cannot be
    # rendered must stop the reminder, not arrive without it.
    if failure is not None:
        return _fail(pr, trigger, scheduled_on, composed, failure)

    queue = None

    try:
        queue = frappe.sendmail(
            recipients=composed["recipients"],
            cc=composed.get("cc") or None,
            # BCC is passed to Frappe's mailer, which addresses those copies
            # separately -- it never appears in the headers the recipient sees.
            bcc=composed.get("bcc") or None,
            attachments=attachments,
            subject=composed["subject"],
            message=composed["body"],
            # The template is the whole email. `raw_html` keeps Frappe from
            # wrapping an operator's designed layout in its own, which is what
            # "do not restrict templates to a fixed layout" requires.
            raw_html=True,
            with_container=False,
            # A payment reminder is transactional, not marketing: an
            # unsubscribe footer on a demand for money would be wrong, and
            # unsubscribing from it would silently stop a collection process.
            add_unsubscribe_link=0,
            # Links the mail to the obligation, so Frappe creates the
            # Communication and the Payment Request timeline shows it.
            reference_doctype="Payment Request",
            reference_name=pr.name,
            # Queued, not sent inline: the request must not wait on SMTP, and
            # Frappe's queue already owns retrying.
            delayed=True,
            expose_recipients="header",
        )
    except Exception as exc:
        frappe.log_error(frappe.get_traceback(), "YOB Payment Reminder Dispatch")
        failure = str(exc)[:500]

    if failure is not None:
        return _fail(pr, trigger, scheduled_on, composed, failure)

    log = _log(pr, status="Queued", trigger=trigger, scheduled_on=scheduled_on,
               composed=composed,
               email_queue=getattr(queue, "name", None))

    # Counters and the next date. `db.set_value` rather than a save: an issued
    # Payment Request must never be rewritten wholesale from an in-memory copy.
    frappe.db.set_value("Payment Request", pr.name, {
        F_LAST_SENT: now_datetime(),
        F_COUNT: int(pr.get(F_COUNT) or 0) + 1,
    }, update_modified=False)
    frappe.clear_document_cache("Payment Request", pr.name)
    pr.reload()

    refresh_schedule(pr)

    return log


# =========================================================
# SCHEDULER
# =========================================================

def dispatch_due_reminders():
    """The hourly sweep. ONE job for the whole site, never one per obligation.

    Cheap when there is nothing to do: a single indexed query on the stored
    `custom_reminder_next_on`, and an immediate return when the site switch is
    off or the configured hour has not arrived.

    The stored next-date is only a CANDIDATE FILTER. Every obligation it
    returns is re-derived from scratch by `send` -> `assert_sendable` before
    anything is emailed, so a stale stored value can cause an obligation to be
    reconsidered but never a message to go out.
    """

    if not dispatch_enabled():
        return

    now = now_datetime()

    if now.hour != dispatch_hour():
        return

    candidates = frappe.get_all(
        "Payment Request",
        filters={
            F_ENABLED: 1,
            F_NEXT_ON: ["<=", today()],
            "docstatus": ["<", 2],
        },
        pluck="name",
        order_by="creation asc",
        limit_page_length=0,
    )

    for name in candidates:
        # Per-obligation isolation. One unreadable request, one provider
        # timeout or one malformed template must not strand the rest of the
        # run, so each is committed or rolled back on its own.
        try:
            send(name, trigger="Automatic", scheduled_on=today())
            frappe.db.commit()
        except Exception:
            frappe.db.rollback()
            frappe.log_error(frappe.get_traceback(),
                             f"YOB Payment Reminder Sweep: {name}")


def sync_queued_reminders():
    """Read delivery outcomes back from Frappe's Email Queue.

    `Queued` only ever means "handed over". This promotes a row to `Sent` when
    the queue entry itself reports having sent it, and to `Failed` with the
    queue's own error when it gave up. Nothing here claims delivery or reading:
    those are facts no part of this system is told.
    """

    rows = frappe.get_all(
        LOG, filters={"status": "Queued", "email_queue": ["is", "set"]},
        fields=["name", "email_queue"], limit_page_length=0)

    for row in rows:
        queue = frappe.db.get_value(
            "Email Queue", row.email_queue,
            ["status", "error", "modified", "retry"], as_dict=True)

        if not queue:
            continue

        if queue.status == "Sent":
            frappe.db.set_value(LOG, row.name, {
                "status": "Sent", "sent_on": queue.modified,
                "retry_count": queue.retry or 0}, update_modified=False)
        elif queue.status == "Error":
            frappe.db.set_value(LOG, row.name, {
                "status": "Failed", "failure_reason": (queue.error or "")[:500],
                "retry_count": queue.retry or 0}, update_modified=False)
