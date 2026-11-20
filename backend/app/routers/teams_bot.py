"""Where a button pressed on a Teams card arrives.

This is an unauthenticated route in the sense that no session cookie reaches it, and it
approves visitor requests. Everything below exists to make that safe, so read the two
controls before changing anything here.

**Control one: the request really came from Bot Framework.** Every activity carries a
bearer token signed by Bot Framework's own keys, with our bot's app id as the audience.
It is verified against the published JWKS on every call. Without this the route is an
open "approve any visit" endpoint on the public internet, reachable by anyone who can
read this repository and guess a submission id.

**Control two: the person pressing the button is who the request names.** The card's
payload carries a submission id, and a determined user *can* craft an activity with a
different one -- Teams will happily deliver it, correctly signed. So the payload is
treated as a hint and never as authority. The identity used is `from.aadObjectId`, which
Teams asserts and the sender cannot choose, resolved to a mailbox through Graph and then
matched against the request. A host may only ever decide visits naming them; a member of
staff gets exactly the standing they already have on the Requests screen and no more.

The decision itself is not made here -- services/decisions.py owns that, and the Requests
screen calls the same functions, so a Teams approval and a dashboard approval leave the
same record.

The same endpoint also answers what a host *types*: /today and /history. Those are reads
of that person's own visits, and they hang off the same asserted identity as control two
-- a host cannot type their way into somebody else's register. A super admin is the one
identity those commands widen for, because they already read the whole register on the
Requests screen; a department admin does not, and gets their own visits like anybody
else.
"""

import logging

import httpx
import jwt
from fastapi import APIRouter, Request, Response, status
from jwt import PyJWKClient

from app.config import settings
from app.models import FormSubmission, User
from app.services import decisions, teams_chat, visits

router = APIRouter(prefix="/teams", tags=["teams"])
log = logging.getLogger(__name__)

# Bot Framework's OpenID metadata, and the issuer it signs channel traffic with. Fixed
# values published by Microsoft, not deployment configuration.
OPENID_CONFIG = "https://login.botframework.com/v1/.well-known/openidconfiguration"
ISSUER = "https://api.botframework.com"
METADATA_TIMEOUT = 10.0

# PyJWKClient does its own key caching and rotation; this just avoids rebuilding it, and
# avoids re-fetching the metadata document that names the JWKS endpoint.
_jwks: PyJWKClient | None = None


async def _jwks_client() -> PyJWKClient:
    global _jwks
    if _jwks is None:
        async with httpx.AsyncClient(timeout=METADATA_TIMEOUT) as client:
            config = (await client.get(OPENID_CONFIG)).json()
        # From the metadata rather than hardcoded: Microsoft has moved this URI before,
        # and a stale constant would fail every button in the building at once.
        _jwks = PyJWKClient(config["jwks_uri"])
    return _jwks


async def _authentic(request: Request) -> bool:
    """Whether this activity was signed by Bot Framework for *our* bot.

    Failures are logged coarsely and answered with 401 -- a caller probing this endpoint
    should not learn which of the checks they failed.
    """
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        return False
    try:
        client = await _jwks_client()
        # PyJWKClient.get_signing_key_from_jwt does network I/O on a cache miss. Rare
        # (keys rotate on the order of weeks) and bounded by the client's own timeout.
        signing_key = client.get_signing_key_from_jwt(token)
        jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            # The audience is the whole point: a token Bot Framework minted for a
            # *different* tenant's bot is genuine, unexpired, and must not be accepted
            # here. This line is what makes it ours.
            audience=settings.ms_client_id,
            issuer=ISSUER,
        )
        return True
    except Exception as exc:  # noqa: BLE001
        # Deliberately every exception, not the three obvious ones. This function
        # answers "may this caller approve visits", so the only safe reading of *any*
        # failure in it is no -- a narrower clause let an unreachable metadata endpoint
        # escape as a 500 with a stack trace instead of a refusal. Fail closed, and say
        # only the exception type: a caller probing this route should not learn which
        # check they failed.
        log.warning("teams bot: rejected an activity (%s)", type(exc).__name__)
        return False


def _invoke(card: dict) -> dict:
    """The response shape Teams expects for an `adaptiveCard/action` invoke -- the card
    it should draw in place of the one that was pressed."""
    return {
        "statusCode": 200,
        "type": "application/vnd.microsoft.card.adaptive",
        "value": card,
    }


async def _may_decide(submission: FormSubmission, actor_email: str) -> decisions.Decider | None:
    """The decider this person is for this request, or None if they have no standing.

    Two ways to qualify, and they are deliberately the two that already exist elsewhere:

    - The visitor named this exact address as an unlisted host. This is the new
      authority the feature adds, and it is tightly bound -- it grants nothing beyond
      the single request that names them.
    - They hold an account that could already approve it from the Requests screen. Same
      test routers/submissions._authorize_decision applies, so Teams is a second door
      onto the standing somebody has, never a wider one.
    """
    # Looked up once and reused. An unlisted host usually has no account at all, which
    # is the whole premise of that flow -- but they may, and if they do the decision
    # should carry their name and user id rather than pretend they are a stranger.
    person = await User.find_one({"email": actor_email, "is_active": True})
    decider = decisions.Decider(
        email=actor_email,
        # A host named by address alone has no account and so no name on file. The badge
        # email greets by whatever this is, so fall back to the address.
        name=person.full_name if person else actor_email,
        user=person,
        via="teams",
    )

    named = (submission.requested_host_email or "").strip().lower()
    if named and named == actor_email:
        return decider
    if person and (
        person.role == "super_admin"
        or (person.role == "admin" and submission.department_id in person.departments)
    ):
        return decider
    return None


# --- what a host can type in the chat ------------------------------------------------
#
# Aliases rather than one exact string, because nobody remembers whether it was /today
# or /todayvisits, and a bot answering "unknown command" to a near miss is a bot people
# stop typing to. The leading slash is optional for the same reason.

TODAY_WORDS = {"today", "todayvisit", "todayvisits", "todaysvisits", "visits", "visitors"}
HISTORY_WORDS = {"history", "past", "previous", "recent"}


def _sees_everyone(person: User | None) -> bool:
    """Whether this person's /today and /history cover the whole register.

    Super admin only, and deliberately not "admin": a department admin decides their own
    department's requests and reads them on a Requests screen that is scoped to it.
    Handing them every host's visitor through a chat command would be a wider door than
    the one they already have -- the same rule the buttons follow in _may_decide.
    """
    return bool(person and person.role == "super_admin")


async def _visible(actor_email: str, person: User | None, today: bool) -> list[FormSubmission]:
    """The visits this person may read: their own, or all of them for a super admin.

    Their own means the ones naming their address plus the ones naming their account.
    Deliberately not the department queue an admin could approve from. "Who is coming to
    see me" is the question somebody types into a chat; "everything my department owns"
    is the Requests screen, which has filters, paging and a search box this does not.

    A super admin is the one exception, because they already read every request and every
    visit on that screen -- scoping their /today to the visits naming them personally
    would answer a question nobody asked. Nobody else gets a row about somebody else's
    visitor here.

    ponytail: capped at LIST_LIMIT with no paging and no "and N more" line. A host with
    more than twenty visitors in one day has a reception desk problem, not a chat
    problem. Add a count if that stops being true.
    """
    query: dict = {}
    if not _sees_everyone(person):
        named: list[dict] = [{"requested_host_email": actor_email}]
        if person:
            named.append({"requested_approver_id": str(person.id)})
        query["$or"] = named

    if today:
        start, end = visits.today_window()
        query["scheduled_at"] = {"$gte": start, "$lt": end}
        # Arrival order: the list is read as a running order for the day.
        order = "+scheduled_at"
    else:
        order = "-created_at"
    return (
        await FormSubmission.find(query)
        .sort(order)
        .limit(teams_chat.LIST_LIMIT)
        .to_list()
    )


async def _typed(activity: dict) -> dict:
    """A host typing in the chat, rather than pressing a button on a card.

    The reply is posted back into the same one-to-one chat rather than returned in this
    HTTP response: Teams does not render an activity handed back from a `message` POST,
    and the proactive path already knows how to find the conversation. Fire-and-forget
    for the same reason every other send here is -- Bot Framework retries an endpoint
    that answers slowly.

    Silence, not a help card, when there is no identity to answer: that is a
    conversationUpdate or the bot's own echo, not a person asking for something.

    ponytail: the reply goes out through the same proactive path the request card does,
    which re-resolves the host and re-confirms the install before it posts -- three
    round trips this already had the answers to, since the activity carries both the
    conversation id and the serviceUrl. It reuses code that is known to work in this
    tenant instead of adding a second sender. Teach teams_chat._post_card to take a
    conversation id straight from an activity if the latency shows up.
    """
    object_id = (activity.get("from") or {}).get("aadObjectId")
    if not object_id:
        return {}
    try:
        actor_email = await teams_chat.email_for(object_id)
    except Exception as exc:  # noqa: BLE001 -- Graph being down is not a 500 for Teams
        log.error("teams bot: directory lookup failed: %s", exc)
        return {}
    if not actor_email:
        return {}

    words = (activity.get("text") or "").strip().lower().lstrip("/").split()
    word = words[0] if words else ""
    # Their own account, if they have one. An unlisted host has none -- which is the
    # whole premise of that flow -- and still gets the visits that name their address.
    person = await User.find_one({"email": actor_email, "is_active": True})
    everyone = _sees_everyone(person)

    if word in TODAY_WORDS:
        teams_chat.notify_host_visits(
            actor_email,
            "Expected today (every host)" if everyone else "Expected today",
            await _visible(actor_email, person, today=True),
            "Nobody is expected today.",
            show_host=everyone,
        )
    elif word in HISTORY_WORDS:
        teams_chat.notify_host_visits(
            actor_email,
            "Recent visits (every host)" if everyone else "Your recent visits",
            await _visible(actor_email, person, today=False),
            "No visits on record yet." if everyone else "No visits on record for you yet.",
            show_host=everyone,
        )
    else:
        teams_chat.notify_host_help(actor_email, everyone)
    return {}


@router.post("/messages")
async def messages(request: Request):
    """The bot's messaging endpoint. Configured on the Azure Bot resource."""
    if not await _authentic(request):
        return Response(status_code=status.HTTP_401_UNAUTHORIZED)

    activity = await request.json()

    # A host typing in the chat lands here as a `message` -- /today, /history, or
    # anything else, which gets told what the commands are.
    if activity.get("type") == "message":
        return await _typed(activity)

    # Anything else is not this endpoint's business: a conversationUpdate when the app
    # is installed, a typing indicator. Answering 200 and saying nothing is correct.
    if activity.get("type") != "invoke" or activity.get("name") != "adaptiveCard/action":
        return {}

    action = (activity.get("value") or {}).get("action") or {}
    verb = action.get("verb")
    if verb not in (teams_chat.APPROVE_VERB, teams_chat.REJECT_VERB):
        return _invoke(teams_chat.outcome_card("That button is no longer supported."))

    # Asserted by Teams about the signed-in user who pressed the button. The one field in
    # this payload the sender cannot choose, which is why the whole authorisation below
    # hangs off it rather than off anything in `data`.
    object_id = (activity.get("from") or {}).get("aadObjectId")
    if not object_id:
        log.warning("teams bot: invoke with no aadObjectId, refusing")
        return _invoke(teams_chat.outcome_card("Could not confirm who you are."))

    try:
        actor_email = await teams_chat.email_for(object_id)
    except Exception as exc:  # noqa: BLE001 -- Graph being down is not a 500 for Teams
        log.error("teams bot: directory lookup failed: %s", exc)
        return _invoke(teams_chat.outcome_card("Could not reach the directory. Try again."))
    if not actor_email:
        return _invoke(teams_chat.outcome_card("Could not confirm who you are."))

    submission_id = (action.get("data") or {}).get("submission_id")
    try:
        submission = await FormSubmission.get(submission_id) if submission_id else None
    except Exception:  # noqa: BLE001 -- malformed ObjectId in an attacker-supplied payload
        # Same reasoning as routers/submissions._load_any: Beanie raises InvalidId on an
        # id that is not an ObjectId, which would surface as a 500 and distinguish
        # "malformed" from "does not exist". This payload is chosen by the caller, so
        # that is a free oracle unless both answer identically.
        submission = None
    if submission is None:
        return _invoke(teams_chat.outcome_card("That request no longer exists."))

    decider = await _may_decide(submission, actor_email)
    if decider is None:
        # Same wording as a request that does not exist. Someone probing submission ids
        # should not be able to tell "not yours" from "not real" -- the same reason
        # routers/submissions._authorize_decision answers 404 rather than 403.
        log.warning(
            "teams bot: %s may not decide submission %s", actor_email, submission_id
        )
        return _invoke(teams_chat.outcome_card("That request no longer exists."))

    if decisions.already_decided(submission):
        # The ordinary second-tap: the card is still sitting in the chat because Teams
        # does not remove it, and pressing it again is not an error. Redrawn as the
        # decision itself, so a host who taps an old card gets the visitor's details
        # back rather than a bare "already approved".
        return _invoke(teams_chat.decided_card(submission))

    note = (action.get("data") or {}).get("note") or None
    decide = decisions.approve if verb == teams_chat.APPROVE_VERB else decisions.reject
    # The card that replaces the one they pressed, built from the saved record rather
    # than from the payload -- so what the host is left looking at is what was written.
    return _invoke(
        teams_chat.decided_card(await decide(submission, decider, note=note), decider.name)
    )
