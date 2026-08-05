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
    """The configured wall-clock zone.

    Resolved on every call rather than cached at import so a bad SITE_TIMEZONE
    surfaces as a loud error on the first submission instead of at process start.
    Windows ships no IANA database, which is why `tzdata` is a dependency -- without
    it every zone name raises here.
    """
    return ZoneInfo(settings.site_timezone)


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
    password_hash: str
    full_name: str
    role: Role = "receptionist"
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


ALL_DOCUMENTS = [
    User,
    Department,
    FormTemplate,
    FormSubmission,
    AuditLog,
    NotificationSettings,
    PhotoPolicy,
]
