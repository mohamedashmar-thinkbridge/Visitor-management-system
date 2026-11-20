"""The audit dashboard's numbers, and the same window as an Excel workbook.

Approvers only, via `require_approver`. A receptionist is not excluded because the
figures are secret -- route by route, they are exactly the rows that person could
already page through on the Requests screen (visibility is uniform for every
signed-in role, see `department_filter`). They are excluded because this dashboard
is framed as an approver's audit tool, not a general reporting screen.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from io import BytesIO

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from openpyxl import Workbook

from app.auth import require_approver
from app.models import FormSubmission, SubmissionStatus, User
from app.schemas import VisitorReport
from app.services import audit, reporting

router = APIRouter(prefix="/reports", tags=["reports"])


@dataclass
class _Window:
    conditions: dict
    date_from: date
    date_to: date
    date_field: reporting.DateField


async def _window(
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
) -> _Window:
    """The filters both routes below take. One dependency, so the export cannot hold a
    different set of visits from the tiles the admin was looking at when they clicked.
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
    return _Window(conditions, date_from, date_to, date_field)


@router.get("/visitors", response_model=VisitorReport)
async def visitor_report(window: _Window = Depends(_window)) -> VisitorReport:
    """Totals, trend and breakdowns for one date window.

    Every filter here is also a filter on `GET /submissions`, and both build their
    Mongo conditions with the same function -- so the count in a stat tile and the
    number of rows you can page through underneath it cannot disagree.
    """
    return await reporting.visitor_report(
        window.conditions,
        date_from=window.date_from,
        date_to=window.date_to,
        date_field=window.date_field,
    )


XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

EXPORT_COLUMNS = (
    "Visit Date", "Visit Time", "Visitor Name", "Visitor Email", "Company",
    "Purpose of Visit", "Department", "Host", "Status", "Approved / Rejected By",
    "Decided At", "Checked In", "Checked Out", "Gadgets", "Storage Devices", "Reference",
)

# Only what a column above reads. Phone, photos and the template snapshot stay in the
# database: an export is a file that gets emailed around, so it carries no more
# personal data than the columns somebody asked for.
_EXPORT_PROJECTION = {
    "scheduled_at": 1, "created_at": 1, "status": 1, "department_name": 1,
    "requested_approver_name": 1, "reviewed_by_email": 1, "reviewed_at": 1,
    "checked_in_at": 1, "checked_out_at": 1, "reference": 1,
    **{f"data.{key}": 1 for key in (
        "visitor_name", "email", "company", "purpose", "purpose_other",
        "gadgets", "storage_devices",
    )},
}


def _naive_local(value: datetime | None) -> datetime | None:
    # openpyxl refuses aware datetimes, and the wall clock at the door is what a
    # reader of the sheet means by "10:30" anyway.
    local = reporting._local(value)
    return local.replace(tzinfo=None) if local else None


def _items(rows, *keys: str) -> str:
    """A declared-items group as one cell: "Laptop Dell XPS 13 (SN 123); Tablet ..."."""
    if not isinstance(rows, list):
        return ""
    parts = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        label = " ".join(str(row[k]) for k in keys if row.get(k))
        serial = row.get("serial_number")
        parts.append(f"{label} (SN {serial})" if serial else label)
    return "; ".join(p for p in parts if p)


def _export_row(doc: dict) -> list:
    data = doc.get("data") or {}
    # Walk-ins on a dateless form have no scheduled_at; the request date stands in.
    visit = _naive_local(doc.get("scheduled_at") or doc.get("created_at"))
    purpose = data.get("purpose") or ""
    if purpose == "Other" and data.get("purpose_other"):
        purpose = f"Other: {data['purpose_other']}"
    decided = doc.get("status") in ("approved", "rejected")
    return [
        visit.date() if visit else None,
        visit.time() if visit else None,
        data.get("visitor_name"),
        data.get("email"),
        data.get("company"),
        purpose,
        doc.get("department_name"),
        doc.get("requested_approver_name"),
        (doc.get("status") or "").title(),
        doc.get("reviewed_by_email") if decided else None,
        _naive_local(doc.get("reviewed_at")) if decided else None,
        _naive_local(doc.get("checked_in_at")),
        _naive_local(doc.get("checked_out_at")),
        _items(data.get("gadgets"), "gadget_type", "model_name"),
        _items(data.get("storage_devices"), "type_capacity"),
        doc.get("reference"),
    ]


def build_workbook(docs: list[dict]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Visitors"
    ws.append(EXPORT_COLUMNS)
    ws.freeze_panes = "A2"
    for doc in docs:
        ws.append(_export_row(doc))
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            if isinstance(cell.value, str):
                # Visitor answers are untrusted. openpyxl turns any string starting
                # with "=" into a live formula; pinning the type keeps it inert text.
                cell.data_type = "s"
            elif isinstance(cell.value, datetime):
                cell.number_format = "yyyy-mm-dd hh:mm"
            elif isinstance(cell.value, date):
                cell.number_format = "yyyy-mm-dd"
            elif cell.value is not None:
                cell.number_format = "hh:mm"
    # ponytail: fixed widths, not measured. Good enough for these columns.
    for letter, width in zip("ABCDEFGHIJKLMNOP", (12, 10, 24, 30, 20, 24, 16, 22, 11, 30,
                                                   17, 17, 17, 40, 30, 14)):
        ws.column_dimensions[letter].width = width
    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


@router.get("/visitors.xlsx")
async def export_visitors(
    request: Request,
    user: User = Depends(require_approver),
    window: _Window = Depends(_window),
) -> Response:
    """The filtered window as an .xlsx, one row per visit, oldest first."""
    sort_field = window.date_field
    docs = await (
        FormSubmission.get_pymongo_collection()
        .find(window.conditions, _EXPORT_PROJECTION)
        .sort([(sort_field, 1), ("created_at", 1)])
        .limit(reporting.MAX_REPORT_ROWS + 1)
        .to_list(length=reporting.MAX_REPORT_ROWS + 1)
    )
    if len(docs) > reporting.MAX_REPORT_ROWS:
        # Refuse rather than hand over a silently clipped file that looks complete.
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"More than {reporting.MAX_REPORT_ROWS} visits match. Narrow the range or filters.",
        )

    # Bulk personal data leaving the system is worth a line in the audit trail.
    await audit.log(
        "report.export", "submission", actor=user, request=request,
        date_from=window.date_from.isoformat(), date_to=window.date_to.isoformat(),
        rows=len(docs),
    )
    filename = f"visitors_{window.date_from.isoformat()}_to_{window.date_to.isoformat()}.xlsx"
    return Response(
        build_workbook(docs),
        media_type=XLSX,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )
