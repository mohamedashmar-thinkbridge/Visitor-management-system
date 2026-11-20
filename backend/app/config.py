from functools import lru_cache

from pydantic import Field, field_validator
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

    # Every credential below carries repr=False. A pytest failure anywhere near a
    # settings object prints the whole model, and this object holds the database
    # password, the mail relay password and the signing keys -- so one unrelated
    # assertion error was enough to put production credentials into a terminal, a CI
    # log, or a pasted traceback. repr=False costs nothing and closes all of those at
    # once; the values still compare and validate exactly as before.

    # Core
    jwt_secret: str = Field(default=INSECURE_JWT_SECRET, repr=False)
    jwt_algorithm: str = "HS256"
    # Seed only -- Settings > Site.
    session_hours: int = 12
    environment: str = "development"
    # Which build is actually running, stamped into the image (see backend/Dockerfile)
    # and echoed by /health. It exists because "is the live API the code I just pushed?"
    # was not answerable from outside the container, and neither pipeline in this project
    # deploys on push -- so a stale container and a bug in the code look identical from
    # the outside, and the first hour of every such investigation is spent proving which
    # one it is. Defaults to the string below when nothing stamped it, which is what a
    # local run and a test are.
    app_build: str = "dev"
    cors_origins: list[str] = ["http://localhost:3000"]
    # Slug of the department that hosts "Interview" visits. Departments are created in
    # the admin UI, so the slug is whatever was typed there ("hr", "human-resource"...).
    interview_department_slug: str = "hr"
    # Host header allow-list. Defaults to open because the correct value is the
    # deployment's own hostname and nothing here knows it; set ALLOWED_HOSTS at deploy
    # time. Wired rather than left to a doc snippet so that is a config change, not a
    # code change.
    allowed_hosts: list[str] = ["*"]
    # Addresses that may open browser devtools without the frontend locking itself --
    # the office network and whoever is on call, not the lobby wifi. Plain addresses or
    # CIDR ranges, matched against ratelimit.client_ip; see routers/public.devtools_allowed
    # and frontend/components/devtools-guard.tsx for what this actually buys (a
    # deterrent, not a control).
    #
    # Loopback by default so a developer running the stack locally is never locked out
    # of their own console. Everything else has to be named at deploy time, because a
    # default that guessed an office range would be wrong everywhere but one building.
    devtools_allow_ips: list[str] = ["127.0.0.1", "::1"]
    # Signs badge codes and visitor reference codes. Separate from jwt_secret so
    # rotating sessions does not invalidate every badge in circulation, and so
    # expiring badges does not log every member of staff out. Falls back to
    # jwt_secret when unset, which is what an existing deployment gets on upgrade.
    badge_secret: str = Field(default="", repr=False)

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
    ms_client_secret: str = Field(default="", repr=False)
    ms_redirect_uri: str = ""

    # Mongo
    mongo_uri: str = Field(default="mongodb://localhost:27017", repr=False)
    mongo_db: str = "visitor_log"

    # Blob
    azure_storage_connection_string: str = Field(default="", repr=False)
    azure_blob_container: str = "visitor-files"
    sas_ttl_minutes: int = 15

    # Email. Two providers, chosen by whichever is set; Resend wins if both are, so
    # don't leave RESEND_API_KEY in a production environment.
    resend_api_key: str = Field(default="", repr=False)
    # Generic SMTP relay -- SMTP2GO, or any other provider that speaks SMTP. Set
    # SMTP_HOST to turn it on; SMTP_USER/SMTP_PASSWORD are the relay's own credentials,
    # not a per-recipient login.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = Field(default="", repr=False)
    email_from: str = "noreply@example.com"
    email_from_name: str = "Visitor Desk"

    # Microsoft Teams. A webhook URL is a bearer credential -- anyone holding it can
    # post into that chat -- so it follows the same rule as RESEND_API_KEY/SMTP_*:
    # deploy-time only, never in the database. NotificationSettings.teams_enabled
    # (Settings screen, super admin) is the actual on/off switch a deployment uses
    # day to day; this only says whether posting is *possible* at all.
    teams_webhook_url: str = Field(default="", repr=False)

    # The one-to-one Teams bot (services/teams_chat.py), which is a different feature
    # from the webhook above: it messages a named host in their own chat and gives them
    # Accept/Reject buttons that decide the request.
    #
    # No credentials of its own. An Azure Bot resource is registered against the same
    # Entra app registration the sign-in already uses, so MS_TENANT_ID, MS_CLIENT_ID and
    # MS_CLIENT_SECRET above are what it authenticates with -- the Bot resource only
    # holds the messaging endpoint, which is not a secret and lives in the portal.
    #
    # This is the manifest's `id` (its externalId in Graph), not a credential: it is how
    # the tenant's app catalog is searched for our published app so it can be installed
    # for a host before the first message. Without it there is no way to open a chat.
    teams_app_external_id: str = ""

    # Seed
    seed_admin_email: str = "admin@example.com"
    seed_admin_password: str = Field(default="ChangeMe123!", repr=False)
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
    #
    # Generous, because the key is now the visitor's real address (see
    # ratelimit.client_ip) and a real address means a corporate NAT: a delegation of six
    # people arriving from one company shares one egress IP, and so does a reception
    # tablet. A per-IP limit tight enough to stop a flood is tight enough to stop the
    # sixth visitor of the morning, and a control that only ever fires on legitimate
    # traffic is worth less than nothing. The per-address quota and the hourly ceiling
    # below are the real bound; this one stops a single-source burst.
    public_request_rate: str = "20/hour"
    public_upload_rate: str = "40/hour"
    # Self check-in and check-out. The code a visitor types is a suffix of their
    # submission id, matched only against visits scheduled today -- this is what
    # keeps somebody from working through the space a character at a time.
    public_code_rate: str = "20/hour"

    # --- what actually bounds abuse of the portal --------------------------------
    #
    # These moved onto the Settings screen (models.AbusePolicy) -- a super admin can now
    # edit them there, and every change emails every other super admin so it cannot be
    # done silently from a compromised session. The values below only seed that row the
    # first time the platform starts; after that they are ignored, same contract as
    # SiteSettings above. public_duplicate_window_seconds and the two email ceilings
    # further down stay environment-only -- they tune de-duplication and provider quota,
    # not spam exposure.
    #
    # How many requests one email address may send through the portal, and over what
    # window. The window is deliberately short: a long one plus a 429 turns this into an
    # oracle for "has this person requested a visit recently", which is exactly what the
    # narrow public response shapes exist to withhold.
    # Seed only -- Settings > Spam & abuse protection.
    public_email_quota: int = 3
    # Seed only -- Settings > Spam & abuse protection.
    public_email_quota_minutes: int = 10
    # A resubmit inside this window with the same address and the same form is treated as
    # the same request and handed back the reference it already has. A double-tapped
    # Send otherwise creates two visits, two references and two acknowledgements.
    public_duplicate_window_seconds: int = 120
    # Total public requests the portal will take in an hour, across every address. The
    # backstop for a caller who rotates addresses, which the per-address quota cannot
    # see. 0 disables. Generous on purpose: a real lobby sees tens of requests a day, and
    # a ceiling any stranger can trip for a full hour needs the headroom.
    # Seed only -- Settings > Spam & abuse protection.
    public_hourly_ceiling: int = 300
    # The fraction of that ceiling at which the portal goes quiet -- still accepting
    # requests, but sending no acknowledgement and no approver alert. Two stages rather
    # than one because the emails are the amplified, irreversible half.
    # Seed only -- Settings > Spam & abuse protection.
    public_ceiling_quiet_fraction: float = 0.5
    # Refuse temporary-inbox domains on the public form. See services/reputation.py.
    # Seed only -- Settings > Spam & abuse protection.
    block_disposable_email: bool = True
    # Domains to refuse on top of the bundled list, for the "block one more today" case
    # that should not need a code change.
    # Seed only -- Settings > Spam & abuse protection.
    blocked_email_domains_extra: list[str] = []
    # Outbound mail ceilings, per hour. The recipient cap is the one control an abuser
    # cannot route around: to fill somebody's inbox they have to name that inbox, and
    # naming a different one sends the mail elsewhere. The global cap guards the
    # provider quota, and both guard the sending reputation -- a blocklisted domain
    # means badges stop arriving, which breaks the product rather than costing money.
    # 0 disables either.
    #
    # 30 rather than a tighter number because a *visitor* gets two messages a visit while a
    # department admin gets one per request all morning, and both go through this counter.
    # Sized for the busiest plausible approver rather than for the visitor, so the control
    # never fires on real traffic -- a limit that only ever drops legitimate mail is worth
    # less than no limit. It still stops mail-bombing dead: the abuse case is hundreds of
    # messages to one inbox, not thirty.
    email_recipient_hourly_cap: int = 30
    email_global_hourly_cap: int = 500

    # --- photo processing and orphan cleanup --------------------------------------
    #
    # How many visitor photographs may be decoded at once, and how long a request will wait
    # for a turn before being told to come back. Deployment-dependent rather than fixed
    # because the binding constraint is the instance's memory: see the reasoning on
    # photos._decode_slots, which is where the megabyte arithmetic lives.
    photo_decode_slots: int = 4
    photo_decode_queue_seconds: int = 20
    # How long a photograph may sit in storage unattached to any request before the sweep
    # treats it as abandoned. Generously long: the visitor uploads at the photo step and
    # submits minutes later, and deleting one still in play would take the picture out of a
    # badge somebody is waiting for.
    photo_orphan_grace_hours: int = 24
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

        Resend goes over its HTTPS API; SMTP_HOST turns on a generic SMTP relay
        instead (SMTP2GO, or whichever provider owns SMTP_HOST/PORT/USER/PASSWORD).
        Render, and most container hosts, silently drop outbound SMTP ports, where a
        send sits out a 60-second timeout before failing -- port 443 is never blocked,
        which is why Resend stays the option for those hosts.
        """
        if self.resend_api_key:
            return "resend"
        if self.smtp_host:
            return "smtp"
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
