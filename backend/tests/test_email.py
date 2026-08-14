"""The two things about sending that a visitor feels.

Neither needs a database: send() decides a transport and hands the message off.
"""

import asyncio
import base64
import json

import pytest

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
    # Enough of the addressee to act on, and not the mailbox itself. The domain is what
    # says which tenant stopped accepting mail; the local part is a visitor's personal
    # data and the log is the one place it would otherwise be written in clear. Both
    # halves are asserted because either one alone passes for the wrong reason -- a mask
    # that swallowed the domain too, or one that never applied.
    assert "v***r@example.com" in caplog.text
    assert "visitor@example.com" not in caplog.text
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
    monkeypatch.setattr(settings, "smtp_host", "")
    assert await email.send("visitor@example.com", "Subject", "<p>hello</p>") is False
    assert "EMAIL NOT SENT" in caplog.text


# --- the caps: what stops the platform being used to mail somebody else -----------
#
# One anonymous submission already sends 1 + N messages -- an acknowledgement to an address
# the caller typed, plus an alert to every admin of the department they picked. The
# recipient cap is the one control an abuser cannot key around: reaching an inbox means
# naming it, and naming a different one sends the mail somewhere else.


@pytest.fixture
def counting_provider(monkeypatch):
    """A configured Resend that records rather than posts. Returns the accepted payloads."""
    monkeypatch.setattr(settings, "resend_api_key", "re_test")
    accepted: list[dict] = []

    def capture(payload):
        accepted.append(payload)
        return 200, "{}"

    monkeypatch.setattr(email, "_post_resend", capture)
    return accepted


async def _settle():
    """Delivery is a background task, so the provider has not been called when send()
    returns. Nothing here waits on a network, so a few loop turns are enough."""
    for _ in range(50):
        await asyncio.sleep(0.01)


async def test_one_address_cannot_be_mailbombed(monkeypatch, caplog, counting_provider):
    monkeypatch.setattr(settings, "email_recipient_hourly_cap", 2)

    assert await email.send("victim@example.com", "One", "<p>1</p>") is True
    assert await email.send("victim@example.com", "Two", "<p>2</p>") is True
    assert await email.send("victim@example.com", "Three", "<p>3</p>") is False

    # Per address, not overall: somebody else's mail still goes.
    assert await email.send("other@example.com", "Theirs", "<p>x</p>") is True

    await _settle()
    assert len(counting_provider) == 3
    assert "recipient cap 2/hour" in caplog.text
    assert "victim@example.com" in caplog.text


async def test_plus_addressing_does_not_reset_the_recipient_cap(monkeypatch, counting_provider):
    """victim+1@ through victim+99@ all arrive in one inbox, so a cap keyed on the raw
    address is defeated by typing a digit."""
    monkeypatch.setattr(settings, "email_recipient_hourly_cap", 2)

    assert await email.send("victim@example.com", "One", "<p>1</p>") is True
    assert await email.send("Victim@Example.com", "Two", "<p>2</p>") is True
    assert await email.send("victim+badge@example.com", "Three", "<p>3</p>") is False

    await _settle()
    assert len(counting_provider) == 2


async def test_the_global_cap_bounds_a_caller_who_rotates_addresses(
    monkeypatch, caplog, counting_provider
):
    monkeypatch.setattr(settings, "email_recipient_hourly_cap", 0)  # off, isolate the global one
    monkeypatch.setattr(settings, "email_global_hourly_cap", 2)

    assert await email.send("one@example.com", "One", "<p>1</p>") is True
    assert await email.send("two@example.com", "Two", "<p>2</p>") is True
    assert await email.send("three@example.com", "Three", "<p>3</p>") is False

    await _settle()
    assert len(counting_provider) == 2
    assert "global cap 2/hour" in caplog.text


async def test_the_counters_do_not_grow_without_bound(monkeypatch, counting_provider):
    """The keys are chosen by whoever fills in the public form, so an unpruned dict is a
    memory leak an anonymous caller controls. Time is moved rather than waited on."""
    monkeypatch.setattr(settings, "email_recipient_hourly_cap", 5)
    monkeypatch.setattr(settings, "email_global_hourly_cap", 0)

    for index in range(50):
        assert await email.send(f"v{index}@example.com", "Subject", "<p>x</p>") is True
    assert len(email._recipient_sends) == 50

    later = email._now() + email.CAP_WINDOW_SECONDS + 1
    monkeypatch.setattr(email, "_now", lambda: later)
    assert await email.send("fresh@example.com", "Subject", "<p>x</p>") is True

    assert len(email._recipient_sends) == 1, "expired recipients were not pruned"


async def test_a_visitors_name_cannot_write_its_own_log_line(monkeypatch, caplog):
    """Text answers get only .strip(), so newlines survive in the middle of a visitor's
    name -- and that name becomes an email subject that is logged verbatim. A subject
    carrying its own newline is an attacker-chosen line in the application log, and on the
    SMTP path a second header."""
    monkeypatch.setattr(settings, "resend_api_key", "")
    monkeypatch.setattr(settings, "smtp_host", "")

    await email.send(
        "visitor@example.com",
        "Visit from Ada\nBcc: victim@example.com",
        "<p>hello</p>",
    )
    assert "Bcc: victim@example.com" in caplog.text  # still readable, on one line
    assert "\nBcc:" not in caplog.text


async def test_a_cc_address_cannot_smuggle_in_a_second_header(monkeypatch):
    """Cc goes through the same collapse as To. Today's only caller passes a registered
    user's stored address, but send() is the one chokepoint before the wire and a later
    caller routing a visitor-typed address here is the case this closes."""
    monkeypatch.setattr(settings, "resend_api_key", "re_test")
    sent: dict = {}
    monkeypatch.setattr(email, "_post_resend", lambda payload: (sent.update(payload), (200, "{}"))[1])

    await email.send(
        "host@thinkbridge.in",
        "Subject",
        "<p>hi</p>",
        cc=["admin@example.com\nBcc: victim@example.com"],
    )
    for _ in range(50):
        await asyncio.sleep(0.01)
        if sent:
            break

    assert "\n" not in sent["cc"][0]
    assert sent["cc"] == ["admin@example.com Bcc: victim@example.com"]


async def test_cc_reaches_the_resend_payload(monkeypatch):
    monkeypatch.setattr(settings, "resend_api_key", "re_test")
    sent: dict = {}

    def capture(payload):
        sent.update(payload)
        return 200, "{}"

    monkeypatch.setattr(email, "_post_resend", capture)

    await email.send(
        "host@thinkbridge.in", "Subject", "<p>hi</p>", cc=["office.admin@example.com"]
    )
    for _ in range(50):
        await asyncio.sleep(0.01)
        if sent:
            break

    assert sent["cc"] == ["office.admin@example.com"]


def test_cc_reaches_the_smtp_message():
    """`_message` is the pure function both transports build from -- the SMTP path
    (`_via_smtp`) sends whatever headers land on this message, unmocked, so proving
    the header is present here proves the SMTP path carries it without inventing a
    new aiosmtplib-mocking harness this suite has never needed before."""
    msg = email._message(
        "host@thinkbridge.in", "Subject", "<p>hi</p>", None, None,
        cc=["office.admin@example.com"],
    )
    assert msg["Cc"] == "office.admin@example.com"


async def test_send_host_visit_notice_has_no_login_only_link(db, monkeypatch):
    """The recipient has no dashboard account -- a "Review the request" button
    would dead-end at a sign-in page, so this email must not have one.

    Takes `db` unlike its neighbours: it is the first test here to call a template
    function rather than send() directly, and every subject line goes through
    _subject -> models.site(), which builds a Beanie document. Without init_beanie
    that raises CollectionWasNotInitialized before a single assertion is reached.
    """
    monkeypatch.setattr(settings, "resend_api_key", "re_test")
    sent: dict = {}
    monkeypatch.setattr(email, "_post_resend", lambda payload: (sent.update(payload), (200, "{}"))[1])

    await email.send_host_visit_notice(
        "host@thinkbridge.in",
        ["office.admin@example.com"],
        "Ada Lovelace",
        "10 Aug 2026, 14:30",
        "Grace Hopper",
    )
    for _ in range(50):
        await asyncio.sleep(0.01)
        if sent:
            break

    assert "Ada Lovelace" in sent["html"]
    assert "Grace Hopper" in sent["html"]
    assert sent["cc"] == ["office.admin@example.com"]
    assert "href" not in sent["html"]
