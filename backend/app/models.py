from datetime import UTC, datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

import pymongo
from beanie import Document
from pydantic import BaseModel, EmailStr, Field

from app.config import settings

# "admin" is a *department* admin: it approves only for the departments listed on
# its User record. "super_admin" is the unscoped role that creates departments,
# users and forms. Renaming "admin" would have been clearer, but every existing
# row, cookie and test uses it -- the scope change is enough churn.
Role = Literal["super_admin", "admin", "receptionist"]

# Whether a super admin has let this person in at all, which is a separate question
# from what they may do once in (Role) and from whether the account is currently
# suspended (is_active).
#
# "approved" is the default because an account a super admin typed out on the Users
# screen is approved by the act of creating it -- so every row that existed before
# this field did keeps working untouched. Only Microsoft sign-in ever writes
# "pending": somebody proved they own a company mailbox, which earns them a place in
# the queue and nothing else until an admin picks a role for them.
AccessStatus = Literal["pending", "approved", "rejected"]
FormStatus = Literal["draft", "published", "archived"]
SubmissionStatus = Literal["pending", "approved", "rejected"]
SubmissionSource = Literal["staff", "public"]

# The single source of truth for field types on the backend. Its twin lives in
# frontend/lib/field-registry.ts -- adding a type means touching both.
FieldType = Literal[
    "text",
    "email",
    "phone",
    "number",
    "date",
    "time",
    "textarea",
    "dropdown",
    "boolean",
    "image",
    "group",
]


def utcnow() -> datetime:
    return datetime.now(UTC)


def as_utc(value: datetime | None) -> datetime | None:
    """BSON has no timezone, so a datetime read back from Mongo is naive even
    though it was stored as UTC. Anything comparing a stored timestamp against
    utcnow() must go through this, or Python raises on naive/aware mixing."""
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


def site_zone() -> ZoneInfo:
    """The site's wall-clock zone, as a super admin set it on the Settings screen.

    Resolved on every call rather than cached at import so a change on that screen
    applies to the next submission instead of the next deploy. Windows ships no IANA
    database, which is why `tzdata` is a dependency -- without it every zone name
    raises here.
    """
    return ZoneInfo(site().site_timezone)


def local_to_utc(date_value: str | None, time_value: str | None) -> datetime | None:
    """"2026-08-04" + "14:30" in the site's zone -> the UTC instant.

    A visitor types wall-clock time. Storing that verbatim would put the calendar
    hours out for any site not on UTC, so the conversion happens once, here, at
    write time. Missing or unparseable input yields None -- the date and time
    fields are template-defined and a template need not have them. A *broken zone*
    is not swallowed: that is a misconfiguration, and silently dropping every
    scheduled_at would empty the calendar with nothing to point at.
    """
    if not date_value:
        return None
    try:
        naive = datetime.fromisoformat(f"{date_value}T{time_value or '00:00'}")
    except ValueError:
        return None
    return naive.replace(tzinfo=site_zone()).astimezone(UTC)


class ShowIf(BaseModel):
    """Show this field only when another field on the same form has a given value.

    One condition on one sibling field, deliberately. That covers "does the visitor
    have electronic items?" and every variant of it anyone has asked for; a boolean
    expression tree needs a parser on both sides and an editor nobody wants to use.
    """

    field: str = Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)
    equals: Any = True


class FieldDef(BaseModel):
    """A single field in a form template. Embedded, never its own collection."""

    key: str = Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)
    type: FieldType
    label: str = Field(max_length=200)
    placeholder: str | None = None
    description: str | None = None
    tooltip: str | None = None
    required: bool = False
    read_only: bool = False
    default: Any = None
    order: int = 0

    # Conditional visibility. A hidden field is never required and its answer is
    # discarded -- see validation.visible().
    show_if: ShowIf | None = None

    # Validation
    regex: str | None = None
    min_length: int | None = None
    max_length: int | None = None
    min_value: float | None = None
    max_value: float | None = None

    options: list[str] = []  # dropdown only

    # group only. ponytail: exactly one level of nesting -- deeper needs a
    # recursive renderer and validator, and nothing asks for it yet.
    fields: list["FieldDef"] = []
    max_items: int | None = None


class FileRef(BaseModel):
    field_key: str
    blob_path: str
    filename: str
    size: int
    content_type: str


class Department(Document):
    """HR, ISMS, SDLC ... Created by a super admin, approved for by its admins.

    Never deleted, only deactivated: a submission keeps its department_id forever
    and a dangling id would make old records unreadable.
    """

    name: str = Field(max_length=80)
    slug: str = Field(pattern=r"^[a-z0-9-]+$", max_length=80)
    description: str | None = Field(default=None, max_length=500)
    is_active: bool = True
    created_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "departments"
        indexes = [
            pymongo.IndexModel([("slug", pymongo.ASCENDING)], unique=True),
            pymongo.IndexModel([("is_active", pymongo.ASCENDING)]),
        ]


class User(Document):
    email: EmailStr
    # Empty on an account that only ever signs in with Microsoft -- the sign-in itself
    # created it and nobody has set a password. The password route verifies against
    # DECOY_HASH when this is blank, so a blank hash can never be matched into a
    # session; see routers/auth.login.
    password_hash: str = ""
    full_name: str
    role: Role = "receptionist"
    # Gate before the role check. A pending account holds no session and passes no
    # permission test -- auth.current_user rejects anything that is not "approved".
    access_status: AccessStatus = "approved"
    # Department ids this admin may approve for. Meaningless for the other two
    # roles. Empty on an admin means they see nothing until a super admin assigns
    # a department -- deliberately fail-closed.
    departments: list[str] = []
    is_active: bool = True
    # When this user's password or role last changed. Tokens minted before it are
    # rejected -- see auth.current_user. None on an account whose credentials have not
    # been touched since it was created, which is every account before this existed.
    credentials_changed_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "users"
        indexes = [
            pymongo.IndexModel([("email", pymongo.ASCENDING)], unique=True),
            # Powers "who can approve for this department", asked on every public
            # request and every approver picker.
            pymongo.IndexModel([("departments", pymongo.ASCENDING)]),
        ]


class FormTemplate(Document):
    name: str
    slug: str = Field(pattern=r"^[a-z0-9-]+$")
    description: str | None = None
    status: FormStatus = "draft"
    # The one template the unauthenticated visitor portal serves. Flagged rather
    # than hardcoded by slug so a super admin can swap it in the form builder.
    is_public: bool = False
    fields: list[FieldDef] = []
    created_by: str | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "form_templates"
        indexes = [
            pymongo.IndexModel([("slug", pymongo.ASCENDING)], unique=True),
            pymongo.IndexModel([("status", pymongo.ASCENDING)]),
        ]


class FormSubmission(Document):
    template_id: str
    template_name: str
    # The reason this platform works: submissions carry the field definitions
    # they were rendered from, so editing a template can never rewrite history.
    template_snapshot: list[FieldDef]

    data: dict[str, Any] = {}
    files: list[FileRef] = []

    # --- routing. Which department owns the approval, and who was asked for. ---
    # Names are denormalised alongside the ids for the same reason as
    # template_snapshot: renaming a department must not rewrite history.
    department_id: str | None = None
    department_name: str | None = None
    # A hint, not a lock: any admin of the department may act on the request. See
    # the comment on approve() for why.
    requested_approver_id: str | None = None
    requested_approver_name: str | None = None

    # When the visitor said they are coming, as UTC. Derived at submission time
    # from the first date + time answers so the calendar is one indexed range
    # query rather than a scan that parses strings out of `data`.
    scheduled_at: datetime | None = None

    # The code the visitor quotes, stored rather than recomputed on every read. It is an
    # HMAC of this document's id (services/visits.reference_of), and it used to be matched
    # by scanning one day's ids in Python -- affordable only because the lookup was scoped
    # to today, which is what stopped a visitor checking on a request before the day they
    # arrived. Resolving a code on any date turns that scan into the whole collection, so
    # the value lives here behind an index. Same derivation, so every code already on a
    # badge or in an inbox still resolves.
    reference: str | None = None

    source: SubmissionSource = "staff"

    status: SubmissionStatus = "pending"
    submitted_by: str | None = None
    submitted_by_email: str | None = None
    reviewed_by: str | None = None
    reviewed_by_email: str | None = None
    reviewed_at: datetime | None = None
    review_note: str | None = None

    badge_blob_path: str | None = None
    created_at: datetime = Field(default_factory=utcnow)

    # --- on-site visit lifecycle. Set by reception when a badge is scanned. ---
    # How long the approving admin allows this visitor on site. Written at
    # approval, so the badge can print its own validity window.
    allowed_minutes: int | None = None
    checked_in_at: datetime | None = None
    checked_in_by_email: str | None = None
    checked_out_at: datetime | None = None
    checked_out_by_email: str | None = None
    # checked_in_at + allowed_minutes, stored rather than derived so the overdue
    # sweep is one indexed range query instead of a scan over every visit.
    due_at: datetime | None = None

    class Settings:
        name = "form_submissions"
        indexes = [
            pymongo.IndexModel([("status", pymongo.ASCENDING), ("created_at", pymongo.DESCENDING)]),
            # The audit log's own shape: a date window with no status, newest first.
            # The compound index above cannot serve it -- status is its prefix.
            pymongo.IndexModel([("created_at", pymongo.DESCENDING)]),
            pymongo.IndexModel([("template_id", pymongo.ASCENDING)]),
            pymongo.IndexModel([("submitted_by", pymongo.ASCENDING)]),
            # A department admin's queue: their departments, newest first.
            pymongo.IndexModel(
                [
                    ("department_id", pymongo.ASCENDING),
                    ("status", pymongo.ASCENDING),
                    ("created_at", pymongo.DESCENDING),
                ]
            ),
            # A department admin's *audit* window: their departments over a date
            # range, every status. Without this the query above degrades to a
            # department scan plus an in-memory sort.
            pymongo.IndexModel(
                [("department_id", pymongo.ASCENDING), ("created_at", pymongo.DESCENDING)]
            ),
            # The calendar's range query, narrowed to approved visits.
            pymongo.IndexModel([("scheduled_at", pymongo.ASCENDING), ("status", pymongo.ASCENDING)]),
            # Powers "who is overdue": on-site visits are the ones with a due_at
            # and no checked_out_at.
            pymongo.IndexModel([("due_at", pymongo.ASCENDING)]),
            # Search hooks for the two fields reception actually looks people up by.
            pymongo.IndexModel([("data.visitor_name", pymongo.ASCENDING)]),
            pymongo.IndexModel([("data.email", pymongo.ASCENDING)]),
            # The visitor's own code. Unique, because two submissions answering to one
            # code would make "check me in" ambiguous between two people. Partial,
            # because rows written before the field existed hold null until the start-up
            # backfill reaches them and null is not unique -- a plain unique index would
            # refuse to build on any existing deployment.
            pymongo.IndexModel(
                [("reference", pymongo.ASCENDING)],
                unique=True,
                partialFilterExpression={"reference": {"$type": "string"}},
            ),
        ]


VISIT_STATES = ("not_approved", "not_checked_in", "on_site", "overdue", "checked_out")


def visit_state_of(
    status: str,
    checked_in_at: datetime | None,
    checked_out_at: datetime | None,
    due_at: datetime | None,
    now: datetime,
) -> str:
    """The four values, from the four values -- no document required.

    Split out from visit_state so the audit report can classify rows it read with a
    projection instead of hydrating full submissions. Same rule, one copy.
    """
    if status != "approved":
        return "not_approved"
    if checked_out_at:
        return "checked_out"
    if not checked_in_at:
        return "not_checked_in"
    due = as_utc(due_at)
    return "overdue" if due and due < now else "on_site"


def visit_state(s: FormSubmission, now: datetime) -> str:
    """not_approved | not_checked_in | on_site | overdue | checked_out.

    Derived, never stored: it is a function of three timestamps and the status, and
    a stored copy would be wrong the moment a due_at passes with nobody looking.
    Lives here rather than in a router because the desk, the badge scan and the
    calendar all colour by it.
    """
    return visit_state_of(s.status, s.checked_in_at, s.checked_out_at, s.due_at, now)


class AuditLog(Document):
    """Append-only. No update or delete route exists for this collection.

    ponytail: append-only is not the same as immutable -- MongoDB gives no
    write-once guarantee without Atlas-side controls. Enable those if the audit
    trail ever needs to survive a compromised admin credential.
    """

    actor_id: str | None = None
    actor_email: str | None = None
    action: str
    entity_type: str
    entity_id: str | None = None
    meta: dict[str, Any] = {}
    ip: str | None = None
    at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "audit_logs"
        indexes = [
            pymongo.IndexModel([("at", pymongo.DESCENDING)]),
            pymongo.IndexModel([("entity_type", pymongo.ASCENDING), ("entity_id", pymongo.ASCENDING)]),
        ]


class NotificationSettings(Document):
    """Which of the four emails the platform sends. One row, edited by a super admin.

    In the database rather than the environment because turning staff alerts off is
    an operational decision somebody makes at 9am when a bulk import is flooding
    inboxes -- not something worth a redeploy. The defaults are the flow as designed,
    so a deployment that never opens the screen behaves exactly as it did before this
    document existed.

    ponytail: one global row, not a preference per user. Add a per-user opt-out only
    if somebody actually asks to be left off a list everyone else wants.
    """

    # Visitor-facing. Off means the visitor gets no automated mail at all, which is a
    # legitimate choice for a site that hands badges over at the desk.
    notify_visitor_on_request: bool = True
    notify_visitor_on_decision: bool = True
    # Staff-facing. A new request always lands in the dashboards either way -- these
    # only decide whether it also arrives by email.
    notify_department_admins: bool = True
    # Off by default: the platform owner does not want every request in the building,
    # and the dashboard already shows them all.
    notify_super_admins: bool = False

    updated_at: datetime = Field(default_factory=utcnow)
    updated_by_email: str | None = None

    class Settings:
        name = "notification_settings"


# The ceiling a super admin cannot raise the photo limit past, in kilobytes. A visitor
# photograph is a head-and-shoulders shot that reception looks at on a tablet; a
# megabyte is already generous for that, and the client downscales below it before
# uploading anyway. The cap is here rather than in the environment because it bounds
# what an administrator may choose, and that is a product decision, not a deployment one.
MAX_PHOTO_KB_CEILING = 1024

# Floor on the retention window. A badge carries the visitor's photograph, so deleting
# it the same day would break the flow it exists to serve.
MIN_RETENTION_DAYS = 1
MAX_RETENTION_DAYS = 3650


class PhotoPolicy(Document):
    """How large a visitor photograph may be, and how long it is kept.

    One row, edited by a super admin, same shape and reasoning as
    NotificationSettings: both are cross-department policy somebody changes on a
    Tuesday afternoon, and neither is worth a redeploy.

    Retention in particular has to live here rather than in the environment because
    it is the setting a data protection request asks about, and "who shortened it, and
    when" needs an answer. Every change is audited.
    """

    # Initial values come from the environment so an existing deployment keeps the
    # behaviour its .env already describes; after the first save this row is the
    # authority and PHOTO_RETENTION_DAYS is ignored.
    retention_days: int = Field(default_factory=lambda: _initial_retention_days())
    max_photo_kb: int = MAX_PHOTO_KB_CEILING

    # Off switch. A site that must keep photographs for as long as the visit record
    # exists sets this to false rather than typing an absurd number of days.
    purge_enabled: bool = True

    # Bookkeeping for the daily sweep, so the screen can say when it last ran and
    # whether it is running at all -- a purge that silently stopped looks identical
    # to a purge that has nothing to do.
    last_purge_at: datetime | None = None
    last_purge_count: int = 0

    updated_at: datetime = Field(default_factory=utcnow)
    updated_by_email: str | None = None

    class Settings:
        name = "photo_policy"


def _initial_retention_days() -> int:
    """Imported lazily: models must not import config at module scope, or the
    settings object is built before tests can override the environment."""
    from app.config import settings

    return max(MIN_RETENTION_DAYS, min(settings.photo_retention_days, MAX_RETENTION_DAYS))


# --- how the site runs: the settings a super admin owns, not the deployment ---------
#
# Bounds the API enforces, so a typo cannot lock everyone out or hand a visitor a badge
# valid for a year. Product decisions, which is why they are here and not in the
# environment: they bound what an administrator may choose.
MIN_SESSION_HOURS, MAX_SESSION_HOURS = 1, 24 * 30
MIN_VISIT_MINUTES, MAX_VISIT_MINUTES_CEILING = 5, 60 * 24
MIN_UPLOAD_MB, MAX_UPLOAD_MB_CEILING = 1, 100
CLOSE_TIME_PATTERN = r"^([01]\d|2[0-3]):[0-5]\d$"


class SiteSettings(Document):
    """The values somebody changes about how the building runs, not about the host.

    These were environment variables, which meant "we now close at 18:00" was a
    redeploy and a person with production access. They are the same class of thing as
    NotificationSettings and PhotoPolicy -- operational policy, decided on a Tuesday
    afternoon -- so they live in the same place, on the same screen, audited the same way.

    What deliberately stayed in the environment: secrets (JWT_SECRET, BADGE_SECRET, the
    Mongo URI, the storage and mail provider keys) and the values needed to reach the
    database or answer the first request (CORS_ORIGINS, ALLOWED_HOSTS, PUBLIC_APP_URL,
    ENVIRONMENT). A setting read from the database cannot be what lets you read the
    database, and a credential in a document is a credential in every backup of it.
    """

    # Initial values come from the environment, so an existing deployment keeps behaving
    # exactly as its .env describes. After the first save this row is the authority and
    # those variables are ignored -- same contract as PhotoPolicy.retention_days.
    # Read off `settings` at construction, not at import, so a test that overrides the
    # environment before touching the database still gets its own values.
    org_name: str = Field(default_factory=lambda: settings.org_name, max_length=80)
    site_timezone: str = Field(default_factory=lambda: settings.site_timezone, max_length=64)
    site_close_time: str = Field(
        default_factory=lambda: settings.site_close_time, pattern=CLOSE_TIME_PATTERN
    )
    default_visit_minutes: int = Field(default_factory=lambda: settings.default_visit_minutes)
    max_visit_minutes: int = Field(default_factory=lambda: settings.max_visit_minutes)
    max_upload_mb: int = Field(default_factory=lambda: settings.max_upload_mb)
    session_hours: int = Field(default_factory=lambda: settings.session_hours)

    updated_at: datetime = Field(default_factory=utcnow)
    updated_by_email: str | None = None

    class Settings:
        name = "site_settings"

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


# The live row, so the values can be read without an await. site_zone() is called from
# `local_to_utc`, which is sync and called from everywhere; minting a session cookie and
# rendering a badge are sync too. An async read at each of those would mean colouring
# half the codebase async for seven integers.
#
# ponytail: one process-local cache, refreshed at start-up and on every write. The known
# ceiling: with more than one replica, a change on one is not seen by the others until
# they restart. Publish the change over a Mongo change stream, or drop the cache and
# await the row, if this is ever deployed behind more than one container.
_live_site: "SiteSettings | None" = None


def site() -> "SiteSettings":
    """The current site settings. Falls back to the environment defaults until the row
    has been loaded, which is what a test that never starts the app gets."""
    return _live_site or SiteSettings()


def use_site(row: "SiteSettings | None") -> None:
    global _live_site
    _live_site = row


ALL_DOCUMENTS = [
    User,
    Department,
    FormTemplate,
    FormSubmission,
    AuditLog,
    NotificationSettings,
    PhotoPolicy,
    SiteSettings,
]
