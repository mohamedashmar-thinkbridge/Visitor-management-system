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

import asyncio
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


# An hour, against PyJWKClient's default of five minutes. The default would put a fetch
# in front of most sign-ins at a reception desk, where they arrive minutes apart -- an
# extra round trip inside a redirect somebody is watching, for a key set that changes a
# few times a year. Staleness is not the risk it looks like: get_signing_key refetches
# on its own the moment a token arrives with a `kid` it has not seen, so a rotation is
# picked up on the first token signed with the new key rather than up to an hour later.
_JWKS_LIFESPAN = 3600.0

# One JWKS client per tenant, kept for the life of the process. Keyed on the URL rather
# than held in a single global so that changing the tenant -- in settings, or in a test
# -- cannot go on serving the previous tenant's keys.
_JWKS_CLIENTS: dict[str, jwt.PyJWKClient] = {}


def _jwks() -> jwt.PyJWKClient:
    url = f"https://login.microsoftonline.com/{settings.ms_tenant_id}/discovery/v2.0/keys"
    client = _JWKS_CLIENTS.get(url)
    if client is None:
        client = _JWKS_CLIENTS[url] = jwt.PyJWKClient(
            url, cache_keys=True, lifespan=_JWKS_LIFESPAN, timeout=_EXCHANGE_TIMEOUT
        )
    return client


async def _signing_key(id_token: str):
    """The tenant's public key for this token's `kid`.

    On a worker thread because PyJWKClient fetches over blocking urllib, and this runs
    inside a request a person is watching redirect. Cached, so the fetch is roughly
    hourly rather than once per sign-in.
    """
    try:
        signing_key = await asyncio.to_thread(_jwks().get_signing_key_from_jwt, id_token)
    except PyJWTError:
        # Covers an unreadable header and a JWKS endpoint that would not answer, because
        # PyJWKClientError subclasses PyJWTError. Either way there is no key, so there is
        # nothing to trust -- refusing is the only safe branch.
        raise SsoError("no_signing_key") from None
    return signing_key.key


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
    return _identity(id_token, stashed.get("nonce", ""), await _signing_key(id_token))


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


def _identity(id_token: str, nonce: str, key) -> tuple[str, str]:
    """The address this token vouches for, after the signature and every claim that
    matters is checked. `key` is the tenant's public key, from _signing_key.

    The signature is verified even though this token came back over a direct TLS call
    to the tenant's own token endpoint in _exchange and never through the browser --
    which under OIDC Core 3.1.3.7 clause 6 would permit skipping it. TLS is one control,
    and it is the wrong one to rest a whole sign-in on: it says the bytes came from
    login.microsoftonline.com, not that this tenant minted them, and it stops proving
    even that the day the token starts arriving by any other route.
    """
    try:
        # RS256 named explicitly, never the `alg` out of the header. Trusting the header
        # is the algorithm-confusion attack: an attacker re-signs the token as HS256
        # using the tenant's *public* key -- which is published -- as the HMAC secret,
        # and a decode that believes the header verifies it happily.
        #
        # The signature is checked here; the claims are checked by hand below rather
        # than by the library, so that each one raises its own SsoError instead of an
        # InvalidAudienceError the caller would have to unpick. Each flag is named even
        # where PyJWT's default matches, so a future default cannot quietly change which
        # error a wrong audience produces.
        claims = jwt.decode(
            id_token,
            key,
            algorithms=["RS256"],
            options={
                "verify_signature": True,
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
