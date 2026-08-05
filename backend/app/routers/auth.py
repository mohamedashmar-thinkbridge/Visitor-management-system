from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from app.auth import (
    clear_session_cookie,
    current_user,
    mint_token,
    set_session_cookie,
    verify_password,
)
from app.models import User
from app.ratelimit import limiter
from app.schemas import LoginIn, UserOut
from app.services import audit

router = APIRouter(prefix="/auth", tags=["auth"])


def _out(user: User) -> UserOut:
    return UserOut(
        id=str(user.id),
        email=user.email,
        full_name=user.full_name,
        role=user.role,
        departments=user.departments,
        is_active=user.is_active,
    )


@router.post("/login", response_model=UserOut)
@limiter.limit("10/minute")
async def login(request: Request, payload: LoginIn, response: Response):
    user = await User.find_one(User.email == payload.email.lower())
    # Same message and roughly the same work either way -- do not leak which
    # half of the credential pair was wrong.
    if user is None or not user.is_active or not verify_password(payload.password, user.password_hash):
        await audit.log("login_failed", "user", request=request, email=payload.email.lower())
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password")

    set_session_cookie(response, mint_token(user), secure=request.url.scheme == "https")
    await audit.log("login", "user", str(user.id), actor=user, request=request)
    return _out(user)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(response: Response):
    clear_session_cookie(response)


@router.get("/me", response_model=UserOut)
async def me(user: User = Depends(current_user)):
    return _out(user)
