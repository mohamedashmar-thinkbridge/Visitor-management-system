"""The visitor portal's API. Every route here is reachable without a session.

That is the whole point -- a visitor has no account -- and it is also why this is
its own module rather than a few `Depends`-free routes scattered through the
others: the auth-less surface should be short enough to read in one sitting and
audit in one glance.

Four things keep it safe:
  * writes are rate limited per IP (slowapi, the same limiter as /auth/login);
  * every response shape is narrow -- no staff emails, no form answers, no photos;
  * the department/approver pair is validated server side, so a hand-rolled body
    cannot route a request to people who are not allowed to see it;
  * a visitor's reference code is a 40-bit HMAC of the submission id, so it cannot be
    computed from a neighbouring code or guessed at 20 attempts an hour per IP.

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

from fastapi import APIRouter, File, HTTPException, Request, Response, UploadFile, status

from app.config import settings
from app.models import (
    Department,
    FormSubmission,
    FormTemplate,
    as_utc,
    site_zone,
    utcnow,
    visit_state,
)
from app.ratelimit import limiter
from app.routers.files import save_upload
from app.schemas import (
    ApproverOut,
    DepartmentOut,
    FileUploadOut,
    FormTemplateOut,
    PhotoLimitOut,
    PublicSubmissionIn,
    PublicSubmissionOut,
    PublicVisitOut,
    VerifyIn,
)
from app.services import audit, email, notify, photos, routing, storage, visits
from app.validation import ValidationFailed, first_value, validate_submission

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

    department, approver = await routing.resolve_routing(
        payload.department_id, payload.requested_approver_id
    )

    # The same validator the staff route uses. Client-side Zod is UX; this decides.
    cleaned, errors = validate_submission(template.fields, payload.data)
    if errors:
        raise ValidationFailed(errors)

    visitor_email = first_value(template.fields, cleaned, "email")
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
    )

    await audit.log(
        "public_request_created",
        "form_submission",
        str(submission.id),
        request=request,
        department=department.name if department else None,
        approver=approver.full_name if approver else None,
    )

    prefs = await notify.current()
    if visitor_email and prefs.notify_visitor_on_request:
        await email.send_acknowledgement(
            visitor_email,
            first_value(template.fields, cleaned, "text") or "",
            template.name,
            visits.reference(submission),
        )
    # The approvers' nudge. Both create routes call this, so the staff form and the
    # portal cannot drift on who hears about a new request.
    await notify.announce_new_request(submission)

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
