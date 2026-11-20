"""Microsoft Teams, one-to-one: an Adaptive Card in the host's own chat, with buttons
that actually decide the request.

Distinct from services/teams.py, which posts a plain card to one shared channel over an
incoming webhook. That is a noticeboard; this is a conversation with a named person, and
the two answer different questions ("what is happening at reception today" versus "is
this visitor yours"). Both stay, each behind its own switch.

Why a bot and not Graph alone. The reference implementation this was modelled on sends
chat messages as a signed-in service account over Graph, which works -- but an Adaptive
Card posted that way renders its buttons and does nothing when they are pressed. Card
actions are delivered as an `invoke` activity, and only a registered bot has an endpoint
for one to be delivered to. So the sender here is the bot, and the credentials are
app-only client credentials rather than the reference's username/password grant. That is
the better trade anyway: no service-account password in the environment, and nothing that
breaks the morning Conditional Access or MFA is switched on for that mailbox.

Nothing here raises into a caller. A visitor's request must not fail because Graph was
slow -- same contract as services/email.py and services/teams.py, for the same reason.

The credentials are the ones the Entra sign-in already uses (MS_TENANT_ID, MS_CLIENT_ID,
MS_CLIENT_SECRET); an Azure Bot resource is registered against that same app id and holds
the messaging endpoint. See docs for the portal steps.
"""

import asyncio
import logging
from collections.abc import Coroutine
from time import monotonic
from typing import Any
from urllib.parse import quote

import httpx

from app.config import settings
from app.models import FormSubmission
from app.services import storage, visits
from app.validation import first_value, first_value_in_groups

log = logging.getLogger(__name__)

GRAPH = "https://graph.microsoft.com/v1.0"
# Where the Bot Connector answers for Teams. Region-specific in principle; this is the
# global traffic-manager entry every Teams tenant resolves through, and an inbound
# activity carries its own serviceUrl which would be more precise -- but the first
# proactive message to a host happens before any inbound activity exists, so there is
# nothing to learn it from. Overridable for a sovereign cloud.
BOT_SERVICE_URL = "https://smba.trafficmanager.net/teams/"

# Bounded like every other outbound call in this app: this runs in a background task, but
# an unbounded one still pins a connection and a task slot indefinitely.
TIMEOUT = 15.0
# Refresh a little before expiry rather than on it, so a token that dies in flight does
# not turn into a lost notification.
TOKEN_SKEW_SECONDS = 120

# Strong references to in-flight deliveries -- same reasoning as email._pending and
# teams._pending: an unawaited task is free to be garbage-collected before it sends.
_pending: set[asyncio.Task] = set()

# (token, monotonic expiry). Two audiences, so two entries. Module-level rather than a
# class because there is exactly one of each per process and a client-credentials token
# is good for an hour -- fetching one per notification would triple the latency of every
# card for no gain.
_tokens: dict[str, tuple[str, float]] = {}
# The tenant catalog's id for our Teams app, resolved from the manifest's externalId
# once. It cannot change without the app being re-published, and re-publishing restarts
# nothing -- so if that ever becomes false, this is the cache to drop.
_catalog_app_id: str | None = None
# Users already known to have the app, so the throttled install endpoint is hit once per
# host per process rather than once per card. ponytail: lost on restart (one re-check per
# host, harmless); persist only if restarts get frequent.
_installed: set[str] = set()


def configured() -> bool:
    """Whether a card could be delivered at all.

    Deliberately not `settings.microsoft_enabled`: that property also demands
    MS_REDIRECT_URI, which is sign-in's business and has nothing to do with a bot. A
    deployment may run the Teams bot without browser SSO, and the reverse.
    """
    return all(
        (
            settings.ms_tenant_id,
            settings.ms_client_id,
            settings.ms_client_secret,
            settings.teams_app_external_id,
        )
    )


async def _token(scope: str) -> str:
    """A cached app-only access token for one audience."""
    # time.monotonic, not the event loop's clock: the loop's is only meaningful within
    # one loop, and a cache that outlives the loop it was stamped by -- which is exactly
    # what a module-level dict does -- would compare against a clock that restarted.
    cached = _tokens.get(scope)
    if cached and cached[1] > monotonic():
        return cached[0]

    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        response = await client.post(
            f"https://login.microsoftonline.com/{settings.ms_tenant_id}/oauth2/v2.0/token",
            data={
                "client_id": settings.ms_client_id,
                "client_secret": settings.ms_client_secret,
                "scope": scope,
                "grant_type": "client_credentials",
            },
        )
    if response.status_code != 200:
        # The body names the actual problem -- a missing admin consent and a wrong
        # secret are both 401 here and are fixed in different places.
        raise RuntimeError(f"token {response.status_code} for {scope}: {response.text[:300]}")
    body = response.json()
    token = body["access_token"]
    _tokens[scope] = (token, monotonic() + body.get("expires_in", 3600) - TOKEN_SKEW_SECONDS)
    return token


async def _graph(method: str, path: str, **kwargs) -> httpx.Response:
    token = await _token("https://graph.microsoft.com/.default")
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        return await client.request(
            method, f"{GRAPH}{path}", headers={"Authorization": f"Bearer {token}"}, **kwargs
        )


async def _bot(method: str, path: str, **kwargs) -> httpx.Response:
    # Single-tenant bot, so the token comes from the tenant's own endpoint rather than
    # from login.botframework.com -- which is the multi-tenant path and answers with an
    # audience this bot's channel registration will reject.
    token = await _token("https://api.botframework.com/.default")
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        return await client.request(
            method,
            f"{BOT_SERVICE_URL.rstrip('/')}{path}",
            headers={"Authorization": f"Bearer {token}"},
            **kwargs
        )


async def user_id_for(email: str) -> str | None:
    """The host's Entra object id, or None if the directory does not know them.

    None is an ordinary outcome, not a failure: a visitor types the host's address on a
    public form, and the allow-list in routers/public.py checks the *domain*, not that
    the mailbox exists. A typo lands here.
    """
    response = await _graph("GET", f"/users/{quote(email)}?$select=id")
    if response.status_code == 404:
        return None
    if response.status_code != 200:
        raise RuntimeError(f"graph user lookup {response.status_code}: {response.text[:300]}")
    return response.json().get("id")


async def email_for(object_id: str) -> str | None:
    """The mailbox behind an Entra object id, or None if the directory has no address.

    The inbound half of user_id_for. routers/teams_bot.py needs it to answer the only
    question that matters when a button is pressed: is the person pressing it the host
    this request actually names? Teams asserts the object id; the address is what every
    record in this platform is keyed on, so one has to be turned into the other.

    `mail` before `userPrincipalName` -- a tenant may keep a routable address in one and
    a sign-in name in the other, and the visitor typed the routable one.
    """
    response = await _graph("GET", f"/users/{quote(object_id)}?$select=mail,userPrincipalName")
    if response.status_code == 404:
        return None
    if response.status_code != 200:
        raise RuntimeError(f"graph id lookup {response.status_code}: {response.text[:300]}")
    body = response.json()
    address = (body.get("mail") or body.get("userPrincipalName") or "").strip().lower()
    return address or None


async def _app_id() -> str:
    """Our Teams app's id *in this tenant's catalog*, which is not the manifest's id.

    The manifest carries an externalId the developer chooses; publishing assigns a
    separate catalog id, and installing for a user needs the latter.
    """
    global _catalog_app_id
    if _catalog_app_id:
        return _catalog_app_id
    response = await _graph(
        "GET",
        "/appCatalogs/teamsApps"
        f"?$filter=externalId eq '{settings.teams_app_external_id}'&$select=id",
    )
    if response.status_code != 200:
        raise RuntimeError(f"graph app catalog {response.status_code}: {response.text[:300]}")
    entries = response.json().get("value", [])
    if not entries:
        raise RuntimeError(
            f"no Teams app published with externalId {settings.teams_app_external_id!r} -- "
            "upload the manifest to the tenant app catalog first"
        )
    _catalog_app_id = entries[0]["id"]
    return _catalog_app_id


async def _ensure_installed(user_id: str) -> None:
    """Install the app for this host if it is not already.

    A bot cannot open a chat with somebody who has not got it installed -- the
    conversation create answers 403. Installing on their behalf is what makes this work
    for a host who has never heard of the visitor desk, which is every host the first
    time. Idempotent: an already-installed app answers 409 and that is a success.
    """
    if user_id in _installed:
        return
    app_id = await _app_id()
    response = await _graph(
        "POST",
        f"/users/{user_id}/teamwork/installedApps",
        json={"teamsApp@odata.bind": f"{GRAPH}/appCatalogs/teamsApps/{app_id}"},
    )
    if response.status_code in (200, 201, 409):
        _installed.add(user_id)
        return
    if response.status_code == 429:
        # Teams throttles this endpoint per app. The host very likely has the app already,
        # so try the chat anyway -- if they truly don't, that call answers 403 and says so.
        log.warning("teams chat: app install throttled (429) for %s, trying chat anyway", user_id)
        return
    # Names both ids in the failure: a 403 here is as often a mismatch between the
    # manifest's webApplicationInfo.id and this client id as it is a missing grant, and
    # the response body alone doesn't say which app id it evaluated the call against.
    raise RuntimeError(
        f"app install {response.status_code}: {response.text[:300]} "
        f"(graph client_id={settings.ms_client_id}, catalog app_id={app_id})"
    )


async def _conversation_with(user_id: str) -> str:
    """The id of the one-to-one chat between the bot and this host, creating it if new.

    Idempotent by design: asking again for a pair that already has a chat returns that
    same chat, which is what keeps the check-in notice landing under the request card
    rather than in a second thread.
    """
    response = await _bot(
        "POST",
        "/v3/conversations",
        json={
            "bot": {"id": f"28:{settings.ms_client_id}"},
            "members": [{"id": user_id}],
            "channelData": {"tenant": {"id": settings.ms_tenant_id}},
            "isGroup": False,
        },
    )
    if response.status_code not in (200, 201):
        raise RuntimeError(f"conversation create {response.status_code}: {response.text[:300]}")
    return response.json()["id"]


def _message(card: dict) -> dict:
    """One message carrying one Adaptive Card -- the shape both posting a card and
    editing one already posted take."""
    return {
        "type": "message",
        "attachments": [
            {"contentType": "application/vnd.microsoft.card.adaptive", "content": card}
        ],
    }


async def _post_card(conversation_id: str, card: dict) -> str | None:
    response = await _bot(
        "POST",
        f"/v3/conversations/{quote(conversation_id)}/activities",
        json=_message(card),
    )
    if response.status_code not in (200, 201):
        raise RuntimeError(f"activity post {response.status_code}: {response.text[:300]}")
    # The id of the message just written, which is what makes it editable later. A
    # Connector that answers without one is not a failure -- the card is delivered and
    # readable; it is only a card nobody can correct afterwards.
    return (response.json() if response.content else {}).get("id")


async def _edit_card(conversation_id: str, activity_id: str, card: dict) -> None:
    """Replace what a message this bot sent actually says.

    Not the same thing as the card an invoke returns: this rewrites the message in the
    store, so it is what every client draws from then on, including one signing in
    fresh. See notify_card_decided.
    """
    response = await _bot(
        "PUT",
        f"/v3/conversations/{quote(conversation_id)}/activities/{quote(activity_id)}",
        json=_message(card),
    )
    if response.status_code not in (200, 201):
        raise RuntimeError(f"activity update {response.status_code}: {response.text[:300]}")


async def _deliver(host_email: str, card: dict) -> tuple[str, str] | None:
    """Look the host up, make sure they have the app, and post the card.

    Returns where it landed, as (conversation id, activity id), or None if it did not
    land or the Connector did not name the message. Only the request card has any use
    for that -- see _deliver_request.
    """
    user_id = await user_id_for(host_email)
    if user_id is None:
        # Not an error worth shouting about, but worth recording: this is what a
        # mistyped host address looks like, and the email still went out.
        log.warning("teams chat: no directory user for %s, card not sent", host_email)
        return None
    # ponytail: no retry between these two. A brand-new install can take a moment to
    # become visible to the Bot Connector, so the very first card to a host who has never
    # had the app can lose the race and fail with a 403 here. It self-heals -- the app
    # stays installed, so their next request works -- and the email went regardless. Add
    # one bounded retry on 403 if that first-message case turns out to matter.
    await _ensure_installed(user_id)
    conversation_id = await _conversation_with(user_id)
    activity_id = await _post_card(conversation_id, card)
    return (conversation_id, activity_id) if activity_id else None


async def _deliver_request(submission: FormSubmission, host_email: str, review_url: str) -> None:
    """The request card, and a note of where it went.

    $push rather than a save: one request can be carded to several approvers at once,
    each in its own chat and its own background task, and a whole-document write from
    one of them would drop what the others recorded.

    ponytail: a decision taken in the same instant as this post can still save a
    submission it loaded before the push, dropping the reference -- the card then stays
    live-looking until somebody taps it, which is the old behaviour and is safe. Make it
    a re-read if visits ever get decided that fast.
    """
    posted = await _deliver(host_email, request_card(submission, review_url))
    if posted is None:
        return
    conversation_id, activity_id = posted
    await submission.update(
        {"$push": {"teams_cards": {"conversation": conversation_id, "activity": activity_id}}}
    )


async def _redraw_decided(submission: FormSubmission) -> None:
    card = decided_card(submission)
    for reference in submission.teams_cards:
        conversation_id, activity_id = reference.get("conversation"), reference.get("activity")
        if conversation_id and activity_id:
            await _edit_card(conversation_id, activity_id, card)


async def _guarded(label: str, work: Coroutine[Any, Any, None]) -> None:
    """Nothing awaits the task this wraps, so an exception here would otherwise surface
    as a bare "Task exception was never retrieved" with nothing to act on."""
    try:
        await asyncio.wait_for(work, timeout=TIMEOUT * 4)
    except Exception as exc:  # noqa: BLE001
        log.error("teams chat %s failed: %s", label, exc)


def _launch(label: str, work: Coroutine[Any, Any, None]) -> bool:
    """Returns whether the work was *accepted*, not whether it arrived -- same contract
    as email.send and teams._send, and for the same reason."""
    if not configured():
        log.warning("TEAMS CHAT NOT SENT (bot not configured)")
        # An abandoned coroutine warns at collection time, and in a deployment with no
        # bot this path is taken on every notification.
        work.close()
        return False
    task = asyncio.create_task(_guarded(label, work))
    _pending.add(task)
    task.add_done_callback(_pending.discard)
    return True


def _send(host_email: str, card: dict) -> bool:
    return _launch(f"to {host_email}", _deliver(host_email, card))


# --- cards -------------------------------------------------------------------------
#
# Verbs rather than a free-text action name: routers/teams_bot.py dispatches on these,
# and a typo should fail closed at one named constant instead of silently matching
# nothing. The submission id rides in `data`, but it is a *hint* -- the handler never
# trusts it for authority. See routers/teams_bot.py.

APPROVE_VERB = "visit_approve"
REJECT_VERB = "visit_reject"

# A card stays in the chat long after it was decided, so the SAS on the visitor's
# photograph has to outlive the default fifteen minutes by a wide margin -- a host
# scrolling back to yesterday's approval should still see a face. Not unbounded: the
# link *is* the photograph to anybody holding it, and services/photos.py is what
# actually enforces the retention the visitor was promised.
PHOTO_URL_MINUTES = 7 * 24 * 60

# Which Adaptive Card container tint a status gets. Absent means no tint, which is what
# a pending request should have -- a decision is the thing worth colouring.
STATUS_STYLE = {"approved": "good", "rejected": "attention"}

# Teams refuses an Adaptive Card payload over 28 KB, and a list card is the one shape
# here that grows with the data.
LIST_LIMIT = 20


def _card(*body: Any, actions: list[dict] | None = None) -> dict:
    """Every card in this module, so the schema and version live in one place.

    Falsy elements are dropped: the builders below return None for a section with
    nothing in it (a FactSet with no facts renders as a stray gap), and filtering here
    means no caller has to assemble its body list conditionally.
    """
    card: dict[str, Any] = {
        "type": "AdaptiveCard",
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        # 1.4 is what Action.Execute needs. Below it the buttons render and do nothing.
        "version": "1.4",
        "body": [element for element in body if element],
    }
    if actions:
        card["actions"] = actions
    return card


def _tint(status: str) -> dict:
    """`{"style": ...}` for a status that has a colour, and `{}` for one that does not.

    Spread into a container rather than assigned, because Adaptive Cards refuses a null
    where it expects an enum -- so "no tint" has to mean an absent key.
    """
    return {"style": STATUS_STYLE[status]} if status in STATUS_STYLE else {}


def _facts(pairs: list[tuple[str, str | None]]) -> dict | None:
    facts = [{"title": label, "value": value} for label, value in pairs if value]
    return {"type": "FactSet", "facts": facts} if facts else None


def _photo_url(submission: FormSubmission) -> str | None:
    """A link the Teams client can fetch the visitor's photograph from, or None.

    Group-aware for the same reason services/badge.py is: a template may keep its photo
    field inside a section, and a visitor has exactly one face.
    """
    path = first_value_in_groups(submission.template_snapshot, submission.data, "image")
    if not path:
        return None
    url = storage.signed_url(path, minutes=PHOTO_URL_MINUTES)
    # The local-disk fallback answers with a relative path only this API can serve, and
    # a Teams client would draw a broken image from it. No photo is better than that.
    return url if url.startswith("https://") else None


def _visitor_name(submission: FormSubmission) -> str:
    return first_value(submission.template_snapshot, submission.data, "text") or "A visitor"


def _who(submission: FormSubmission) -> dict:
    """The visitor: face, name, company. The top of every card about one person.

    A host approves by recognising somebody, not by reading a form -- and the card
    before this listed the name in a FactSet with no photograph and no company, which
    is the least useful arrangement of what the submission already knows. Company is
    read by key, the same convention as visits.is_multi_entry: a template that does not
    ask the question simply does not show it.
    """
    company = str(submission.data["company"]).strip() if submission.data.get("company") else None
    named: list[dict] = [
        {
            "type": "TextBlock",
            "text": _visitor_name(submission),
            "weight": "Bolder",
            "size": "Medium",
            "wrap": True,
        }
    ]
    if company:
        named.append(
            {
                "type": "TextBlock",
                "text": company,
                "isSubtle": True,
                "spacing": "None",
                "wrap": True,
            }
        )

    photo = _photo_url(submission)
    if not photo:
        return {"type": "Container", "items": named}
    return {
        "type": "ColumnSet",
        "columns": [
            {
                "type": "Column",
                "width": "auto",
                "items": [
                    {
                        "type": "Image",
                        "url": photo,
                        # Square, which is the default and so is not stated. It was a
                        # circular "Person" crop, and a circle cuts the corners off a
                        # phone photograph taken at arm's length -- which is where the
                        # lanyard, the badge and often part of the face are.
                        "width": "64px",
                        "altText": _visitor_name(submission),
                    }
                ],
            },
            {
                "type": "Column",
                "width": "stretch",
                "verticalContentAlignment": "Center",
                "items": named,
            },
        ],
    }


def _details(submission: FormSubmission) -> dict | None:
    return _facts(
        [
            ("Expected", visits.display_datetime(submission.scheduled_at)),
            ("Reference", submission.reference),
            ("Department", submission.department_name),
        ]
    )


def request_card(submission: FormSubmission, review_url: str) -> dict:
    """The card a host decides on. No emoji, no filler -- the tone of the emails."""
    return _card(
        {
            "type": "TextBlock",
            "text": "A visitor has asked for you",
            "weight": "Bolder",
            "wrap": True,
        },
        _who(submission),
        _details(submission),
        {
            "type": "Input.Text",
            "id": "note",
            "label": "Note (optional)",
            "placeholder": "Anything reception should know",
            "isMultiline": True,
            # Matches schemas.ReviewIn, so the card cannot compose a note the API
            # would then refuse.
            "maxLength": 2000,
        },
        actions=[
            {
                "type": "Action.Execute",
                "title": "Accept",
                "verb": APPROVE_VERB,
                "style": "positive",
                "data": {"submission_id": str(submission.id)},
            },
            {
                "type": "Action.Execute",
                "title": "Reject",
                "verb": REJECT_VERB,
                "style": "destructive",
                "data": {"submission_id": str(submission.id)},
            },
            {"type": "Action.OpenUrl", "title": "Open in dashboard", "url": review_url},
        ],
    )


def decided_card(submission: FormSubmission, decided_by: str | None = None) -> dict:
    """What replaces the request card once it has been decided -- or once somebody
    presses a button on a card that was already decided elsewhere.

    Deliberately the same shape as the request card. The version before this collapsed
    to a one-line "Approved.", which threw away everything the host had just been
    looking at: pressing Accept made the visitor's name, face and arrival time vanish
    from the chat, so the one person who let them in was the one person who could no
    longer see who was coming. Now the details stay and the card is tinted by the
    outcome -- green for approved, red for rejected.

    No actions, on purpose: the decision is made, and a card that still offers Accept is
    a card somebody presses twice.
    """
    approved = submission.status == "approved"
    return _card(
        {
            "type": "Container",
            # Omitted rather than null when a status has no tint. Unreachable today --
            # this card is only built for a decided request -- but Adaptive Cards refuses
            # a null where it expects an enum, and "the one status without a colour
            # silently breaks every card" is not a failure worth leaving armed.
            **_tint(submission.status),
            # Tint the full width of the card rather than an inset block, so the outcome
            # is legible from the chat list without opening anything.
            "bleed": True,
            "items": [
                {
                    "type": "TextBlock",
                    "text": "Approved" if approved else "Rejected",
                    "weight": "Bolder",
                    "size": "Medium",
                    "wrap": True,
                },
                {
                    "type": "TextBlock",
                    "text": f"by {decided_by or submission.reviewed_by_email or 'someone else'}",
                    "isSubtle": True,
                    "spacing": "None",
                    "wrap": True,
                },
            ],
        },
        _who(submission),
        _details(submission),
        {
            "type": "TextBlock",
            "text": (
                "The visitor has been sent their badge and reference."
                if approved
                else "The visitor has been told."
            ),
            "isSubtle": True,
            "wrap": True,
        },
    )


def outcome_card(headline: str, detail: str | None = None) -> dict:
    """A refusal rather than a decision: an unknown verb, a request that has gone, an
    identity the directory could not confirm. A decided request gets decided_card."""
    return _card(
        {"type": "TextBlock", "text": headline, "weight": "Bolder", "wrap": True},
        detail and {"type": "TextBlock", "text": detail, "wrap": True, "isSubtle": True},
    )


def checkin_card(submission: FormSubmission) -> dict:
    """An arrival. No buttons -- nobody approves a visitor who is already at the desk."""
    return _card(
        {
            "type": "TextBlock",
            "text": "Your visitor has checked in",
            "weight": "Bolder",
            "wrap": True,
        },
        _who(submission),
        _facts(
            [
                ("Checked in", visits.display_datetime(submission.checked_in_at)),
                ("Reference", submission.reference),
            ]
        ),
    )


def _host_of(submission: FormSubmission) -> str | None:
    """Who the visit names, by account or by address alone."""
    return submission.requested_approver_name or submission.requested_host_email


def visits_card(
    title: str, submissions: list[FormSubmission], empty: str, show_host: bool = False
) -> dict:
    """A list of visits -- what /today and /history answer with.

    One tinted row per visit, so the answer reads at a glance in a chat window instead
    of as a wall of facts. No photographs: this is up to LIST_LIMIT rows, and that many
    signed URLs is a payload Teams refuses, for a view nobody is identifying anybody
    from.

    `show_host` names the host on each row. Off for the host's own list, where every
    row would repeat the reader's own name; on for the super admin's, where a row
    without it says nothing about whose visitor this is.
    """
    rows = [
        {
            "type": "Container",
            "separator": True,
            **_tint(submission.status),
            "items": [
                {
                    "type": "ColumnSet",
                    "columns": [
                        {
                            "type": "Column",
                            "width": "stretch",
                            "items": [
                                {
                                    "type": "TextBlock",
                                    "text": _visitor_name(submission),
                                    "weight": "Bolder",
                                    "wrap": True,
                                },
                                {
                                    "type": "TextBlock",
                                    "text": " - ".join(
                                        part
                                        for part in (
                                            visits.display_datetime(submission.scheduled_at),
                                            submission.reference,
                                            _host_of(submission) if show_host else None,
                                        )
                                        if part
                                    ),
                                    "isSubtle": True,
                                    "spacing": "None",
                                    "wrap": True,
                                },
                            ],
                        },
                        {
                            "type": "Column",
                            "width": "auto",
                            "verticalContentAlignment": "Center",
                            "items": [
                                {
                                    "type": "TextBlock",
                                    "text": submission.status.title(),
                                    "isSubtle": True,
                                }
                            ],
                        },
                    ],
                }
            ],
        }
        for submission in submissions
    ]
    return _card(
        {"type": "TextBlock", "text": title, "weight": "Bolder", "size": "Medium", "wrap": True},
        *(rows or [{"type": "TextBlock", "text": empty, "isSubtle": True, "wrap": True}]),
    )


def help_card(everyone: bool = False) -> dict:
    """The answer to anything else a host types. A bot with commands nobody is told
    about has no commands.

    `everyone` says the same two commands answer with the whole register, which is what
    a super admin gets -- a card promising "your last 20 visits" to somebody who is
    about to be handed every host's is a card that lies.
    """
    return _card(
        {"type": "TextBlock", "text": "Visitor Desk", "weight": "Bolder", "size": "Medium"},
        {"type": "TextBlock", "text": "Type one of these:", "isSubtle": True, "wrap": True},
        _facts(
            [
                (
                    "/today",
                    "Everyone expected today" if everyone else "Who is expected today",
                ),
                (
                    "/history",
                    f"The last {LIST_LIMIT} visits, every host"
                    if everyone
                    else f"Your last {LIST_LIMIT} visits",
                ),
                ("/help", "This message"),
            ]
        ),
    )


# --- what services/notify.py and routers/teams_bot.py call ---------------------------


def notify_host_request(host_email: str, submission: FormSubmission, review_url: str) -> bool:
    return _launch(f"to {host_email}", _deliver_request(submission, host_email, review_url))


def notify_card_decided(submission: FormSubmission) -> bool:
    """Rewrite the request cards already sitting in hosts' chats as the decision.

    Why this exists. The card an invoke returns (routers/teams_bot.py) redraws the one
    that was pressed, for the person who pressed it, in the client they pressed it in --
    and that is as far as it goes. The message Teams *stores* is still the original
    request, so signing out and back in brings back a visit that was answered days ago
    with Accept and Reject still on it. A decision taken on the dashboard was worse: it
    redrew nothing at all, so every approver's chat kept a live-looking card for a
    settled visit. This edits the stored message, which survives a re-login and reaches
    every chat the card went to.

    Cosmetic, not a control. Pressing a stale button was already safe: the handler
    consults decisions.already_decided and answers the second tap with the decision that
    stands, without writing a second one. This is about what the host is looking at.
    """
    if not submission.teams_cards:
        return False
    return _launch(
        f"update for {submission.reference or submission.id}", _redraw_decided(submission)
    )


def notify_host_checkin(host_email: str, submission: FormSubmission) -> bool:
    return _send(host_email, checkin_card(submission))


def notify_host_visits(
    host_email: str,
    title: str,
    submissions: list[FormSubmission],
    empty: str,
    show_host: bool = False,
) -> bool:
    return _send(host_email, visits_card(title, submissions, empty, show_host))


def notify_host_help(host_email: str, everyone: bool = False) -> bool:
    return _send(host_email, help_card(everyone))
