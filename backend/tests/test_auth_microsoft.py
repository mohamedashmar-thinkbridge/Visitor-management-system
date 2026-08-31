"""Microsoft Entra ID sign-in, over the real ASGI app.

The two calls that are faked are the token exchange and the JWKS fetch -- both are
requests to Microsoft, and a test suite that needs a tenant is a test suite nobody
runs. Everything either side of them is real: the authorize URL this app builds, the
state cookie it signs, the RS256 signature check against the tenant key, and every
claim check in entra._identity. That is deliberate, because those checks are the
security boundary. `tid` in particular is the only thing standing between this login
page and every Microsoft account in the world.
"""

from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import pytest
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from app.auth import COOKIE_NAME, hash_password
from app.config import settings
from app.models import AuditLog, User, utcnow
from app.services import entra

from .conftest import ADMIN, DESK, NEW_ACCOUNT_PASSWORD

TENANT = "11111111-2222-3333-4444-555555555555"
CLIENT = "66666666-7777-8888-9999-000000000000"
ISSUER = f"https://login.microsoftonline.com/{TENANT}/v2.0"
REDIRECT = "http://test/auth/microsoft/callback"


# Stands in for the tenant's signing key. Generated once for the module because RSA
# keygen is the slowest thing in this file by an order of magnitude, and every test
# wants the same key. _OTHER_KEY is the forger: a real, well-formed RS256 signature
# from a key the tenant never published.
_TENANT_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def entra_on(monkeypatch):
    """A configured app registration. Absent this, the routes refuse before redirecting."""
    monkeypatch.setattr(settings, "ms_tenant_id", TENANT)
    monkeypatch.setattr(settings, "ms_client_id", CLIENT)
    monkeypatch.setattr(settings, "ms_client_secret", "client-secret-value")
    monkeypatch.setattr(settings, "ms_redirect_uri", REDIRECT)

    # The JWKS *fetch* is faked -- it is a GET to Microsoft, same reason as the token
    # exchange. The verification is not: entra._identity runs a real RS256 signature
    # check against this key, so a token signed by anything else fails here exactly as
    # it would in production.
    async def signing_key(_id_token):
        return _TENANT_KEY.public_key()

    monkeypatch.setattr(entra, "_signing_key", signing_key)


def _id_token(
    *,
    email=None,
    upn=None,
    name=None,
    tid=TENANT,
    aud=CLIENT,
    iss=ISSUER,
    nonce="",
    age=None,
    key=None,
):
    """An id_token shaped like Entra's, signed RS256 as the real ones are."""
    claims = {
        "tid": tid,
        "aud": aud,
        "iss": iss,
        "nonce": nonce,
        "exp": int((utcnow() + (age or timedelta(minutes=5))).timestamp()),
    }
    if email is not None:
        claims["email"] = email
    if upn is not None:
        claims["preferred_username"] = upn
    if name is not None:
        claims["name"] = name
    return jwt.encode(claims, key or _TENANT_KEY, algorithm="RS256")


async def _start(client):
    """Send the browser off to Microsoft; return the state and nonce it was given."""
    response = await client.get("/auth/microsoft/start")
    assert response.status_code == 302, response.text
    query = parse_qs(urlparse(response.headers["location"]).query)
    return query["state"][0], query["nonce"][0]


async def _callback(client, monkeypatch, token, state, code="an-authorization-code"):
    async def fake_exchange(_code, _verifier):
        return token

    monkeypatch.setattr(entra, "_exchange", fake_exchange)
    return await client.get(f"/auth/microsoft/callback?code={code}&state={state}")


def _reason(response):
    """The sso_error code the login page will be redirected with."""
    return parse_qs(urlparse(response.headers["location"]).query).get("sso_error", [None])[0]


# --- sending the browser out ---------------------------------------------------------


async def test_start_redirects_to_the_tenant_with_pkce(public, entra_on):
    response = await public.get("/auth/microsoft/start")

    assert response.status_code == 302
    target = urlparse(response.headers["location"])
    assert target.netloc == "login.microsoftonline.com"
    assert target.path == f"/{TENANT}/oauth2/v2.0/authorize"

    query = parse_qs(target.query)
    assert query["client_id"] == [CLIENT]
    assert query["redirect_uri"] == [REDIRECT]
    assert query["response_type"] == ["code"]
    # S256, never "plain" -- with "plain" the verifier travels in the URL and PKCE
    # protects nothing.
    assert query["code_challenge_method"] == ["S256"]
    assert query["code_challenge"][0]
    # No Graph scope: asking for one would put a consent prompt in front of every
    # member of staff for a directory this app never reads.
    assert query["scope"] == ["openid email profile"]

    assert response.cookies.get(entra.STATE_COOKIE)


async def test_state_cookie_is_httponly_and_lax(public, entra_on):
    """Strict would withhold the cookie on the cross-site navigation back from
    Microsoft -- the one request that needs it -- and every sign-in would fail."""
    response = await public.get("/auth/microsoft/start")
    header = response.headers["set-cookie"]

    assert "httponly" in header.lower()
    assert "samesite=lax" in header.lower()


async def test_start_refuses_when_not_configured(public, monkeypatch):
    """Refused here rather than at the redirect back, which is after the user has
    already typed their password into a Microsoft page.

    Cleared explicitly, for the same reason conftest clears the mail keys: a developer's
    real backend/.env would otherwise decide what this test sees."""
    monkeypatch.setattr(settings, "ms_client_id", "")
    response = await public.get("/auth/microsoft/start")

    assert response.status_code == 302
    assert _reason(response) == "not_configured"
    assert entra.STATE_COOKIE not in response.cookies


# --- a sign-in that works ------------------------------------------------------------


async def test_known_receptionist_gets_a_session_at_the_desk(public, entra_on, monkeypatch):
    state, nonce = await _start(public)

    response = await _callback(public, monkeypatch, _id_token(email=DESK[0], nonce=nonce), state)

    assert response.status_code == 302
    assert response.headers["location"] == f"{settings.public_app_url}/checkin"
    assert public.cookies.get(COOKIE_NAME)
    # The session is the same one a password produces, so it satisfies current_user.
    me = await public.get("/auth/me")
    assert me.status_code == 200
    assert me.json()["email"] == DESK[0]


async def test_approver_lands_on_the_queue(public, entra_on, monkeypatch):
    state, nonce = await _start(public)

    response = await _callback(public, monkeypatch, _id_token(email=ADMIN[0], nonce=nonce), state)

    assert response.headers["location"] == f"{settings.public_app_url}/submissions"


async def test_upn_carries_the_address_when_the_email_claim_is_absent(
    public, entra_on, monkeypatch
):
    """Most Entra tenants leave `email` unpopulated and put the address in the UPN.
    Case folded, because Entra returns whatever case the mailbox was created with."""
    state, nonce = await _start(public)

    response = await _callback(
        public, monkeypatch, _id_token(upn=DESK[0].upper(), nonce=nonce), state
    )

    assert response.headers["location"] == f"{settings.public_app_url}/checkin"
    assert public.cookies.get(COOKIE_NAME)


async def test_sign_in_is_audited_as_microsoft(public, entra_on, monkeypatch):
    state, nonce = await _start(public)

    await _callback(public, monkeypatch, _id_token(email=ADMIN[0], nonce=nonce), state)

    row = await AuditLog.find_one({"action": "login"})
    assert row is not None
    assert row.actor_email == ADMIN[0]
    assert row.meta["via"] == "microsoft"


# --- sign-ins that must not work -----------------------------------------------------


async def test_a_new_mailbox_raises_an_access_request(public, entra_on, monkeypatch):
    """Proving you own a company mailbox puts you in the queue, and nothing more: the
    row is created pending, with no password and no session."""
    state, nonce = await _start(public)

    response = await _callback(
        public,
        monkeypatch,
        _id_token(email="newjoiner@example.com", name="New Joiner", nonce=nonce),
        state,
    )

    assert _reason(response) == "pending"
    assert not public.cookies.get(COOKIE_NAME)

    requested = await User.find_one(User.email == "newjoiner@example.com")
    assert requested is not None
    assert requested.access_status == "pending"
    # The name is carried so the super admin sees who is asking.
    assert requested.full_name == "New Joiner"
    # No password was set, so the password route cannot be used to get in either.
    assert requested.password_hash == ""


async def test_asking_twice_does_not_make_a_second_request(public, entra_on, monkeypatch):
    for _ in range(2):
        state, nonce = await _start(public)
        response = await _callback(
            public, monkeypatch, _id_token(email="keen@example.com", nonce=nonce), state
        )
        assert _reason(response) == "pending"

    assert await User.find(User.email == "keen@example.com").count() == 1


async def test_a_pending_request_still_cannot_sign_in(public, entra_on, monkeypatch):
    """The waiting state is a real gate, not a label: approval is what opens it."""
    state, nonce = await _start(public)
    await _callback(public, monkeypatch, _id_token(email="waiting@example.com", nonce=nonce), state)

    state, nonce = await _start(public)
    response = await _callback(
        public, monkeypatch, _id_token(email="waiting@example.com", nonce=nonce), state
    )

    assert _reason(response) == "pending"
    assert not public.cookies.get(COOKIE_NAME)


async def test_an_approved_request_can_then_sign_in(public, entra_on, monkeypatch):
    """The whole point of the flow: request, approve, in."""
    state, nonce = await _start(public)
    await _callback(public, monkeypatch, _id_token(email="hired@example.com", nonce=nonce), state)

    approved = await User.find_one(User.email == "hired@example.com")
    approved.access_status = "approved"
    approved.role = "receptionist"
    await approved.save()

    state, nonce = await _start(public)
    response = await _callback(
        public, monkeypatch, _id_token(email="hired@example.com", nonce=nonce), state
    )

    assert response.headers["location"] == f"{settings.public_app_url}/checkin"
    assert public.cookies.get(COOKIE_NAME)


async def test_a_declined_request_is_not_reopened_by_asking_again(public, entra_on, monkeypatch):
    """Otherwise "no" lasts exactly as long as it takes to click the button again."""
    state, nonce = await _start(public)
    await _callback(public, monkeypatch, _id_token(email="denied@example.com", nonce=nonce), state)
    declined = await User.find_one(User.email == "denied@example.com")
    declined.access_status = "rejected"
    await declined.save()

    state, nonce = await _start(public)
    response = await _callback(
        public, monkeypatch, _id_token(email="denied@example.com", nonce=nonce), state
    )

    assert _reason(response) == "no_access"
    assert not public.cookies.get(COOKIE_NAME)
    assert (await User.find_one(User.email == "denied@example.com")).access_status == "rejected"


async def test_deactivated_user_is_turned_away(public, entra_on, monkeypatch):
    """Deactivating an account has to end the Microsoft route too, or it ends nothing:
    the mailbox still exists in the tenant long after somebody leaves. It must not come
    back as a fresh access request either."""
    user = await User.find_one(User.email == DESK[0])
    user.is_active = False
    await user.save()
    state, nonce = await _start(public)

    response = await _callback(public, monkeypatch, _id_token(email=DESK[0], nonce=nonce), state)

    assert _reason(response) == "no_access"
    assert not public.cookies.get(COOKIE_NAME)
    assert (await User.find_one(User.email == DESK[0])).access_status == "approved"


async def test_a_token_signed_by_somebody_else_is_refused(public, entra_on, monkeypatch):
    """Every claim correct -- right tenant, right audience, right issuer, right nonce,
    unexpired -- and signed by a key the tenant never published. The claim checks below
    all pass on this token; only the signature stops it."""
    state, nonce = await _start(public)
    forged = _id_token(email=ADMIN[0], nonce=nonce, key=_OTHER_KEY)

    response = await _callback(public, monkeypatch, forged, state)

    assert _reason(response) == "failed"
    assert not public.cookies.get(COOKIE_NAME)


async def test_a_token_from_another_tenant_is_refused(public, entra_on, monkeypatch):
    """Signed, unexpired, entirely genuine -- and issued for somebody else's directory.
    Without the tid check this is how the whole world signs in."""
    state, nonce = await _start(public)
    foreign = _id_token(email=ADMIN[0], tid="99999999-9999-9999-9999-999999999999", nonce=nonce)

    response = await _callback(public, monkeypatch, foreign, state)

    assert _reason(response) == "failed"
    assert not public.cookies.get(COOKIE_NAME)


async def test_a_token_for_another_application_is_refused(public, entra_on, monkeypatch):
    state, nonce = await _start(public)
    other_app = _id_token(email=ADMIN[0], aud="another-client-id", nonce=nonce)

    response = await _callback(public, monkeypatch, other_app, state)

    assert _reason(response) == "failed"
    assert not public.cookies.get(COOKIE_NAME)


async def test_a_token_from_the_wrong_issuer_is_refused(public, entra_on, monkeypatch):
    state, nonce = await _start(public)
    forged = _id_token(email=ADMIN[0], iss="https://login.example.com/v2.0", nonce=nonce)

    response = await _callback(public, monkeypatch, forged, state)

    assert _reason(response) == "failed"


async def test_an_expired_token_is_refused(public, entra_on, monkeypatch):
    state, nonce = await _start(public)
    stale = _id_token(email=ADMIN[0], nonce=nonce, age=timedelta(minutes=-5))

    response = await _callback(public, monkeypatch, stale, state)

    assert _reason(response) == "failed"


async def test_a_replayed_token_from_another_sign_in_is_refused(public, entra_on, monkeypatch):
    """The nonce ties this id_token to this browser's round trip. A token captured
    from somebody else's sign-in carries their nonce, not the one in our cookie."""
    state, _ = await _start(public)
    someone_elses = _id_token(email=ADMIN[0], nonce="a-nonce-from-a-different-round-trip")

    response = await _callback(public, monkeypatch, someone_elses, state)

    assert _reason(response) == "failed"
    assert not public.cookies.get(COOKIE_NAME)


async def test_a_mismatched_state_is_refused(public, entra_on, monkeypatch):
    """The CSRF defence: without it, an attacker can complete a sign-in in a victim's
    browser using their own authorization code."""
    _, nonce = await _start(public)

    response = await _callback(
        public, monkeypatch, _id_token(email=ADMIN[0], nonce=nonce), "not-the-state-we-issued"
    )

    assert _reason(response) == "failed"
    assert not public.cookies.get(COOKIE_NAME)


async def test_a_callback_with_no_state_cookie_is_refused(public, entra_on, monkeypatch):
    """Someone arriving at the callback cold, without ever passing through /start."""
    response = await _callback(public, monkeypatch, _id_token(email=ADMIN[0]), "invented-state")

    assert _reason(response) == "failed"
    assert not public.cookies.get(COOKIE_NAME)


async def test_a_token_with_no_mailbox_claim_is_refused(public, entra_on, monkeypatch):
    """Neither email nor UPN. Refused rather than matched on "", which would otherwise
    find any account seeded with a blank address."""
    state, nonce = await _start(public)

    response = await _callback(public, monkeypatch, _id_token(nonce=nonce), state)

    assert _reason(response) == "failed"


async def test_a_cancelled_consent_screen_is_refused(public, entra_on, monkeypatch):
    """Entra sends the user back with ?error=access_denied and no code."""
    state, nonce = await _start(public)

    response = await _callback(
        public, monkeypatch, _id_token(email=ADMIN[0], nonce=nonce), state, code=""
    )

    assert _reason(response) == "failed"
    assert not public.cookies.get(COOKIE_NAME)


async def test_a_tampered_state_cookie_is_refused(public, entra_on, monkeypatch):
    """The cookie is signed with JWT_SECRET; editing it invalidates it."""
    state, nonce = await _start(public)
    public.cookies.set(entra.STATE_COOKIE, "not.a.real.jwt")

    response = await _callback(public, monkeypatch, _id_token(email=ADMIN[0], nonce=nonce), state)

    assert _reason(response) == "failed"
    assert not public.cookies.get(COOKIE_NAME)


# --- the token exchange itself ------------------------------------------------------
#
# Every test above stubs _exchange, which is right -- they are about what happens to a
# token once it arrives. That leaves the request that fetches it untested, and it is the
# one piece that talks to Microsoft: a wrong grant_type or a dropped code_verifier means
# sign-in never works anywhere, and nothing above would notice. These drive the real
# function over a mock transport, so the body it builds is what gets asserted.


def _mock_transport(monkeypatch, handler):
    real_client = entra.httpx.AsyncClient

    def factory(**kwargs):
        return real_client(transport=entra.httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(entra.httpx, "AsyncClient", factory)


async def test_the_exchange_posts_the_code_and_the_pkce_verifier(entra_on, monkeypatch):
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["form"] = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        return entra.httpx.Response(200, json={"id_token": "the-token"})

    _mock_transport(monkeypatch, handler)

    assert await entra._exchange("the-code", "the-verifier") == "the-token"
    assert seen["url"] == f"https://login.microsoftonline.com/{TENANT}/oauth2/v2.0/token"
    assert seen["form"] == {
        "client_id": CLIENT,
        "client_secret": "client-secret-value",
        "code": "the-code",
        "grant_type": "authorization_code",
        "redirect_uri": REDIRECT,
        "code_verifier": "the-verifier",
    }


async def test_a_rejected_exchange_is_an_sso_error(entra_on, monkeypatch):
    """Entra answers 400 with invalid_grant for a reused or expired code."""
    _mock_transport(
        monkeypatch, lambda request: entra.httpx.Response(400, json={"error": "invalid_grant"})
    )

    with pytest.raises(entra.SsoError, match="exchange_400"):
        await entra._exchange("stale-code", "verifier")


async def test_a_200_with_no_id_token_is_an_sso_error(entra_on, monkeypatch):
    """A 200 is not the same as a usable answer -- scopes can come back without openid."""
    _mock_transport(
        monkeypatch, lambda request: entra.httpx.Response(200, json={"access_token": "only-this"})
    )

    with pytest.raises(entra.SsoError, match="no_id_token"):
        await entra._exchange("code", "verifier")


async def test_an_unreadable_token_is_refused(public, entra_on, monkeypatch):
    """Not a JWT at all. Must raise rather than fall through to the claim checks."""
    state, _ = await _start(public)

    response = await _callback(public, monkeypatch, "this-is-not-a-jwt", state)

    assert _reason(response) == "failed"
    assert not public.cookies.get(COOKIE_NAME)


async def test_the_callback_refuses_when_not_configured(public, monkeypatch):
    """The start route is not the only way in -- a stale bookmark hits this directly."""
    monkeypatch.setattr(settings, "ms_client_id", "")

    response = await public.get("/auth/microsoft/callback?code=x&state=y")

    assert _reason(response) == "not_configured"
    assert not public.cookies.get(COOKIE_NAME)


async def test_an_access_request_is_audited(public, entra_on, monkeypatch):
    """Who asked, and when -- the question a super admin has when a name they do not
    recognise appears in the queue."""
    state, nonce = await _start(public)

    await _callback(
        public, monkeypatch, _id_token(email="contractor@example.com", nonce=nonce), state
    )

    row = await AuditLog.find_one({"action": "access_requested"})
    assert row is not None
    assert row.meta["via"] == "microsoft"
    assert row.meta["email"] == "contractor@example.com"


async def test_a_pending_account_cannot_hold_a_session(public, entra_on, monkeypatch):
    """Defence in depth at the chokepoint every authenticated route passes through:
    even handed a token, a pending account is not signed in."""
    state, nonce = await _start(public)
    await _callback(public, monkeypatch, _id_token(email="ghost@example.com", nonce=nonce), state)
    pending = await User.find_one(User.email == "ghost@example.com")

    from app.auth import mint_token, set_session_cookie  # noqa: PLC0415 -- test-local

    class _Sink:
        def __init__(self):
            self.cookies = {}

        def set_cookie(self, key, value, **_):
            self.cookies[key] = value

    sink = _Sink()
    set_session_cookie(sink, mint_token(pending))
    public.cookies.set(COOKIE_NAME, sink.cookies[COOKIE_NAME])

    assert (await public.get("/auth/me")).status_code == 401


async def test_a_pending_account_cannot_use_the_password_route(public, entra_on, monkeypatch):
    """It has no password, and setting one must not be a way around the gate."""
    state, nonce = await _start(public)
    await _callback(public, monkeypatch, _id_token(email="sneaky@example.com", nonce=nonce), state)
    pending = await User.find_one(User.email == "sneaky@example.com")
    pending.password_hash = await hash_password(NEW_ACCOUNT_PASSWORD)
    await pending.save()

    response = await public.post(
        "/auth/login", json={"email": "sneaky@example.com", "password": NEW_ACCOUNT_PASSWORD}
    )

    assert response.status_code == 401
    assert not public.cookies.get(COOKIE_NAME)


async def test_an_empty_password_hash_cannot_be_matched(public, entra_on, monkeypatch):
    """An approved-but-passwordless account is a Microsoft-only account. The password
    route must refuse it however the request is shaped, including an empty string."""
    state, nonce = await _start(public)
    await _callback(public, monkeypatch, _id_token(email="msonly@example.com", nonce=nonce), state)
    user = await User.find_one(User.email == "msonly@example.com")
    user.access_status = "approved"
    await user.save()

    for attempt in ("", " ", "anything"):
        response = await public.post(
            "/auth/login", json={"email": "msonly@example.com", "password": attempt}
        )
        assert response.status_code in (401, 422), attempt
        assert not public.cookies.get(COOKIE_NAME)
