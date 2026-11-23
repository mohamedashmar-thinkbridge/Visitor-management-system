from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

import re

import pymongo
from beanie import Document
from pydantic import BaseModel, EmailStr, Field, field_validator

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


class HostRule(BaseModel):
    """When a dropdown answer is X, the Host picker offers only these departments.

    One rule per answer ("Interview" -> HR). Data on the template rather than code, so
    a super admin edits it in the form builder; see routing.allowed_department_ids.
    """

    field: str = Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)
    equals: str = Field(max_length=200)
    department_ids: list[str] = Field(default=[], max_length=50)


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


# A blob path exactly as services/storage.build_path produces one. Lives here rather
# than in validation.py because FileRef below is the first thing that has to enforce it
# and validation.py imports from this module, not the other way round.
BLOB_PATH_PATTERN = r"^(photos|attachments|badges)/\d{4}/\d{2}/[0-9a-f]{32}\.[a-z0-9]{1,8}$"


# Everything a display filename may contain. An allow-list, for the reason written above
# BLOB_PATH_PATTERN: the deny-list is the one that misses a case, and this string arrives
# from an anonymous caller.
_UNSAFE_NAME_CHARS = re.compile(r"[^A-Za-z0-9._ -]+")

# Long enough for any real filename, short enough that the security screen's table stays
# readable when somebody uploads a name built out of four hundred dots.
MAX_DISPLAY_FILENAME = 120


def safe_filename(raw: str | None) -> str:
    """A filename safe to store and to render, out of one the caller chose.

    This lives here rather than in validation.py because FileRef below needs it and
    validation.py already imports *from* this module -- the same reason BLOB_PATH_PATTERN
    is here.

    What it is not for: naming anything on disk. services/storage.build_path generates
    every stored path from a UUID and the sniffed extension, and that has always been
    true. This value is a label shown next to a record, which is a smaller job with its
    own hazards -- it reaches a table on the settings screen, a submission detail view,
    and potentially a Content-Disposition header if anyone ever adds a download route.
    So: no separators, no control characters, nothing that can end a quoted header value.

    It replaced `(file.filename or "upload")[-120:]`, which was commented as sanitising
    and only truncated -- and truncated from the *left*, so it preserved the tail an
    attacker controls and threw away the part a real filename identifies itself by.

    ponytail: an allow-list of ASCII, so a filename in a non-Latin script comes back as
    underscores rather than as itself. Worth it -- reasoning about Unicode normalisation,
    bidirectional overrides and homoglyphs on a value an anonymous caller picks is a much
    larger surface than a mangled label is a problem, and the label is decoration on a
    record that is identified by its blob path.
    """
    name = (raw or "").replace("\\", "/").rpartition("/")[2]
    name = _UNSAFE_NAME_CHARS.sub("_", name)
    # Leading dots hide a file; trailing dots and spaces are stripped by Windows, so a
    # name ending in one is a name that means something different once written down.
    name = name.strip(". ")
    return name[:MAX_DISPLAY_FILENAME] or "upload"


class FileRef(BaseModel):
    field_key: str
    # Allow-listed at the boundary, because this string is a filesystem path on the
    # local-disk storage fallback and it arrives from an anonymous caller
    # (POST /public/submissions writes payload.files through untouched). Reads already
    # re-check the shape, but services/photos.purge_due does not: it hands the value
    # straight to storage.delete, so an unvalidated `../../..` here is Path.unlink() on a
    # file of the caller's choosing, ninety days after they chose it.
    blob_path: str = Field(pattern=BLOB_PATH_PATTERN)
    filename: str = Field(max_length=255)
    size: int = Field(ge=0)
    content_type: str = Field(max_length=100)

    @field_validator("filename")
    @classmethod
    def _display_only(cls, value: str) -> str:
        """The boundary that matters most: POST /public/submissions writes payload.files
        through untouched, so without this the only filename ever cleaned was the one the
        upload response echoed back -- which the client is free not to send back."""
        return safe_filename(value)


class Department(Document):
    """HR, ISMS, SDLC ... Created by a super admin, approved for by its admins.

    Deactivating just hides it from the visitor portal. Deleting it outright is also
    possible -- see routers/departments.py::delete_department -- but only after every
    submission that named it has been reassigned to another department or had its
    department_id cleared; a submission is never left pointing at an id that no longer
    resolves to anything.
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
    # Whether visitors can pick this person as their host. None is the default: admins
    # are listed, super admins are not. True/False is a super admin's explicit choice,
    # so a super admin can be listed and an admin can be hidden -- see
    # routing.hosts_query. Hiding someone does not stop them approving or being notified.
    show_as_host: bool | None = None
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
    host_rules: list[HostRule] = []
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

    # Set instead of the two above when the visitor named a host who is not a
    # registered approver -- see services/notify.announce_unlisted_host. The two
    # are mutually exclusive; routers/public.py enforces that, never both.
    requested_host_email: str | None = None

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

    # Where the one-to-one Teams request cards for this visit were posted: one
    # {"conversation": ..., "activity": ...} per chat, because a request can go to
    # several approvers at once. Kept so a decision can edit the cards still sitting in
    # those chats -- see services/teams_chat.notify_card_decided for why redrawing them
    # in the invoke response is not enough.
    teams_cards: list[dict] = Field(default_factory=list)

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

    # When the retention sweep last considered this record, whether or not it found
    # anything to delete. This is what keeps the sweep from re-reading the whole
    # collection every day: a record it has already been through is done with forever.
    #
    # It replaced a filter on "has files or has a badge", which looked equivalent and was
    # not -- a portal submission stores its photo as an `image` answer inside `data` and
    # sends no `files` at all, so every one of them failed that filter and its photograph
    # was never deleted. Absent means never swept, which is what every existing row gets.
    photos_purged_at: datetime | None = None

    class Settings:
        name = "form_submissions"
        indexes = [
            pymongo.IndexModel([("status", pymongo.ASCENDING), ("created_at", pymongo.DESCENDING)]),
            # The audit log's own shape: a date window with no status, newest first.
            # The compound index above cannot serve it -- status is its prefix.
            pymongo.IndexModel([("created_at", pymongo.DESCENDING)]),
            pymongo.IndexModel([("template_id", pymongo.ASCENDING)]),
            pymongo.IndexModel([("submitted_by", pymongo.ASCENDING)]),
            # The portal's per-address quota and its duplicate collapse, both of which
            # run on every public request before the write. `source` is not a third key:
            # cardinality two, and one address has a handful of rows.
            pymongo.IndexModel(
                [("submitted_by_email", pymongo.ASCENDING), ("created_at", pymongo.DESCENDING)]
            ),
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
            # The security screen asks for one action over a recent window
            # (routers/security.py). Without this it is a collection scan over every row
            # the platform has ever written, on a screen a super admin opens to find out
            # whether they are being probed right now.
            pymongo.IndexModel([("action", pymongo.ASCENDING), ("at", pymongo.DESCENDING)]),
        ]


class NotificationSettings(Document):
    """Which of the six emails the platform sends. One row, edited by a super admin.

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
    # Sent the moment a visitor checks in, to the host they picked on the form -- so
    # whoever is expecting them learns it from an inbox, not by walking to reception
    # to ask. Only fires when a host was actually picked (services.visits.host_of):
    # a template with its own free-text `host` answer names somebody with no address
    # to send to, so that case stays silent rather than guess one.
    notify_host_on_checkin: bool = True

    # Sent when a visitor names a host who is not a registered approver -- see
    # services/notify.announce_unlisted_host. Independent of the toggle above: this
    # is the one case where nobody with a User account was named at all.
    notify_host_email_on_request: bool = True

    # --- unlisted-host requests -----------------------------------------------
    # The one user Cc'd on every such notice. None means the feature is not set up
    # yet, and the portal must not offer "someone else" with nowhere for it to go.
    office_admin_user_id: str | None = None
    # Or a distribution list instead of one person. An unlisted-host request is the
    # one request with no department queue behind it, so naming a single individual
    # makes them the bottleneck -- and their leave day the outage. Set instead of the
    # user above, never as well: routers/notifications.py clears one when the other is
    # set, so "who is Cc'd" has one answer rather than a precedence rule.
    office_admin_email: str | None = None
    # Domains an ad-hoc host email may use. A visitor cannot be trusted to only ever
    # name a real colleague, so this is an allow-list, not a warning.
    allowed_host_email_domains: list[str] = ["thinkbridge.in", "thinkbridge.com"]

    # Whether the three staff-facing notifications also post to the configured Teams
    # chat. Independent of whether a webhook URL is actually set (settings.teams_webhook_url)
    # -- see services/teams.py, which no-ops and logs rather than raising when it isn't.
    teams_enabled: bool = False

    # Whether a named host is messaged directly in Teams, with buttons that decide the
    # request. Separate from teams_enabled above because they are separate features
    # pointed at separate audiences: that one mirrors events into a shared channel
    # somebody watches, this one starts a conversation with one person and asks them a
    # question.
    #
    # Off by default, and it is the switch that matters most on this row: turning it on
    # is what lets a host who has no account here approve a visit naming them. See
    # routers/teams_bot.py for how narrowly that authority is bound.
    teams_host_chat_enabled: bool = False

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

# What a fresh install starts at -- comfortably under the ceiling above. A visitor
# photo is a small head-and-shoulders shot; 200KB is plenty at the resolution a
# reception tablet or a printed badge actually needs, and keeps blob storage and the
# badge PDF attachment small by default. An existing deployment's own PhotoPolicy row,
# once created, is unaffected by this constant -- see the Photos settings screen.
DEFAULT_MAX_PHOTO_KB = 200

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
    max_photo_kb: int = DEFAULT_MAX_PHOTO_KB

    # Refuse a photograph with no recognisable face in it -- a screenshot, a photo of a
    # wall, a picture of an object. On by default: the image exists to be matched against
    # the person at the desk and printed on their badge, and one without a face in it
    # cannot do either.
    #
    # An off switch rather than a constant because the detector is a model with a false
    # rejection rate, and the person who needs it turned off is a receptionist with a
    # queue in front of them, not somebody who can wait for a redeploy. The confidence
    # floor and the minimum face size stay module constants in services/faces.py: those
    # are tuning, and every number added here is one more thing a super admin has to have
    # an opinion about.
    require_face: bool = True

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


# Bounds a super admin cannot move these past. A ceiling of 0 on the quota or the
# hourly ceiling is a legitimate "disable this check" value elsewhere in this file
# (see services/abuse.py) and is kept reachable; these floors and ceilings only stop
# a fat-fingered value from locking out every visitor or opening the portal wide.
MIN_EMAIL_QUOTA_MINUTES, MAX_EMAIL_QUOTA_MINUTES = 1, 24 * 60
MAX_PUBLIC_HOURLY_CEILING = 10_000
MAX_VISITOR_EMAIL_HOURLY_CAP = 200


class AbusePolicy(Document):
    """What actually bounds abuse of the public portal -- the per-address request
    quota, the site-wide hourly ceiling, and the disposable-email block.

    These used to be environment variables and nothing else, on the reasoning that a
    control whose off switch is reachable from a stolen super-admin session is not a
    control. The client asked for exactly that switch anyway, having weighed the
    trade-off: a super admin already controls plenty of comparable blast radius (every
    user's role, how long photographs are kept), and being unable to react to a real
    flood without a redeploy was the sharper edge. The concession to the original
    reasoning is `services/notify.announce_abuse_policy_change`: every edit here emails
    every *other* super admin, so a change made from a compromised session is loud
    rather than silent. `public_duplicate_window_seconds`, `email_recipient_hourly_cap`
    and `email_global_hourly_cap` stay environment-only -- they tune de-duplication and
    provider quota, not spam exposure, and adding them here would be three more knobs
    to explain for no protection gained.
    """

    public_email_quota: int = Field(default_factory=lambda: settings.public_email_quota, ge=0)
    public_email_quota_minutes: int = Field(
        default_factory=lambda: settings.public_email_quota_minutes,
        ge=MIN_EMAIL_QUOTA_MINUTES, le=MAX_EMAIL_QUOTA_MINUTES,
    )
    # New, and visitor-specific: the existing email_recipient_hourly_cap (env-only,
    # default 30/hour) is shared with staff/approver mail, sized for a busy approver
    # rather than for spam exposure. This is the tighter, visitor-only ceiling the
    # client actually asked for -- see services/email.send's `visitor` flag.
    visitor_email_hourly_cap: int = Field(default=10, ge=0, le=MAX_VISITOR_EMAIL_HOURLY_CAP)
    public_hourly_ceiling: int = Field(
        default_factory=lambda: settings.public_hourly_ceiling, ge=0, le=MAX_PUBLIC_HOURLY_CEILING
    )
    public_ceiling_quiet_fraction: float = Field(
        default_factory=lambda: settings.public_ceiling_quiet_fraction, ge=0, le=1,
    )
    block_disposable_email: bool = Field(
        default_factory=lambda: settings.block_disposable_email
    )
    blocked_email_domains_extra: list[str] = Field(
        default_factory=lambda: list(settings.blocked_email_domains_extra)
    )

    updated_at: datetime = Field(default_factory=utcnow)
    updated_by_email: str | None = None

    class Settings:
        name = "abuse_policy"


# --- mail: what the emails say, and what happened to each one ------------------------

# How long a delivery record is kept. Long enough to answer "did the badge go out last
# month", short enough that a collection of visitor addresses is not accumulating
# forever -- every row names a real mailbox, which is personal data the same way a
# visitor's photograph is. Enforced by a TTL index rather than a sweep, so it holds even
# if nothing ever runs.
MAIL_LOG_RETENTION_DAYS = 90

# Ceilings on an editable template. A subject longer than a header is silently truncated
# on the wire (see email._header_safe), and a body of unbounded length is a payload every
# visitor then receives.
MAX_MAIL_SUBJECT = 200
MAX_MAIL_HEADING = 200
MAX_MAIL_BODY = 20000

# "queued" is written before the send is attempted and replaced when it settles, so a
# row that stays queued is itself the finding: the process stopped with the message in
# flight. "skipped" is the platform declining to send -- no provider configured, or a
# rate cap reached -- which is neither a success nor a transport failure and was
# previously visible only as a log line nobody reads.
MailStatus = Literal["queued", "sent", "failed", "skipped"]


class MailTemplate(Document):
    """A super admin's rewrite of one of the built-in emails.

    Absent means the built-in, which is deliberate: there is no seeding step, no
    migration, and reverting is a delete rather than a restore from a copy of the
    defaults that would rot the moment the code changed. services/mail_templates.py
    holds the built-in copy and is the only thing that reads this.

    Only subject, heading and body are editable. The wrapper -- the branded shell, the
    "do not reply" footer -- and the structural pieces the mail cannot work without (the
    badge attachment, the reference block) stay in code, because an email that lost its
    reference to a typo is a visitor who cannot check in.
    """

    key: str
    subject: str
    heading: str
    body: str
    updated_at: datetime = Field(default_factory=utcnow)
    updated_by_email: str | None = None

    class Settings:
        name = "mail_templates"
        indexes = [
            # One override per built-in. Two rows for one key would make "which copy is
            # live" a question about insertion order.
            pymongo.IndexModel([("key", pymongo.ASCENDING)], unique=True),
        ]


class MailLog(Document):
    """One row per message this platform tried to send, and what became of it.

    It exists because a failure had nowhere to surface. Delivery is a background task
    that nothing awaits -- correctly, since no visitor should wait on a mail server --
    so a badge that never arrived left a line in stdout and no trace anybody
    administering the platform could reach. "The visitor says they got nothing" was
    unanswerable from inside the product.

    Not an audit log: audit rows record decisions people made, are append-only and are
    kept indefinitely. This is operational telemetry about a transport, and it expires.
    """

    to: str
    cc: list[str] = []
    subject: str
    # Which built-in this was, so a template that has been edited into something broken
    # can be found by its failures. None for a message sent outside the template set.
    template_key: str | None = None
    provider: str | None = None
    status: MailStatus = "queued"
    # The provider's own words on a failure, or which ceiling declined the send. Trimmed
    # by the writer -- a provider that answers with a page of HTML should not put a page
    # of HTML in every row.
    error: str | None = None
    attachments: int = 0
    at: datetime = Field(default_factory=utcnow)
    settled_at: datetime | None = None
    # Stored rather than derived from `at` so the window can be changed by editing one
    # constant: a TTL index's expireAfterSeconds cannot be altered without dropping and
    # rebuilding the index, and a deployment that did that on boot would silently keep
    # the old window on whichever replica started first.
    expires_at: datetime = Field(
        default_factory=lambda: utcnow() + timedelta(days=MAIL_LOG_RETENTION_DAYS)
    )

    class Settings:
        name = "mail_logs"
        indexes = [
            # The screen's own query: newest first, optionally narrowed to one status.
            pymongo.IndexModel([("at", pymongo.DESCENDING)]),
            pymongo.IndexModel([("status", pymongo.ASCENDING), ("at", pymongo.DESCENDING)]),
            # Retention, enforced by the database. A separate index from the one above
            # because a TTL index may only cover a single field.
            pymongo.IndexModel(
                [("expires_at", pymongo.ASCENDING)],
                expireAfterSeconds=0,
                name="mail_log_ttl",
            ),
        ]


# --- addresses a super admin has shut out of the portal --------------------------------

# How much of a super admin's note is kept, and how far back the security screen looks.
MAX_BLOCK_REASON = 200
UPLOAD_REFUSAL_WINDOW_DAYS = 7


class BlockedIP(Document):
    """One address refused the public portal, and who decided that.

    Many rows rather than a list on a policy document, because each one carries its own
    note and its own author and the screen has to show both. Modelled on MailLog, not on
    the singleton policies.

    Scope is deliberately narrow and is enforced in main.py, not here: a blocked address
    is refused the anonymous surface -- the visitor portal and the upload route -- and
    nothing else. Signed-in staff are unaffected, so blocking the office's own NAT address
    cannot lock reception out of the app, or lock the super admin out of the screen they
    would need to undo it from. That failure mode is the whole reason the scope is what it
    is; widening it later means answering it.

    No expiry field. A block stays until somebody removes it, and the Unblock button is on
    the same screen -- a timed block is a second concept to explain for nothing gained.
    """

    ip: str
    reason: str = Field(default="", max_length=MAX_BLOCK_REASON)
    blocked_by_email: str
    at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "blocked_ips"
        indexes = [
            # Unique, so blocking an address twice is an error rather than two rows the
            # Unblock button removes one of.
            pymongo.IndexModel([("ip", pymongo.ASCENDING)], unique=True),
            pymongo.IndexModel([("at", pymongo.DESCENDING)]),
        ]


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


# Same cache, same trade-off, as _live_site above -- and the same reason it has to be
# one: reputation.is_disposable and email._over_cap are both sync, called from deep
# inside a request or a background send task, and an async settings read would mean
# colouring either of those async for a handful of integers.
_live_abuse: "AbusePolicy | None" = None


def abuse_policy() -> "AbusePolicy":
    """The current abuse policy. Falls back to the environment defaults until the row
    has been loaded, which is what a test that never starts the app gets."""
    return _live_abuse or AbusePolicy()


def use_abuse_policy(row: "AbusePolicy | None") -> None:
    global _live_abuse
    _live_abuse = row


ALL_DOCUMENTS = [
    User,
    Department,
    FormTemplate,
    FormSubmission,
    AuditLog,
    NotificationSettings,
    PhotoPolicy,
    SiteSettings,
    AbusePolicy,
    MailTemplate,
    MailLog,
    BlockedIP,
]
