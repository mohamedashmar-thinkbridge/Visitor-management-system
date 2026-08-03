from datetime import timedelta

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from bson.errors import InvalidId
from fastapi import Cookie, Depends, HTTPException, status
from jose import JWTError, jwt

from app.config import settings
from app.models import Role, User, utcnow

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
        "exp": now + timedelta(hours=settings.session_hours),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def set_session_cookie(response, token: str) -> None:
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        httponly=True,
        secure=settings.is_prod,
        samesite="lax",
        max_age=settings.session_hours * 3600,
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
    return user


def require_role(*roles: Role):
    """Dependency factory. ponytail: two roles as a literal check -- a permissions
    collection is config for a value that does not change until role #4 exists."""

    async def dep(user: User = Depends(current_user)) -> User:
        if user.role not in roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient permissions"
            )
        return user

    return dep


require_admin = require_role("admin")
