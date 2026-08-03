from datetime import date, datetime, time

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from app.auth import current_user, require_admin
from app.config import settings
from app.models import FormSubmission, FormTemplate, SubmissionStatus, User, utcnow
from app.schemas import Page, ReviewIn, SubmissionIn, SubmissionListItem, SubmissionOut
from app.services import audit, badge, email, storage
from app.validation import ValidationFailed, first_value, validate_submission

router = APIRouter(prefix="/submissions", tags=["submissions"])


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
        reviewed_by_email=s.reviewed_by_email,
        reviewed_at=s.reviewed_at,
        review_note=s.review_note,
        badge_blob_path=s.badge_blob_path,
        created_at=s.created_at,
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
    template = await FormTemplate.get(payload.template_id)
    if template is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Form not found")
    if template.status != "published":
        raise HTTPException(status.HTTP_409_CONFLICT, "This form is not accepting submissions")

    cleaned, errors = validate_submission(template.fields, payload.data)
    if errors:
        raise ValidationFailed(errors)

    submission = await FormSubmission(
        template_id=str(template.id),
        template_name=template.name,
        # The whole point: freeze the field definitions with the answers.
        template_snapshot=template.fields,
        data=cleaned,
        files=payload.files,
        submitted_by=str(user.id),
        submitted_by_email=user.email,
    ).insert()

    await audit.log(
        "submission_created",
        "form_submission",
        str(submission.id),
        actor=user,
        request=request,
        template=template.slug,
    )

    if visitor_email := first_value(template.fields, cleaned, "email"):
        await email.send_acknowledgement(
            visitor_email,
            first_value(template.fields, cleaned, "text") or "",
            template.name,
        )
    return _out(submission)


@router.get("", response_model=Page)
async def list_submissions(
    user: User = Depends(current_user),
    status_filter: SubmissionStatus | None = Query(default=None, alias="status"),
    template_id: str | None = None,
    q: str | None = Query(default=None, max_length=120),
    date_from: date | None = None,
    date_to: date | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    conditions: dict = {}
    if user.role != "admin":
        conditions["submitted_by"] = str(user.id)  # receptionists see only their own
    if status_filter:
        conditions["status"] = status_filter
    if template_id:
        conditions["template_id"] = template_id
    if date_from or date_to:
        window = {}
        if date_from:
            window["$gte"] = datetime.combine(date_from, time.min)
        if date_to:
            window["$lte"] = datetime.combine(date_to, time.max)
        conditions["created_at"] = window
    if q:
        # Anchored, escaped prefix match on the two indexed answer fields.
        # ponytail: covers "look up a visitor by name or email". Swap for an
        # Atlas Search index when free-text across all answers is needed.
        import re as _re

        pattern = {"$regex": f"^{_re.escape(q)}", "$options": "i"}
        conditions["$or"] = [
            {"data.visitor_name": pattern},
            {"data.email": pattern},
            {"submitted_by_email": pattern},
        ]

    total = await FormSubmission.find(conditions).count()
    rows = (
        await FormSubmission.find(conditions)
        .sort("-created_at")
        .skip((page - 1) * page_size)
        .limit(page_size)
        .to_list()
    )
    return Page(
        items=[
            SubmissionListItem(
                id=str(s.id),
                template_name=s.template_name,
                status=s.status,
                submitted_by_email=s.submitted_by_email,
                created_at=s.created_at,
                summary=_summary(s),
            )
            for s in rows
        ],
        total=total,
        page=page,
        page_size=page_size,
    )


async def _load_for(user: User, submission_id: str) -> FormSubmission:
    submission = await FormSubmission.get(submission_id)
    if submission is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Submission not found")
    if user.role != "admin" and submission.submitted_by != str(user.id):
        # 404 not 403: do not confirm that someone else's submission exists.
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
    actor: User = Depends(require_admin),
):
    submission = await _load_for(actor, submission_id)
    if submission.status != "pending":
        raise HTTPException(status.HTTP_409_CONFLICT, f"Already {submission.status}")

    submission.status = "approved"
    submission.reviewed_by = str(actor.id)
    submission.reviewed_by_email = actor.email
    submission.reviewed_at = utcnow()
    submission.review_note = payload.note
    submission.badge_blob_path = badge.render_and_store(submission)
    await submission.save()

    await audit.log(
        "submission_approved", "form_submission", str(submission.id), actor=actor, request=request
    )

    if visitor_email := first_value(submission.template_snapshot, submission.data, "email"):
        await email.send_badge(
            visitor_email,
            first_value(submission.template_snapshot, submission.data, "text") or "",
            storage.signed_url(submission.badge_blob_path, minutes=60 * 24),
            expires_minutes=60 * 24,
        )
    return _out(submission)


@router.post("/{submission_id}/reject", response_model=SubmissionOut)
async def reject(
    submission_id: str,
    payload: ReviewIn,
    request: Request,
    actor: User = Depends(require_admin),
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

    if visitor_email := first_value(submission.template_snapshot, submission.data, "email"):
        await email.send_rejection(
            visitor_email,
            first_value(submission.template_snapshot, submission.data, "text") or "",
            submission.template_name,
            payload.note,
        )
    return _out(submission)


@router.get("/{submission_id}/badge")
async def badge_url(submission_id: str, user: User = Depends(current_user)):
    submission = await _load_for(user, submission_id)
    if not submission.badge_blob_path:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No badge for this submission")
    return {
        "url": storage.signed_url(submission.badge_blob_path),
        "expires_minutes": settings.sas_ttl_minutes,
    }
