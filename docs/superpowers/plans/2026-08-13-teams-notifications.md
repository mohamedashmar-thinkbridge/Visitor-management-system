# Microsoft Teams Notifications Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Mirror three existing staff-facing notifications (new request, checked-in, unlisted-host) into one shared Microsoft Teams chat, on a super-admin-controlled toggle, with the webhook URL kept as a server-side secret rather than a Settings field.

**Architecture:** A new `services/teams.py`, built on the same fire-and-forget/bounded-timeout/log-don't-raise shape as `services/email.py`, POSTs a plain Adaptive Card to `settings.teams_webhook_url`. `services/notify.py`'s three `announce_*` functions — already the single place that decides "who gets told" — each gain one guarded call to it. No new permission logic, no new abuse controls, no new dependency.

**Tech Stack:** FastAPI backend, Next.js/React frontend, pytest, stdlib `urllib` (no new HTTP client).

**Spec:** `docs/superpowers/specs/2026-08-13-teams-notifications-design.md`

**Depends on:** `docs/superpowers/plans/2026-08-13-unlisted-host-requests.md` (this plan's Task 3 calls `notify.announce_unlisted_host`, added there — implement that plan first).

---

### Task 1: `teams_enabled` toggle, `teams_webhook_url` env var, and the API surface

**Files:**
- Modify: `backend/app/config.py`
- Modify: `backend/.env.example`
- Modify: `backend/app/models.py` (`NotificationSettings`)
- Modify: `backend/app/schemas.py` (`NotificationSettingsOut`, `NotificationSettingsIn`)
- Modify: `backend/app/routers/notifications.py` (`_out`)
- Test: `backend/tests/test_api.py`

- [ ] **Step 1: Write the failing test**

Add to `backend/tests/test_api.py`, right after
`test_office_admin_and_domain_list_are_editable_by_a_super_admin` (added by the
unlisted-host plan):

```python
async def test_teams_toggle_is_editable_and_reports_whether_a_webhook_is_configured(
    admin, monkeypatch
):
    monkeypatch.setattr(settings, "teams_webhook_url", "")
    unconfigured = await admin.get("/notifications/settings")
    assert unconfigured.json()["teams_configured"] is False
    assert unconfigured.json()["teams_enabled"] is False

    saved = await admin.patch("/notifications/settings", json={"teams_enabled": True})
    assert saved.status_code == 200, saved.text
    assert saved.json()["teams_enabled"] is True

    monkeypatch.setattr(settings, "teams_webhook_url", "https://example.com/webhook")
    configured = await admin.get("/notifications/settings")
    assert configured.json()["teams_configured"] is True
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && uv run pytest tests/test_api.py::test_teams_toggle_is_editable_and_reports_whether_a_webhook_is_configured -v`
Expected: FAIL — `teams_enabled`/`teams_configured` are not recognised fields yet, and
`settings.teams_webhook_url` does not exist (`AttributeError` from `monkeypatch.setattr`
on a nonexistent attribute).

- [ ] **Step 3: Add the config setting**

In `backend/app/config.py`, add this field right after `email_from_name: str = "Visitor Desk"`:

```python
    email_from: str = "noreply@example.com"
    email_from_name: str = "Visitor Desk"

    # Microsoft Teams. A webhook URL is a bearer credential -- anyone holding it can
    # post into that chat -- so it follows the same rule as RESEND_API_KEY/SMTP_*:
    # deploy-time only, never in the database. NotificationSettings.teams_enabled
    # (Settings screen, super admin) is the actual on/off switch a deployment uses
    # day to day; this only says whether posting is *possible* at all.
    teams_webhook_url: str = ""
```

- [ ] **Step 4: Document it in `.env.example`**

In `backend/.env.example`, add this block right after the existing `EMAIL_FROM_NAME=Visitor Desk`
line (which sits at the end of the "--- Email ---" section):

```
EMAIL_FROM_NAME=Visitor Desk

# --- Microsoft Teams (optional) ---
# A webhook URL for one Teams chat or channel -- get one from Teams: open the chat,
# "+" > Workflows > "Post to a channel when a webhook request is received" (or the
# equivalent chat template), and paste the URL it gives you here. Settings > Emails,
# super admin only, turns delivery on/off -- the URL itself stays here, same reasoning
# as RESEND_API_KEY above: a sending credential in the database is a credential in
# every backup of it.
TEAMS_WEBHOOK_URL=
```

- [ ] **Step 5: Add the model field**

In `backend/app/models.py`, inside `class NotificationSettings`, replace:

```python
    # Domains an ad-hoc host email may use. A visitor cannot be trusted to only ever
    # name a real colleague, so this is an allow-list, not a warning.
    allowed_host_email_domains: list[str] = ["thinkbridge.in", "thinkbridge.com"]

    updated_at: datetime = Field(default_factory=utcnow)
```

with:

```python
    # Domains an ad-hoc host email may use. A visitor cannot be trusted to only ever
    # name a real colleague, so this is an allow-list, not a warning.
    allowed_host_email_domains: list[str] = ["thinkbridge.in", "thinkbridge.com"]

    # Whether the three staff-facing notifications also post to the configured Teams
    # chat. Independent of whether a webhook URL is actually set (settings.teams_webhook_url)
    # -- see services/teams.py, which no-ops and logs rather than raising when it isn't.
    teams_enabled: bool = False

    updated_at: datetime = Field(default_factory=utcnow)
```

- [ ] **Step 6: Update the schemas**

In `backend/app/schemas.py`, replace:

```python
class NotificationSettingsOut(BaseModel):
    """Which of the six automated emails the platform sends, and the unlisted-host
    configuration alongside them."""

    notify_visitor_on_request: bool
    notify_visitor_on_decision: bool
    notify_department_admins: bool
    notify_super_admins: bool
    notify_host_on_checkin: bool
    notify_host_email_on_request: bool
    office_admin_user_id: str | None = None
    allowed_host_email_domains: list[str]
    updated_at: datetime
    updated_by_email: str | None = None
    # Read-only, so the screen can say "nothing will send" rather than let a super
    # admin toggle switches that do nothing because no provider key is set.
    email_configured: bool


class NotificationSettingsIn(BaseModel):
    """Every field optional: the screen PATCHes one control at a time."""

    notify_visitor_on_request: bool | None = None
    notify_visitor_on_decision: bool | None = None
    notify_department_admins: bool | None = None
    notify_super_admins: bool | None = None
    notify_host_on_checkin: bool | None = None
    notify_host_email_on_request: bool | None = None
    office_admin_user_id: str | None = None
    allowed_host_email_domains: list[str] | None = None
```

with:

```python
class NotificationSettingsOut(BaseModel):
    """Which of the six automated emails the platform sends, the unlisted-host
    configuration, and whether the same three staff-facing events also post to
    Microsoft Teams."""

    notify_visitor_on_request: bool
    notify_visitor_on_decision: bool
    notify_department_admins: bool
    notify_super_admins: bool
    notify_host_on_checkin: bool
    notify_host_email_on_request: bool
    office_admin_user_id: str | None = None
    allowed_host_email_domains: list[str]
    teams_enabled: bool
    updated_at: datetime
    updated_by_email: str | None = None
    # Read-only, so the screen can say "nothing will send" rather than let a super
    # admin toggle switches that do nothing because no provider key is set.
    email_configured: bool
    # Read-only, same reasoning: whether TEAMS_WEBHOOK_URL is set server-side. Never
    # the URL itself.
    teams_configured: bool


class NotificationSettingsIn(BaseModel):
    """Every field optional: the screen PATCHes one control at a time."""

    notify_visitor_on_request: bool | None = None
    notify_visitor_on_decision: bool | None = None
    notify_department_admins: bool | None = None
    notify_super_admins: bool | None = None
    notify_host_on_checkin: bool | None = None
    notify_host_email_on_request: bool | None = None
    office_admin_user_id: str | None = None
    allowed_host_email_domains: list[str] | None = None
    teams_enabled: bool | None = None
```

- [ ] **Step 7: Update the router's `_out`**

In `backend/app/routers/notifications.py`, replace:

```python
def _out(s: NotificationSettings) -> NotificationSettingsOut:
    return NotificationSettingsOut(
        notify_visitor_on_request=s.notify_visitor_on_request,
        notify_visitor_on_decision=s.notify_visitor_on_decision,
        notify_department_admins=s.notify_department_admins,
        notify_super_admins=s.notify_super_admins,
        notify_host_on_checkin=s.notify_host_on_checkin,
        notify_host_email_on_request=s.notify_host_email_on_request,
        office_admin_user_id=s.office_admin_user_id,
        allowed_host_email_domains=s.allowed_host_email_domains,
        updated_at=s.updated_at,
        updated_by_email=s.updated_by_email,
        email_configured=settings.mail_provider is not None,
    )
```

with:

```python
def _out(s: NotificationSettings) -> NotificationSettingsOut:
    return NotificationSettingsOut(
        notify_visitor_on_request=s.notify_visitor_on_request,
        notify_visitor_on_decision=s.notify_visitor_on_decision,
        notify_department_admins=s.notify_department_admins,
        notify_super_admins=s.notify_super_admins,
        notify_host_on_checkin=s.notify_host_on_checkin,
        notify_host_email_on_request=s.notify_host_email_on_request,
        office_admin_user_id=s.office_admin_user_id,
        allowed_host_email_domains=s.allowed_host_email_domains,
        teams_enabled=s.teams_enabled,
        updated_at=s.updated_at,
        updated_by_email=s.updated_by_email,
        email_configured=settings.mail_provider is not None,
        teams_configured=bool(settings.teams_webhook_url),
    )
```

- [ ] **Step 8: Run test to verify it passes**

Run: `cd backend && uv run pytest tests/test_api.py::test_teams_toggle_is_editable_and_reports_whether_a_webhook_is_configured -v`
Expected: PASS

- [ ] **Step 9: Run the full backend suite**

Run: `cd backend && uv run pytest -q`
Expected: all passing.

- [ ] **Step 10: Commit**

```bash
cd backend
git add app/config.py .env.example app/models.py app/schemas.py app/routers/notifications.py tests/test_api.py
git commit -m "feat: teams_enabled toggle and TEAMS_WEBHOOK_URL config"
```

---

### Task 2: `services/teams.py`

**Files:**
- Create: `backend/app/services/teams.py`
- Test: `backend/tests/test_teams.py`

- [ ] **Step 1: Write the failing tests**

Create `backend/tests/test_teams.py`:

```python
"""Mirrors test_email.py's shape: delivery never blocks the caller, and a failure
is logged rather than raised."""

import asyncio
import json

import pytest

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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && uv run pytest tests/test_teams.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.services.teams'`

- [ ] **Step 3: Write the module**

Create `backend/app/services/teams.py`:

```python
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
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && uv run pytest tests/test_teams.py -v`
Expected: PASS

- [ ] **Step 5: Run the full backend suite**

Run: `cd backend && uv run pytest -q`
Expected: all passing (this task adds a new, self-contained module with no callers yet).

- [ ] **Step 6: Commit**

```bash
cd backend
git add app/services/teams.py tests/test_teams.py
git commit -m "feat: services/teams.py -- Adaptive Card delivery to a Teams webhook"
```

---

### Task 3: Wire Teams into `notify.py`

**Files:**
- Modify: `backend/app/services/notify.py`
- Test: `backend/tests/test_api.py`

- [ ] **Step 1: Write the failing tests**

Add to `backend/tests/test_api.py`, right after `test_unlisted_host_gets_a_notice_cc_to_the_office_admin`
(added by the unlisted-host plan):

```python
@pytest.fixture
def teams_capture(monkeypatch):
    """Captured Teams cards, in post order -- same idea as the `mailbox` fixture,
    for the other channel."""
    posted: list[dict] = []

    def capture(card):
        posted.append(card)

    from app.services import teams

    monkeypatch.setattr(teams, "_post", capture)
    return posted


async def _settle_teams():
    for _ in range(50):
        await asyncio.sleep(0.01)


async def test_new_request_posts_to_teams_when_enabled(
    public, admin, seeded, depts, teams_capture, monkeypatch
):
    monkeypatch.setattr(settings, "teams_webhook_url", "https://example.com/webhook")
    await admin.patch("/notifications/settings", json={"teams_enabled": True})

    await _request_from_visitor(public, seeded, depts)
    await _settle_teams()

    assert any("Ada Lovelace" in json.dumps(card) for card in teams_capture)


async def test_no_teams_post_when_disabled(public, seeded, depts, teams_capture, monkeypatch):
    monkeypatch.setattr(settings, "teams_webhook_url", "https://example.com/webhook")
    # teams_enabled defaults to False -- deliberately not toggled on here.

    await _request_from_visitor(public, seeded, depts)
    await _settle_teams()

    assert teams_capture == []


async def test_checkin_posts_to_teams_when_enabled(
    public, hr, admin, seeded, depts, teams_capture, monkeypatch
):
    monkeypatch.setattr(settings, "teams_webhook_url", "https://example.com/webhook")
    await admin.patch("/notifications/settings", json={"teams_enabled": True})

    body = await _request_from_visitor(
        public, seeded, depts, approver_name="Hema Rao", visit_date=_today_local()
    )
    await hr.post(f"/submissions/{body['id']}/approve", json={"allowed_minutes": 90})
    teams_capture.clear()

    await public.post("/public/visit/check-in", json={"code": body["reference"]})
    await _settle_teams()

    assert any("Ada Lovelace" in json.dumps(card) for card in teams_capture)


async def test_unlisted_host_posts_to_teams_when_enabled(
    public, admin, seeded, depts, teams_capture, monkeypatch
):
    monkeypatch.setattr(settings, "teams_webhook_url", "https://example.com/webhook")
    users = (await admin.get("/users")).json()
    office_admin_id = next(u["id"] for u in users if u["email"] == "admin@example.com")
    await admin.patch(
        "/notifications/settings",
        json={"office_admin_user_id": office_admin_id, "teams_enabled": True},
    )

    await public.post(
        "/public/submissions",
        json={
            "template_id": str(seeded.id),
            "requested_host_email": "grace.hopper@thinkbridge.in",
            "data": VALID_VISITOR,
        },
    )
    await _settle_teams()

    assert any("grace.hopper@thinkbridge.in" in json.dumps(card) for card in teams_capture)
```

Neither `json` nor `asyncio` is yet imported in `test_api.py` (it currently starts with
`import io`). Replace:

```python
import io
from datetime import UTC, datetime, timedelta
from pathlib import Path
```

with:

```python
import asyncio
import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
```

`_today_local` and `_request_from_visitor` are the existing helpers already used by the
check-in tests earlier in the file.

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && uv run pytest tests/test_api.py -k "posts_to_teams or no_teams_post" -v`
Expected: FAIL — every assertion on `teams_capture` fails because nothing in
`notify.py` calls into `services.teams` yet, so the list stays empty in every case.

- [ ] **Step 3: Wire `announce_new_request`**

In `backend/app/services/notify.py`, replace the import line:

```python
from app.services import email
```

with:

```python
from app.services import email, teams
```

Replace `announce_new_request`'s tail:

```python
    # Concurrently, because the visitor is sitting on the submit button waiting for
    # this: four admins in series is four SMTP round trips added to their POST.
    await asyncio.gather(
        *(
            email.send_request_alert(
                address,
                person.full_name,
                visitor,
                submission.department_name,
                when,
                review_url,
            )
            for address, person in recipients.items()
        )
    )
    return len(recipients)
```

with:

```python
    # Concurrently, because the visitor is sitting on the submit button waiting for
    # this: four admins in series is four SMTP round trips added to their POST.
    await asyncio.gather(
        *(
            email.send_request_alert(
                address,
                person.full_name,
                visitor,
                submission.department_name,
                when,
                review_url,
            )
            for address, person in recipients.items()
        )
    )
    if prefs.teams_enabled:
        await teams.notify_new_request(visitor, submission.department_name, when, review_url)
    return len(recipients)
```

- [ ] **Step 4: Wire `announce_checkin`**

In `backend/app/services/notify.py`, replace `announce_checkin` (as left by the
unlisted-host plan):

```python
async def announce_checkin(submission: FormSubmission) -> int:
    """Email the host this visitor picked, the moment they check in. Returns how many
    messages went out (0, 1, or 2 -- a registered approver and an ad-hoc host email
    are mutually exclusive on one submission, so it is never both at once, but the
    return value stays a count rather than a bool for the same reason `announce_new_request`'s
    does).

    A template with its own free-text `host` answer (see services.visits.host_of)
    names somebody with no address to send to either way, so that case stays a no-op.
    """
    prefs = await current()
    if not prefs.notify_host_on_checkin:
        return 0
    visitor = first_value(submission.template_snapshot, submission.data, "text") or "A visitor"
    sent = 0
    if submission.requested_approver_id:
        host = await User.get(submission.requested_approver_id)
        if host and host.is_active:
            await email.send_checkin_alert(host.email, host.full_name, visitor)
            sent += 1
    if submission.requested_host_email:
        await email.send_checkin_alert(
            submission.requested_host_email, "there", visitor
        )
        sent += 1
    return sent
```

with:

```python
async def announce_checkin(submission: FormSubmission) -> int:
    """Email the host this visitor picked, the moment they check in. Returns how many
    messages went out (0, 1, or 2 -- a registered approver and an ad-hoc host email
    are mutually exclusive on one submission, so it is never both at once, but the
    return value stays a count rather than a bool for the same reason `announce_new_request`'s
    does).

    A template with its own free-text `host` answer (see services.visits.host_of)
    names somebody with no address to send to either way, so that case stays a no-op.
    """
    prefs = await current()
    if not prefs.notify_host_on_checkin:
        return 0
    visitor = first_value(submission.template_snapshot, submission.data, "text") or "A visitor"
    sent = 0
    if submission.requested_approver_id:
        host = await User.get(submission.requested_approver_id)
        if host and host.is_active:
            await email.send_checkin_alert(host.email, host.full_name, visitor)
            sent += 1
    if submission.requested_host_email:
        await email.send_checkin_alert(
            submission.requested_host_email, "there", visitor
        )
        sent += 1
    if prefs.teams_enabled:
        # Denormalised names already on the submission -- no second User lookup
        # needed just to label a chat message.
        host_label = submission.requested_approver_name or submission.requested_host_email or "their host"
        await teams.notify_checkin(visitor, host_label)
    return sent
```

- [ ] **Step 5: Wire `announce_unlisted_host`**

In `backend/app/services/notify.py`, replace `announce_unlisted_host`'s tail:

```python
    visitor = first_value(submission.template_snapshot, submission.data, "text") or "A visitor"
    when = _when(submission)
    await email.send_host_visit_notice(
        submission.requested_host_email,
        [office_admin.email],
        visitor,
        when,
        office_admin.full_name,
    )
    return 1
```

with:

```python
    visitor = first_value(submission.template_snapshot, submission.data, "text") or "A visitor"
    when = _when(submission)
    await email.send_host_visit_notice(
        submission.requested_host_email,
        [office_admin.email],
        visitor,
        when,
        office_admin.full_name,
    )
    if prefs.teams_enabled:
        review_url = f"{settings.public_app_url.rstrip('/')}/submissions/{submission.id}"
        await teams.notify_unlisted_host(visitor, submission.requested_host_email, when, review_url)
    return 1
```

(`settings` is already imported at the top of `notify.py` -- it is used the same way
a few lines above, in `announce_new_request`.)

- [ ] **Step 6: Run tests to verify they pass**

Run: `cd backend && uv run pytest tests/test_api.py -k "posts_to_teams or no_teams_post" -v`
Expected: PASS

- [ ] **Step 7: Run the full backend suite**

Run: `cd backend && uv run pytest -q`
Expected: all passing. In particular, every existing notification test that does not
touch `teams_enabled` (which defaults to `False`) must still pass unchanged --
`prefs.teams_enabled` is `False` by default, so none of the three new `if` branches
fire for them.

- [ ] **Step 8: Commit**

```bash
cd backend
git add app/services/notify.py tests/test_api.py
git commit -m "feat: mirror new-request/checkin/unlisted-host notifications to Teams"
```

---

### Task 4: Frontend types and API

**Files:**
- Modify: `frontend/lib/types.ts`

- [ ] **Step 1: Extend `NotificationSettings`**

In `frontend/lib/types.ts`, this type was already extended by the unlisted-host plan
to include `notify_host_email_on_request`, `office_admin_user_id`, and
`allowed_host_email_domains`. Replace:

```typescript
export type NotificationSettings = {
  notify_visitor_on_request: boolean;
  notify_visitor_on_decision: boolean;
  notify_department_admins: boolean;
  notify_super_admins: boolean;
  notify_host_on_checkin: boolean;
  notify_host_email_on_request: boolean;
  office_admin_user_id: string | null;
  allowed_host_email_domains: string[];
  updated_at: string;
  updated_by_email: string | null;
  /** False when no mail provider key is set: the toggles are live, but nothing leaves
   * the server. The screen says so rather than letting someone flip five switches
   * and wonder why no mail arrived. */
  email_configured: boolean;
};
```

with:

```typescript
export type NotificationSettings = {
  notify_visitor_on_request: boolean;
  notify_visitor_on_decision: boolean;
  notify_department_admins: boolean;
  notify_super_admins: boolean;
  notify_host_on_checkin: boolean;
  notify_host_email_on_request: boolean;
  office_admin_user_id: string | null;
  allowed_host_email_domains: string[];
  teams_enabled: boolean;
  updated_at: string;
  updated_by_email: string | null;
  /** False when no mail provider key is set: the toggles are live, but nothing leaves
   * the server. The screen says so rather than letting someone flip five switches
   * and wonder why no mail arrived. */
  email_configured: boolean;
  /** False when no TEAMS_WEBHOOK_URL is set server-side. Never the URL itself --
   * that stays a deploy-time secret, same reasoning as email_configured above. */
  teams_configured: boolean;
};
```

No change needed in `frontend/lib/api.ts` -- `notificationSettings`/
`updateNotificationSettings` are already generic over this type.

- [ ] **Step 2: Commit**

```bash
cd frontend
git add lib/types.ts
git commit -m "feat: frontend NotificationSettings type carries the Teams fields"
```

---

### Task 5: Settings page — Microsoft Teams section

**Files:**
- Modify: `frontend/app/(app)/settings/page.tsx`

- [ ] **Step 1: Add the section**

In `frontend/app/(app)/settings/page.tsx`, add a new section function after
`EmailSection` (right before the `// --- 2. Emails ---` block's closing, i.e. directly
after `EmailSection`'s closing `}` and before the `ToggleCard` function definition --
place it as its own top-level function anywhere in that file; here it is shown
immediately after `EmailSection`):

```typescript
// --- 2b. Microsoft Teams --------------------------------------------------------

function TeamsSection({ canEdit }: { canEdit: boolean }) {
  const queryClient = useQueryClient();
  const [failure, setFailure] = useState<string | null>(null);

  const { data, isLoading, error } = useQuery<NotificationSettings>({
    queryKey: ["notification-settings"],
    queryFn: api.notificationSettings,
  });

  const update = useMutation({
    mutationFn: (changes: Partial<NotificationSettings>) => api.updateNotificationSettings(changes),
    onSuccess: (fresh) => {
      setFailure(null);
      queryClient.setQueryData(["notification-settings"], fresh);
    },
    onError: (mutationError) =>
      setFailure(mutationError instanceof Error ? mutationError.message : "Could not save"),
  });

  return (
    <Section
      title="Microsoft Teams"
      blurb="Mirrors three of the notifications above into one shared Teams chat: a new
        request awaiting approval, a visitor checking in, and an unlisted host being
        named."
    >
      {failure && <Alert>{failure}</Alert>}
      {error && <Alert>{(error as Error).message}</Alert>}
      {isLoading && <Spinner label="Loading Teams settings" />}

      {data &&
        (data.teams_configured ? (
          <Alert tone="success">Teams delivery is configured. The switch below is live.</Alert>
        ) : (
          <Alert tone="warning">
            <span className="font-semibold">Nothing will post to Teams.</span> No webhook URL
            is set up on the server. Ask your technical team to add one -- this can&apos;t be
            turned on from this screen, on purpose: a webhook URL is a credential, same as a
            mail provider key.
          </Alert>
        ))}

      {data && (
        <Card className="p-0">
          <label
            className={
              canEdit
                ? "flex cursor-pointer items-start gap-4 p-5 transition-colors hover:bg-lavender/40"
                : "flex items-start gap-4 p-5"
            }
          >
            <input
              type="checkbox"
              className="mt-0.5 h-5 w-5 shrink-0 rounded accent-brand-600 enabled:cursor-pointer"
              checked={data.teams_enabled}
              disabled={!canEdit || update.isPending}
              onChange={(event) => update.mutate({ teams_enabled: event.target.checked })}
            />
            <span className="min-w-0">
              <span className="block font-semibold text-ink">Post to the Teams chat</span>
              <span className="mt-1 block text-sm text-ink-soft">
                Covers the same three events regardless of the per-email toggles above --
                switching an email off does not stop its Teams post, and vice versa.
              </span>
            </span>
          </label>
        </Card>
      )}
      {data && <LastChanged by={data.updated_by_email} at={data.updated_at} />}
    </Section>
  );
}
```

- [ ] **Step 2: Render it**

In `frontend/app/(app)/settings/page.tsx`, find the top-level `SettingsPage` component.
Replace:

```typescript
      <SiteSection canEdit={canEdit} />
      <EmailSection canEdit={canEdit} />
      <PhotoSection canEdit={canEdit} />
      <AbuseSection canEdit={canEdit} />
```

with:

```typescript
      <SiteSection canEdit={canEdit} />
      <EmailSection canEdit={canEdit} />
      <TeamsSection canEdit={canEdit} />
      <PhotoSection canEdit={canEdit} />
      <AbuseSection canEdit={canEdit} />
```

- [ ] **Step 3: Manual verification**

Use the `run` skill to start the dev servers, sign in as the seeded super admin, go to
Settings:
1. Confirm a new "Microsoft Teams" section appears between Emails and Visitor photos,
   showing the "nothing will post" warning (no `TEAMS_WEBHOOK_URL` set locally).
2. Toggle "Post to the Teams chat" on and off, confirm it saves (no explicit Save
   button, matches the existing toggle pattern) and `LastChanged` updates.
3. (Optional, needs a real Teams webhook URL) Set `TEAMS_WEBHOOK_URL` in
   `backend/.env`, restart the API, confirm the banner switches to "Teams delivery is
   configured," submit a visitor request with the toggle on, and confirm a card
   arrives in the configured Teams chat.

- [ ] **Step 4: Commit**

```bash
cd frontend
git add app/\(app\)/settings/page.tsx
git commit -m "feat: Microsoft Teams section in Settings"
```

---

## Summary of files touched

Backend: `app/config.py`, `.env.example`, `app/models.py`, `app/schemas.py`,
`app/routers/notifications.py`, `app/services/teams.py` (new),
`app/services/notify.py`, `tests/test_api.py`, `tests/test_teams.py` (new).

Frontend: `lib/types.ts`, `app/(app)/settings/page.tsx`.

No new dependencies (stdlib `urllib`, same as `services/email.py`'s Resend path).
