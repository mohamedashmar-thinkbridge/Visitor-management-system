"""The audit dashboard's numbers.

Approvers only -- a super admin over every department, a department admin over theirs.
A receptionist is not excluded because the figures are secret; they are, route by
route, exactly the rows that person could already page through. They are excluded
because `department_filter` scopes a receptionist to their own typed submissions, so
the dashboard would show them a total of "requests I typed" under a heading that says
"visitors", which is worse than no dashboard.
"""

from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.auth import require_approver
from app.models import SubmissionStatus, User
from app.schemas import VisitorReport
from app.services import reporting

router = APIRouter(prefix="/reports", tags=["reports"])


@router.get("/visitors", response_model=VisitorReport)
async def visitor_report(
    user: User = Depends(require_approver),
    # date_from / date_to, not the calendar's from / to: the audit page sends one
    # filter object to this route and to GET /submissions, and the two have to accept
    # the same names or the tiles and the rows can be filtered differently by a typo.
    date_from: date = Query(),
    date_to: date = Query(),
    date_field: reporting.DateField = Query(default="created_at"),
    status_filter: SubmissionStatus | None = Query(default=None, alias="status"),
    template_id: str | None = None,
    department_id: str | None = None,
    source: str | None = Query(default=None, pattern="^(staff|public)$"),
    visit_state: str | None = Query(default=None, pattern=f"^({reporting.VISIT_STATE_FILTERS})$"),
    q: str | None = Query(default=None, max_length=120),
) -> VisitorReport:
    """Totals, trend and breakdowns for one date window.

    Every filter here is also a filter on `GET /submissions`, and both build their
    Mongo conditions with the same function -- so the count in a stat tile and the
    number of rows you can page through underneath it cannot disagree.
    """
    if date_to < date_from:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "`to` must not be before `from`")
    if (date_to - date_from) > timedelta(days=reporting.MAX_RANGE_DAYS):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"Range must be {reporting.MAX_RANGE_DAYS} days or fewer",
        )

    conditions = reporting.submission_conditions(
        user,
        status=status_filter,
        template_id=template_id,
        department_id=department_id,
        q=q,
        date_from=date_from,
        date_to=date_to,
        date_field=date_field,
        source=source,
        visit_state=visit_state,
    )
    return await reporting.visitor_report(
        conditions, date_from=date_from, date_to=date_to, date_field=date_field
    )
