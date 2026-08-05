from datetime import timedelta

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from bson.errors import InvalidId
from fastapi import Cookie, Depends, HTTPException, status
from jose import JWTError, jwt

from app.config import settings
from app.models import Role, User, as_utc, site, utcnow

COOKIE_NAME = "vl_session"
_hasher = PasswordHasher()  # argon2id defaults


def hash_password(raw: str) -> str:
    return _hasher.hash(raw)


def verify_password(raw: str, hashed: str) -> bool:
    try:
        return _hasher.verify(hashed, raw)
    except (VerifyMismatchError, ValueError):
        return False


def mint_token(user: User) -> str:
    now = utcnow()
    payload = {
        "sub": str(user.id),
        "email": user.email,
        "role": user.role,
        "iat": now,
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
    except JWTError:
        raise _UNAUTHORIZED
    try:
        user = await User.get(payload.get("sub", ""))
    except (InvalidId, TypeError):  # tampered or malformed subject
        raise _UNAUTHORIZED
    if user is None or not user.is_active:
        raise _UNAUTHORIZED
    # Sessions are stateless, so a token keeps whatever role it was minted with for up
    # to SESSION_HOURS. Re-reading is_active covers deactivation; this covers the other
    # two: a password reset has to end the sessions it was reset because of, and an
    # admin demoted at 10am must not keep approving until their cookie expires at 10pm.
    changed = as_utc(user.credentials_changed_at)
    if changed and payload.get("iat", 0) < changed.timestamp():
        raise _UNAUTHORIZED
    return user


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

    The single place the visibility rule lives, so a new route cannot forget it.
    An admin with no departments assigned matches `$in: []` -- nothing at all.
    That is deliberate: a department admin who has not been given a department is
    not an admin of anything yet.
    """
    if user.role == "super_admin":
        return {}
    if user.role == "admin":
        return {"department_id": {"$in": user.departments}}
    return {"submitted_by": str(user.id)}  # receptionist: only what they typed
