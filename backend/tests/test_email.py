"""The two things about sending that a visitor feels.

Neither needs a database: send() decides a transport and hands the message off.
"""

import asyncio
import base64
import json

from app.config import settings
from app.services import email


async def test_delivery_never_holds_up_the_request(monkeypatch):
    """A visitor's submit button once waited two minutes: four messages, each sitting
    out a 60-second SMTP timeout on a host that filters port 587. The record was
    already written, so they got no reference for a request that existed. Delivery is a
    background task now, and the response must not wait on a mail server."""
    monkeypatch.setattr(settings, "resend_api_key", "re_test")
    delivered = asyncio.Event()

    async def slow(*_args, **_kwargs):
        await asyncio.sleep(0.2)
        delivered.set()

    monkeypatch.setattr(email, "_via_resend", slow)

    assert await email.send("visitor@example.com", "Subject", "<p>hello</p>") is True
    assert not delivered.is_set(), "send() waited for delivery"
    await asyncio.wait_for(delivered.wait(), timeout=5)


async def test_a_failed_delivery_is_logged_and_not_raised(monkeypatch, caplog):
    """Nothing awaits the task, so an unhandled error there would surface as a bare
    "Task exception was never retrieved" with no addressee to act on."""
    monkeypatch.setattr(settings, "resend_api_key", "re_test")
    monkeypatch.setattr(email, "_post_resend", lambda _payload: (403, '{"message":"not verified"}'))

    assert await email.send("visitor@example.com", "Subject", "<p>hello</p>") is True
    for _ in range(50):  # let the background task run
        await asyncio.sleep(0.01)
        if "email send failed" in caplog.text:
            break
    assert "email send failed" in caplog.text
    assert "visitor@example.com" in caplog.text
    assert "not verified" in caplog.text


async def test_the_badge_pdf_survives_the_json_body(monkeypatch):
    """The Resend API is JSON, so the one attachment this app sends has to be base64.
    A mangled attachment is a badge the visitor cannot show at the door."""
    monkeypatch.setattr(settings, "resend_api_key", "re_test")
    sent: dict = {}

    def capture(payload):
        sent.update(payload)
        return 200, "{}"

    monkeypatch.setattr(email, "_post_resend", capture)

    pdf = b"%PDF-1.4 fake badge bytes"
    await email.send(
        "visitor@example.com",
        "Your visitor badge is ready",
        "<p>attached</p>",
        attachments=[("visitor-badge-ABC123.pdf", pdf, "application/pdf")],
    )
    for _ in range(50):
        await asyncio.sleep(0.01)
        if sent:
            break

    assert sent["to"] == ["visitor@example.com"]
    attachment = sent["attachments"][0]
    assert attachment["filename"] == "visitor-badge-ABC123.pdf"
    assert base64.b64decode(attachment["content"]) == pdf
    # The whole body has to survive json.dumps -- raw bytes would not.
    assert json.dumps(sent)


async def test_no_key_configured_logs_instead_of_sending(monkeypatch, caplog):
    monkeypatch.setattr(settings, "resend_api_key", "")
    monkeypatch.setattr(settings, "sendgrid_api_key", "")
    assert await email.send("visitor@example.com", "Subject", "<p>hello</p>") is False
    assert "EMAIL NOT SENT" in caplog.text
