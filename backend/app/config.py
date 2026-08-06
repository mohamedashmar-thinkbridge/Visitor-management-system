from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# The development fallback. Named rather than inlined so the production start-up
# check can recognise it -- a deployment still running on this value can have its
# session cookies and its badge codes forged by anyone who has read this file.
INSECURE_JWT_SECRET = "dev-only-insecure-secret"
MIN_SECRET_LENGTH = 32


class Settings(BaseSettings):
    """Deployment configuration: secrets, and what the app needs before it can read a
    database.

    Everything marked "seed only" below has moved onto the Settings screen, where a
    super admin owns it (see models.SiteSettings). The value here is used once, to
    create that row the first time the platform starts; after that it is ignored, so
    changing it on a running deployment does nothing. Change it on the screen, where it
    is audited and needs no redeploy.
    """

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Core
    jwt_secret: str = INSECURE_JWT_SECRET
    jwt_algorithm: str = "HS256"
    # Seed only -- Settings > Site.
    session_hours: int = 12
    environment: str = "development"
    cors_origins: list[str] = ["http://localhost:3000"]
    # Host header allow-list. Defaults to open because the correct value is the
    # deployment's own hostname and nothing here knows it; set ALLOWED_HOSTS at deploy
    # time. Wired rather than left to a doc snippet so that is a config change, not a
    # code change.
    allowed_hosts: list[str] = ["*"]
    # Signs badge codes and visitor reference codes. Separate from jwt_secret so
    # rotating sessions does not invalidate every badge in circulation, and so
    # expiring badges does not log every member of staff out. Falls back to
    # jwt_secret when unset, which is what an existing deployment gets on upgrade.
    badge_secret: str = ""

    # Microsoft Entra ID sign-in. Optional: leave any of these empty and the platform
    # runs on email and password alone, which is what every existing deployment gets.
    #
    # MS_REDIRECT_URI is written out rather than derived from public_app_url because
    # Entra matches it byte for byte against the app registration, and it is not the
    # same shape in both places: locally the browser talks to this API directly on
    # :8000, while a deployment reaches it through the frontend's /api rewrite (see
    # frontend/next.config.ts). Deriving it would guess wrong in one of the two.
    ms_tenant_id: str = ""
    ms_client_id: str = ""
    ms_client_secret: str = ""
    ms_redirect_uri: str = ""

    # Mongo
    mongo_uri: str = "mongodb://localhost:27017"
    mongo_db: str = "visitor_log"

    # Blob
    azure_storage_connection_string: str = ""
    azure_blob_container: str = "visitor-files"
    sas_ttl_minutes: int = 15

    # Email. Two providers, chosen by whichever key is set; Resend wins if both are, so
    # don't leave RESEND_API_KEY in a production environment.
    resend_api_key: str = ""
    sendgrid_api_key: str = ""
    email_from: str = "noreply@example.com"
    email_from_name: str = "Visitor Desk"

    # Seed
    seed_admin_email: str = "admin@example.com"
    seed_admin_password: str = "ChangeMe123!"
    seed_admin_name: str = "Platform Admin"

    # Branding. Seed only -- Settings > Site.
    org_name: str = "thinkbridge"

    # Policy
    # Seed only -- Settings > Visitor photos.
    photo_retention_days: int = 90
    # Seed only -- Settings > Site.
    max_upload_mb: int = 10
    # Where the visitor portal answers. Stays here: it goes into badge QR codes and
    # every email link, so it has to be right before anyone can sign in to correct it,
    # and getting it wrong from the inside is how you mail a thousand dead links.
    public_app_url: str = "http://localhost:3000"
    # The site's wall-clock zone. A visitor types "3 Aug, 14:30" meaning local
    # time; this is what turns that into the UTC instant the calendar sorts by.
    # Seed only -- Settings > Site. Still validated at start-up, because a zone this
    # build cannot resolve must not become the stored one.
    site_timezone: str = "Asia/Kolkata"
    # slowapi limits on the two unauthenticated write routes. The public portal is
    # the only surface anyone on the internet can POST to.
    public_request_rate: str = "5/hour"
    public_upload_rate: str = "10/hour"
    # Self check-in and check-out. The code a visitor types is a suffix of their
    # submission id, matched only against visits scheduled today -- this is what
    # keeps somebody from working through the space a character at a time.
    public_code_rate: str = "20/hour"
    # Default time on site an approving admin is offered, and the ceiling no approval
    # or extension may exceed. Seed only -- Settings > Site.
    default_visit_minutes: int = 120
    max_visit_minutes: int = 60 * 24
    # When the site closes, on the wall clock in SITE_TIMEZONE. Two jobs: it is the
    # expiry a multiple-entry badge gets instead of a fixed number of minutes, and it
    # is the line after which anyone still on site is stamped out automatically. A
    # visitor register that says people never left is worse than no register.
    # Seed only -- Settings > Site.
    site_close_time: str = "19:00"

    @field_validator("public_app_url", "ms_redirect_uri")
    @classmethod
    def _strip_trailing_slash(cls, value: str) -> str:
        """Every link the platform builds concatenates a path onto these, so one stray
        slash in a deployment's value yields `https://host//login` and
        `https://host//submissions`. Next.js happens to normalise those; email clients
        and Entra do not, and it reads as broken either way.

        Normalised here rather than at each use. badge.py and notify.py each learned this
        separately and carry their own `.rstrip('/')`; the sign-in redirects would have
        been the third and fourth places to remember it. Same normalisation
        next.config.ts already does to API_ORIGIN, for the same reason.

        ms_redirect_uri gets it too, and there it matters more: Entra compares the value
        byte for byte against the app registration, so a trailing slash is not cosmetic
        -- it is AADSTS50011 and a sign-in that cannot complete.
        """
        return value.rstrip("/")

    @property
    def is_prod(self) -> bool:
        return self.environment.lower() in ("production", "prod")

    @property
    def mail_provider(self) -> str | None:
        """Which transport delivers mail, or None when unconfigured (emails are logged).

        Resend goes over its HTTPS API and SendGrid over its SMTP relay. That is not a
        style choice: Render, and most container hosts, silently drop outbound port 587,
        where every SMTP send sat for a full 60-second timeout before failing. Port 443
        is never blocked. SendGrid keeps the relay because the deployment it serves
        (Azure App Service) allows submission, and because SMTP keeps that path free of
        a second vendor payload shape.
        """
        if self.resend_api_key:
            return "resend"
        if self.sendgrid_api_key:
            return "sendgrid"
        return None

    @property
    def badge_key(self) -> str:
        """Key for badge and reference signatures. See `badge_secret`."""
        return self.badge_secret or self.jwt_secret

    @property
    def microsoft_enabled(self) -> bool:
        """All four or none. A half-configured app registration fails at the redirect
        back from Microsoft, by which point the user has already typed their password
        into a Microsoft page -- so the start route refuses before sending them."""
        return all(
            (self.ms_tenant_id, self.ms_client_id, self.ms_client_secret, self.ms_redirect_uri)
        )


def production_secret_problem(s: Settings) -> str | None:
    """Why this settings object must not serve production traffic, or None.

    Checked at start-up rather than trusted to a deployment checklist: both of these
    fail *open*. A missing JWT_SECRET does not break anything visible -- the app comes
    up, logins work, and every session cookie and badge code on it is forgeable.
    """
    if not s.is_prod:
        return None
    for name, value in (("JWT_SECRET", s.jwt_secret), ("BADGE_SECRET", s.badge_secret)):
        # An unset BADGE_SECRET is fine: badge_key falls back to jwt_secret, which
        # this same loop has already vetted.
        if name == "BADGE_SECRET" and not value:
            continue
        if value == INSECURE_JWT_SECRET:
            return f"{name} is still the built-in development value"
        if len(value) < MIN_SECRET_LENGTH:
            return f"{name} is shorter than {MIN_SECRET_LENGTH} characters"
    return None


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
