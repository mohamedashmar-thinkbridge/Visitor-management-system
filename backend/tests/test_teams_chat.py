"""The one-to-one Teams bot: what the card says, and who is allowed to press it.

Split roughly in half. The first part is the outbound transport, which mirrors
test_teams.py -- delivery never blocks the caller and a failure is logged rather than
raised. The second part is routers/teams_bot.py, and it is the half that matters: that
route approves visitor requests with no session cookie anywhere near it, so every one of
its two controls gets a test that fails if the control is removed.

What is NOT covered here, and cannot be from a test process: that Teams actually renders
Action.Execute, that Bot Framework actually delivers the invoke, and that the proactive
install actually opens a chat. Those need a published app and a public endpoint. The
seam is drawn at our own HTTP boundary -- everything this side of it is real, including
the signature verification, and everything past it is stubbed.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app.config import settings
from app.models import FormSubmission, NotificationSettings, site_zone
from app.routers import teams_bot
from app.services import routing, teams_chat
from tests.conftest import ADMIN, HR_ADMIN, VALID_VISITOR

HOST = "grace.hopper@thinkbridge.in"
STRANGER = "mallory@thinkbridge.in"


async def _settle():
    for _ in range(50):
        await asyncio.sleep(0.01)


@pytest.fixture
def configured(monkeypatch):
    """A deployment with the bot wired up. Values are shaped like the real ones and
    open nothing -- every outbound call is stubbed in the tests that use this."""
    monkeypatch.setattr(settings, "ms_tenant_id", "11111111-1111-1111-1111-111111111111")
    monkeypatch.setattr(settings, "ms_client_id", "22222222-2222-2222-2222-222222222222")
    monkeypatch.setattr(settings, "ms_client_secret", "not-a-real-secret")
    monkeypatch.setattr(settings, "teams_app_external_id", "33333333-3333-3333-3333-333333333333")
    return settings


@pytest.fixture
def cards(monkeypatch, configured):
    """Every card the app tried to deliver, as (host address, card)."""
    delivered: list[tuple[str, dict]] = []

    async def _capture(host_email, card):
        delivered.append((host_email, card))

    monkeypatch.setattr(teams_chat, "_deliver", _capture)
    return delivered


# --- outbound: the card, and never raising into the caller -------------------------


async def test_nothing_is_sent_and_it_is_logged_when_the_bot_is_not_configured(
    monkeypatch, caplog, seeded
):
    monkeypatch.setattr(settings, "teams_app_external_id", "")
    submission = await _unlisted_request(seeded)
    assert teams_chat.notify_host_checkin(HOST, submission) is False
    assert "TEAMS CHAT NOT SENT" in caplog.text


async def test_the_request_card_carries_buttons_that_can_actually_fire(cards, seeded):
    """Action.Execute and version 1.4. A card built at 1.2, or with Action.Submit,
    renders buttons in Teams that look identical and do nothing when pressed -- which
    is the exact failure this whole feature exists to avoid."""
    teams_chat.notify_host_request(HOST, await _unlisted_request(seeded), "https://app/x")
    await _settle()

    _, card = cards[0]
    assert card["version"] == "1.4"
    verbs = {a.get("verb") for a in card["actions"]}
    assert verbs == {teams_chat.APPROVE_VERB, teams_chat.REJECT_VERB, None}
    assert [a["type"] for a in card["actions"]].count("Action.Execute") == 2
    # The note has to be an input on the card, not a second round trip.
    assert any(b.get("id") == "note" for b in card["body"])


async def test_the_request_card_names_the_visit_and_the_reference(cards, seeded):
    submission = await _unlisted_request(seeded)
    teams_chat.notify_host_request(HOST, submission, "https://app/x")
    await _settle()

    facts = next(b for b in cards[0][1]["body"] if b["type"] == "FactSet")["facts"]
    assert {"title": "Expected", "value": "10 Aug 2026, 14:30"} in facts
    assert {"title": "Reference", "value": submission.reference} in facts


async def test_the_checkin_card_has_no_buttons(cards, seeded):
    """Nobody approves a visitor already standing at the desk."""
    teams_chat.notify_host_checkin(HOST, await _unlisted_request(seeded))
    await _settle()
    assert "actions" not in cards[0][1]


async def test_a_failed_delivery_is_logged_and_never_raised(
    monkeypatch, configured, caplog, seeded
):
    async def broken(_host, _card):
        raise RuntimeError("graph is down")

    monkeypatch.setattr(teams_chat, "_deliver", broken)

    assert teams_chat.notify_host_checkin(HOST, await _unlisted_request(seeded)) is True
    await _settle()
    assert "teams chat to" in caplog.text
    assert "graph is down" in caplog.text


async def test_a_host_the_directory_does_not_know_is_logged_not_raised(
    monkeypatch, configured, caplog
):
    """A visitor types the host's address by hand and the domain allow-list only checks
    the domain, so a typo reaches here. The email still went out; this must not explode."""
    async def _no_such_user(_email):
        return None

    monkeypatch.setattr(teams_chat, "user_id_for", _no_such_user)

    await teams_chat._deliver("tpyo@thinkbridge.in", {"type": "AdaptiveCard"})
    assert "no directory user" in caplog.text


# --- the card that is left behind, and correcting it -------------------------------


async def test_a_throttled_install_does_not_stop_the_card_and_installs_are_not_repeated(
    monkeypatch, configured
):
    calls = []

    async def _throttled(method, path, **kwargs):
        calls.append(path)
        return SimpleNamespace(status_code=429, text="TooManyRequests")

    async def _app_id():
        return "app"

    monkeypatch.setattr(teams_chat, "_graph", _throttled)
    monkeypatch.setattr(teams_chat, "_app_id", _app_id)
    await teams_chat._ensure_installed("u1")  # 429 must not raise
    # a confirmed install is remembered, so the throttled endpoint is not hit again
    monkeypatch.setattr(
        teams_chat, "_graph", lambda *a, **k: _ok(calls)
    )
    await teams_chat._ensure_installed("u2")
    await teams_chat._ensure_installed("u2")
    assert calls.count("/users/u2/teamwork/installedApps") == 1


async def _ok(calls):
    calls.append("/users/u2/teamwork/installedApps")
    return SimpleNamespace(status_code=409, text="")


@pytest.fixture
def connector(monkeypatch, configured):
    """Graph and the Bot Connector at the HTTP seam, recording every call.

    Stubbed lower than the `cards` fixture on purpose: these tests are about the message
    id the Connector hands back and the edit that is later sent to it, which is exactly
    what stubbing `_deliver` throws away.
    """
    calls: list[tuple[str, str, dict]] = []

    async def _known_user(_email):
        return "a-directory-id"

    async def _already_installed(_user_id):
        return None

    async def _fake_bot(method, path, **kwargs):
        calls.append((method, path, kwargs.get("json") or {}))
        named = "a:the-hosts-chat" if path == "/v3/conversations" else "the-card-message"
        return SimpleNamespace(status_code=200, content=b"{}", json=lambda: {"id": named})

    monkeypatch.setattr(teams_chat, "user_id_for", _known_user)
    monkeypatch.setattr(teams_chat, "_ensure_installed", _already_installed)
    monkeypatch.setattr(teams_chat, "_bot", _fake_bot)
    return calls


THE_CARD = "/v3/conversations/a%3Athe-hosts-chat/activities/the-card-message"


def _edits(calls) -> list[dict]:
    """The cards that were written over a message already in the chat."""
    return [
        payload["attachments"][0]["content"]
        for method, path, payload in calls
        if method == "PUT" and path == THE_CARD
    ]


async def test_where_the_request_card_landed_is_remembered(connector, seeded):
    """Without the conversation and message ids there is nothing to correct later."""
    submission = await _unlisted_request(seeded)
    teams_chat.notify_host_request(HOST, submission, "https://app/x")
    await _settle()

    saved = await FormSubmission.get(submission.id)
    assert saved.teams_cards == [
        {"conversation": "a:the-hosts-chat", "activity": "the-card-message"}
    ]


async def test_a_card_the_connector_did_not_name_is_delivered_and_not_recorded(
    monkeypatch, connector, seeded
):
    """A message with no id is a card nobody can edit afterwards -- which is the old
    behaviour, not a failure, and must not be recorded as editable."""
    async def _nameless(_method, _path, **_kwargs):
        return SimpleNamespace(status_code=200, content=b"", json=lambda: {})

    monkeypatch.setattr(teams_chat, "_bot", _nameless)
    submission = await _unlisted_request(seeded)
    teams_chat.notify_host_request(HOST, submission, "https://app/x")
    await _settle()

    assert (await FormSubmission.get(submission.id)).teams_cards == []


async def test_tapping_accept_rewrites_the_card_left_in_the_chat(
    anon, seeded, authentic, tapper, connector, mailbox
):
    """The reported bug. The invoke response redraws the card only in the client that
    pressed it, so signing out and back in brought back an answered request with Accept
    and Reject still on it. Editing the stored message is what survives a re-login."""
    submission = await _unlisted_request(seeded)
    teams_chat.notify_host_request(HOST, submission, "https://app/x")
    await _settle()
    connector.clear()

    await anon.post("/teams/messages", json=_tap(submission, teams_chat.APPROVE_VERB))
    await _settle()

    (card,) = _edits(connector)
    assert "Approved" in str(card)
    # The whole point: no buttons left to press a second time.
    assert "actions" not in card


async def test_approving_from_the_dashboard_rewrites_the_card_too(
    admin, seeded, connector, mailbox
):
    """The half that was never redrawn at all: a decision taken on the Requests screen
    left every approver's chat holding a live-looking card for a settled visit."""
    submission = await _unlisted_request(seeded)
    teams_chat.notify_host_request(HOST, submission, "https://app/x")
    await _settle()
    connector.clear()

    response = await admin.post(f"/submissions/{submission.id}/approve", json={})
    assert response.status_code == 200
    await _settle()

    (card,) = _edits(connector)
    assert "Approved" in str(card)
    assert "actions" not in card


async def test_rejecting_rewrites_the_card_as_the_rejection(
    admin, seeded, connector, mailbox
):
    submission = await _unlisted_request(seeded)
    teams_chat.notify_host_request(HOST, submission, "https://app/x")
    await _settle()
    connector.clear()

    assert (
        await admin.post(f"/submissions/{submission.id}/reject", json={})
    ).status_code == 200
    await _settle()

    (card,) = _edits(connector)
    assert "Rejected" in str(card)


async def test_a_decision_on_a_visit_with_no_card_edits_nothing(admin, seeded, connector):
    """Most visits have no Teams card at all -- the switch is off, or the bot was never
    configured. A decision must not go looking for one."""
    submission = await _unlisted_request(seeded)

    assert (
        await admin.post(f"/submissions/{submission.id}/reject", json={})
    ).status_code == 200
    await _settle()

    assert _edits(connector) == []


async def test_an_edit_that_fails_is_logged_and_never_raised(
    monkeypatch, admin, seeded, connector, caplog
):
    """A visitor's rejection must not fail because Teams would not take an edit."""
    submission = await _unlisted_request(seeded)
    teams_chat.notify_host_request(HOST, submission, "https://app/x")
    await _settle()

    async def _refused(_method, _path, **_kwargs):
        return SimpleNamespace(status_code=403, text="nope", content=b"", json=lambda: {})

    monkeypatch.setattr(teams_chat, "_bot", _refused)

    assert (
        await admin.post(f"/submissions/{submission.id}/reject", json={})
    ).status_code == 200
    await _settle()
    assert "activity update 403" in caplog.text
    assert (await FormSubmission.get(submission.id)).status == "rejected"


# --- inbound: control one, the request really came from Bot Framework --------------


@pytest.fixture(scope="module")
def signing_key():
    """One RSA key for the module. Bot Framework signs RS256; these tests verify against
    a real signature rather than a stubbed-out check, because a stubbed-out check is
    exactly the bug worth catching here."""
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def bot_jwt(monkeypatch, signing_key, configured):
    """Mints tokens the way Bot Framework would, and points the route's key discovery at
    the matching public key."""
    public = signing_key.public_key()

    async def _fake_jwks():
        return SimpleNamespace(get_signing_key_from_jwt=lambda _t: SimpleNamespace(key=public))

    monkeypatch.setattr(teams_bot, "_jwks_client", _fake_jwks)

    def mint(audience=None, issuer=teams_bot.ISSUER, expires_in=300):
        return jwt.encode(
            {
                "iss": issuer,
                "aud": audience or settings.ms_client_id,
                "exp": datetime.now(UTC) + timedelta(seconds=expires_in),
                "iat": datetime.now(UTC),
            },
            signing_key,
            algorithm="RS256",
        )

    return mint


async def test_an_activity_with_no_token_at_all_is_refused(anon):
    response = await anon.post("/teams/messages", json={"type": "invoke"})
    assert response.status_code == 401


async def test_an_activity_signed_for_a_different_bot_is_refused(anon, bot_jwt):
    """The audience check. A token Bot Framework minted for somebody else's bot is
    genuine, correctly signed and unexpired -- this is the only line that stops it."""
    token = bot_jwt(audience="99999999-9999-9999-9999-999999999999")
    response = await anon.post(
        "/teams/messages", json={"type": "invoke"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 401


async def test_an_activity_from_the_wrong_issuer_is_refused(anon, bot_jwt):
    token = bot_jwt(issuer="https://evil.example.com")
    response = await anon.post(
        "/teams/messages", json={"type": "invoke"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 401


async def test_an_expired_activity_is_refused(anon, bot_jwt):
    token = bot_jwt(expires_in=-60)
    response = await anon.post(
        "/teams/messages", json={"type": "invoke"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 401


async def test_it_fails_closed_when_the_signing_keys_cannot_be_fetched(
    anon, monkeypatch, configured
):
    """Microsoft's metadata endpoint being unreachable must refuse the request, never
    wave it through."""
    async def _broken():
        raise RuntimeError("no network")

    monkeypatch.setattr(teams_bot, "_jwks_client", _broken)

    response = await anon.post(
        "/teams/messages", json={"type": "invoke"}, headers={"Authorization": "Bearer x.y.z"}
    )
    assert response.status_code == 401


async def test_a_valid_token_gets_past_the_gate(anon, bot_jwt):
    """The negative tests above are only meaningful if a good token is actually accepted
    -- otherwise they would pass with the route hardcoded to 401."""
    token = bot_jwt()
    response = await anon.post(
        "/teams/messages",
        json={"type": "message", "text": "thanks"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200


# --- inbound: control two, the presser is who the request names -------------------


@pytest.fixture
def authentic(monkeypatch):
    """Past control one, so a test can be about control two alone."""
    async def _yes(_request):
        return True

    monkeypatch.setattr(teams_bot, "_authentic", _yes)


@pytest.fixture
def tapper(monkeypatch):
    """Who Teams says pressed the button. Returns a setter, because the whole point of
    these tests is that this and the submission's host can disagree."""
    identity = {"email": HOST}

    async def _email_for(_object_id):
        return identity["email"]

    monkeypatch.setattr(teams_chat, "email_for", _email_for)
    return identity


async def _unlisted_request(template):
    return await routing.create_submission(
        template,
        {**VALID_VISITOR},
        [],
        department=None,
        approver=None,
        submitted_by=None,
        submitted_by_email="ada@example.com",
        source="public",
        requested_host_email=HOST,
    )


def _tap(submission, verb, note=None):
    data = {"submission_id": str(submission.id)}
    if note:
        data["note"] = note
    return {
        "type": "invoke",
        "name": "adaptiveCard/action",
        "from": {"aadObjectId": "44444444-4444-4444-4444-444444444444"},
        "value": {"action": {"type": "Action.Execute", "verb": verb, "data": data}},
    }


async def test_the_named_host_can_approve_from_the_card(
    anon, seeded, authentic, tapper, mailbox
):
    submission = await _unlisted_request(seeded)

    response = await anon.post(
        "/teams/messages", json=_tap(submission, teams_chat.APPROVE_VERB)
    )
    assert response.status_code == 200
    assert "Approved" in str(response.json()["value"])

    saved = await FormSubmission.get(submission.id)
    assert saved.status == "approved"
    # No User row behind them, so the address is the whole identity on the record.
    assert saved.reviewed_by_email == HOST
    assert saved.reviewed_by is None
    # The badge is what the visitor is actually waiting for.
    assert saved.badge_blob_path
    assert any(m["to"] == "ada@example.com" and m["attachments"] for m in mailbox)


async def test_a_stranger_cannot_approve_a_request_that_does_not_name_them(
    anon, seeded, authentic, tapper
):
    """The control that matters most. The submission id travels in the card payload and
    a determined user can put a different one there -- so authority comes from the
    identity Teams asserts, never from the payload."""
    submission = await _unlisted_request(seeded)
    tapper["email"] = STRANGER

    response = await anon.post(
        "/teams/messages", json=_tap(submission, teams_chat.APPROVE_VERB)
    )
    assert response.status_code == 200
    # Same wording as a request that does not exist: "not yours" and "not real" must not
    # be distinguishable to somebody probing ids.
    assert "no longer exists" in str(response.json()["value"])

    saved = await FormSubmission.get(submission.id)
    assert saved.status == "pending"
    assert saved.reviewed_by_email is None


async def test_an_admin_of_another_department_gets_no_standing_from_teams(
    anon, seeded, depts, authentic, tapper, mailbox
):
    """Teams is a second door onto the standing somebody already has, never a wider one:
    an ISMS admin cannot decide an HR request here any more than on the Requests screen."""
    from app.models import User

    hr = await User.find_one({"email": "hr@example.com"})
    submission = await routing.create_submission(
        seeded,
        {**VALID_VISITOR},
        [],
        department=depts["hr"],
        approver=hr,
        submitted_by=None,
        submitted_by_email="ada@example.com",
        source="public",
    )
    tapper["email"] = "isms@example.com"

    response = await anon.post(
        "/teams/messages", json=_tap(submission, teams_chat.APPROVE_VERB)
    )
    assert "no longer exists" in str(response.json()["value"])
    assert (await FormSubmission.get(submission.id)).status == "pending"


async def test_the_approver_the_visitor_asked_for_can_decide_from_teams(
    anon, seeded, depts, authentic, tapper, mailbox
):
    from app.models import User

    hr = await User.find_one({"email": "hr@example.com"})
    submission = await routing.create_submission(
        seeded,
        {**VALID_VISITOR},
        [],
        department=depts["hr"],
        approver=hr,
        submitted_by=None,
        submitted_by_email="ada@example.com",
        source="public",
    )
    tapper["email"] = "hr@example.com"

    response = await anon.post(
        "/teams/messages", json=_tap(submission, teams_chat.APPROVE_VERB)
    )
    assert "Approved" in str(response.json()["value"])

    saved = await FormSubmission.get(submission.id)
    assert saved.status == "approved"
    # They do have an account, so the decision carries their user id and their name.
    assert saved.reviewed_by == str(hr.id)
    assert saved.reviewed_by_email == "hr@example.com"


async def test_a_second_tap_reports_the_decision_already_made(
    anon, seeded, authentic, tapper, mailbox
):
    """Teams leaves the card in the chat, so pressing it again is ordinary, not an
    error -- and must not overwrite the first decision."""
    submission = await _unlisted_request(seeded)
    await anon.post("/teams/messages", json=_tap(submission, teams_chat.APPROVE_VERB))

    again = await anon.post("/teams/messages", json=_tap(submission, teams_chat.REJECT_VERB))
    card = again.json()["value"]
    # Redrawn as the decision that stands, details and tint intact -- not as an error,
    # and not as the rejection they just pressed.
    assert card["body"][0]["style"] == "good"
    assert "Approved" in str(card) and "Ada Lovelace" in str(card)

    saved = await FormSubmission.get(submission.id)
    assert saved.status == "approved"


async def test_the_note_typed_on_the_card_lands_on_the_record(
    anon, seeded, authentic, tapper, mailbox
):
    submission = await _unlisted_request(seeded)
    await anon.post(
        "/teams/messages",
        json=_tap(submission, teams_chat.APPROVE_VERB, note="Send them to the 4th floor"),
    )
    saved = await FormSubmission.get(submission.id)
    assert saved.review_note == "Send them to the 4th floor"


async def test_rejecting_from_the_card_tells_the_visitor(
    anon, seeded, authentic, tapper, mailbox
):
    submission = await _unlisted_request(seeded)
    response = await anon.post(
        "/teams/messages", json=_tap(submission, teams_chat.REJECT_VERB, note="Not today")
    )
    assert "Rejected" in str(response.json()["value"])

    saved = await FormSubmission.get(submission.id)
    assert saved.status == "rejected"
    assert saved.review_note == "Not today"
    assert any(m["to"] == "ada@example.com" for m in mailbox)


@pytest.mark.parametrize("bogus", [None, "not-an-object-id", "", 12345])
async def test_a_malformed_submission_id_is_answered_not_crashed(
    anon, seeded, authentic, tapper, bogus
):
    """The payload is chosen by whoever presses the button, so a 500 on a bad id would
    be both a crash and an oracle separating "malformed" from "does not exist"."""
    response = await anon.post(
        "/teams/messages",
        json={
            "type": "invoke",
            "name": "adaptiveCard/action",
            "from": {"aadObjectId": "4444"},
            "value": {
                "action": {"verb": teams_chat.APPROVE_VERB, "data": {"submission_id": bogus}}
            },
        },
    )
    assert response.status_code == 200
    assert "no longer exists" in str(response.json()["value"])


async def test_an_invoke_with_no_asserted_identity_is_refused(anon, seeded, authentic, tapper):
    """No aadObjectId means nothing to authorise against, so there is nothing to do but
    refuse -- the payload's submission id is not standing."""
    submission = await _unlisted_request(seeded)
    activity = _tap(submission, teams_chat.APPROVE_VERB)
    activity["from"] = {}

    response = await anon.post("/teams/messages", json=activity)
    assert "Could not confirm who you are" in str(response.json()["value"])
    assert (await FormSubmission.get(submission.id)).status == "pending"


# --- the switch a super admin owns ------------------------------------------------


async def test_the_host_chat_switch_is_off_until_a_super_admin_turns_it_on(admin):
    read = await admin.get("/notifications/settings")
    assert read.json()["teams_host_chat_enabled"] is False

    saved = await admin.patch(
        "/notifications/settings", json={"teams_host_chat_enabled": True}
    )
    assert saved.status_code == 200
    assert saved.json()["teams_host_chat_enabled"] is True


async def test_a_department_admin_cannot_turn_the_host_chat_on(hr):
    response = await hr.patch(
        "/notifications/settings", json={"teams_host_chat_enabled": True}
    )
    assert response.status_code == 403


async def test_the_switch_is_independent_of_the_shared_channel_one(admin):
    """Two features, two audiences. Turning the noticeboard off must not silence the
    conversation with a host, and vice versa."""
    await admin.patch(
        "/notifications/settings",
        json={"teams_enabled": True, "teams_host_chat_enabled": False},
    )
    row = await NotificationSettings.find_one({})
    assert row.teams_enabled is True and row.teams_host_chat_enabled is False


async def test_the_screen_is_told_whether_the_bot_can_send(admin, configured):
    assert (await admin.get("/notifications/settings")).json()["teams_bot_configured"] is True


async def test_the_screen_is_told_when_the_bot_is_not_set_up(admin, monkeypatch):
    monkeypatch.setattr(settings, "teams_app_external_id", "")
    assert (await admin.get("/notifications/settings")).json()["teams_bot_configured"] is False


# --- the wiring in services/notify.py ---------------------------------------------


async def test_an_unlisted_host_gets_a_card_when_the_switch_is_on(admin, seeded, cards, mailbox):
    await admin.patch(
        "/notifications/settings",
        json={
            "office_admin_email": "reception@thinkbridge.in",
            "teams_host_chat_enabled": True,
        },
    )
    from app.services import notify

    submission = await _unlisted_request(seeded)
    await notify.announce_unlisted_host(submission)
    await _settle()

    assert [address for address, _ in cards] == [HOST]


async def test_no_card_when_the_switch_is_off(admin, seeded, cards, mailbox):
    await admin.patch(
        "/notifications/settings", json={"office_admin_email": "reception@thinkbridge.in"}
    )
    from app.services import notify

    await notify.announce_unlisted_host(await _unlisted_request(seeded))
    await _settle()

    assert cards == []


async def test_the_host_chat_does_not_depend_on_the_host_email_toggle(
    admin, seeded, cards, mailbox
):
    """A site can reasonably want the chat and not the mail. Reading an email switch to
    decide whether a chat message sends would deny them that silently."""
    await admin.patch(
        "/notifications/settings",
        json={
            "office_admin_email": "reception@thinkbridge.in",
            "teams_host_chat_enabled": True,
            "notify_host_email_on_request": False,
        },
    )
    from app.services import notify

    submission = await _unlisted_request(seeded)
    assert await notify.announce_unlisted_host(submission) == 0  # no email
    await _settle()
    assert [address for address, _ in cards] == [HOST]  # but the card went


# --- what the cards actually say ---------------------------------------------------


def _elements(node, kind: str) -> list[dict]:
    """Every element of one type anywhere in a card, however deeply columned.

    The cards nest now -- a photograph and a name sit in two columns of a ColumnSet --
    and a test that walked `body` by index would be asserting the layout rather than
    the content.
    """
    if isinstance(node, dict):
        found = [node] if node.get("type") == kind else []
        for value in node.values():
            found += _elements(value, kind)
        return found
    if isinstance(node, list):
        return [f for item in node for f in _elements(item, kind)]
    return []


async def _today_request(template, host=HOST):
    """A visit scheduled for today at the site's wall clock, which is what /today reads.

    VALID_VISITOR carries a fixed date, and a fixed date stops being today the day
    after it was written.
    """
    return await routing.create_submission(
        template,
        {**VALID_VISITOR, "visit_date": datetime.now(site_zone()).date().isoformat()},
        [],
        department=None,
        approver=None,
        submitted_by=None,
        submitted_by_email="ada@example.com",
        source="public",
        requested_host_email=host,
    )


def _says(text: str) -> dict:
    """A host typing in the chat, rather than pressing a button."""
    return {
        "type": "message",
        "text": text,
        "from": {"aadObjectId": "44444444-4444-4444-4444-444444444444"},
        "conversation": {"id": "a:chat-with-the-host"},
    }


async def test_the_card_leads_with_the_visitor_and_their_company(cards, seeded, mailbox, admin):
    """A host approves by recognising somebody. Their name and where they are from are
    the two things that make that possible, and the FactSet this replaced buried the
    name in a list and left the company off the card entirely."""
    await admin.patch("/notifications/settings", json={"teams_host_chat_enabled": True})
    from app.services import notify

    await notify.announce_unlisted_host(await _unlisted_request(seeded))
    await _settle()

    shown = str(cards[0][1]["body"])
    assert "Ada Lovelace" in shown
    assert "Analytical Engines Ltd" in shown


async def test_no_photograph_is_shown_when_the_link_is_not_one_teams_could_fetch(
    seeded, configured, monkeypatch
):
    """Local-disk storage answers with a relative path only this API can serve. Putting
    it on a card draws a broken image in Teams, which is worse than no image at all."""
    monkeypatch.setattr(
        teams_chat.storage, "signed_url", lambda path, minutes=None: f"/files/local/{path}"
    )
    submission = await _unlisted_request(seeded)
    submission.data["visitor_photo"] = "photos/2026/08/abc.jpg"

    assert _elements(teams_chat.request_card(submission, "https://app/x"), "Image") == []


async def test_the_photograph_rides_on_the_card_when_storage_can_sign_one(
    seeded, configured, monkeypatch
):
    asked: list[int | None] = []

    def _sign(path, minutes=None):
        asked.append(minutes)
        return f"https://blob.example.com/{path}?sig=x"

    monkeypatch.setattr(teams_chat.storage, "signed_url", _sign)
    submission = await _unlisted_request(seeded)
    submission.data["visitor_photo"] = "photos/2026/08/abc.jpg"

    images = _elements(teams_chat.request_card(submission, "https://app/x"), "Image")
    assert [image["url"] for image in images] == [
        "https://blob.example.com/photos/2026/08/abc.jpg?sig=x"
    ]
    # A card outlives the default fifteen-minute SAS by a wide margin, or a host
    # scrolling back to yesterday's approval is looking at a broken face.
    assert asked == [teams_chat.PHOTO_URL_MINUTES]
    assert teams_chat.PHOTO_URL_MINUTES > 24 * 60
    # Square, not the circular "Person" crop: a circle cuts the corners off a phone
    # photograph, which is where the lanyard and often part of the face are.
    assert [image.get("style") for image in images] == [None]


# --- the card that replaces the one that was pressed --------------------------------


async def test_approving_leaves_the_visitor_on_screen_in_green(
    anon, seeded, authentic, tapper, mailbox
):
    """The bug this fixes: the old outcome card collapsed to "Approved.", so the one
    person who had just let a visitor in was the one person who could no longer see who
    was coming or when."""
    submission = await _unlisted_request(seeded)

    response = await anon.post(
        "/teams/messages", json=_tap(submission, teams_chat.APPROVE_VERB)
    )
    card = response.json()["value"]
    shown = str(card)

    assert card["body"][0]["style"] == "good"
    assert "Approved" in shown
    assert HOST in shown  # and who approved it
    assert "Ada Lovelace" in shown and "Analytical Engines Ltd" in shown
    assert "10 Aug 2026, 14:30" in shown  # when they are coming
    assert "badge" in shown
    # Still no buttons: a card that offers Accept again is a card somebody presses twice.
    assert "actions" not in card


async def test_rejecting_leaves_the_same_card_in_red(anon, seeded, authentic, tapper, mailbox):
    submission = await _unlisted_request(seeded)

    response = await anon.post(
        "/teams/messages", json=_tap(submission, teams_chat.REJECT_VERB)
    )
    card = response.json()["value"]

    assert card["body"][0]["style"] == "attention"
    assert "Rejected" in str(card)
    assert "Ada Lovelace" in str(card)


# --- what a host can type ----------------------------------------------------------


async def test_today_answers_with_the_visits_that_name_this_host(
    anon, seeded, authentic, tapper, cards
):
    submission = await _today_request(seeded)

    response = await anon.post("/teams/messages", json=_says("/today"))
    assert response.status_code == 200
    await _settle()

    address, card = cards[0]
    assert address == HOST
    shown = str(card)
    assert "Expected today" in shown
    assert "Ada Lovelace" in shown
    assert submission.reference in shown


async def test_today_shows_nobody_elses_visitors(anon, seeded, authentic, tapper, cards):
    """The read hangs off the identity Teams asserts, exactly as the buttons do. A host
    typing /today must not get the register."""
    await _today_request(seeded)
    tapper["email"] = STRANGER

    await anon.post("/teams/messages", json=_says("/today"))
    await _settle()

    address, card = cards[0]
    assert address == STRANGER
    assert "Ada Lovelace" not in str(card)
    assert "Nobody is expected today" in str(card)


async def test_today_leaves_out_a_visit_that_is_not_today(
    anon, seeded, authentic, tapper, cards
):
    """The window is the whole point of the command -- VALID_VISITOR's fixed date is
    somebody else's day."""
    await _unlisted_request(seeded)

    await anon.post("/teams/messages", json=_says("/today"))
    await _settle()

    assert "Nobody is expected today" in str(cards[0][1])


async def test_history_lists_the_hosts_own_visits_whatever_day_they_were(
    anon, seeded, authentic, tapper, cards
):
    """Not scoped to today, which is the whole difference from /today."""
    await _unlisted_request(seeded)

    await anon.post("/teams/messages", json=_says("history"))
    await _settle()

    shown = str(cards[0][1])
    assert "Your recent visits" in shown
    assert "Ada Lovelace" in shown
    assert "Pending" in shown


async def test_the_list_is_tinted_by_what_happened(
    anon, seeded, authentic, tapper, cards, mailbox
):
    submission = await _unlisted_request(seeded)
    await anon.post("/teams/messages", json=_tap(submission, teams_chat.APPROVE_VERB))
    cards.clear()

    await anon.post("/teams/messages", json=_says("/history"))
    await _settle()

    rows = [b for b in cards[0][1]["body"] if b["type"] == "Container"]
    assert [row.get("style") for row in rows] == ["good"]


async def test_a_super_admin_gets_every_hosts_visits_and_is_told_whose(
    anon, seeded, authentic, tapper, cards
):
    """The one identity these commands widen for. A super admin already reads the whole
    register on the Requests screen, so scoping /today to visits naming them personally
    would answer a question nobody asked -- and a row with no host on it would not say
    whose visitor it is."""
    await _today_request(seeded, host=HOST)
    tapper["email"] = ADMIN[0]

    await anon.post("/teams/messages", json=_says("/today"))
    await _settle()

    address, card = cards[0]
    assert address == ADMIN[0]
    shown = str(card)
    assert "every host" in shown  # the title says which of the two lists this is
    assert "Ada Lovelace" in shown
    assert HOST in shown  # whose visitor she is


async def test_a_department_admin_gets_only_their_own_visits(
    anon, seeded, authentic, tapper, cards
):
    """Not the register. A department admin decides their own department's requests on a
    scoped Requests screen, and a chat command must not be a wider door than that."""
    await _today_request(seeded, host=HOST)
    tapper["email"] = HR_ADMIN[0]

    await anon.post("/teams/messages", json=_says("/today"))
    await _settle()

    card = str(cards[0][1])
    assert "Ada Lovelace" not in card
    assert "Nobody is expected today" in card


async def test_the_help_card_promises_the_list_the_reader_will_actually_get(
    anon, seeded, authentic, tapper, cards
):
    """A card offering "your last 20 visits" to somebody about to be handed every
    host's is a card that lies."""
    tapper["email"] = ADMIN[0]

    await anon.post("/teams/messages", json=_says("hello?"))
    await _settle()

    assert "every host" in str(cards[0][1])


async def test_anything_else_is_answered_with_the_commands(anon, seeded, authentic, tapper, cards):
    """A bot with commands nobody is told about has no commands."""
    await anon.post("/teams/messages", json=_says("hello?"))
    await _settle()

    shown = str(cards[0][1])
    assert "/today" in shown and "/history" in shown


async def test_a_message_with_no_asserted_identity_is_answered_with_silence(
    anon, seeded, authentic, tapper, cards
):
    """A conversationUpdate or the bot's own echo, not a person asking for anything."""
    activity = _says("/today")
    activity["from"] = {}

    assert (await anon.post("/teams/messages", json=activity)).status_code == 200
    await _settle()
    assert cards == []
