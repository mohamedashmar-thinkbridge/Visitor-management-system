"""Email via SendGrid's SMTP relay.

aiosmtplib rather than the sendgrid SDK: the SDK is sync/requests-based and would
block the event loop, and SMTP keeps the provider swappable to a host change.
Username is the literal string "apikey"; the password is the API key.

With SENDGRID_API_KEY empty, messages print to stdout -- dev runs without a mailbox.
"""

import logging
from email.message import EmailMessage

import aiosmtplib

from app.config import settings

log = logging.getLogger(__name__)

SENDGRID_HOST = "smtp.sendgrid.net"
SENDGRID_PORT = 587


async def send(to: str, subject: str, html: str, text: str | None = None) -> bool:
    msg = EmailMessage()
    msg["From"] = f"{settings.email_from_name} <{settings.email_from}>"
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(text or _strip_tags(html))
    msg.add_alternative(html, subtype="html")

    if not settings.sendgrid_api_key:
        # log, not print: print() buffers when stdout is not a tty, which makes
        # the stub look like it never ran.
        log.warning("EMAIL NOT SENT (no SENDGRID_API_KEY) to=%s subject=%s", to, subject)
        return False

    try:
        await aiosmtplib.send(
            msg,
            hostname=SENDGRID_HOST,
            port=SENDGRID_PORT,
            start_tls=True,
            username="apikey",
            password=settings.sendgrid_api_key,
        )
        return True
    except Exception as exc:  # noqa: BLE001
        # A dead mail server must not fail the submission the visitor just made.
        log.error("email send failed to=%s subject=%s err=%s", to, subject, exc)
        return False


def _strip_tags(html: str) -> str:
    import re

    return re.sub(r"<[^>]+>", "", html).strip()


def _shell(title: str, body: str) -> str:
    return f"""<div style="font-family:system-ui,-apple-system,Segoe UI,sans-serif;max-width:520px;
        margin:0 auto;padding:24px;color:#1f1235">
      <h2 style="margin:0 0 16px;font-size:20px;color:#4c1d95">{title}</h2>
      {body}
      <p style="margin-top:28px;font-size:12px;color:#6b7280">
        This is an automated message from the visitor desk. Please do not reply.</p>
    </div>"""


async def send_acknowledgement(to: str, name: str, form_name: str) -> bool:
    return await send(
        to,
        f"{form_name} received - pending approval",
        _shell(
            "We received your details",
            f"<p>Hello {name or 'there'},</p>"
            f"<p>Your <strong>{form_name}</strong> request has been logged and is "
            "awaiting approval. You will receive another email once it is reviewed.</p>",
        ),
    )


async def send_badge(to: str, name: str, badge_url: str, expires_minutes: int) -> bool:
    return await send(
        to,
        "Your visitor badge is ready",
        _shell(
            "Visit approved",
            f"<p>Hello {name or 'there'},</p>"
            "<p>Your visit has been approved. Open the link below to view and print your badge, "
            "and bring it with you to reception.</p>"
            f'<p><a href="{badge_url}" style="display:inline-block;background:#6d28d9;color:#fff;'
            'padding:10px 18px;border-radius:6px;text-decoration:none">View badge</a></p>'
            f"<p style='font-size:13px;color:#6b7280'>This link expires in "
            f"{expires_minutes} minutes for your privacy.</p>",
        ),
    )


async def send_rejection(to: str, name: str, form_name: str, note: str | None) -> bool:
    reason = f"<p><strong>Note:</strong> {note}</p>" if note else ""
    return await send(
        to,
        f"{form_name} - not approved",
        _shell(
            "Request not approved",
            f"<p>Hello {name or 'there'},</p>"
            f"<p>Your <strong>{form_name}</strong> request was not approved.</p>{reason}"
            "<p>Please contact your host if you believe this is an error.</p>",
        ),
    )
