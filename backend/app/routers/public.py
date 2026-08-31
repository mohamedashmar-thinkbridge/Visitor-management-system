"""The visitor portal's API. Every route here is reachable without a session.

That is the whole point -- a visitor has no account -- and it is also why this is
its own module rather than a few `Depends`-free routes scattered through the
others: the auth-less surface should be short enough to read in one sitting and
audit in one glance.

Six things keep it safe:
  * writes are rate limited per IP (slowapi, the same limiter as /auth/login), on the
    caller's real address rather than one they chose -- see ratelimit.client_ip;
  * one email address gets a handful of requests per window and no more, and the portal
    stops announcing (then stops accepting) once the hour's total gets high enough. Both
    are counted out of the submissions collection: see services/abuse.py, which is also
    where the reasoning for the *short* per-address window lives;
  * throwaway inboxes are refused, because a badge emailed to an address that expires
    within the hour reaches nobody -- see services/reputation.py;
  * every response shape is narrow -- no staff emails, no form answers, no photos;
  * the department/approver pair is validated server side, so a hand-rolled body
    cannot route a request to people who are not allowed to see it -- and a body that
    names an unlisted host by email instead is held to the configured allow-list of
    company domains, and refused outright until an office admin exists to receive it;
  * a visitor's reference code is a 40-bit HMAC of the submission id, so it cannot be
    computed from a neighbouring code or guessed at 20 attempts an hour per IP.

The abuse checks live here rather than in routing.create_submission because that function
is shared with the authenticated staff route, and reception must keep being able to
register a walk-in while the portal is throttled or shut. Anything the desk should not be
subject to belongs in this file.

The code used to resolve only against visits scheduled today, which confined guessing
further -- but it also meant a visitor could not check whether their request had been
approved until the morning they arrived, which reads as a broken code rather than a
policy. The read is now open on any date and the HMAC carries it alone. The writes did
not follow: check-in and check-out still refuse a visit that is not today's, because
stamping an arrival early has consequences that reading a status does not.

The one thing that is deliberately open: GET /public/today publishes the day's
visitor list -- names, companies, hosts -- to anyone who loads the portal. That is
the lobby board, chosen knowingly. Narrow the payload in _public_visit if a privacy
review says otherwise.
"""

import asyncio
import logging
from ipaddress import ip_address, ip_network

from fastapi import APIRouter, File, HTTPException, Request, Response, UploadFile, status

from app.config import settings
from app.models import (
    Department,
    FormSubmission,
    FormTemplate,
    User,
    as_utc,
    site_zone,
    utcnow,
    visit_state,
)
from app.ratelimit import client_ip, limiter
from app.routers.files import save_upload
from app.schemas import (
    ApproverOut,
    DepartmentOut,
    DevtoolsAccessOut,
    FileUploadOut,
    FormTemplateOut,
    PhotoLimitOut,
    PortalOptionsOut,
    PublicSubmissionIn,
    PublicSubmissionOut,
    PublicVisitOut,
    VerifyIn,
)
from app.services import abuse, audit, email, notify, photos, reputation, routing, storage, visits
from app.validation import ValidationFailed, first_field, first_value, validate_submission

log = logging.getLogger(__name__)

router = APIRouter(prefix="/public", tags=["public"])


@router.get("/form", response_model=FormTemplateOut)
async def public_form():
    """The template the portal renders. Flagged on the template rather than looked
    up by slug, so a super admin can point the portal at a different form from the
    builder without a deploy."""
    template = await FormTemplate.find_one({"is_public": True, "status": "published"})
    if template is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "No visitor request form is published yet. Please contact reception.",
        )
    return FormTemplateOut(
        id=str(template.id),
        name=template.name,
        slug=template.slug,
        description=template.description,
        status=template.status,
        is_public=template.is_public,
        fields=sorted(template.fields, key=lambda f: f.order),
        created_at=template.created_at,
        updated_at=template.updated_at,
    )


@router.get("/departments", response_model=list[DepartmentOut])
async def public_departments():
    """Active departments that have at least one active admin.

    A department nobody can approve for must not be offerable: choosing it would
    park the request in a queue with no reader.
    """
    # Two queries, not one per department: see routing.approvers_by_department.
    departments = await Department.find(Department.is_active == True).sort("+name").to_list()  # noqa: E712
    by_department = await routing.approvers_by_department()

    out = []
    for department in departments:
        approvers = by_department.get(str(department.id), [])
        if not approvers:
            continue
        out.append(
            DepartmentOut(
                id=str(department.id),
                name=department.name,
                slug=department.slug,
                description=department.description,
                is_active=True,
                approvers=[ApproverOut(id=str(u.id), full_name=u.full_name) for u in approvers],
            )
        )
    return out


@router.get("/departments/{department_id}/approvers", response_model=list[ApproverOut])
async def public_approvers(department_id: str):
    """404, never an empty list. "Available" and "has somebody to approve" are the
    same condition here -- returning [] would let the portal offer a department it
    has no approver for, which is the state GET /public/departments exists to hide.
    """
    try:
        department = await Department.get(department_id)
    except Exception:  # noqa: BLE001 -- malformed ObjectId in the path
        department = None
    approvers = await routing.approvers_for(department_id) if department else []
    if department is None or not department.is_active or not approvers:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "That department is not available")
    return [ApproverOut(id=str(u.id), full_name=u.full_name) for u in approvers]


@router.get("/portal-options", response_model=PortalOptionsOut)
async def public_portal_options():
    """Whether to offer "someone else" on the Host dropdown at all. Showing it with
    no office admin configured to receive it would be a dead end."""
    prefs = await notify.current()
    return PortalOptionsOut(
        unlisted_host_enabled=bool(prefs.office_admin_user_id or prefs.office_admin_email)
    )


@router.get("/photo-limit", response_model=PhotoLimitOut)
async def public_photo_limit():
    """What size the portal must compress a photo down to before uploading.

    Unauthenticated and deliberately one field. The browser needs the number to hit its
    target on the first try; publishing the retention window alongside it would tell
    anyone who loads the portal how long the building keeps images of its visitors.
    Not rate limited: it is a read of one integer, and throttling it would break the
    form for the second visitor at a shared reception tablet.
    """
    return PhotoLimitOut(max_photo_kb=(await photos.current()).max_photo_kb)


def devtools_allowed(ip: str) -> bool:
    """Whether `ip` falls inside one of the DEVTOOLS_ALLOW_IPS entries.

    Entries are plain addresses or CIDR ranges. A malformed entry is skipped rather than
    raised: the alternative is one typo in an operations variable turning into a 500 on
    a route the whole frontend calls on load. Skipping fails closed -- the range simply
    never matches -- which is the direction to fail in.
    """
    try:
        caller = ip_address(ip)
    except ValueError:
        # What client_ip returns when there is no forwarded header and no socket.
        return False
    for entry in settings.devtools_allow_ips:
        try:
            if caller in ip_network(entry.strip(), strict=False):
                return True
        except ValueError:
            continue
    return False


@router.get("/devtools", response_model=DevtoolsAccessOut)
async def public_devtools_access(request: Request):
    """Whether this caller is allowed to inspect the app with browser devtools.

    The frontend asks once on load and, for anyone not on the list, starts watching for
    an open console and blanks the page when it finds one -- see
    frontend/components/devtools-guard.tsx.

    Be clear about what this is: a deterrent aimed at a curious visitor on the lobby
    tablet, not a security control. Anything the browser rendered, it rendered on the
    caller's machine; disabling JavaScript, pausing before this component mounts, or
    reading the Network tab all defeat it, and nothing served to a browser can prevent
    that. The controls that matter are still the ones on this side of the wire -- the
    session cookie, the rate limits, and the narrow response shapes above.

    Unauthenticated and not rate limited, for the same reason as /public/photo-limit:
    it reads no state, and throttling it would lock the page for the second visitor at
    a shared reception tablet. It answers about the caller's own address only.
    """
    return DevtoolsAccessOut(allowed=devtools_allowed(client_ip(request)))


@router.post("/files", response_model=FileUploadOut, status_code=status.HTTP_201_CREATED)
@limiter.limit(settings.public_upload_rate)
async def public_upload(request: Request, file: UploadFile = File(...)):
    """The visitor's own photo, for the badge. Images only -- the portal has no
    reason to accept a PDF and every reason not to. save_upload narrows that further
    to JPEG and PNG and re-encodes what it stores; see services/photos.py."""
    return await save_upload(file, "photos", request, None, images_only=True)


@router.post("/submissions", response_model=PublicSubmissionOut, status_code=status.HTTP_201_CREATED)
@limiter.limit(settings.public_request_rate)
async def public_submit(payload: PublicSubmissionIn, request: Request):
    template = await FormTemplate.find_one({"is_public": True, "status": "published"})
    if template is None or str(template.id) != payload.template_id:
        raise HTTPException(status.HTTP_409_CONFLICT, "This form is not accepting requests")

    prefs = await notify.current()

    if payload.requested_host_email:
        if payload.department_id or payload.requested_approver_id:
            raise ValidationFailed(
                {
                    "requested_host_email": 'Choose either a listed host or '
                    '"someone else", not both.'
                }
            )
        if not (prefs.office_admin_user_id or prefs.office_admin_email):
            raise ValidationFailed(
                {
                    "requested_host_email": "Requests to someone not on the list are "
                    "not accepted yet. Please choose from the list, or call reception."
                }
            )
        domain = payload.requested_host_email.rpartition("@")[2].lower()
        allowed = {d.lower() for d in prefs.allowed_host_email_domains}
        if domain not in allowed:
            names = " or ".join(prefs.allowed_host_email_domains)
            raise ValidationFailed(
                {"requested_host_email": f"Please use a {names} email address for your host."}
            )
    elif not (payload.department_id and payload.requested_approver_id):
        raise ValidationFailed({"requested_approver_id": "Choose your host."})

    department, approver = await routing.resolve_routing(
        payload.department_id, payload.requested_approver_id
    )

    # The same validator the staff route uses. Client-side rules are UX; this decides.
    cleaned, errors = validate_submission(template.fields, payload.data)
    if errors:
        raise ValidationFailed(errors)

    # Everything below reads the *cleaned* email, never payload.data: the lowercasing and
    # trimming happen in the validator, and a check run on the raw body would let
    # " ADA@MAILINATOR.COM " past all three of them.
    found_email = first_field(template.fields, cleaned, "email")
    email_key, visitor_email = found_email or (None, None)

    pressure = await abuse.pressure()
    if pressure == "closed":
        # 503, not 429. The portal is over capacity, which is a fact about the portal; a
        # 429 would be a claim about this caller and it would be false. It also says
        # nothing they could learn from.
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "The visitor portal is not accepting requests just now. Please call reception.",
        )

    if email_key and visitor_email and reputation.is_disposable(visitor_email):
        # A set lookup, so it goes ahead of the two per-address checks below rather than
        # paying for their round trips first. Raised as a field error rather than a 4xx so
        # the portal pins the message to the email input the visitor typed it into -- see
        # main.validation_failed_handler.
        raise ValidationFailed(
            {
                email_key: "Please use your work or personal email address. Temporary "
                "inboxes are not accepted, because your visitor badge is emailed to you."
            }
        )

    if visitor_email is None:
        # No email-typed field on the published public template holds a value, so
        # submitted_by_email will be null and both of the checks below would quietly match
        # nothing. routers/forms.py refuses to make such a template public, so this is the
        # belt to that braces: a control that has silently become a no-op is worse than one
        # that was never added, and this is the only place the fact is observable.
        log.warning(
            "public request with no email answer: template=%s (%s) -- per-address limits "
            "cannot apply to it",
            template.name,
            template.id,
        )
    else:
        if existing := await abuse.duplicate_of(
            visitor_email,
            str(template.id),
            cleaned,
            department_id=str(department.id) if department else None,
            approver_id=str(approver.id) if approver else None,
            host_email=payload.requested_host_email,
        ):
            # Not an error. The visitor gets the reference they already have, which is what
            # they wanted from pressing Send a second time.
            return _submitted(existing, department, approver)
        if await abuse.over_quota(visitor_email):
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                f"We already have a request from this email address. Please wait "
                f"{settings.public_email_quota_minutes} minutes or call reception.",
            )

    submission = await routing.create_submission(
        template,
        cleaned,
        payload.files,
        department=department,
        approver=approver,
        submitted_by=None,  # no account behind this one
        # Stamped so the records table still has a "from" column, and so reception
        # can search by it exactly as they do for a staff-entered visit.
        submitted_by_email=visitor_email,
        source="public",
        requested_host_email=payload.requested_host_email,
    )

    await audit.log(
        "public_request_created",
        "form_submission",
        str(submission.id),
        request=request,
        department=department.name if department else None,
        approver=approver.full_name if approver else None,
    )

    # Under pressure the register keeps recording and the mail stops. One submission sends
    # an acknowledgement plus one alert per department admin, so the email is the amplified
    # half and the half that cannot be recalled -- and a request is not lost by going
    # unannounced, because it is on the Requests dashboard either way. The audit row above
    # is written whatever happens.
    if pressure == "quiet":
        log.warning(
            "portal under pressure: no acknowledgement and no approver alert for %s",
            submission.id,
        )
        await audit.log(
            "public_notifications_suppressed",
            "form_submission",
            str(submission.id),
            request=request,
            reason="hourly ceiling",
        )
    else:
        if visitor_email and prefs.notify_visitor_on_request:
            await email.send_acknowledgement(
                visitor_email,
                first_value(template.fields, cleaned, "text") or "",
                template.name,
                visits.reference(submission),
                when=visits.display_date(submission.scheduled_at),
            )
        # The approvers' nudge. Both create routes call this, so the staff form and the
        # portal cannot drift on who hears about a new request.
        await notify.announce_new_request(submission)
        await notify.announce_unlisted_host(submission)

    return _submitted(submission, department, approver)


def _submitted(
    submission: FormSubmission, department: Department | None, approver: User | None
) -> PublicSubmissionOut:
    """The one shape a successful submit answers with, whether it created a record or
    recognised a resubmission of one. Shared so the two cannot be told apart -- a
    different message on the duplicate path would tell a caller that the address they
    typed had submitted before."""
    return PublicSubmissionOut(
        id=str(submission.id),
        # Last 8 of the ObjectId: short enough to read down a phone line, the same
        # string the badge prints, and what the visitor types to check themselves in.
        reference=visits.reference(submission),
        message=(
            f"Your request has gone to {department.name if department else 'reception'}"
            f"{f' for {approver.full_name}' if approver else ''}."
            " You will get your visitor badge by email once it is approved."
        ),
    )


# --- today at the door: the list, and a visitor stamping themselves in or out ---
#
# The desk keeps its badge-scanning flow untouched. This is the other path: a visitor
# who already has their reference can start and close their own visit without
# queueing. The code is the only thing standing in for identity, so all three write
# routes are rate limited and every one of them lands in the audit log.


def _public_visit(s: FormSubmission) -> PublicVisitOut:
    now = utcnow()
    due = as_utc(s.due_at)
    remaining = round((due - now).total_seconds() / 60) if due and not s.checked_out_at else None
    return PublicVisitOut(
        reference=visits.reference(s),
        visitor_name=first_value(s.template_snapshot, s.data, "text") or "Visitor",
        # `company` is a convention of the built-in template, like `host` was. Absent
        # on other forms and simply omitted then.
        company=(str(s.data["company"]) if s.data.get("company") else None),
        department_name=s.department_name,
        host=visits.host_of(s),
        scheduled_at=s.scheduled_at,
        status=s.status,
        visit_state=visit_state(s, now),
        badge_ready=bool(s.badge_blob_path),
        checked_in_at=s.checked_in_at,
        checked_out_at=s.checked_out_at,
        due_at=s.due_at,
        minutes_remaining=remaining,
    )


@router.get("/today", response_model=list[PublicVisitOut])
async def public_today():
    """Everyone expected at the door today. The same set the desk sees.

    Unauthenticated, and readable by anyone who loads the portal -- which is a
    deliberate product decision, not an oversight: this is the lobby board. It is
    also why the payload carries no email, no phone, no photo and no form answers.
    Not rate limited: the query is bounded and served by the
    (scheduled_at, status) index.
    """
    rows = (
        await FormSubmission.find(visits.today_conditions())
        .sort("+scheduled_at")
        .limit(100)
        .to_list()
    )
    return [_public_visit(s) for s in rows]


async def _by_code(payload: VerifyIn) -> FormSubmission:
    submission = await visits.find_by_reference(payload.code)
    if submission is None:
        # Opaque token, not PII -- safe to log, and the only server-side trail a
        # "my valid code says invalid" report leaves to check against the database.
        log.info("public code lookup failed: %s", payload.code)
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "We cannot find a request for that code. Check the code and try again.",
        )
    return submission


def _must_be_today(submission: FormSubmission) -> None:
    """Refuse to stamp a visit that is not today's.

    The lookup resolves a code on any date so a visitor can watch their request being
    approved. Arriving is different: checking in a week early would put somebody on the
    on-site register for a visit nobody is expecting, and the overdue sweep would chase
    them for it. The read is open, the writes are not.

    Says which day it is for, unlike the old shared 404. That answer is not a leak once
    the code has resolved -- whoever holds it can already read the whole visit -- and
    "not today" is the only thing a visitor standing at the door needs to hear.
    """
    start, end = visits.today_window()
    when = as_utc(submission.scheduled_at)
    if when is None or not (start <= when < end):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This visit is not scheduled for today. Please see reception."
            if when is None
            # The visitor's own calendar, not UTC: scheduled_at is stored as UTC and on a
            # site east of it the instant belongs to the day before for half the evening.
            else f"This visit is scheduled for "
            f"{when.astimezone(site_zone()).date().isoformat()}, not today. "
            "Please see reception.",
        )


@router.post("/visit", response_model=PublicVisitOut)
@limiter.limit(settings.public_code_rate)
async def public_visit(payload: VerifyIn, request: Request):
    """Where has my request got to? The read behind the code box on the portal.

    Answers on any date, which is the point: a visitor who has just submitted wants to
    watch `pending` become `approved`, and that happens days before they arrive. Only the
    check-in and check-out routes below still insist on today.
    """
    return _public_visit(await _by_code(payload))


@router.post("/visit/badge")
@limiter.limit(settings.public_code_rate)
async def public_badge(payload: VerifyIn, request: Request):
    """The visitor's own badge PNG, for anyone who lost the email.

    Streams the bytes rather than returning a signed URL like the staff route does:
    storage.signed_url falls back to /files/local in dev, and that route is behind a
    session a visitor does not have. Streaming works on both storage backends.

    Same code and same rate limit as the check-in routes, so this widens the auth-less
    surface by nothing: whoever can read the visit can already see everything the badge
    prints. Not restricted to today either -- the badge only exists once the visit is
    approved, and it was emailed to this visitor on the day it was issued.
    """
    submission = await _by_code(payload)
    if not submission.badge_blob_path:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "Your badge is not ready yet -- this visit is still waiting for approval.",
        )
    try:
        data = await asyncio.to_thread(storage.download, submission.badge_blob_path)
    except FileNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "That badge is no longer available")

    await audit.log(
        "badge_downloaded",
        "form_submission",
        str(submission.id),
        request=request,
        self_service=True,
    )
    name = f"visitor-badge-{visits.reference(submission)}.png"
    return Response(
        data,
        media_type="image/png",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.post("/visit/check-in", response_model=PublicVisitOut)
@limiter.limit(settings.public_code_rate)
async def public_check_in(payload: VerifyIn, request: Request):
    submission = await _by_code(payload)
    _must_be_today(submission)
    # Stamped with the visitor's own email, because that is literally who did it --
    # the record should not read as though somebody on the desk was involved.
    await visits.check_in(
        submission,
        by_email=first_value(submission.template_snapshot, submission.data, "email"),
    )
    await audit.log(
        "visit_checked_in",
        "form_submission",
        str(submission.id),
        request=request,
        allowed_minutes=submission.allowed_minutes,
        self_service=True,
    )
    await notify.announce_checkin(submission)
    return _public_visit(submission)


@router.post("/visit/check-out", response_model=PublicVisitOut)
@limiter.limit(settings.public_code_rate)
async def public_check_out(payload: VerifyIn, request: Request):
    submission = await _by_code(payload)
    _must_be_today(submission)
    await visits.check_out(
        submission,
        by_email=first_value(submission.template_snapshot, submission.data, "email"),
    )
    await audit.log(
        "visit_checked_out",
        "form_submission",
        str(submission.id),
        request=request,
        overdue=visits.was_overdue(submission),
        self_service=True,
    )
    return _public_visit(submission)
