import asyncio
import logging
import math
import uuid
from contextlib import asynccontextmanager, suppress
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.config import production_secret_problem, settings
from app.db import close_db, init_db
from app.models import site as site_settings  # `site` is taken by services.site below
from app.ratelimit import client_ip, limiter
from app.routers import (
    abuse_policy as abuse_policy_router,
    auth,
    calendar,
    departments,
    files,
    forms,
    mail as mail_router,
    notifications,
    photos as photos_router,
    public,
    reports,
    security as security_router,
    site as site_router,
    submissions,
    teams_bot,
    users,
)
from app.services import abuse, blocklist, photos, reputation, site, visits
from app.validation import ValidationFailed

log = logging.getLogger(__name__)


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
    # Same reasoning as site.current() above, for the portal's spam/abuse controls --
    # and reputation.refresh() has to follow it, since the disposable-domain set is
    # derived from this row and cached separately (see reputation.DOMAINS).
    await abuse.current()
    reputation.refresh()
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


def api_docs_urls(config) -> dict:
    """Swagger UI, ReDoc and the OpenAPI schema off in production (pentest #16): a full
    map of every admin route is recon an anonymous visitor does not need. Kept locally,
    where it is how the API gets explored."""
    return dict(docs_url=None, redoc_url=None, openapi_url=None) if config.is_prod else {}


app = FastAPI(
    title="Dynamic Visitor & Form Management Platform",
    version="0.1.0",
    lifespan=lifespan,
    **api_docs_urls(settings),
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# Only when it would do something. Added unconditionally with the ["*"] default it is a
# middleware hop that inspects every request to allow all of them.
if settings.allowed_hosts != ["*"]:
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)


# Headroom over the attachment limit for multipart framing and boundaries. The cap has to
# clear the largest legitimate upload or it becomes an outage on the biggest attachment.
BODY_OVERHEAD_BYTES = 1024 * 1024


def _public_surface(request: Request) -> bool:
    """Is this a route an anonymous caller reaches? The scope of an IP block.

    `/public` is the visitor portal. `POST /files` is the upload route, which needs a
    session -- included anyway, because a stolen or shared staff session used to push
    files at the server is the other half of what somebody would be blocked for, and
    refusing an upload costs a blocked staff member one screen rather than the whole app.
    """
    path = request.url.path
    return path.startswith("/public") or (path == "/files" and request.method == "POST")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    # Refused before the body is read, which is the point: /files caps the bytes it
    # streams, but a 100MB JSON body to /public/submissions was parsed into Python objects
    # in full before any check in that route ran -- cheaper for an anonymous caller than
    # any of the abuse this app defends against, and cheaper than the parse it triggers.
    # Advisory rather than authoritative: Content-Length can lie, and a chunked body sends
    # none at all. Set the limit on the proxy too; this stops the honest large body and the
    # lazy attack, and /files still counts what it actually reads.
    declared = request.headers.get("content-length")
    if declared and declared.isdigit():
        if int(declared) > site_settings().max_upload_bytes + BODY_OVERHEAD_BYTES:
            return JSONResponse(status_code=413, content={"detail": "That request is too large"})

    # An address a super admin has shut out, refused before it reaches a route. Here
    # rather than as a dependency because this is where a request is cheapest to turn
    # away, and because it has to cover every public route at once rather than be
    # remembered on each new one.
    #
    # The anonymous surface only: the visitor portal, and the upload route by POST.
    # GET /files/* stays open because those are authenticated staff reads, and an office
    # behind one NAT address must not lose reception's photo thumbnails because somebody
    # on the guest wifi was probing the form. See models.BlockedIP.
    if _public_surface(request) and await blocklist.is_blocked(client_ip(request)):
        return JSONResponse(
            status_code=403,
            content={"detail": "This service is not available from your network."},
        )

    # One id per request, on the response and on the log line of anything that crashes,
    # so a user's "it said error" can be matched to a traceback.
    request_id = uuid.uuid4().hex
    try:
        response = await call_next(request)
    except Exception:
        # Caught here rather than left to Starlette's ServerErrorMiddleware, which sits
        # outside this one: a 500 from there was bare text/plain with none of the headers
        # below (pentest #14) and no way to find it in the log (pentest #5).
        log.exception("unhandled error request_id=%s %s %s", request_id, request.method, request.url.path)
        response = JSONResponse(
            status_code=500, content={"detail": "Internal server error", "request_id": request_id}
        )
    response.headers["X-Request-ID"] = request_id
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


# Registered LAST, which is what makes it the OUTERMOST middleware -- Starlette's
# add_middleware inserts at index 0 and the stack is built in reverse, so the last one
# registered is the first one a request meets.
#
# That ordering is load-bearing, not incidental. `security_headers` above returns early in
# two cases -- an oversized body, and a blocked address -- and a response returned from
# outside this middleware never passes through it, so it goes back to the browser with no
# `Access-Control-Allow-Origin` at all. The browser then refuses to let the page read it,
# and a visitor who should see "This service is not available from your network" gets a
# generic "could not reach the server" instead. Verified in a browser: with CORS registered
# first (inner), both the 413 and the 403 arrived as opaque network failures.
#
# So: anything that can answer a request on its own must sit *inside* this. Add new
# middleware above this line, never below it.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,  # explicit list; never "*" with credentials
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _finite(value):
    """inf/nan as strings, recursively. JSON has no spelling for them."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {key: _finite(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_finite(item) for item in value]
    return value


@app.exception_handler(RequestValidationError)
async def request_validation_handler(request: Request, exc: RequestValidationError):
    """FastAPI's own handler, except that it survives the input it is reporting on.

    Python's json reads `1e999` as inf, the error echoes the input back, and the response
    encoder refuses inf -- so the 422 became an unhandled 500 on every route with a typed
    body, including the anonymous portal (pentest #8, #11).
    """
    return JSONResponse(status_code=422, content={"detail": _finite(jsonable_encoder(exc.errors()))})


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
app.include_router(mail_router.router)
app.include_router(photos_router.router)
app.include_router(site_router.router)
app.include_router(abuse_policy_router.router)
app.include_router(security_router.router)
# The only unauthenticated surface besides /auth/login and /health.
app.include_router(public.router)
# Also unauthenticated in the session sense -- no cookie reaches it -- but every request
# carries a Bot Framework token that is verified before anything is read. See the module
# docstring; this route approves visitor requests and the two controls there are what
# make that safe.
app.include_router(teams_bot.router)


@app.get("/health", tags=["meta"])
async def health():
    """Liveness, and which build answered.

    `build` is the one field here nothing in the app reads: it is for a person outside
    the container asking whether the fix they deployed is the code that is running. See
    settings.app_build.
    """
    return {
        "status": "ok",
        "environment": settings.environment,
        "build": settings.app_build,
    }
