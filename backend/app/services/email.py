"""Email: Resend over its HTTPS API, or a generic SMTP relay (SMTP2GO, or any other
provider that speaks SMTP -- set via SMTP_HOST/PORT/USER/PASSWORD).

No vendor SDK either way -- both are sync/requests-based and would block the event
loop. The Resend path is stdlib urllib on a worker thread, which is smaller than the
dependency it replaces.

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
import json
import logging
import time
import urllib.error
import urllib.request
from email.message import EmailMessage
from html import escape

import aiosmtplib

from app.config import settings
from app.models import abuse_policy, site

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
    if provider is None:
        # log, not print: print() buffers when stdout is not a tty, which makes
        # the stub look like it never ran.
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
        # The rule matches "RESEND_API_KEY" in the format string. Those are the *names* of
        # the settings an operator has to go and fill in -- naming them is the entire point
        # of the line, and no value of either is in scope here. Reviewed, not a leak.
        log.warning(
            "EMAIL NOT SENT (no RESEND_API_KEY / SMTP_HOST) to=%s subject=%s",
            _masked(to),
            subject,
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
        return False

    if provider == "resend":
        coro = _via_resend(to, subject, html, text, attachments, cc)
    else:
        coro = _via_smtp(_message(to, subject, html, text, attachments, cc))

    # ponytail: in-process task, no retry and no persistence -- a message in flight when
    # the process stops is lost. A queue if a lost notification ever costs more than a
    # visitor re-reading their reference off the screen.
    task = asyncio.create_task(_guarded(coro, to, subject))
    _pending.add(task)
    task.add_done_callback(_pending.discard)
    return True


async def _guarded(coro, to: str, subject: str) -> None:
    """Nothing awaits these tasks, so an exception in one would otherwise surface as a
    bare "Task exception was never retrieved" with no addressee in it."""
    try:
        await asyncio.wait_for(coro, timeout=DELIVERY_TIMEOUT_SECONDS)
    except Exception as exc:  # noqa: BLE001
        log.error("email send failed to=%s subject=%s err=%s", _masked(to), subject, exc)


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
    # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
    # The rule's concern is a caller-controlled URL reaching urllib, which also speaks
    # file:// and would turn this into an arbitrary file read. There is no URL parameter
    # here to control: RESEND_ENDPOINT is a module-level https:// literal (see the top of
    # this file), the scheme is fixed, and nothing in `payload` can reach it. Only the
    # request *body* is dynamic. Reviewed, not reachable.
    request = urllib.request.Request(
        RESEND_ENDPOINT,
        data=json.dumps(payload).encode(),
        headers={
            "Authorization": f"Bearer {settings.resend_api_key}",
            "Content-Type": "application/json",
            # Named explicitly because the API sits behind Cloudflare, which rejects
            # urllib's default agent with "403 error code: 1010" -- a rejection that
            # looks nothing like a bad key or an unverified sender.
            "User-Agent": "visitor-log-platform",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=DELIVERY_TIMEOUT_SECONDS) as response:
            return response.status, response.read(400).decode(errors="replace")
    except urllib.error.HTTPError as exc:
        # Resend puts the reason in the body -- an unverified domain, or a recipient the
        # sandbox will not accept. Losing that leaves nothing to act on.
        return exc.code, exc.read(400).decode(errors="replace")


def _strip_tags(html: str) -> str:
    import re

    return re.sub(r"<[^>]+>", "", html).strip()


def _shell(title: str, body: str) -> str:
    """`title` and `body` are trusted: callers escape their own inputs with _text."""
    return f"""<div style="font-family:system-ui,-apple-system,Segoe UI,sans-serif;max-width:520px;
        margin:0 auto;padding:24px;color:#1f1235">
      <h2 style="margin:0 0 16px;font-size:20px;color:#4c1d95">{title}</h2>
      {body}
      <p style="margin-top:28px;font-size:12px;color:#6b7280">
        This is an automated message from the visitor desk. Please do not reply.</p>
    </div>"""


def _subject(action: str, when: str | None = None) -> str:
    """`{org} Desk | Request Approved for 13 Aug 2026` -- one recognisable shape
    across every visitor and approver email, so an inbox list reads as one desk
    rather than five differently-worded senders."""
    org = site().org_name or "Visitor"
    return f"{org} Desk | {action}" + (f" for {when}" if when else "")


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


async def send_acknowledgement(
    to: str, name: str, form_name: str, reference: str, when: str | None = None
) -> bool:
    """Sent the moment a request is submitted. Carries the reference, because that is
    what the visitor types into the portal to check their status and to stamp
    themselves in -- an acknowledgement without it leaves them nothing to hold."""
    greeting = _text(name, NAME_DISPLAY_LIMIT) or "there"
    return await send(
        to,
        _subject("Request Received", when),
        _shell(
            "Thank you, we have your request",
            f"<p>Hello {greeting},</p>"
            f"<p>Thank you for letting us know you are coming. Your <strong>{_text(form_name)}</strong> "
            "request has been logged and sent to the department you are visiting.</p>"
            + _code_block(reference)
            + '<p><strong>Status: pending approval.</strong> You will get another email with '
            "your visitor badge as soon as it is approved.</p>"
            f'<p>Check your status any time at '
            f'<a href="{_text(settings.public_app_url)}">{_text(settings.public_app_url)}</a> '
            "using the reference above.</p>",
        ),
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
    return await send(
        to,
        _subject("New Visit Request", when.split(",")[0] if when else None),
        _shell(
            "A visit request needs approving",
            f"<p>Hello {_text(recipient_name, NAME_DISPLAY_LIMIT) or 'there'},</p>"
            f"<p><strong>{_text(visitor_name, NAME_DISPLAY_LIMIT)}</strong> has requested a visit"
            f"{f' to {_text(department_name)}' if department_name else ''}"
            f"{f', expected {_text(when)}' if when else ''}.</p>"
            f'<p><a href="{_text(review_url)}" style="display:inline-block;background:#6d28d9;'
            'color:#fff;padding:10px 18px;border-radius:6px;text-decoration:none">'
            "Review the request</a></p>"
            "<p style='font-size:13px;color:#6b7280'>It is also waiting on your Requests "
            "dashboard. Any admin for the department can approve it.</p>",
        ),
    )


async def send_checkin_alert(to: str, host_name: str, visitor_name: str) -> bool:
    """Sent the moment a visitor checks in, to the host they picked on the form --
    reception has them in the building now, not merely on the calendar."""
    greeting = _text(host_name, NAME_DISPLAY_LIMIT) or "there"
    return await send(
        to,
        _subject("Visitor Checked In"),
        _shell(
            "Your visitor has arrived",
            f"<p>Hello {greeting},</p>"
            f"<p><strong>{_text(visitor_name, NAME_DISPLAY_LIMIT)}</strong> has checked in "
            "and is waiting in the reception hall for you.</p>",
        ),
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
    later, still has a working badge with nothing to expire on them.
    """
    greeting = _text(name, NAME_DISPLAY_LIMIT) or "there"
    approved_line = (
        f"Your request has been approved by <strong>{_text(approver_name, NAME_DISPLAY_LIMIT)}</strong>, "
        "and your visitor badge has been issued."
        if approver_name
        else "Your request has been approved, and your visitor badge has been issued."
    )
    message = (
        '<p style="padding:12px 14px;background:#f5f3ff;border-radius:8px">'
        f"<strong>Note from your host:</strong> {_text(note)}</p>"
        if note
        else ""
    )
    return await send(
        to,
        _subject("Request Approved", when),
        _shell(
            "Visit approved",
            f"<p>Hello {greeting},</p>"
            f"<p>{approved_line} It is attached to this email as a PDF; please bring it with "
            "you to reception, printed or on your phone.</p>"
            + message
            + _code_block(reference),
        ),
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
    return await send(
        to,
        _subject("New Visit Request", when),
        _shell(
            "A visit request needs confirming",
            f"<p>Hello,</p>"
            f"<p><strong>{_text(visitor_name, NAME_DISPLAY_LIMIT)}</strong> has asked to "
            f"visit you{f', expected {_text(when)}' if when else ''}.</p>"
            "<p>If this is expected, please reply to confirm so it can be approved, or "
            f"contact <strong>{_text(office_admin_name, NAME_DISPLAY_LIMIT)}</strong> "
            "directly.</p>",
        ),
        cc=cc,
    )


async def send_abuse_policy_changed(to: str, actor_email: str, changes: dict) -> bool:
    """Sent to every other super admin the moment somebody edits the spam/abuse
    settings -- see notify.announce_abuse_policy_change for why this exists at all."""
    rows = "".join(
        f"<li><strong>{_text(key)}</strong>: {_text(str(value))}</li>"
        for key, value in changes.items()
    )
    return await send(
        to,
        _subject("Spam & Abuse Policy Updated"),
        _shell(
            "Spam & abuse protection settings changed",
            f"<p><strong>{_text(actor_email)}</strong> changed the following:</p>"
            f"<ul style='padding-left:20px'>{rows}</ul>"
            "<p>If this was not expected, review it on the Settings screen.</p>",
        ),
    )


async def send_rejection(
    to: str, name: str, form_name: str, note: str | None, when: str | None = None
) -> bool:
    greeting = _text(name, NAME_DISPLAY_LIMIT) or "there"
    reason = f"<p><strong>Note:</strong> {_text(note)}</p>" if note else ""
    return await send(
        to,
        _subject("Request Not Approved", when),
        _shell(
            "Request not approved",
            f"<p>Hello {greeting},</p>"
            f"<p>Your <strong>{_text(form_name)}</strong> request was not approved.</p>{reason}"
            "<p>Please contact your host if you believe this is an error.</p>",
        ),
        visitor=True,
    )
