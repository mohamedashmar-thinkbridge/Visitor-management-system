import asyncio
import logging
from datetime import date, timedelta
from urllib.parse import unquote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from app.auth import current_user, require_approver, require_super_admin
from app.config import settings
from app.models import (
    FormSubmission,
    FormTemplate,
    SubmissionStatus,
    User,
    as_utc,
    site,
    utcnow,
    visit_state,
)
from app.schemas import (
    ExtendIn,
    Page,
    PurgeRangeIn,
    PurgeRangeOut,
    ReviewIn,
    SubmissionIn,
    SubmissionListItem,
    SubmissionOut,
    VerifyIn,
    VisitOut,
)
from app.services import (
    audit,
    badge,
    email,
    notify,
    purge,
    reporting,
    routing,
    storage,
    visits,
)
from app.services.visits import host_of
from app.validation import ValidationFailed, first_value, validate_submission

router = APIRouter(prefix="/submissions", tags=["submissions"])
log = logging.getLogger(__name__)


def _out(s: FormSubmission) -> SubmissionOut:
    return SubmissionOut(
        id=str(s.id),
        template_id=s.template_id,
        template_name=s.template_name,
        template_snapshot=sorted(s.template_snapshot, key=lambda f: f.order),
        data=s.data,
        files=s.files,
        status=s.status,
        submitted_by_email=s.submitted_by_email,
        department_id=s.department_id,
        department_name=s.department_name,
        requested_approver_id=s.requested_approver_id,
        requested_approver_name=s.requested_approver_name,
        scheduled_at=s.scheduled_at,
        source=s.source,
        reviewed_by_email=s.reviewed_by_email,
        reviewed_at=s.reviewed_at,
        review_note=s.review_note,
        badge_blob_path=s.badge_blob_path,
        created_at=s.created_at,
        allowed_minutes=s.allowed_minutes,
        checked_in_at=s.checked_in_at,
        checked_in_by_email=s.checked_in_by_email,
        checked_out_at=s.checked_out_at,
        checked_out_by_email=s.checked_out_by_email,
        due_at=s.due_at,
    )


def _visit(s: FormSubmission) -> VisitOut:
    now = utcnow()
    fields = s.template_snapshot
    due = as_utc(s.due_at)
    remaining = None
    if due and not s.checked_out_at:
        remaining = round((due - now).total_seconds() / 60)
    return VisitOut(
        id=str(s.id),
        template_name=s.template_name,
        status=s.status,
        visitor_name=first_value(fields, s.data, "text") or "Visitor",
        contact=first_value(fields, s.data, "email", "phone"),
        photo_path=first_value(fields, s.data, "image"),
        # Reception needs to know who to call. On the built-in form that is the
        # department admin the visitor picked; a template carrying its own `host`
        # answer wins, and a form with neither simply omits it.
        host=host_of(s),
        department_name=s.department_name,
        scheduled_at=s.scheduled_at,
        allowed_minutes=s.allowed_minutes,
        checked_in_at=s.checked_in_at,
        checked_out_at=s.checked_out_at,
        due_at=s.due_at,
        visit_state=visit_state(s, now),
        minutes_remaining=remaining,
    )


def _summary(s: FormSubmission) -> dict:
    """Two display columns for the table, derived from the snapshot rather than
    from hardcoded field names -- works for any template."""
    return {
        "primary": first_value(s.template_snapshot, s.data, "text") or "-",
        "secondary": first_value(s.template_snapshot, s.data, "email", "phone") or "",
    }


@router.post("", response_model=SubmissionOut, status_code=status.HTTP_201_CREATED)
async def create_submission(
    payload: SubmissionIn, request: Request, user: User = Depends(current_user)
):
    try:
        template = await FormTemplate.get(payload.template_id)
    except Exception:  # noqa: BLE001 -- malformed ObjectId from the request body
        template = None
    if template is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Form not found")
    if template.status != "published":
        raise HTTPException(status.HTTP_409_CONFLICT, "This form is not accepting submissions")

    # Same pair check the public portal runs. A receptionist may leave both blank
    # for a walk-in nobody has named yet; the request then sits unrouted, visible
    # to super admins only, which is the honest state of "we do not know who this
    # is for".
    department, approver = await routing.resolve_routing(
        payload.department_id, payload.requested_approver_id
    )

    cleaned, errors = validate_submission(template.fields, payload.data)
    if errors:
        raise ValidationFailed(errors)

    submission = await routing.create_submission(
        template,
        cleaned,
        payload.files,
        department=department,
        approver=approver,
        submitted_by=str(user.id),
        submitted_by_email=user.email,
        source="staff",
    )

    await audit.log(
        "submission_created",
        "form_submission",
        str(submission.id),
        actor=user,
        request=request,
        template=template.slug,
        department=department.name if department else None,
    )

    prefs = await notify.current()
    if (visitor_email := first_value(template.fields, cleaned, "email")) and (
        prefs.notify_visitor_on_request
    ):
        await email.send_acknowledgement(
            visitor_email,
            first_value(template.fields, cleaned, "text") or "",
            template.name,
            visits.reference(submission),
            when=visits.display_date(submission.scheduled_at),
        )
    await notify.announce_new_request(submission)
    await notify.announce_unlisted_host(submission)
    return _out(submission)


@router.get("", response_model=Page)
async def list_submissions(
    user: User = Depends(current_user),
    status_filter: SubmissionStatus | None = Query(default=None, alias="status"),
    template_id: str | None = None,
    department_id: str | None = None,
    mine: bool = Query(default=False, description="Only requests that named me as approver"),
    q: str | None = Query(default=None, max_length=120),
    date_from: date | None = None,
    date_to: date | None = None,
    date_field: reporting.DateField = Query(
        default="created_at",
        description="Which timestamp the date window applies to. The audit log filters "
        "on scheduled_at -- when the visitor was due -- rather than on when the "
        "request was typed.",
    ),
    source: str | None = Query(default=None, pattern="^(staff|public)$"),
    # Aliased rather than named for the query string it serves: an argument called
    # `visit_state` would shadow the imported function of the same name.
    visit_state_filter: str | None = Query(
        default=None,
        alias="visit_state",
        pattern=f"^({reporting.VISIT_STATE_FILTERS})$",
    ),
    # An allow-list, not a passthrough: `sort` reaches Mongo as a field name, so an
    # arbitrary string would let a caller probe and order by any field on the record.
    sort: str = Query(default="-created_at", pattern=r"^[-+]?(created_at|scheduled_at)$"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    # Super admin: everything. Department admin: their departments. Receptionist:
    # what they typed. One helper, shared with the audit report, so no route can
    # forget the rule and the two can never disagree about what a filter means.
    conditions = reporting.submission_conditions(
        user,
        status=status_filter,
        template_id=template_id,
        department_id=department_id,
        mine=mine,
        q=q,
        date_from=date_from,
        date_to=date_to,
        date_field=date_field,
        source=source,
        visit_state=visit_state_filter,
    )

    # Both queries at once. They are independent -- one counts the window, the other
    # reads one page of it -- and awaiting them in sequence made every page turn cost
    # two round trips end to end instead of one.
    #
    # ponytail: skip/limit, so the cost of page N grows with N -- Mongo walks the index
    # to the offset. Fine to a few thousand rows, which is what a date-filtered audit
    # window is. Switch to a range cursor (`created_at < last_seen`) if anyone ever
    # needs to page deep into an unfiltered collection.
    total, rows = await asyncio.gather(
        FormSubmission.find(conditions).count(),
        FormSubmission.find(conditions)
        .sort(sort)
        .skip((page - 1) * page_size)
        .limit(page_size)
        .to_list(),
    )
    now = utcnow()
    return Page(
        items=[
            SubmissionListItem(
                id=str(s.id),
                template_name=s.template_name,
                status=s.status,
                submitted_by_email=s.submitted_by_email,
                department_name=s.department_name,
                requested_approver_name=s.requested_approver_name,
                scheduled_at=s.scheduled_at,
                source=s.source,
                created_at=s.created_at,
                summary=_summary(s),
                # The audit log's "did they actually turn up" column. Derived, so it
                # costs nothing to send and the row cannot go stale against the desk.
                visit_state=visit_state(s, now),
                checked_in_at=s.checked_in_at,
                checked_out_at=s.checked_out_at,
            )
            for s in rows
        ],
        total=total,
        page=page,
        page_size=page_size,
    )


# --- reception desk: badge verification and the on-site visit lifecycle ---
#
# These routes deliberately skip the "receptionists see only their own
# submissions" rule of _load_for. Whoever is on the desk has to be able to scan a
# badge issued off the back of somebody else's submission, and holding the badge
# is the authorisation -- its signature is what makes that safe. The payload they
# get back is VisitOut, not the full record.


@router.get("/overdue", response_model=list[VisitOut])
async def overdue_visits(user: User = Depends(current_user)):
    """Visitors past their allowed time who have not been checked out. Reception
    polls this; it is the notification everyone on the desk sees.

    Scoped like the submissions list, except that a receptionist sees every
    department's overstays -- they are the ones who have to go and find the person.
    A department admin sees only their own, so an HR alert does not nag ISMS.

    ponytail: polled, not pushed. A websocket or web-push subscription is a lot
    of moving parts for a list that changes every few minutes.
    """
    # A read that writes, deliberately. This is the one endpoint every signed-in
    # client already hits once a minute, which makes it the cheapest place to hang
    # the closing-time sweep -- and an overstay list that still shows yesterday's
    # visitors as on site is the exact thing the sweep exists to prevent, so running
    # it here means the answer is never stale in the direction that matters. See
    # visits.close_out_the_day for what it costs and when to give it a scheduler.
    if closed := await visits.close_out_the_day():
        await audit.log(
            "visits_closed_at_end_of_day", "form_submission", None, actor=user, count=closed
        )

    conditions: dict = {
        "status": "approved",
        "checked_out_at": None,
        "due_at": {"$ne": None, "$lt": utcnow()},
    }
    if user.role == "admin":
        conditions["department_id"] = {"$in": user.departments}

    rows = await FormSubmission.find(conditions).sort("due_at").limit(50).to_list()
    return [_visit(s) for s in rows]


@router.get("/today", response_model=list[VisitOut])
async def todays_visits(user: User = Depends(current_user)):
    """Everyone expected at the door today: requested, approved, on site or gone.

    The desk's running list, and the same set the visitor portal shows -- so a
    receptionist and a visitor looking at their phone see one version of the day.
    Scoped exactly like /overdue: a receptionist staffs one door for the whole
    building and sees every department, an admin sees only theirs.
    """
    conditions = visits.today_conditions()
    if user.role == "admin":
        conditions["department_id"] = {"$in": user.departments}

    rows = await FormSubmission.find(conditions).sort("+scheduled_at").limit(200).to_list()
    return [_visit(s) for s in rows]


async def _load_any(submission_id: str) -> FormSubmission:
    """The submission, or 404 -- including when the id is not an ObjectId at all.

    Beanie raises InvalidId on a malformed id, which surfaced as a 500 and as a weak
    oracle for id format: a 500 for "not an ObjectId" against a 404 for "an ObjectId
    that does not exist".
    """
    try:
        submission = await FormSubmission.get(submission_id)
    except Exception:  # noqa: BLE001 -- malformed ObjectId in the path
        submission = None
    if submission is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Submission not found")
    return submission


async def _load_for_desk(user: User, submission_id: str) -> FormSubmission:
    """The submission, for somebody acting on a visit at the door.

    Wider than _load_for on purpose: whoever is on the desk stamps in whoever turns up,
    including visitors from submissions they did not type. That is the job.

    Narrower than nothing at all, which is what these routes used to do. The comment
    above /overdue justifies skipping the department rule by saying the badge is the
    authorisation -- true of POST /verify, which checks an HMAC, and not true of these,
    which take a bare id from the path. A department admin could check out any visitor
    in the building, which contradicts the isolation _load_for enforces everywhere else.
    """
    submission = await _load_any(submission_id)
    if user.role == "admin" and submission.department_id not in user.departments:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Submission not found")
    return submission


async def _load_by_badge(code: str) -> FormSubmission:
    # Accept either the bare signed code or the whole URL the phone camera app
    # resolved, so pasting whatever the scanner produced just works.
    raw = code
    if "code=" in code:
        code = code.rsplit("code=", 1)[1].split("&")[0]
    submission_id = badge.verify(unquote(code))
    if submission_id is None:
        # Not a QR badge code -- but it might be the short reference a visitor was
        # emailed and reads off the confirmation, which looks nothing like it and
        # which reception has no separate box for. Try that before giving up, so
        # typing either code at this desk works rather than failing with an
        # identical "not valid" error regardless of which one was actually typed.
        submission = await visits.find_by_reference(code)
        if submission is None:
            log.info("badge verification failed: %s", raw)
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "This badge code is not valid")
        return submission
    try:
        submission = await FormSubmission.get(submission_id)
    except Exception:  # noqa: BLE001 -- malformed ObjectId despite a good signature
        submission = None
    if submission is None:
        log.info("badge verification failed: %s", raw)
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No visit found for this badge")
    return submission


@router.post("/verify", response_model=VisitOut)
async def verify_badge(payload: VerifyIn, request: Request, user: User = Depends(current_user)):
    submission = await _load_by_badge(payload.code)
    await audit.log(
        "badge_verified", "form_submission", str(submission.id), actor=user, request=request
    )
    return _visit(submission)


@router.post("/{submission_id}/check-in", response_model=VisitOut)
async def check_in(submission_id: str, request: Request, user: User = Depends(current_user)):
    submission = await _load_for_desk(user, submission_id)

    # The rules live in services/visits.py because the visitor portal drives the same
    # transition from a typed code, and the two must not drift.
    await visits.check_in(submission, by_email=user.email)
    await audit.log(
        "visit_checked_in",
        "form_submission",
        str(submission.id),
        actor=user,
        request=request,
        allowed_minutes=submission.allowed_minutes or site().default_visit_minutes,
    )
    await notify.announce_checkin(submission)
    return _visit(submission)


@router.post("/{submission_id}/check-out", response_model=VisitOut)
async def check_out(submission_id: str, request: Request, user: User = Depends(current_user)):
    submission = await _load_for_desk(user, submission_id)

    await visits.check_out(submission, by_email=user.email)
    await audit.log(
        "visit_checked_out",
        "form_submission",
        str(submission.id),
        actor=user,
        request=request,
        overdue=visits.was_overdue(submission),
    )
    return _visit(submission)


@router.post("/{submission_id}/extend", response_model=VisitOut)
async def extend_visit(
    submission_id: str, payload: ExtendIn, request: Request, user: User = Depends(current_user)
):
    """The other answer to an overdue alert: the visitor is still here legitimately.

    Extends from now rather than from the old due_at, so a visit that ran over by
    an hour does not get an extension that has already expired.
    """
    submission = await _load_for_desk(user, submission_id)
    if not submission.checked_in_at or submission.checked_out_at:
        raise HTTPException(status.HTTP_409_CONFLICT, "This visit is not on site")

    submission.due_at = utcnow() + timedelta(minutes=_within_the_ceiling(payload.minutes))
    await submission.save()

    await audit.log(
        "visit_extended",
        "form_submission",
        str(submission.id),
        actor=user,
        request=request,
        minutes=payload.minutes,
        note=payload.note,
    )
    return _visit(submission)


def _within_the_ceiling(minutes: int | None) -> int:
    """Minutes on site, defaulted and then bounded by what a super admin allows.

    The bound was configured and never read: MAX_VISIT_MINUTES existed in config.py and
    nothing consulted it, so any approver could grant a visitor 24 hours -- the static
    ceiling in ExtendIn and ReviewIn. Both the approval and the extension come through
    here, because "one extension at a time, forever" is the same hole with more steps.

    Clamped rather than refused: an approver picking a longer slot than the site allows
    has made a reasonable request of an unreasonable policy, and failing their approval
    over it would leave the visitor at the door. The badge and the audit log both carry
    what was actually granted.
    """
    limits = site()
    return min(minutes or limits.default_visit_minutes, limits.max_visit_minutes)


async def _load_for(user: User, submission_id: str) -> FormSubmission:
    """The one submission, or 404 if this user has no business seeing it.

    404 not 403 throughout: an ISMS admin poking at HR submission ids should not
    learn which of them exist.
    """
    submission = await _load_any(submission_id)

    if user.role == "super_admin":
        return submission
    if user.role == "admin":
        if submission.department_id not in user.departments:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Submission not found")
        return submission
    if submission.submitted_by != str(user.id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Submission not found")
    return submission


@router.get("/{submission_id}", response_model=SubmissionOut)
async def get_submission(submission_id: str, user: User = Depends(current_user)):
    return _out(await _load_for(user, submission_id))


@router.post("/{submission_id}/approve", response_model=SubmissionOut)
async def approve(
    submission_id: str,
    payload: ReviewIn,
    request: Request,
    actor: User = Depends(require_approver),
):
    # _load_for is the department gate: an ISMS admin gets 404 on an HR request.
    # Within a department, *any* admin may act -- the visitor's chosen approver is
    # a routing hint, not a lock, so a request does not stall because one person is
    # on leave. Who actually decided is in the audit log and on the record.
    submission = await _load_for(actor, submission_id)
    if submission.status != "pending":
        raise HTTPException(status.HTTP_409_CONFLICT, f"Already {submission.status}")

    submission.status = "approved"
    submission.reviewed_by = str(actor.id)
    submission.reviewed_by_email = actor.email
    submission.reviewed_at = utcnow()
    submission.review_note = payload.note
    # Set before rendering: the badge prints its own validity window.
    submission.allowed_minutes = _within_the_ceiling(payload.allowed_minutes)
    # Off the event loop: this is Pillow encoding a PNG and then a blob upload over the
    # network, and on the loop it stalls every other request for its duration -- an
    # approving admin blocking the visitor checking in at the door.
    #
    # The bytes come back so the email's PDF can be built from them instead of drawing
    # the badge a second time. See badge.render_pdf.
    submission.badge_blob_path, badge_png = await asyncio.to_thread(
        badge.render_and_store, submission
    )
    await submission.save()

    await audit.log(
        "submission_approved",
        "form_submission",
        str(submission.id),
        actor=actor,
        request=request,
        allowed_minutes=submission.allowed_minutes,
    )

    prefs = await notify.current()
    if (
        visitor_email := first_value(submission.template_snapshot, submission.data, "email")
    ) and prefs.notify_visitor_on_decision:
        await email.send_badge(
            visitor_email,
            first_value(submission.template_snapshot, submission.data, "text") or "",
            # The same pixels the desk's copy was stored from, wrapped in a PDF -- the
            # attachment and the blob cannot disagree because they are one render.
            await asyncio.to_thread(badge.render_pdf, badge_png),
            visits.reference(submission),
            actor.full_name,
            payload.note,
            when=visits.display_date(submission.scheduled_at),
        )
    return _out(submission)


@router.post("/{submission_id}/reject", response_model=SubmissionOut)
async def reject(
    submission_id: str,
    payload: ReviewIn,
    request: Request,
    actor: User = Depends(require_approver),
):
    submission = await _load_for(actor, submission_id)
    if submission.status != "pending":
        raise HTTPException(status.HTTP_409_CONFLICT, f"Already {submission.status}")

    submission.status = "rejected"
    submission.reviewed_by = str(actor.id)
    submission.reviewed_by_email = actor.email
    submission.reviewed_at = utcnow()
    submission.review_note = payload.note
    await submission.save()

    await audit.log(
        "submission_rejected",
        "form_submission",
        str(submission.id),
        actor=actor,
        request=request,
        note=payload.note,
    )

    prefs = await notify.current()
    if (
        visitor_email := first_value(submission.template_snapshot, submission.data, "email")
    ) and prefs.notify_visitor_on_decision:
        await email.send_rejection(
            visitor_email,
            first_value(submission.template_snapshot, submission.data, "text") or "",
            submission.template_name,
            payload.note,
            when=visits.display_date(submission.scheduled_at),
        )
    return _out(submission)


@router.post("/purge", response_model=PurgeRangeOut)
async def purge_submissions(
    payload: PurgeRangeIn,
    request: Request,
    actor: User = Depends(require_super_admin),
):
    """Delete every visit record created in a date window, and the blobs it points at.

    The one route in the platform that destroys a visit record rather than a photograph
    of one. It exists because a deployment gets tested before it goes live, and the test
    requests are indistinguishable from real ones to every other screen -- there is no
    "this was a rehearsal" flag to filter on, and there should not be one.

    Super admin only, and not because the data is sensitive: a department admin already
    reads these rows. Because deleting them is irreversible and platform-wide, which is
    the same standing every other setting on that screen needs.
    """
    if not payload.confirm:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Confirm the deletion first")
    if payload.date_to < payload.date_from:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "`to` must not be before `from`")

    deleted, blobs = await purge.purge_range(payload.date_from, payload.date_to)

    # Audited with the window and the counts, and audited whatever the counts are: the
    # question after a register comes up short is "who deleted what, and when", and a
    # purge that found nothing is still the answer to half of it.
    await audit.log(
        "submissions_purged",
        "form_submission",
        actor=actor,
        request=request,
        date_from=str(payload.date_from),
        date_to=str(payload.date_to),
        deleted=deleted,
        blobs_deleted=blobs,
    )
    return PurgeRangeOut(deleted=deleted, blobs_deleted=blobs)


@router.get("/{submission_id}/badge")
async def badge_url(submission_id: str, user: User = Depends(current_user)):
    submission = await _load_for(user, submission_id)
    if not submission.badge_blob_path:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No badge for this submission")
    return {
        "url": storage.signed_url(submission.badge_blob_path),
        "expires_minutes": settings.sas_ttl_minutes,
    }
