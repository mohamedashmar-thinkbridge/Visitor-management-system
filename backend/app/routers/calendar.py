from datetime import date, datetime, time, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.auth import current_user, department_filter
from app.models import FormSubmission, User, utcnow, visit_state
from app.schemas import CalendarEntry
from app.services.visits import host_of
from app.validation import first_value

router = APIRouter(prefix="/calendar", tags=["calendar"])

MAX_RANGE_DAYS = 31


@router.get("", response_model=list[CalendarEntry])
async def visit_calendar(
    user: User = Depends(current_user),
    date_from: date = Query(alias="from"),
    date_to: date = Query(alias="to"),
):
    """Approved visits scheduled in a date range, as blocks for the schedule view.

    Scoping mirrors the submissions list with one deliberate exception: a
    receptionist sees *every* department's visits. They staff one door for the
    whole building, so a calendar filtered to their own submissions would be
    useless to them -- and the payload is already narrow enough that this buys no
    access to anybody's form answers.
    """
    if date_to < date_from:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "`to` must not be before `from`")
    if (date_to - date_from) > timedelta(days=MAX_RANGE_DAYS):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, f"Range must be {MAX_RANGE_DAYS} days or fewer"
        )

    conditions: dict = {
        "status": "approved",
        "scheduled_at": {
            "$gte": datetime.combine(date_from, time.min),
            "$lte": datetime.combine(date_to, time.max),
        },
    }
    if user.role != "receptionist":
        conditions.update(department_filter(user))

    rows = await FormSubmission.find(conditions).sort("+scheduled_at").limit(500).to_list()

    now = utcnow()
    return [
        CalendarEntry(
            id=str(s.id),
            visitor_name=first_value(s.template_snapshot, s.data, "text") or "Visitor",
            department_name=s.department_name,
            requested_approver_name=s.requested_approver_name,
            host=host_of(s),
            scheduled_at=s.scheduled_at,
            allowed_minutes=s.allowed_minutes,
            visit_state=visit_state(s, now),
        )
        for s in rows
        if s.scheduled_at is not None
    ]
