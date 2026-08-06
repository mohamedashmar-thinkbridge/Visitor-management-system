import asyncio
from contextlib import asynccontextmanager, suppress
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.config import production_secret_problem, settings
from app.db import close_db, init_db
from app.ratelimit import limiter
from app.routers import (
    auth,
    calendar,
    departments,
    files,
    forms,
    notifications,
    photos as photos_router,
    public,
    reports,
    site as site_router,
    submissions,
    users,
)
from app.services import photos, site, visits
from app.validation import ValidationFailed


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Refuse to start rather than serve production traffic on a forgeable key. This is
    # the one misconfiguration that leaves no symptom to notice later: the app comes up,
    # logins work, and every session cookie and badge code on it can be minted by
    # anyone who has read the repository.
    if problem := production_secret_problem(settings):
        raise RuntimeError(
            f"Refusing to start: {problem}. Generate one with: "
            'python -c "import secrets; print(secrets.token_urlsafe(48))"'
        )
    # Same reasoning, different variable. SITE_TIMEZONE seeds the site settings row the
    # first time the platform starts, and a zone that cannot be resolved shows up as a
    # 500 on the first submission and on /public/today while logins and every list read
    # keep working -- which reads as a broken app rather than a typo in one variable.
    # Checked before the row is written, so the bad value never becomes the stored one.
    # Editing it later goes through SiteSettingsIn, which refuses the same thing.
    try:
        ZoneInfo(settings.site_timezone)
    except Exception as exc:  # noqa: BLE001 -- ZoneInfo raises several types
        raise RuntimeError(
            f"Refusing to start: SITE_TIMEZONE={settings.site_timezone!r} is not a zone "
            f"this build can resolve ({exc}). Use an IANA name such as Asia/Kolkata, "
            "with no quotes and no trailing spaces."
        ) from exc
    await init_db()
    # Stamp the visitor reference onto submissions that predate it being stored. After
    # init_db, because it needs the collection and the index; before anything serves, so
    # no visitor can type a code that has not been backfilled yet. A no-op on every boot
    # after the first. See visits.backfill_references for why this is not a manual step.
    await visits.backfill_references()
    # Load the settings a super admin owns -- closing time, visit lengths, session
    # length -- into the process. Read through models.site(), which falls back to the
    # environment until this runs, so a failure here degrades to the .env values rather
    # than to nothing.
    await site.current()
    # The photo retention sweep. Started here rather than deployed as its own cron
    # service so the policy is enforced wherever the app runs, with nothing extra to
    # configure -- a retention window that depends on a second deployment being wired
    # up correctly is a window that quietly is not enforced. See services/photos.py.
    sweep = asyncio.create_task(photos.purge_loop())
    try:
        yield
    finally:
        sweep.cancel()
        with suppress(asyncio.CancelledError):
            await sweep
        await close_db()


app = FastAPI(
    title="Dynamic Visitor & Form Management Platform",
    version="0.1.0",
    lifespan=lifespan,
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,  # explicit list; never "*" with credentials
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Only when it would do something. Added unconditionally with the ["*"] default it is a
# middleware hop that inspects every request to allow all of them.
if settings.allowed_hosts != ["*"]:
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    # This app answers with JSON and with image bytes from /files. Nothing it serves
    # should ever load a script, a stylesheet or a frame, so say so: an injection that
    # reached a response body would have nowhere to reach out to.
    response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
    # Keyed off the live scheme, not only ENVIRONMENT. `is_prod` fails open -- a
    # deployment that forgets the variable serves over TLS with no HSTS and, below in
    # auth.set_session_cookie, hands out session cookies without Secure. Behind a
    # TLS-terminating proxy this needs uvicorn's --proxy-headers to see https; see
    # docs/DEPLOYMENT-SECURITY.md.
    if settings.is_prod or request.url.scheme == "https":
        response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"
    return response


@app.exception_handler(ValidationFailed)
async def validation_failed_handler(request: Request, exc: ValidationFailed):
    return JSONResponse(status_code=422, content={"detail": "Validation failed", "errors": exc.errors})


app.include_router(auth.router)
app.include_router(users.router)
app.include_router(departments.router)
app.include_router(forms.router)
app.include_router(submissions.router)
app.include_router(calendar.router)
app.include_router(reports.router)
app.include_router(files.router)
app.include_router(notifications.router)
app.include_router(photos_router.router)
app.include_router(site_router.router)
# The only unauthenticated surface besides /auth/login and /health.
app.include_router(public.router)


@app.get("/health", tags=["meta"])
async def health():
    return {"status": "ok", "environment": settings.environment}
