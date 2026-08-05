"""Email: Resend over its HTTPS API, SendGrid over its SMTP relay.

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
import urllib.error
import urllib.request
from email.message import EmailMessage
from html import escape

import aiosmtplib

from app.config import settings

log = logging.getLogger(__name__)

SENDGRID_HOST = "smtp.sendgrid.net"
SMTP_PORT = 587
RESEND_ENDPOINT = "https://api.resend.com/emails"
# Bounded so a filtered port or a wedged provider costs seconds, not the minute
# aiosmtplib allows by default. Nothing waits on this, but a pile of stuck tasks is
# still a leak.
DELIVERY_TIMEOUT_SECONDS = 15

# Strong references to in-flight deliveries. Without this the event loop is free to
# garbage-collect a task that nobody awaits, and the mail silently never goes.
_pending: set[asyncio.Task] = set()
# Visitor names arrive from the public portal and are echoed back into an email whose
# recipient the same anonymous caller chose. Long before that is a display problem it
# is a phishing one, so the display name is cut short as well as escaped.
NAME_DISPLAY_LIMIT = 120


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
) -> bool:
    """`attachments` are (filename, bytes, content_type). Kept as a plain argument
    rather than a second sending function because the only difference an attachment
    makes to this code is three lines, and two send paths would drift.

    Returns whether delivery was *accepted for sending*, not whether it arrived: the
    caller is a request a visitor is waiting on, and it must not be held open for a
    mail server. The outcome lands in the log.
    """
    provider = settings.mail_provider
    if provider is None:
        # log, not print: print() buffers when stdout is not a tty, which makes
        # the stub look like it never ran.
        log.warning(
            "EMAIL NOT SENT (no RESEND_API_KEY / SENDGRID_API_KEY) to=%s subject=%s", to, subject
        )
        return False

    if provider == "resend":
        coro = _via_resend(to, subject, html, text, attachments)
    else:
        coro = _via_sendgrid(_message(to, subject, html, text, attachments), to)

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
        log.error("email send failed to=%s subject=%s err=%s", to, subject, exc)


def _message(
    to: str,
    subject: str,
    html: str,
    text: str | None,
    attachments: list[tuple[str, bytes, str]] | None,
) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = f"{settings.email_from_name} <{settings.email_from}>"
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(text or _strip_tags(html))
    msg.add_alternative(html, subtype="html")
    for filename, data, content_type in attachments or []:
        maintype, _, subtype = content_type.partition("/")
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)
    return msg


async def _via_sendgrid(msg: EmailMessage, to: str) -> None:
    """SMTP submission. Username is the literal string "apikey"; the key is the
    password. Needs outbound 587, which not every host allows -- see mail_provider."""
    await aiosmtplib.send(
        msg,
        hostname=SENDGRID_HOST,
        port=SMTP_PORT,
        start_tls=True,
        username="apikey",
        password=settings.sendgrid_api_key,
    )


async def _via_resend(
    to: str,
    subject: str,
    html: str,
    text: str | None,
    attachments: list[tuple[str, bytes, str]] | None,
) -> None:
    payload: dict = {
        "from": f"{settings.email_from_name} <{settings.email_from}>",
        "to": [to],
        "subject": subject,
        "html": html,
        "text": text or _strip_tags(html),
    }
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


async def send_acknowledgement(to: str, name: str, form_name: str, reference: str) -> bool:
    """Sent the moment a request is submitted. Carries the reference, because that is
    what the visitor types into the portal to check their status and to stamp
    themselves in -- an acknowledgement without it leaves them nothing to hold."""
    greeting = _text(name, NAME_DISPLAY_LIMIT) or "there"
    return await send(
        to,
        f"{form_name} received - pending approval",
        _shell(
            "Thank you - we have your request",
            f"<p>Hello {greeting},</p>"
            f"<p>Thank you for telling us you are coming. Your <strong>{_text(form_name)}</strong> "
            "request has been logged and sent to the department you are visiting.</p>"
            + _code_block(reference)
            + '<p><strong>Status: pending approval.</strong> You will get another email with '
            "your visitor badge as soon as it is approved.</p>"
            f'<p>You can check where it has got to any time at '
            f'<a href="{_text(settings.public_app_url)}">{_text(settings.public_app_url)}</a> '
            "using the reference above.</p>",
        ),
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
        f"Visit request awaiting approval - {visitor_name[:NAME_DISPLAY_LIMIT]}",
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


async def send_badge(
    to: str,
    name: str,
    badge_pdf: bytes,
    reference: str,
    approver_name: str | None,
    note: str | None,
    badge_url: str,
    expires_minutes: int,
) -> bool:
    """Approved: the badge as an attached PDF, plus who approved it and what they said.

    Attached rather than only linked. The link is a signed URL that expires, which is
    right for privacy and wrong for the visitor who opens the email at the door two
    days later -- the PDF in their inbox still works.
    """
    greeting = _text(name, NAME_DISPLAY_LIMIT) or "there"
    approved_by = (
        f"<p>Approved by <strong>{_text(approver_name, NAME_DISPLAY_LIMIT)}</strong>.</p>"
        if approver_name
        else ""
    )
    message = (
        '<p style="padding:12px 14px;background:#f5f3ff;border-radius:8px">'
        f"<strong>Note from your host:</strong> {_text(note)}</p>"
        if note
        else ""
    )
    return await send(
        to,
        "Your visitor badge is ready",
        _shell(
            "Visit approved",
            f"<p>Hello {greeting},</p>"
            "<p>Your visit has been approved. Your badge is attached as a PDF — print it or "
            "keep it on your phone, and bring it with you to reception.</p>"
            + approved_by
            + message
            + _code_block(reference)
            + "<p>You can also check yourself in and out with that reference at "
            f'<a href="{_text(settings.public_app_url)}">{_text(settings.public_app_url)}</a>.</p>'
            # Ours, not the caller's -- but a SAS URL is full of & and = and belongs
            # escaped inside an attribute like any other interpolated value.
            f'<p><a href="{_text(badge_url)}" style="display:inline-block;background:#6d28d9;'
            'color:#fff;padding:10px 18px;border-radius:6px;text-decoration:none">View badge online</a></p>'
            f"<p style='font-size:13px;color:#6b7280'>That link expires in "
            f"{expires_minutes} minutes for your privacy. The attached PDF does not.</p>",
        ),
        attachments=[(f"visitor-badge-{reference}.pdf", badge_pdf, "application/pdf")],
    )


async def send_rejection(to: str, name: str, form_name: str, note: str | None) -> bool:
    greeting = _text(name, NAME_DISPLAY_LIMIT) or "there"
    reason = f"<p><strong>Note:</strong> {_text(note)}</p>" if note else ""
    return await send(
        to,
        f"{form_name} - not approved",
        _shell(
            "Request not approved",
            f"<p>Hello {greeting},</p>"
            f"<p>Your <strong>{_text(form_name)}</strong> request was not approved.</p>{reason}"
            "<p>Please contact your host if you believe this is an error.</p>",
        ),
    )
