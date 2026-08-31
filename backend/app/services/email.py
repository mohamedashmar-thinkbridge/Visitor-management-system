"""Email: Resend over its HTTPS API, or a generic SMTP relay (SMTP2GO, or any other
provider that speaks SMTP -- set via SMTP_HOST/PORT/USER/PASSWORD).

No vendor SDK either way -- both are sync/requests-based and would block the event
loop. The Resend path is a plain httpx POST on a worker thread, which is smaller than
the dependency it replaces.

Two transports rather than one because port 587 is not reachable everywhere: on Render
every SMTP send sat for a 60-second timeout and then failed, so a visitor's submit
button waited two minutes for four messages that never arrived. Port 443 always works.
See `settings.mail_provider`.

Delivery is handed to a background task and never awaited by a request. Nothing a
visitor is waiting for should depend on a mail server answering; failures are logged.

With no provider key set, messages are logged -- dev runs without a mailbox.
"""

import asyncio
import base64
import logging
import time
from email.message import EmailMessage
from html import escape

import aiosmtplib
import httpx

from app.config import settings
from app.models import abuse_policy
from app.services import mail_templates, maillog

log = logging.getLogger(__name__)

RESEND_ENDPOINT = "https://api.resend.com/emails"
# Bounded so a filtered port or a wedged provider costs seconds, not the minute
# aiosmtplib allows by default. Nothing waits on this, but a pile of stuck tasks is
# still a leak.
DELIVERY_TIMEOUT_SECONDS = 15
CAP_WINDOW_SECONDS = 3600

# Strong references to in-flight deliveries. Without this the event loop is free to
# garbage-collect a task that nobody awaits, and the mail silently never goes.
_pending: set[asyncio.Task] = set()
# Send timestamps, keyed by canonicalised recipient, and the same for every message
# regardless of recipient. Unlike _pending these keys are chosen by whoever fills in the
# public form, so they are pruned on every call -- an unpruned dict keyed by untrusted
# input is a memory leak with a name.
#
# ponytail: in-process and per-instance, so the counters reset on restart and each
# replica keeps its own. Consistent with the rate limiter and the photo sweep, and the
# failure direction is permissive rather than an outage. A shared store only if this is
# ever scaled out and the gap matters.
_recipient_sends: dict[str, list[float]] = {}
_global_sends: list[float] = []
# Visitor names arrive from the public portal and are echoed back into an email whose
# recipient the same anonymous caller chose. Long before that is a display problem it
# is a phishing one, so the display name is cut short as well as escaped.
NAME_DISPLAY_LIMIT = 120
SUBJECT_LIMIT = 200


def _now() -> float:
    """Seam. The cap windows are the only clock-dependent logic here, and a test that
    proves the counters shrink has to be able to move time without sleeping an hour."""
    return time.monotonic()


def _header_safe(value: str, limit: int) -> str:
    """A header value with no way to become two headers, or an extra log line.

    EMAIL_RE already refuses whitespace, so a newline cannot reach `To` through a
    validated address -- but the subject carries a visitor-supplied name that got only
    `.strip()`, and interior newlines survive that. They reach an SMTP header on one path
    and `log.error("... subject=%s")` on both, so a visitor called
    "Ada\\nBcc: victim@example.com" writes a line of their choosing into the application
    log. Collapse rather than reject: this is the last stop before the wire, and dropping
    a real notification over a stray tab would be the wrong trade.
    """
    return " ".join(value.split())[:limit]


def _masked(address: str) -> str:
    """An address that identifies a log line without republishing the mailbox.

    Every recipient here is a visitor who filled in the public portal, so the address is
    personal data and the log is the one place in this app it gets written in clear.
    Logs travel further than the database does -- stdout, a platform's log pane, whatever
    aggregator someone points at it later -- and "who visited this building" is precisely
    what the narrow public response shapes in routers/public.py exist to withhold.

    The domain is kept whole and the local part reduced to its first and last character,
    which is what an operator actually debugs with: it distinguishes two recipients in a
    stuck queue and tells you the tenant a delivery failed for, while the mailbox itself
    stops being readable. Short local parts collapse entirely rather than leak the one
    letter they have.
    """
    local, at, domain = address.partition("@")
    if not at:
        # Not an address -- _header_safe has already flattened it, so this only happens
        # when a caller logs something malformed. Say nothing about it.
        return "***"
    masked = f"{local[0]}***{local[-1]}" if len(local) > 3 else "***"
    return f"{masked}@{domain}"


def _cap_key(address: str) -> str:
    """The inbox a recipient cap should count against.

    `+suffix` is stripped because victim+1@ through victim+99@ all arrive in one mailbox,
    and without this a cap keyed on the raw address is defeated by typing a digit. Dots
    are kept: stripping them is a Gmail-specific rule that would merge genuinely
    different mailboxes on Exchange and Fastmail. Both errors are possible; this one only
    ever over-merges, and over-merging costs a dropped notification rather than a wrong
    record.
    """
    local, _, domain = address.strip().lower().rpartition("@")
    return f"{local.partition('+')[0]}@{domain}" if local else address.strip().lower()


def _over_cap(to: str, *, visitor: bool = False) -> str | None:
    """Which ceiling this message would breach, or None. Records the send if neither.

    Synchronous, and called before the delivery task is created, so there is no window
    for two concurrent sends to both read an under-limit count.

    `visitor` narrows the count against a second, tighter ceiling on top of the shared
    one below -- see AbusePolicy.visitor_email_hourly_cap. The shared cap is sized for
    the busiest plausible *approver*, who is not who a mail-bombing report is about;
    a message a visitor's own address triggers (acknowledgement, badge, decision) is
    the one abuse actually reaches, so it alone is checked against both.
    """
    now = _now()
    cutoff = now - CAP_WINDOW_SECONDS

    # Prune first, everywhere, so the dict tracks the window and not the history.
    for key in [k for k, stamps in _recipient_sends.items() if not any(s > cutoff for s in stamps)]:
        del _recipient_sends[key]
    _global_sends[:] = [s for s in _global_sends if s > cutoff]

    key = _cap_key(to)
    recent = [s for s in _recipient_sends.get(key, []) if s > cutoff]

    if visitor:
        cap = abuse_policy().visitor_email_hourly_cap
        if cap and len(recent) >= cap:
            return f"visitor email cap {cap}/hour reached for {key}"
    if settings.email_recipient_hourly_cap and len(recent) >= settings.email_recipient_hourly_cap:
        return f"recipient cap {settings.email_recipient_hourly_cap}/hour reached for {key}"
    if settings.email_global_hourly_cap and len(_global_sends) >= settings.email_global_hourly_cap:
        return f"global cap {settings.email_global_hourly_cap}/hour reached"

    recent.append(now)
    _recipient_sends[key] = recent
    _global_sends.append(now)
    return None


def _text(value: str | None, limit: int | None = None) -> str:
    """Untrusted text, safe to drop into an HTML body.

    Every interpolated value in this module goes through here. The visitor's name and
    the recipient address both come off the public form, so an unescaped body turns the
    platform into a relay for organisation-branded HTML sent from its own domain and
    sender reputation -- the approval and rejection notes are the same shape of hole.
    """
    if not value:
        return ""
    return escape(value[:limit] if limit else value)


async def send(
    to: str,
    subject: str,
    html: str,
    text: str | None = None,
    attachments: list[tuple[str, bytes, str]] | None = None,
    *,
    visitor: bool = False,
    cc: list[str] | None = None,
    template_key: str | None = None,
) -> bool:
    """`attachments` are (filename, bytes, content_type). Kept as a plain argument
    rather than a second sending function because the only difference an attachment
    makes to this code is three lines, and two send paths would drift.

    Returns whether delivery was *accepted for sending*, not whether it arrived: the
    caller is a request a visitor is waiting on, and it must not be held open for a
    mail server. The outcome lands in the log.
    """
    # All of these are the last stop before a header, so they are applied here rather
    # than at each of the template functions. Cc gets the same treatment as To even
    # though today's only caller passes a registered user's stored address: this is the
    # one chokepoint, and a future caller routing a visitor-typed address through here
    # is exactly the header-injection case _header_safe exists to close.
    to = _header_safe(to, 320)  # RFC 5321's ceiling on an address
    subject = _header_safe(subject, SUBJECT_LIMIT)
    cc = [_header_safe(address, 320) for address in cc] if cc else None

    provider = settings.mail_provider
    # Every branch below writes a row, including the two that decline to send. That is
    # the point of the log: "not sent, and here is which ceiling said no" is the answer
    # to the reported bug far more often than a transport failure is, and it was
    # previously a warning in stdout and nothing else. See services/maillog.py.
    logged = dict(
        cc=cc,
        template_key=template_key,
        provider=provider,
        attachments=len(attachments or []),
    )

    if provider is None:
        # log, not print: print() buffers when stdout is not a tty, which makes
        # the stub look like it never ran.
        #
        # The settings an operator has to go and fill in are named in the maillog row
        # below and in .env.example, not here. No value of either was ever in scope on
        # this line, but a log line carrying credential *names* is indistinguishable
        # from one carrying credential values to anything reading the logs later --
        # a scanner, a support ticket, a pasted traceback -- and the row is the place
        # somebody actually looks when a message did not arrive.
        log.warning(
            "EMAIL NOT SENT (no mail provider configured) to=%s subject=%s",
            _masked(to),
            subject,
        )
        await maillog.record(
            to,
            subject,
            **logged,
            status="skipped",
            error="No mail provider configured -- set RESEND_API_KEY or SMTP_HOST",
        )
        return False

    # After the provider check so an unconfigured deployment's logged messages do not
    # consume the budget, and before the task is created so the count cannot race.
    #
    # One anonymous submission already sends 1 + N messages -- an acknowledgement plus one
    # alert per department admin -- so the amplification is in the flow by design. The
    # recipient cap is the only bound an abuser cannot sidestep: filling somebody's inbox
    # means naming that inbox, and naming a different one sends the mail somewhere else.
    # Sized for the busiest plausible approver, not for the visitor -- see
    # settings.email_recipient_hourly_cap. That is what makes it safe to have no per-message
    # exemption: the badge, the one message whose loss a visitor would notice, is nowhere
    # near the ceiling on any real traffic.
    if breach := _over_cap(to, visitor=visitor):
        # Names the setting, because the only useful response to seeing this is to decide
        # whether it was abuse or a busy morning, and the second one needs a knob.
        log.warning(
            "EMAIL NOT SENT (%s) to=%s subject=%s -- raise EMAIL_RECIPIENT_HOURLY_CAP / "
            "EMAIL_GLOBAL_HOURLY_CAP if this was legitimate traffic",
            breach,
            _masked(to),
            subject,
        )
        await maillog.record(to, subject, **logged, status="skipped", error=breach)
        return False

    if provider == "resend":
        coro = _via_resend(to, subject, html, text, attachments, cc)
    else:
        coro = _via_smtp(_message(to, subject, html, text, attachments, cc))

    # Opened before the task, so a message the process dies holding leaves a row that
    # stays "queued" -- which is the only way that failure is visible at all.
    row_id = await maillog.record(to, subject, **logged)

    # ponytail: in-process task, no retry and no persistence -- a message in flight when
    # the process stops is lost. A queue if a lost notification ever costs more than a
    # visitor re-reading their reference off the screen.
    task = asyncio.create_task(_guarded(coro, to, subject, row_id))
    _pending.add(task)
    task.add_done_callback(_pending.discard)
    return True


async def _guarded(coro, to: str, subject: str, row_id=None) -> None:
    """Nothing awaits these tasks, so an exception in one would otherwise surface as a
    bare "Task exception was never retrieved" with no addressee in it.

    The log row is closed here rather than by the caller because this is the only place
    that knows the outcome -- `send` has already returned by the time the wire answers.
    """
    try:
        await asyncio.wait_for(coro, timeout=DELIVERY_TIMEOUT_SECONDS)
    except Exception as exc:  # noqa: BLE001
        log.error("email send failed to=%s subject=%s err=%s", _masked(to), subject, exc)
        # str(exc) rather than the type: a Resend 403 for an unverified sending domain and
        # a 422 for a bad recipient are both RuntimeError, and the body is the difference
        # between "fix DNS" and "fix the address".
        await maillog.settle(row_id, "failed", f"{type(exc).__name__}: {exc}")
    else:
        await maillog.settle(row_id, "sent")


def _message(
    to: str,
    subject: str,
    html: str,
    text: str | None,
    attachments: list[tuple[str, bytes, str]] | None,
    cc: list[str] | None = None,
) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = f"{settings.email_from_name} <{settings.email_from}>"
    msg["To"] = to
    if cc:
        msg["Cc"] = ", ".join(cc)
    msg["Subject"] = subject
    msg.set_content(text or _strip_tags(html))
    msg.add_alternative(html, subtype="html")
    for filename, data, content_type in attachments or []:
        maintype, _, subtype = content_type.partition("/")
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)
    return msg


async def _via_smtp(msg: EmailMessage) -> None:
    """Generic SMTP submission against SMTP_HOST/PORT/USER/PASSWORD. Needs outbound
    access on that port, which not every host allows -- see mail_provider."""
    await aiosmtplib.send(
        msg,
        hostname=settings.smtp_host,
        port=settings.smtp_port,
        start_tls=True,
        username=settings.smtp_user,
        password=settings.smtp_password,
    )


async def _via_resend(
    to: str,
    subject: str,
    html: str,
    text: str | None,
    attachments: list[tuple[str, bytes, str]] | None,
    cc: list[str] | None = None,
) -> None:
    payload: dict = {
        "from": f"{settings.email_from_name} <{settings.email_from}>",
        "to": [to],
        "subject": subject,
        "html": html,
        "text": text or _strip_tags(html),
    }
    if cc:
        payload["cc"] = cc
    if attachments:
        # Resend takes attachment bytes base64 encoded in the JSON body; the badge PDF
        # is the only one this app sends.
        payload["attachments"] = [
            {"filename": filename, "content": base64.b64encode(data).decode()}
            for filename, data, _ in attachments
        ]
    # urlopen blocks, so it runs off the event loop. One thread per message, and the
    # only caller is a background task that nothing is waiting on.
    status, body = await asyncio.to_thread(_post_resend, payload)
    if not 200 <= status < 300:
        # Raised rather than returned: _guarded logs it with the addressee attached, and
        # a 4xx from Resend is the same class of event as a refused SMTP connection.
        raise RuntimeError(f"resend returned {status}: {body}")


def _post_resend(payload: dict) -> tuple[int, str]:
    # httpx, not urllib. RESEND_ENDPOINT was always a module-level https:// literal and
    # no caller could reach it, but urllib also speaks file:// and ftp://, so every
    # scanner has to flag the call site and every reviewer has to re-derive that the URL
    # is fixed. httpx only speaks HTTP, is already a dependency (entra, teams_chat), and
    # will not follow a redirect off to somewhere else unless asked. The blocking client
    # is deliberate: the caller runs this in a worker thread, off the event loop.
    response = httpx.post(
        RESEND_ENDPOINT,
        json=payload,
        headers={
            "Authorization": f"Bearer {settings.resend_api_key}",
            # Named explicitly because the API sits behind Cloudflare, which rejects a
            # default client agent with "403 error code: 1010" -- a rejection that looks
            # nothing like a bad key or an unverified sender.
            "User-Agent": "visitor-log-platform",
            "Accept": "application/json",
        },
        timeout=DELIVERY_TIMEOUT_SECONDS,
    )
    # The body comes back on failures too -- Resend puts the reason there, an unverified
    # domain or a recipient the sandbox will not accept. Losing that leaves nothing to
    # act on, which is why this returns the status rather than raising on 4xx.
    return response.status_code, response.text[:400]


def _strip_tags(html: str) -> str:
    import re

    return re.sub(r"<[^>]+>", "", html).strip()


def _shell(title: str, body: str) -> str:
    """`title` and `body` are trusted: callers escape their own inputs with _text.

    Not editable from the Settings screen. This is the envelope -- the brand, the width,
    the "do not reply" footer -- and it has to be the same on all seven messages or an
    inbox stops reading as one desk. The words inside it are what a super admin owns.
    """
    return f"""<div style="font-family:system-ui,-apple-system,Segoe UI,sans-serif;max-width:520px;
        margin:0 auto;padding:24px;color:#1f1235">
      <h2 style="margin:0 0 16px;font-size:20px;color:#4c1d95">{title}</h2>
      {body}
      <p style="margin-top:28px;font-size:12px;color:#6b7280">
        This is an automated message from the visitor desk. Please do not reply.</p>
    </div>"""


def _code_block(reference: str) -> str:
    """The reference, set big enough to read off a phone at arm's length. It is the
    one thing in the acknowledgement the visitor has to act on later."""
    return (
        '<p style="margin:20px 0;padding:14px 16px;background:#f5f3ff;border-radius:8px;'
        'text-align:center">'
        '<span style="display:block;font-size:12px;letter-spacing:.08em;text-transform:uppercase;'
        'color:#6b7280">Your reference</span>'
        '<strong style="display:block;margin-top:4px;font-size:26px;letter-spacing:.12em;'
        f'font-family:ui-monospace,Menlo,Consolas,monospace;color:#4c1d95">{_text(reference)}</strong>'
        "</p>"
    )


def _note_block(note: str | None) -> str:
    """A host's note, or nothing. The reason this is a block placeholder rather than a
    plain `{{note}}`: a template author cannot write "show this box only if there is a
    note", and one that hardcoded the label would send "Note from your host:" followed by
    empty space on every request nobody commented on."""
    if not note:
        return ""
    return (
        '<p style="padding:12px 14px;background:#f5f3ff;border-radius:8px">'
        f"<strong>Note from your host:</strong> {_text(note)}</p>"
    )


def _button(url: str, label: str) -> str:
    return (
        f'<a href="{_text(url)}" style="display:inline-block;background:#6d28d9;'
        'color:#fff;padding:10px 18px;border-radius:6px;text-decoration:none">'
        f"{_text(label)}</a>"
    )


def _for(when: str | None) -> str:
    """` for 13 Aug 2026`, or nothing.

    One placeholder instead of asking a template author to write `for {{when}}` and then
    live with a trailing "for" on every request that has no date. The leading space is
    part of it, so `Request Approved{{when_suffix}}` closes up when there is no date.
    """
    return f" for {_text(when)}" if when else ""


async def _compose(
    key: str,
    to: str,
    values: dict[str, str | None],
    *,
    attachments: list[tuple[str, bytes, str]] | None = None,
    visitor: bool = False,
    cc: list[str] | None = None,
) -> bool:
    """Render one built-in through whatever copy is currently in force, and send it.

    Every send_* function below is this call plus the values it knows how to compute.
    The subject and the words come from services/mail_templates.py, which is where a
    super admin's edits live; the shell, the attachment and the caps stay here.
    """
    subject, heading, body = await mail_templates.render(key, values)
    return await send(
        to,
        subject,
        _shell(heading, body),
        attachments=attachments,
        visitor=visitor,
        cc=cc,
        template_key=key,
    )


async def send_acknowledgement(
    to: str, name: str, form_name: str, reference: str, when: str | None = None
) -> bool:
    """Sent the moment a request is submitted. Carries the reference, because that is
    what the visitor types into the portal to check their status and to stamp
    themselves in -- an acknowledgement without it leaves them nothing to hold."""
    return await _compose(
        "acknowledgement",
        to,
        {
            "name": name[:NAME_DISPLAY_LIMIT] if name else "there",
            "form_name": form_name,
            "reference": reference,
            "reference_block": _code_block(reference),
            "portal_url": settings.public_app_url,
            "when": when,
            "when_suffix": _for(when),
        },
        visitor=True,
    )


async def send_request_alert(
    to: str,
    recipient_name: str,
    visitor_name: str,
    department_name: str | None,
    when: str | None,
    review_url: str,
) -> bool:
    """A new request is waiting. Sent to the department's approvers, and to super
    admins if that toggle is on -- both see it in their dashboard regardless.

    Carries no contact details and no form answers: it is a nudge to go and look at
    the record, and staff inboxes are not the right place for a visitor's data.
    """
    # The date alone in the subject, the full wall clock in the body. An approver
    # scanning an inbox wants the day; somebody reading the mail wants the hour.
    return await _compose(
        "request_alert",
        to,
        {
            "recipient_name": (recipient_name[:NAME_DISPLAY_LIMIT] if recipient_name else "there"),
            "visitor_name": visitor_name[:NAME_DISPLAY_LIMIT] if visitor_name else "",
            "department_name": department_name,
            "department_suffix": f" to {_text(department_name)}" if department_name else "",
            "when": when,
            "when_suffix": _for(when.split(",")[0] if when else None),
            "expected_suffix": f", expected {_text(when)}" if when else "",
            "review_url": review_url,
            "review_button": _button(review_url, "Review the request"),
        },
    )


async def send_checkin_alert(to: str, host_name: str, visitor_name: str) -> bool:
    """Sent the moment a visitor checks in, to the host they picked on the form --
    reception has them in the building now, not merely on the calendar."""
    return await _compose(
        "checkin_alert",
        to,
        {
            "host_name": host_name[:NAME_DISPLAY_LIMIT] if host_name else "there",
            "visitor_name": visitor_name[:NAME_DISPLAY_LIMIT] if visitor_name else "",
        },
    )


async def send_badge(
    to: str,
    name: str,
    badge_pdf: bytes,
    reference: str,
    approver_name: str | None,
    note: str | None,
    when: str | None = None,
) -> bool:
    """Approved: the badge as an attached PDF, plus who approved it and what they said.

    Attached rather than linked -- a visitor who opens this at the door, possibly days
    later, still has a working badge with nothing to expire on them. The attachment is
    added here and not from the template, so rewording this mail cannot drop the badge.
    """
    approver = approver_name[:NAME_DISPLAY_LIMIT] if approver_name else None
    approved_line = (
        f"Your request has been approved by <strong>{_text(approver)}</strong>, "
        "and your visitor badge has been issued."
        if approver
        else "Your request has been approved, and your visitor badge has been issued."
    )
    return await _compose(
        "badge",
        to,
        {
            "name": name[:NAME_DISPLAY_LIMIT] if name else "there",
            "approver_name": approver,
            "approved_line": approved_line,
            "note": note,
            "note_block": _note_block(note),
            "reference": reference,
            "reference_block": _code_block(reference),
            "when": when,
            "when_suffix": _for(when),
        },
        attachments=[(f"visitor-badge-{reference}.pdf", badge_pdf, "application/pdf")],
        visitor=True,
    )


async def send_host_visit_notice(
    to: str,
    cc: list[str],
    visitor_name: str,
    when: str | None,
    office_admin_name: str,
) -> bool:
    """The one email in this module whose recipient has no dashboard login.

    Sent when a visitor names a host who is not a registered approver (see
    services.notify.announce_unlisted_host). No "Review the request" button --
    that link needs a sign-in this person does not have, and a button that
    dead-ends at a login page is worse than no button. Confirmation happens over
    ordinary email, outside this system: the host replies, and whoever is Cc'd
    (the office admin) acts on it in the dashboard.
    """
    return await _compose(
        "host_visit_notice",
        to,
        {
            "visitor_name": visitor_name[:NAME_DISPLAY_LIMIT] if visitor_name else "",
            "office_admin_name": (
                office_admin_name[:NAME_DISPLAY_LIMIT] if office_admin_name else ""
            ),
            "when": when,
            "when_suffix": _for(when),
            "expected_suffix": f", expected {_text(when)}" if when else "",
        },
        cc=cc,
    )


async def send_abuse_policy_changed(to: str, actor_email: str, changes: dict) -> bool:
    """Sent to every other super admin the moment somebody edits the spam/abuse
    settings -- see notify.announce_abuse_policy_change for why this exists at all."""
    rows = "".join(
        f"<li><strong>{_text(key)}</strong>: {_text(str(value))}</li>"
        for key, value in changes.items()
    )
    return await _compose(
        "abuse_policy_changed",
        to,
        {
            "actor_email": actor_email,
            "changes_list": f"<ul style='padding-left:20px'>{rows}</ul>",
        },
    )


async def send_rejection(
    to: str, name: str, form_name: str, note: str | None, when: str | None = None
) -> bool:
    return await _compose(
        "rejection",
        to,
        {
            "name": name[:NAME_DISPLAY_LIMIT] if name else "there",
            "form_name": form_name,
            "note": note,
            "note_block": _note_block(note),
            "when": when,
            "when_suffix": _for(when),
        },
        visitor=True,
    )
