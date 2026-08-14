"""Mirrors test_email.py's shape: delivery never blocks the caller, and a failure
is logged rather than raised."""

import asyncio
import json

from app.config import settings
from app.services import teams


async def _settle():
    for _ in range(50):
        await asyncio.sleep(0.01)


async def test_no_op_and_logged_when_no_webhook_is_configured(monkeypatch, caplog):
    monkeypatch.setattr(settings, "teams_webhook_url", "")
    assert await teams.notify_checkin("Ada Lovelace", "Hema Rao") is False
    assert "TEAMS NOT SENT" in caplog.text


async def test_new_request_card_carries_the_visitor_department_and_link(monkeypatch):
    monkeypatch.setattr(settings, "teams_webhook_url", "https://example.com/webhook")
    posted: dict = {}

    def capture(card):
        posted.update(card)

    monkeypatch.setattr(teams, "_post", capture)

    assert await teams.notify_new_request(
        "Ada Lovelace", "HR", "10 Aug 2026, 14:30", "https://app.example.com/submissions/1"
    ) is True
    await _settle()

    body = json.dumps(posted)
    assert "Ada Lovelace" in body
    assert "HR" in body
    assert "https://app.example.com/submissions/1" in body


async def test_checkin_card_has_no_action_link(monkeypatch):
    """There is nothing to act on for an arrival -- a card with a dead button reads
    as broken."""
    monkeypatch.setattr(settings, "teams_webhook_url", "https://example.com/webhook")
    posted: dict = {}
    monkeypatch.setattr(teams, "_post", lambda card: posted.update(card))

    await teams.notify_checkin("Ada Lovelace", "Hema Rao")
    await _settle()

    assert "actions" not in posted


async def test_a_failed_post_is_logged_and_not_raised(monkeypatch, caplog):
    monkeypatch.setattr(settings, "teams_webhook_url", "https://example.com/webhook")

    def broken(_card):
        raise RuntimeError("boom")

    monkeypatch.setattr(teams, "_post", broken)

    assert await teams.notify_checkin("Ada Lovelace", "Hema Rao") is True
    await _settle()

    assert "teams post failed" in caplog.text
    assert "boom" in caplog.text
