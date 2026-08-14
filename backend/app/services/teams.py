"""Microsoft Teams: a plain Adaptive Card, POSTed to one configured webhook.

Mirrors services/email.py's shape on purpose -- same fire-and-forget background
task, same bounded timeout, same "never raise into the caller's path" contract. A
Teams outage must cost a member of staff a missed chat message, never a visitor's
request.

The webhook URL is a bearer credential, so it lives in settings.teams_webhook_url
(TEAMS_WEBHOOK_URL, deploy-time only) rather than the database -- see config.py.
services/notify.py checks NotificationSettings.teams_enabled before ever calling into
this module; nothing here reads that document, which is what keeps this module free
of a circular import back to notify.py.
"""

import asyncio
import json
import logging
import urllib.request

from app.config import settings

log = logging.getLogger(__name__)

DELIVERY_TIMEOUT_SECONDS = 15
# Strong references to in-flight deliveries -- same reasoning as email._pending: an
# unawaited task is free for the event loop to garbage-collect before it sends.
_pending: set[asyncio.Task] = set()


def _card(title: str, facts: list[tuple[str, str]], action_url: str | None = None) -> dict:
    """One Adaptive Card: a bold title, a fact table, and an optional single button.
    No emoji, no filler -- the same tone as the platform's emails."""
    card: dict = {
        "type": "AdaptiveCard",
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "version": "1.4",
        "body": [
            {"type": "TextBlock", "text": title, "weight": "Bolder", "size": "Medium", "wrap": True},
            {"type": "FactSet", "facts": [{"title": label, "value": value} for label, value in facts]},
        ],
    }
    if action_url:
        card["actions"] = [{"type": "Action.OpenUrl", "title": "Open in dashboard", "url": action_url}]
    return card


def _post(card: dict) -> None:
    """Blocking POST, run off the event loop by `_guarded` -- see email._post_resend
    for why this is plain urllib rather than a client library."""
    request = urllib.request.Request(
        settings.teams_webhook_url,
        data=json.dumps(card).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    urllib.request.urlopen(request, timeout=DELIVERY_TIMEOUT_SECONDS).read(400)


async def _guarded(card: dict) -> None:
    """Nothing awaits the task this wraps, so an exception here would otherwise
    surface as a bare "Task exception was never retrieved" with nothing to act on."""
    try:
        await asyncio.wait_for(asyncio.to_thread(_post, card), timeout=DELIVERY_TIMEOUT_SECONDS)
    except Exception as exc:  # noqa: BLE001
        log.error("teams post failed: %s", exc)


async def _send(card: dict) -> bool:
    """Returns whether delivery was *accepted for sending*, not whether it arrived --
    same contract as email.send, and for the same reason: nothing waits on this."""
    if not settings.teams_webhook_url:
        log.warning("TEAMS NOT SENT (no TEAMS_WEBHOOK_URL)")
        return False
    task = asyncio.create_task(_guarded(card))
    _pending.add(task)
    task.add_done_callback(_pending.discard)
    return True


async def notify_new_request(
    visitor_name: str, department_name: str | None, when: str | None, review_url: str
) -> bool:
    facts = [("Visitor", visitor_name)]
    if department_name:
        facts.append(("Department", department_name))
    if when:
        facts.append(("Expected", when))
    return await _send(_card("New visit request awaiting approval", facts, review_url))


async def notify_checkin(visitor_name: str, host_name: str) -> bool:
    """No action link -- an arrival is not something anyone approves or reviews."""
    return await _send(_card("Visitor checked in", [("Visitor", visitor_name), ("Host", host_name)]))


async def notify_unlisted_host(
    visitor_name: str, host_email: str, when: str | None, review_url: str
) -> bool:
    facts = [("Visitor", visitor_name), ("Named host", host_email)]
    if when:
        facts.append(("Expected", when))
    return await _send(_card("Unlisted host named, notified directly", facts, review_url))
