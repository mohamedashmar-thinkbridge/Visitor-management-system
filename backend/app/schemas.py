from datetime import date, datetime
from ipaddress import ip_address
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, EmailStr, Field, field_validator

from app.models import (
    CLOSE_TIME_PATTERN,
    AccessStatus,
    MAX_EMAIL_QUOTA_MINUTES,
    MAX_MAIL_BODY,
    MAX_MAIL_HEADING,
    MAX_MAIL_SUBJECT,
    MAX_PHOTO_KB_CEILING,
    MAX_PUBLIC_HOURLY_CEILING,
    MAX_RETENTION_DAYS,
    MAX_SESSION_HOURS,
    MAX_UPLOAD_MB_CEILING,
    MAX_VISIT_MINUTES_CEILING,
    MAX_VISITOR_EMAIL_HOURLY_CAP,
    MIN_EMAIL_QUOTA_MINUTES,
    MIN_RETENTION_DAYS,
    MIN_SESSION_HOURS,
    MAX_BLOCK_REASON,
    MIN_UPLOAD_MB,
    MIN_VISIT_MINUTES,
    UPLOAD_REFUSAL_WINDOW_DAYS,
    FieldDef,
    HostRule,
    FileRef,
    FormStatus,
    Role,
    SubmissionStatus,
)


# --- auth ---
class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


class UserOut(BaseModel):
    id: str
    email: EmailStr
    full_name: str
    role: Role
    departments: list[str] = []
    is_active: bool
    access_status: AccessStatus = "approved"
    show_as_host: bool | None = None


# --- users ---
class UserCreateIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=256)
    full_name: str = Field(min_length=1, max_length=200)
    role: Role = "receptionist"
    departments: list[str] = []


class UserUpdateIn(BaseModel):
    full_name: str | None = Field(default=None, max_length=200)
    role: Role | None = None
    departments: list[str] | None = None
    show_as_host: bool | None = None
    is_active: bool | None = None
    password: str | None = Field(default=None, min_length=8, max_length=256)
    # Approving or declining a Microsoft access request. Reuses this route rather than
    # getting one of its own: approving is "set the role, set the departments, let them
    # in", which is one PATCH the screen already knows how to send.
    access_status: AccessStatus | None = None


# --- departments ---
class DepartmentIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    slug: str = Field(pattern=r"^[a-z0-9-]+$", max_length=80)
    description: str | None = Field(default=None, max_length=500)


class DepartmentUpdateIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    slug: str | None = Field(default=None, pattern=r"^[a-z0-9-]+$", max_length=80)
    description: str | None = Field(default=None, max_length=500)
    is_active: bool | None = None


class ApproverOut(BaseModel):
    """A department admin as the visitor portal sees one. Name only -- an
    unauthenticated caller has no business learning staff email addresses."""

    id: str
    full_name: str


class DepartmentOut(BaseModel):
    id: str
    name: str
    slug: str
    description: str | None
    is_active: bool
    approvers: list[ApproverOut] = []


class PortalOptionsOut(BaseModel):
    """Small, deliberately separate from GET /public/departments (which returns a
    bare array -- adding a sibling field there would change its shape for every
    caller). Just enough for the portal to decide whether to offer "someone else"
    at all."""

    unlisted_host_enabled: bool


class DevtoolsAccessOut(BaseModel):
    """Whether the caller's address is one that may inspect the app. One boolean about
    the caller themselves, so there is nothing here they could not already infer by
    opening the console and seeing whether the page locks."""

    allowed: bool


# --- form templates ---
class FormTemplateIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    slug: str = Field(pattern=r"^[a-z0-9-]+$", max_length=80)
    description: str | None = None
    fields: list[FieldDef] = []


class FormTemplateUpdateIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    is_public: bool | None = None
    fields: list[FieldDef] | None = None
    host_rules: list[HostRule] | None = None


class FormTemplateOut(BaseModel):
    id: str
    name: str
    slug: str
    description: str | None
    status: FormStatus
    is_public: bool = False
    fields: list[FieldDef]
    host_rules: list[HostRule] = []
    created_at: datetime
    updated_at: datetime


# --- submissions ---
class SubmissionIn(BaseModel):
    template_id: str
    # Optional so a receptionist can still register a walk-in with no department
    # in mind; when present the request routes to that department's admins.
    department_id: str | None = None
    requested_approver_id: str | None = None
    # An unlisted host named by email instead of picked from the list -- never
    # together with the two above. routing.validate_unlisted_host enforces that,
    # shared by both the staff route and the public one below (it needs a
    # field-pinned `ValidationFailed`, the same shape every other form rejection
    # uses, not a generic pydantic error).
    requested_host_email: EmailStr | None = None
    data: dict[str, Any] = {}
    # Bounded because it was not: an anonymous caller could send as many refs as fit in
    # one body and store a document up to Mongo's 16MB ceiling. Twenty is above anything
    # a real form asks for -- DEFAULT_MAX_ITEMS in validation.py is the same number for
    # the same reason.
    files: list[FileRef] = Field(default=[], max_length=20)


class PublicSubmissionIn(SubmissionIn):
    """Same body as the staff form, but a visitor must name someone: either a listed
    department + approver (mandatory together), or an unlisted host's email instead.
    routers/public.py enforces that a host is named at all -- the staff form has no
    such requirement, since an unrouted walk-in is a valid state there."""


class PublicSubmissionOut(BaseModel):
    """Deliberately narrow: the visitor gets a reference to quote at the desk and
    nothing that would let them read the record back."""

    id: str
    reference: str
    message: str


class ReviewIn(BaseModel):
    note: str | None = Field(default=None, max_length=2000)
    # Approval only. How long this visitor may stay on site once reception scans
    # them in; None falls back to DEFAULT_VISIT_MINUTES.
    allowed_minutes: int | None = Field(default=None, ge=5, le=60 * 24)


class ExtendIn(BaseModel):
    minutes: int = Field(ge=5, le=60 * 24)
    note: str | None = Field(default=None, max_length=500)


class PurgeRangeIn(BaseModel):
    """A closed window of calendar days whose visit records are to be deleted."""

    date_from: date
    date_to: date
    # Required and undefaulted, so a body that forgot it is a 422 rather than a
    # deletion. It is the only thing standing between a mistyped POST and the register.
    confirm: bool


class PurgeRangeOut(BaseModel):
    deleted: int
    blobs_deleted: int


class PublicVisitOut(BaseModel):
    """One visit as the unauthenticated portal shows it.

    Narrower than VisitOut, and narrow on purpose: no email, no phone, no photo, no
    form answers. A visitor needs to recognise their own row and see where their
    visit has got to; nothing here would help anyone else.
    """

    reference: str
    visitor_name: str
    company: str | None = None
    department_name: str | None = None
    host: str | None = None
    scheduled_at: datetime | None = None
    status: SubmissionStatus
    # not_approved | not_checked_in | on_site | overdue | checked_out
    visit_state: str
    # Whether POST /public/visit/badge has anything to hand back. A badge is rendered
    # at approval, so this is "approved" in practice -- but it is read off the stored
    # blob rather than the status, so the portal never offers a download that 404s.
    badge_ready: bool = False
    checked_in_at: datetime | None = None
    checked_out_at: datetime | None = None
    due_at: datetime | None = None
    minutes_remaining: int | None = None


class VerifyIn(BaseModel):
    """The string a scanner produced -- either the signed code or the whole
    check-in URL the phone camera resolved."""

    code: str = Field(min_length=1, max_length=500)


class VisitOut(BaseModel):
    """Deliberately narrow. Holding a badge proves the bearer is at the desk, so
    it buys identity and visit state -- not the answers to every form field."""

    id: str
    template_name: str
    status: SubmissionStatus
    visitor_name: str
    contact: str | None
    photo_path: str | None
    host: str | None
    department_name: str | None = None
    # When they said they were coming. The desk's Today list sorts and labels by it --
    # for somebody who has not arrived yet it is the only time that means anything.
    scheduled_at: datetime | None = None
    allowed_minutes: int | None
    checked_in_at: datetime | None
    checked_out_at: datetime | None
    due_at: datetime | None
    # on_site | overdue | checked_out | not_checked_in | not_approved
    visit_state: str
    minutes_remaining: int | None


class CalendarEntry(BaseModel):
    """One block on the schedule. Same narrow shape as VisitOut for the same
    reason -- a calendar is a list of who and when, not a list of form answers."""

    id: str
    visitor_name: str
    department_name: str | None
    requested_approver_name: str | None
    host: str | None
    scheduled_at: datetime
    allowed_minutes: int | None
    # on_site | overdue | checked_out | not_checked_in
    visit_state: str


class SubmissionOut(BaseModel):
    id: str
    template_id: str
    template_name: str
    template_snapshot: list[FieldDef]
    data: dict[str, Any]
    files: list[FileRef]
    status: SubmissionStatus
    submitted_by_email: str | None

    department_id: str | None = None
    department_name: str | None = None
    requested_approver_id: str | None = None
    requested_approver_name: str | None = None
    scheduled_at: datetime | None = None
    source: str = "staff"

    reviewed_by_email: str | None
    reviewed_at: datetime | None
    review_note: str | None
    badge_blob_path: str | None
    created_at: datetime

    allowed_minutes: int | None = None
    checked_in_at: datetime | None = None
    checked_in_by_email: str | None = None
    checked_out_at: datetime | None = None
    checked_out_by_email: str | None = None
    due_at: datetime | None = None


class SubmissionListItem(BaseModel):
    """Trimmed row for the table -- no snapshot, no file blobs."""

    id: str
    template_name: str
    status: SubmissionStatus
    submitted_by_email: str | None
    department_name: str | None = None
    requested_approver_name: str | None = None
    scheduled_at: datetime | None = None
    source: str = "staff"
    created_at: datetime
    summary: dict[str, Any]

    # Arrival, for the audit log's outcome column. not_approved | not_checked_in |
    # on_site | overdue | checked_out.
    visit_state: str = "not_approved"
    checked_in_at: datetime | None = None
    checked_out_at: datetime | None = None


class Page(BaseModel):
    items: list[Any]
    total: int
    page: int
    page_size: int


# --- audit report ---
class ReportBucket(BaseModel):
    """One row of a breakdown: a day, a month, a department or a form template."""

    key: str
    label: str
    total: int
    arrived: int = 0


class VisitorReport(BaseModel):
    """The audit dashboard's numbers for one date window.

    Everything here is derived from a single projected read of the window, so the
    whole dashboard is one round trip -- see routers/reports.py.
    """

    date_from: date
    date_to: date
    # created_at | scheduled_at -- which timestamp the window was measured against.
    date_field: str
    granularity: Literal["day", "month"]

    total: int
    # pending | approved | rejected -> count
    by_status: dict[str, int]
    # not_approved | not_checked_in | on_site | overdue | checked_out -> count
    by_state: dict[str, int]
    # staff | public -> count
    by_source: dict[str, int]

    # Visitors who actually turned up (a check-in was stamped), and approved visits
    # whose slot has passed with nobody arriving.
    arrived: int
    no_show: int
    avg_minutes_on_site: int | None

    buckets: list[ReportBucket]
    departments: list[ReportBucket]

    # True when the window held more rows than the report is willing to read. The
    # numbers are then a floor, not a total, and the UI says so.
    truncated: bool = False


# --- files ---
class FileUploadOut(BaseModel):
    blob_path: str
    filename: str
    size: int
    content_type: str


# --- notification settings ---
class NotificationSettingsOut(BaseModel):
    """Which of the six automated emails the platform sends, the unlisted-host
    configuration, and whether the same three staff-facing events also post to
    Microsoft Teams."""

    notify_visitor_on_request: bool
    notify_visitor_on_decision: bool
    notify_department_admins: bool
    notify_super_admins: bool
    notify_host_on_checkin: bool
    notify_host_email_on_request: bool
    office_admin_user_id: str | None = None
    office_admin_email: str | None = None
    allowed_host_email_domains: list[str]
    teams_enabled: bool
    teams_host_chat_enabled: bool
    updated_at: datetime
    updated_by_email: str | None = None
    # Read-only, so the screen can say "nothing will send" rather than let a super
    # admin toggle switches that do nothing because no provider key is set.
    email_configured: bool
    # Read-only, same reasoning: whether TEAMS_WEBHOOK_URL is set server-side. Never
    # the URL itself.
    teams_configured: bool
    # Read-only, same reasoning again: whether the Entra app registration and the Teams
    # app id the bot needs are both present. Never any of the values.
    teams_bot_configured: bool


class NotificationSettingsIn(BaseModel):
    """Every field optional: the screen PATCHes one control at a time."""

    notify_visitor_on_request: bool | None = None
    notify_visitor_on_decision: bool | None = None
    notify_department_admins: bool | None = None
    notify_super_admins: bool | None = None
    notify_host_on_checkin: bool | None = None
    notify_host_email_on_request: bool | None = None
    office_admin_user_id: str | None = None
    # EmailStr, not str: this address is the only recipient of a notice about a visitor
    # nobody in the register was expecting, and a typo here fails silently forever.
    office_admin_email: EmailStr | None = None
    allowed_host_email_domains: list[str] | None = None
    teams_enabled: bool | None = None
    teams_host_chat_enabled: bool | None = None


class PhotoPolicyOut(BaseModel):
    """How large a visitor photograph may be, and how long it is kept."""

    retention_days: int
    max_photo_kb: int
    require_face: bool = Field(
        description="Refuse a photo with no recognisable face in it -- a screenshot, a "
        "document, or a picture of an object. Turn this off if the detector is turning "
        "real visitors away."
    )
    purge_enabled: bool
    last_purge_at: datetime | None = None
    last_purge_count: int
    updated_at: datetime
    updated_by_email: str | None = None
    # Read-only, so the screen can state the bound rather than let a super admin type
    # 5000 and have the API silently correct it.
    max_photo_kb_ceiling: int
    min_retention_days: int
    max_retention_days: int


class PhotoPolicyIn(BaseModel):
    """Every field optional: the screen saves one control at a time.

    The bounds are enforced here rather than in the router, so an out-of-range value is
    a 422 naming the field -- and so the ceiling on photo size cannot be raised by any
    caller, screen or otherwise.
    """

    retention_days: int | None = Field(
        default=None, ge=MIN_RETENTION_DAYS, le=MAX_RETENTION_DAYS
    )
    max_photo_kb: int | None = Field(default=None, ge=32, le=MAX_PHOTO_KB_CEILING)
    require_face: bool | None = None
    purge_enabled: bool | None = None


class SiteSettingsOut(BaseModel):
    """How the site runs: its name, its clock, and how long a visit or a session lasts."""

    org_name: str
    site_timezone: str
    site_close_time: str
    default_visit_minutes: int
    max_visit_minutes: int
    max_upload_mb: int
    session_hours: int
    updated_at: datetime
    updated_by_email: str | None = None

    # Read-only, so the screen can state each bound rather than let someone type a
    # number the server will reject.
    min_visit_minutes: int = MIN_VISIT_MINUTES
    max_visit_minutes_ceiling: int = MAX_VISIT_MINUTES_CEILING
    min_upload_mb: int = MIN_UPLOAD_MB
    max_upload_mb_ceiling: int = MAX_UPLOAD_MB_CEILING
    min_session_hours: int = MIN_SESSION_HOURS
    max_session_hours: int = MAX_SESSION_HOURS


class SiteSettingsIn(BaseModel):
    """Every field optional: the screen saves one card at a time.

    The bounds are here rather than in the router so an out-of-range value is a 422
    naming the field. The timezone check is the one that matters most: an unresolvable
    zone name turns every submission and the whole public board into a 500, and it is
    the only value on this screen that can do that. Refused at the write instead --
    a stored bad zone would need a redeploy to fix a setting that exists to avoid one.
    """

    org_name: str | None = Field(default=None, min_length=1, max_length=80)
    site_timezone: str | None = Field(default=None, min_length=1, max_length=64)
    site_close_time: str | None = Field(default=None, pattern=CLOSE_TIME_PATTERN)
    default_visit_minutes: int | None = Field(
        default=None, ge=MIN_VISIT_MINUTES, le=MAX_VISIT_MINUTES_CEILING
    )
    max_visit_minutes: int | None = Field(
        default=None, ge=MIN_VISIT_MINUTES, le=MAX_VISIT_MINUTES_CEILING
    )
    max_upload_mb: int | None = Field(default=None, ge=MIN_UPLOAD_MB, le=MAX_UPLOAD_MB_CEILING)
    session_hours: int | None = Field(default=None, ge=MIN_SESSION_HOURS, le=MAX_SESSION_HOURS)

    @field_validator("site_timezone")
    @classmethod
    def _resolvable_zone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        # Whitespace is the mistake people actually make here, pasting from a list.
        value = value.strip()
        try:
            ZoneInfo(value)
        except Exception:  # noqa: BLE001 -- ZoneInfo raises several types
            raise ValueError(
                f"{value!r} is not a timezone this server can resolve. "
                "Use an IANA name such as Asia/Kolkata or Europe/London."
            )
        return value


class AbusePolicyOut(BaseModel):
    """What bounds abuse of the public portal, in plain terms rather than setting
    names -- see field descriptions, which the settings screen shows as helper text."""

    public_email_quota: int = Field(
        description="How many visit requests one email address may send before it is refused."
    )
    public_email_quota_minutes: int = Field(
        description="The time window the request limit above is measured over, in minutes."
    )
    visitor_email_hourly_cap: int = Field(
        description="How many emails (acknowledgement, badge, decision) one visitor "
        "address may receive per hour. Separate from staff notification email, which "
        "has its own limit."
    )
    public_hourly_ceiling: int = Field(
        description="Total visit requests the portal accepts per hour, across every "
        "address. 0 turns this check off."
    )
    public_ceiling_quiet_fraction: float = Field(
        description="Once requests reach this fraction of the ceiling above, the "
        "portal keeps accepting them but stops sending acknowledgement and approver "
        "emails, to protect inboxes before requests are refused outright."
    )
    block_disposable_email: bool = Field(
        description="Refuse visit requests from known throwaway email services."
    )
    blocked_email_domains_extra: list[str] = Field(
        description="Extra email domains to refuse, beyond the built-in list."
    )
    updated_at: datetime
    updated_by_email: str | None = None

    # Read-only, so the screen can state each bound rather than let someone type a
    # number the server will reject.
    max_email_quota_minutes: int = MAX_EMAIL_QUOTA_MINUTES
    max_public_hourly_ceiling: int = MAX_PUBLIC_HOURLY_CEILING
    max_visitor_email_hourly_cap: int = MAX_VISITOR_EMAIL_HOURLY_CAP


class AbusePolicyIn(BaseModel):
    """Every field optional: the screen saves one control at a time."""

    public_email_quota: int | None = Field(default=None, ge=0)
    public_email_quota_minutes: int | None = Field(
        default=None, ge=MIN_EMAIL_QUOTA_MINUTES, le=MAX_EMAIL_QUOTA_MINUTES
    )
    visitor_email_hourly_cap: int | None = Field(
        default=None, ge=0, le=MAX_VISITOR_EMAIL_HOURLY_CAP
    )
    public_hourly_ceiling: int | None = Field(
        default=None, ge=0, le=MAX_PUBLIC_HOURLY_CEILING
    )
    public_ceiling_quiet_fraction: float | None = Field(default=None, ge=0, le=1)
    block_disposable_email: bool | None = None
    blocked_email_domains_extra: list[str] | None = Field(default=None, max_length=100)


class PhotoLimitOut(BaseModel):
    """The one number the upload form needs, on an unauthenticated route.

    Split from PhotoPolicyOut deliberately: the visitor portal has to know what size to
    compress to, and it has no business knowing the retention window or who set it.
    """

    max_photo_kb: int


# --- mail: the words, and the delivery record ----------------------------------------


class MailTemplateIn(BaseModel):
    """A super admin's rewrite of one built-in email.

    Deliberately not partial, unlike AbusePolicyIn: subject, heading and body are one
    piece of copy that has to read as a whole, and a PATCH that changed the heading and
    left a body referring to it is the failure mode. The editor always sends all three.

    Length is bounded here as well as in mail_templates.problems -- this is the boundary
    that stops a 50MB body reaching the validator at all.
    """

    subject: str = Field(min_length=1, max_length=MAX_MAIL_SUBJECT)
    heading: str = Field(min_length=1, max_length=MAX_MAIL_HEADING)
    body: str = Field(min_length=1, max_length=MAX_MAIL_BODY)


class MailTemplateOut(BaseModel):
    """One email as the screen needs it: what is live, what shipped, and what may be
    interpolated into it."""

    key: str
    label: str
    audience: str
    description: str

    subject: str
    heading: str
    body: str

    # The built-in copy, always -- so "revert" and "what did I change" need no second
    # request, and a release that improves the default wording is visible next to the
    # override somebody is still running.
    default_subject: str
    default_heading: str
    default_body: str

    placeholders: list[str]
    required: list[str]
    # The subset of `placeholders` whose value is HTML this platform composes, so the
    # editor can label them as blocks rather than as words.
    blocks: list[str]

    is_customised: bool
    updated_at: datetime | None = None
    updated_by_email: str | None = None


class MailLogRow(BaseModel):
    """One delivery attempt. `error` carries the provider's own words on a failure, or
    which ceiling declined the send -- the two are different problems with different
    fixes, and collapsing them to "failed" is what made the original bug unreadable."""

    id: str
    to: str
    cc: list[str] = []
    subject: str
    template_key: str | None = None
    provider: str | None = None
    status: str
    error: str | None = None
    attachments: int = 0
    at: datetime
    settled_at: datetime | None = None


class MailLogPage(BaseModel):
    items: list[MailLogRow]
    total: int
    page: int
    page_size: int
    # Every status, regardless of the filter: these feed the tiles that are how somebody
    # notices there are failures at all.
    counts: dict[str, int]


# --- the security screen: refused uploads, and the addresses shut out for them --------


class UploadRefusalOut(BaseModel):
    """One address, and every upload it had turned away inside the window.

    Grouped rather than listed row by row, because the question a super admin opens this
    screen with is "is somebody working through my upload endpoint", and that is a
    question about addresses, not about individual requests.
    """

    ip: str
    attempts: int
    first_at: datetime
    last_at: datetime
    # reason code -> how many times, so the screen can show "script_extension:php x9"
    # rather than making somebody read nine identical rows.
    reasons: dict[str, int]
    # A few of the names that were tried, newest first. The evidence that makes the
    # difference between "one corrupt photo" and "somebody with a wordlist" legible at a
    # glance. Sanitised on the way in -- see models.safe_filename.
    filenames: list[str]
    blocked: bool


class UploadRefusalsOut(BaseModel):
    items: list[UploadRefusalOut]
    window_days: int = UPLOAD_REFUSAL_WINDOW_DAYS
    # True when the scan hit its ceiling, so the screen can say it is showing a slice
    # rather than letting a truncated list read as the whole story.
    truncated: bool = False


class BlockedIPOut(BaseModel):
    id: str
    ip: str
    reason: str
    blocked_by_email: str
    at: datetime


class BlockedIPIn(BaseModel):
    ip: str = Field(max_length=45)  # an IPv6 address in full, plus room
    reason: str = Field(default="", max_length=MAX_BLOCK_REASON)

    @field_validator("ip")
    @classmethod
    def _real_address(cls, value: str) -> str:
        """Parsed with the standard library rather than matched against a pattern: an IP
        regex that handles IPv6 correctly is longer than this whole class, and getting it
        wrong means a block that silently never matches anything.

        Normalised on the way through, so `::FFFF:1.2.3.4` and `::ffff:102:304` cannot
        become two rows that both fail to match what ratelimit.client_ip reports.
        """
        try:
            return str(ip_address(value.strip()))
        except ValueError:
            raise ValueError(
                f"{value!r} is not an IP address. Copy one from the refused uploads list."
            )
