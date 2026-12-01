import asyncio
from datetime import timedelta

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from bson.errors import InvalidId
from fastapi import Cookie, Depends, HTTPException, status
import jwt
from jwt import PyJWTError

from app.config import settings
from app.models import Role, User, as_utc, site, utcnow

COOKIE_NAME = "vl_session"
_hasher = PasswordHasher()  # argon2id defaults

# Both of these run on a worker thread. Argon2id is memory-hard by design -- that is the
# property that makes it worth using -- and at the library defaults one hash costs tens of
# milliseconds of solid CPU. On the event loop that is not this login being slow, it is
# every other request in the process stopping dead for the duration: a burst of sign-ins
# at 9am serialises the reception desk behind it.


async def hash_password(raw: str) -> str:
    return await asyncio.to_thread(_hasher.hash, raw)


async def verify_password(raw: str, hashed: str) -> bool:
    return await asyncio.to_thread(_verify, raw, hashed)


def _verify(raw: str, hashed: str) -> bool:
    try:
        return _hasher.verify(hashed, raw)
    except (VerifyMismatchError, ValueError):
        return False


# Something for /auth/login to verify against when the email matches no account, so the
# two failures cost the same. The route always claimed "roughly the same work either
# way" and never did it: a miss returned before any hashing happened and a hit paid for
# argon2, which is a millisecond against tens of them -- enough to enumerate who has an
# account here. Hashed once at import; the value is not a credential.
DECOY_HASH = _hasher.hash("no-account-with-this-address")


def mint_token(user: User) -> str:
    now = utcnow()
    payload = {
        "sub": str(user.id),
        "email": user.email,
        "role": user.role,
        # Float, not whole seconds (RFC 7519 allows fractions): logout revokes tokens
        # issued before it, and a whole-second iat left a one-second window either way.
        "iat": now.timestamp(),
        # How long a session lasts is a super admin's call on the Settings screen, so
        # both the token and the cookie below read it live rather than at import.
        "exp": now + timedelta(hours=site().session_hours),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def set_session_cookie(response, token: str, *, secure: bool = False) -> None:
    """`secure` comes from the caller, which knows the request's scheme.

    It used to be `settings.is_prod` alone, and that fails open: a deployment that
    forgets ENVIRONMENT serves over TLS while handing out session cookies a network
    attacker can read off the first plaintext request. Any https request now gets a
    Secure cookie whatever the environment claims to be.
    """
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        httponly=True,
        secure=secure or settings.is_prod,
        samesite="lax",
        max_age=site().session_hours * 3600,
        path="/",
    )


def clear_session_cookie(response) -> None:
    response.delete_cookie(COOKIE_NAME, path="/")


_UNAUTHORIZED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated"
)


async def current_user(vl_session: str | None = Cookie(default=None)) -> User:
    if not vl_session:
        raise _UNAUTHORIZED
    try:
        payload = jwt.decode(
            vl_session, settings.jwt_secret, algorithms=[settings.jwt_algorithm]
        )
    except PyJWTError:
        raise _UNAUTHORIZED
    try:
        user = await User.get(payload.get("sub", ""))
    except (InvalidId, TypeError):  # tampered or malformed subject
        raise _UNAUTHORIZED
    # access_status alongside is_active: an account awaiting approval, or one that was
    # turned down, must not hold a session even if something later hands it a token.
    # This is the single chokepoint every authenticated route passes through.
    if user is None or not user.is_active or user.access_status != "approved":
        raise _UNAUTHORIZED
    # Sessions are stateless, so a token keeps whatever role it was minted with for up
    # to SESSION_HOURS. Re-reading is_active covers deactivation; this covers the other
    # two: a password reset has to end the sessions it was reset because of, and an
    # admin demoted at 10am must not keep approving until their cookie expires at 10pm.
    changed = as_utc(user.credentials_changed_at)
    if changed and payload.get("iat", 0) < changed.timestamp():
        raise _UNAUTHORIZED
    return user


def end_sessions(user: User) -> None:
    """Make every token issued to `user` so far stop working (caller saves).

    Rounded *up* to the next millisecond because Mongo stores datetimes at millisecond
    precision and truncates: stamped as-is, a token minted in the same millisecond would
    read as issued after the revocation and survive it.
    """
    now = utcnow()
    user.credentials_changed_at = now.replace(microsecond=now.microsecond // 1000 * 1000) + timedelta(
        milliseconds=1
    )


def require_role(*roles: Role):
    """Dependency factory. ponytail: three roles as a literal check -- a permissions
    collection is config for a value that does not change until role #4 exists."""

    async def dep(user: User = Depends(current_user)) -> User:
        if user.role not in roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient permissions"
            )
        return user

    return dep


# Creating departments, users and form templates.
require_super_admin = require_role("super_admin")
# Acting on a visit request. A plain "admin" is department-scoped on top of this --
# the role check says "may approve something", department_filter says "may approve
# *this*".
require_approver = require_role("admin", "super_admin")


def department_filter(user: User) -> dict:
    """Mongo conditions restricting a submission query to what `user` may see.

    Visibility is uniform: every signed-in role -- receptionist, any department
    admin, super admin -- sees every submission. Only *deciding* one is scoped,
    by department (or super admin) -- see _authorize_decision in
    routers/submissions.py. Kept as a function, not deleted outright, because
    three routes (submissions list, calendar, reports) call it and must keep
    agreeing on what "visible" means; `user` is unused today but this is the
    one place that rule would come back if it ever needs to.
    """
    return {}
