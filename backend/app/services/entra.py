"""Microsoft Entra ID sign-in: the OIDC protocol, kept out of the route.

Authorization code flow with PKCE. What this module deliberately does *not* do is
decide who may sign in -- it answers "which mailbox is this, really" and nothing
else. Matching that address to an account is the router's job, and creating one is
nobody's: see routers/auth.py.

The round trip is two calls, and the state between them lives in a signed cookie
rather than a server-side store. Ten minutes of one user's PKCE verifier does not
justify Redis or a collection, and a cookie survives a restart mid-sign-in where a
process-local dict would not.
"""

import base64
import hashlib
import secrets
from datetime import timedelta
from urllib.parse import urlencode

import httpx
import jwt
from jwt import PyJWTError

from app.config import settings
from app.models import utcnow

# Scoped to "/" like the session cookie, not to /auth/microsoft. A deployment reaches
# this API through the frontend's /api rewrite, so the path the *browser* knows is
# /api/auth/microsoft/callback -- a cookie scoped to the path this app sees would be
# set and then never sent back.
STATE_COOKIE = "vl_oidc"
STATE_TTL = timedelta(minutes=10)

# How long to wait on Microsoft's token endpoint. Bounded because this call happens
# inside a request a person is watching redirect: a hung exchange with no timeout
# holds a worker until the client gives up, and the browser shows a blank tab.
_EXCHANGE_TIMEOUT = 10.0


class SsoError(Exception):
    """Why this sign-in cannot proceed.

    The message is a short code, not prose. It goes to the audit log; the login page
    owns the wording the user reads, and gets a coarser reason than this (see
    routers/auth.py) because "your tenant is wrong" and "no account here" are the
    same event to anybody probing the endpoint.
    """


def _endpoint(name: str) -> str:
    """v2.0, not v1: it is the endpoint that issues an OIDC id_token with `tid`."""
    return f"https://login.microsoftonline.com/{settings.ms_tenant_id}/oauth2/v2.0/{name}"


def _issuer() -> str:
    return f"https://login.microsoftonline.com/{settings.ms_tenant_id}/v2.0"


def begin() -> tuple[str, str]:
    """(url to send the browser to, value for the state cookie)."""
    verifier = secrets.token_urlsafe(64)
    # S256, never "plain". The challenge is what stops an attacker who intercepts the
    # authorization code from redeeming it -- with "plain" the verifier is in the URL.
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    )
    state = secrets.token_urlsafe(24)
    nonce = secrets.token_urlsafe(24)

    url = f"{_endpoint('authorize')}?" + urlencode(
        {
            "client_id": settings.ms_client_id,
            "response_type": "code",
            "redirect_uri": settings.ms_redirect_uri,
            "response_mode": "query",
            # openid yields the id_token; email and profile carry the address. No Graph
            # scope on purpose -- nothing here reads the directory, and asking for one
            # would put a consent prompt in front of every member of staff.
            "scope": "openid email profile",
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    cookie = jwt.encode(
        {"state": state, "nonce": nonce, "verifier": verifier, "exp": utcnow() + STATE_TTL},
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )
    return url, cookie


async def complete(code: str, state: str, cookie: str | None) -> tuple[str, str]:
    """(mailbox, display name) behind a finished round trip. Raises SsoError otherwise.

    The name is carried so a pending access request can show a super admin who is
    asking. It is cosmetic and may be empty; the mailbox is the identity.
    """
    if not cookie:
        raise SsoError("no_state_cookie")
    try:
        stashed = jwt.decode(cookie, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
    except PyJWTError:
        # Tampered, or simply older than STATE_TTL -- someone who left the Microsoft
        # page open over lunch lands here, which is why the login page says "try again".
        raise SsoError("bad_state_cookie") from None

    # compare_digest, not ==: this is the CSRF defence for the whole flow, and a
    # comparison that returns early tells an attacker where their guess diverged.
    if not state or not secrets.compare_digest(stashed.get("state", ""), state):
        raise SsoError("state_mismatch")
    if not code:
        # Entra sends the user back with ?error=access_denied and no code when they
        # cancel at the consent screen. Not worth its own path -- it is not a sign-in.
        # Checked here rather than in _exchange because that is the HTTP call, and
        # validating an argument inside the thing you would stub to test it means the
        # check is not really there.
        raise SsoError("no_code")

    id_token = await _exchange(code, stashed.get("verifier", ""))
    return _identity(id_token, stashed.get("nonce", ""))


async def _exchange(code: str, verifier: str) -> str:
    """Trade the authorization code for an id_token, server to server."""
    async with httpx.AsyncClient(timeout=_EXCHANGE_TIMEOUT) as client:
        response = await client.post(
            _endpoint("token"),
            data={
                "client_id": settings.ms_client_id,
                "client_secret": settings.ms_client_secret,
                "code": code,
                "grant_type": "authorization_code",
                "redirect_uri": settings.ms_redirect_uri,
                "code_verifier": verifier,
            },
        )
    if response.status_code != 200:
        raise SsoError(f"exchange_{response.status_code}")
    id_token = response.json().get("id_token")
    if not id_token:
        raise SsoError("no_id_token")
    return id_token


def _identity(id_token: str, nonce: str) -> tuple[str, str]:
    """The address this token vouches for, after every claim that matters is checked.

    ponytail: the signature is not verified, and that is a deliberate reading of OIDC
    Core 3.1.3.7 clause 6 -- this token came back from a direct TLS call to the
    tenant's own token endpoint in _exchange, never through the browser, so the
    transport is what authenticates it. Verifying it anyway would mean fetching the
    tenant JWKS, caching it, and handling rotation; that buys nothing over TLS here
    and adds the failure mode where every sign-in in the building breaks on the
    morning Microsoft rolls a signing key.

    The ceiling, and it is a hard one: this holds *only* while the token arrives over
    the back channel. If it ever starts coming from the browser instead -- an implicit
    flow, a client-side hand-off, a token posted to an endpoint -- the transport no
    longer proves anything and this must become a real signature check against the
    JWKS before any of the claims below are trusted.
    """
    try:
        # Decode without verifying anything: the checks that matter are spelled out
        # below, and every one of them must produce its own SsoError rather than a
        # library exception. Each flag is named even though PyJWT already defaults them
        # off once `verify_signature` is false -- an unverified decode is worth being
        # unambiguous about, and a future PyJWT that changes those defaults must not
        # quietly start raising InvalidAudienceError where `wrong_audience` belongs.
        claims = jwt.decode(
            id_token,
            options={
                "verify_signature": False,
                "verify_aud": False,
                "verify_exp": False,
                "verify_iss": False,
                "verify_nbf": False,
            },
        )
    except PyJWTError:
        raise SsoError("unreadable_token") from None

    # Each of these is load-bearing, so each is spelled out rather than left to a
    # library flag somebody could flip off. `tid` most of all: a token minted for
    # another Microsoft tenant is real, signed, and unexpired -- it is only this line
    # that stops the entire world's Microsoft accounts signing in to your reception.
    if claims.get("tid") != settings.ms_tenant_id:
        raise SsoError("wrong_tenant")
    if claims.get("aud") != settings.ms_client_id:
        raise SsoError("wrong_audience")
    if claims.get("iss") != _issuer():
        raise SsoError("wrong_issuer")
    if not secrets.compare_digest(str(claims.get("nonce", "")), nonce):
        raise SsoError("nonce_mismatch")
    exp = claims.get("exp")
    if not isinstance(exp, (int, float)) or exp < utcnow().timestamp():
        raise SsoError("token_expired")

    # `email` is only present when the tenant populates it; `preferred_username` holds
    # the UPN, which is where most Entra tenants actually keep the address. A token
    # carrying neither is refused rather than matched against an empty string -- that
    # would find whichever account was seeded with a blank email, if one ever is.
    address = (claims.get("email") or claims.get("preferred_username") or "").strip().lower()
    if "@" not in address:
        raise SsoError("no_mailbox_claim")
    return address, str(claims.get("name") or "").strip()
