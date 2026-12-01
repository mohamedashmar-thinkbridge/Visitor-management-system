from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse

from app.auth import (
    DECOY_HASH,
    clear_session_cookie,
    current_user,
    end_sessions,
    mint_token,
    set_session_cookie,
    verify_password,
)
from app.config import settings
from app.models import User
from app.ratelimit import limiter
from app.schemas import LoginIn, UserOut
from app.services import audit, entra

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
    # Same message and the same work either way -- do not leak which half of the
    # credential pair was wrong, by the reply or by how long it took to arrive. The
    # decoy hash is what makes the second half true; see auth.DECOY_HASH.
    #
    # `or not user.password_hash` covers the Microsoft-provisioned accounts, which
    # carry no password at all. Verifying "" against argon2 would fail anyway, but it
    # would fail *fast* -- and that timing difference is exactly what the decoy exists
    # to remove.
    correct = await verify_password(
        payload.password, user.password_hash if user and user.password_hash else DECOY_HASH
    )
    if user is None or not user.is_active or user.access_status != "approved" or not correct:
        await audit.log("login_failed", "user", request=request, email=payload.email.lower())
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password")

    set_session_cookie(response, mint_token(user), secure=request.url.scheme == "https")
    await audit.log("login", "user", str(user.id), actor=user, request=request)
    return _out(user)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(response: Response, vl_session: str | None = Cookie(default=None)):
    """End the session on the server, not just in this browser (pentest #13).

    Sessions are stateless JWTs, so clearing the cookie used to be all logout did: a copy
    of the token kept working until it expired. Stamping credentials_changed_at reuses the
    revocation current_user already enforces for password resets -- which means logout
    signs the user out on every device, the accepted trade-off for not keeping a token
    store. Exact because mint_token issues a fractional `iat`.
    """
    try:
        user = await current_user(vl_session)
    except HTTPException:
        user = None  # already expired or never signed in: nothing to revoke
    if user is not None:
        end_sessions(user)
        await user.save()
    clear_session_cookie(response)


@router.get("/me", response_model=UserOut)
async def me(user: User = Depends(current_user)):
    return _out(user)


# --- Microsoft Entra ID -------------------------------------------------------------
#
# Two routes the *browser* navigates to, not the API client: an OAuth redirect cannot
# be a fetch. Both end in a 302 back to the frontend, so neither returns a body and
# neither has a response_model.
#
# What they deliberately share with the password path above: mint_token and
# set_session_cookie. A Microsoft sign-in produces exactly the session a password
# produces, which is what keeps SESSION_HOURS, the credentials_changed_at revocation
# in auth.current_user, and every role and department check working untouched.


def _to_login(reason: str) -> RedirectResponse:
    """Back to the sign-in page with a code it turns into a sentence.

    Three codes, deliberately coarser than the dozen SsoError raises: a person can act
    on "no account" and on "not set up", and every other failure is "try again". The
    real reason goes to the audit log, where it does not help someone probing this.
    """
    return RedirectResponse(
        f"{settings.public_app_url}/login?sso_error={reason}", status_code=status.HTTP_302_FOUND
    )


@router.get("/microsoft/start")
async def microsoft_start(request: Request):
    if not settings.microsoft_enabled:
        return _to_login("not_configured")
    url, state_cookie = entra.begin()
    response = RedirectResponse(url, status_code=status.HTTP_302_FOUND)
    response.set_cookie(
        key=entra.STATE_COOKIE,
        value=state_cookie,
        httponly=True,
        secure=request.url.scheme == "https" or settings.is_prod,
        # Lax, never Strict. The browser arrives back here as a top-level navigation
        # from login.microsoftonline.com, which is cross-site: Strict would withhold
        # this cookie on exactly the one request that needs it, and every sign-in
        # would fail the state check.
        samesite="lax",
        max_age=int(entra.STATE_TTL.total_seconds()),
        path="/",
    )
    return response


@router.get("/microsoft/callback")
async def microsoft_callback(request: Request, code: str = "", state: str = ""):
    if not settings.microsoft_enabled:
        return _to_login("not_configured")
    try:
        email, name = await entra.complete(code, state, request.cookies.get(entra.STATE_COOKIE))
    except entra.SsoError as exc:
        await audit.log("login_failed", "user", request=request, via="microsoft", reason=str(exc))
        return _to_login("failed")

    user = await User.find_one(User.email == email)
    if user is None:
        # First arrival from this mailbox. Record the request instead of turning them
        # away: everyone reaching this line has proved they own an address in *our*
        # tenant (entra checks `tid`), and that is what earns a place in the queue --
        # not a role. The row is created unusable and stays that way until a super
        # admin approves it and chooses what it may do. Authentication here,
        # authorisation on the Users screen.
        await User(email=email, full_name=name or email, access_status="pending").insert()
        await audit.log("access_requested", "user", request=request, email=email, via="microsoft")
        return _to_login("pending")
    if user.access_status == "pending":
        # Asked before, still waiting. Same answer, and no second row.
        return _to_login("pending")
    if user.access_status == "rejected" or not user.is_active:
        # Turned down, or suspended. Deliberately not re-opened as a fresh request:
        # otherwise "no" lasts exactly until the person clicks the button again.
        await audit.log(
            "login_failed", "user", str(user.id), request=request, email=email, via="microsoft"
        )
        return _to_login("no_access")

    # Same rule as the password path, which applies it in the browser
    # (frontend/app/login/page.tsx): land where the role's work is.
    landing = "/checkin" if user.role == "receptionist" else "/submissions"
    response = RedirectResponse(
        f"{settings.public_app_url}{landing}", status_code=status.HTTP_302_FOUND
    )
    set_session_cookie(response, mint_token(user), secure=request.url.scheme == "https")
    response.delete_cookie(entra.STATE_COOKIE, path="/")
    await audit.log("login", "user", str(user.id), actor=user, request=request, via="microsoft")
    return response
