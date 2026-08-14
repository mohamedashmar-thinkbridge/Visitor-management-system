"""Filters shared by the visitor log and the audit dashboard, and the report itself.

Two surfaces read the same window of submissions -- the paginated log table and the
totals above it -- and a filter the table honours but the totals ignore is a number
that contradicts the rows underneath it. So the Mongo conditions are built once,
here, and both callers pass the same arguments.

The report is deliberately one projected read rather than a dozen count() calls or a
$facet pipeline: eight fields per row is cheap even for a year of traffic, and every
figure on the dashboard -- statuses, visit states, the trend, the department split,
the average stay -- falls out of the same list in Python.
"""

import re
from collections import Counter
from datetime import date, datetime, time, timedelta
from typing import Literal

from app.auth import department_filter
from app.models import FormSubmission, User, as_utc, site_zone, utcnow, visit_state_of
from app.schemas import ReportBucket, VisitorReport

# Which timestamp a date window is measured against. A whitelist, not a free string:
# it is interpolated straight into a Mongo query.
DateField = Literal["created_at", "scheduled_at"]

# The visit outcomes a caller may filter by. Also a whitelist, for a duller reason: an
# unrecognised value used to fall through to "no conditions", so a typo in the query
# string answered with every row in the window and looked like a real result.
VISIT_STATE_FILTERS = (
    "active|history|not_approved|not_checked_in|on_site|overdue|checked_out|no_show"
)

# Above this a window is summarised from a prefix and flagged `truncated`, so a
# five-year request cannot pull the whole collection into one response.
# ponytail: a ceiling, not a strategy. Precompute daily rollups if a site ever runs
# an audit over more visits than this.
MAX_REPORT_ROWS = 20_000

# Day buckets stop being readable long before they stop being cheap.
DAY_GRANULARITY_LIMIT = 62

MAX_RANGE_DAYS = 366

# The eight fields every figure on the dashboard is derived from. Notably absent:
# template_snapshot and data, which are the bulk of a submission and which no total
# needs.
_PROJECTION = {
    "status": 1,
    "source": 1,
    "created_at": 1,
    "scheduled_at": 1,
    "checked_in_at": 1,
    "checked_out_at": 1,
    "due_at": 1,
    "department_name": 1,
}


def submission_conditions(
    user: User,
    *,
    status: str | None = None,
    template_id: str | None = None,
    department_id: str | None = None,
    mine: bool = False,
    q: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    date_field: DateField = "created_at",
    source: str | None = None,
    visit_state: str | None = None,
    now: datetime | None = None,
) -> dict:
    """Mongo conditions for "the submissions this user asked for, of the ones they may
    see". `department_filter` goes on first so no combination of arguments can widen
    the result past the caller's own scope.
    """
    conditions: dict = dict(department_filter(user))
    # Before the explicit status filter: `not_checked_in` implies approved, and if the
    # caller named a status as well, theirs is the one that should win.
    if visit_state:
        conditions.update(_state_conditions(visit_state, now or utcnow()))
    if status:
        conditions["status"] = status
    if template_id:
        conditions["template_id"] = template_id
    if department_id:
        # Narrowing, never widening: an admin naming a department they do not own
        # gets `$in: []`, which matches nothing, rather than their own scope replaced
        # by the one they asked for.
        allowed = conditions.get("department_id")
        if isinstance(allowed, dict) and department_id not in allowed.get("$in", []):
            conditions["department_id"] = {"$in": []}
        else:
            conditions["department_id"] = department_id
    if mine:
        conditions["requested_approver_id"] = str(user.id)
    if source:
        conditions["source"] = source

    if date_from or date_to:
        # Naive bounds: BSON has no timezone, so a stored UTC timestamp reads back
        # naive and an aware bound would never compare equal. Same convention as
        # routers/calendar.py.
        window: dict = {}
        if date_from:
            window["$gte"] = datetime.combine(date_from, time.min)
        if date_to:
            window["$lte"] = datetime.combine(date_to, time.max)
        conditions[date_field] = window

    if q:
        # Anchored, escaped prefix match on the two indexed answer fields.
        # ponytail: covers "look up a visitor by name or email". Swap for an
        # Atlas Search index when free-text across all answers is needed.
        pattern = {"$regex": f"^{re.escape(q)}", "$options": "i"}
        conditions["$or"] = [
            {"data.visitor_name": pattern},
            {"data.email": pattern},
            {"submitted_by_email": pattern},
        ]
    return conditions


def _settled_clauses(now: datetime) -> list[dict]:
    """The three ways a request stops needing anyone: the visitor left, the request was
    refused, or the slot passed with nobody arriving.

    One list, consumed twice below -- `history` matches it and `active` negates it. That
    is the point of pulling it out: the two views are the halves of one definition, so
    every row lands in exactly one of them and a row can never go missing from both. Two
    hand-written condition sets would drift into a gap the first time somebody edited one.

    The third clause deliberately does NOT match a null `scheduled_at`, and that is the
    one place this parts company with the `no_show` filter below. `no_show` uses
    `$nor: [scheduled_at >= now]`, which is true for a missing date as well as a past
    one. Reused here that would be a bug with a face: `scheduled_at` is optional on the
    model and nothing on the check-in path requires it, so an approved visitor with no
    date and no arrival yet -- a walk-in registered at the desk on a template with no
    date field -- would settle into History while still standing in the lobby waiting to
    be checked in. A date that was never set has not passed. `$lt` excludes nulls, which
    leaves that row in Active where somebody can act on it.

    `no_show` is left as it is: it feeds the audit report, where "approved and never
    arrived" is the question being asked and the answer is not wrong for a dateless row.
    """
    return [
        # The visit happened and ended.
        {"checked_out_at": {"$ne": None}},
        # Refused. Nothing further is expected of anyone.
        {"status": "rejected"},
        # Approved, never arrived, and the slot has actually been and gone.
        {"status": "approved", "checked_in_at": None, "scheduled_at": {"$lt": now}},
    ]


def _state_conditions(state: str, now: datetime) -> dict:
    """The Mongo half of visit_state_of. Kept next to it in spirit -- if one changes
    the other has to, and the audit test asserts they agree.

    `no_show` is not a visit state: it is not_checked_in *and* the slot has passed,
    which needs a second condition the four states do not carry.

    `$nor` rather than `$or` throughout, for "null or not yet due" and "null or already
    past". Both mean the same thing to Mongo, and `$or` is the key the free-text search
    below already owns -- one of the two would silently overwrite the other.
    """
    if state == "active":
        # Everything still owed a decision, an arrival or a departure. The default view
        # on the requests screen, because a desk opening it wants today's work, not the
        # whole register -- which grows without bound and buried the eight rows that
        # mattered under several thousand that did not.
        return {"$nor": _settled_clauses(now)}
    if state == "history":
        # `$and` rather than a bare `$or`: `q` owns the top-level `$or` key (see the
        # free-text branch in submission_conditions), and setting it here would silently
        # drop whichever of the two was assigned first.
        return {"$and": [{"$or": _settled_clauses(now)}]}
    if state == "checked_out":
        return {"checked_out_at": {"$ne": None}}
    if state == "on_site":
        return {
            "checked_in_at": {"$ne": None},
            "checked_out_at": None,
            "$nor": [{"due_at": {"$lt": now}}],
        }
    if state == "overdue":
        return {"checked_in_at": {"$ne": None}, "checked_out_at": None, "due_at": {"$lt": now}}
    if state == "not_checked_in":
        return {"status": "approved", "checked_in_at": None}
    if state == "no_show":
        return {
            "status": "approved",
            "checked_in_at": None,
            "$nor": [{"scheduled_at": {"$gte": now}}],
        }
    if state == "not_approved":
        return {"status": {"$ne": "approved"}}
    return {}


def _local(value: datetime | None) -> datetime | None:
    """A stored UTC timestamp as the wall clock at the site.

    Buckets are calendar buckets: "August" has to mean August at the door, or a site
    east of UTC sees its late-evening visits filed under the following day.
    """
    aware = as_utc(value)
    return aware.astimezone(site_zone()) if aware else None


def _bucket_key(moment: datetime, granularity: str) -> str:
    return moment.strftime("%Y-%m" if granularity == "month" else "%Y-%m-%d")


def _bucket_label(key: str, granularity: str) -> str:
    parts = [int(p) for p in key.split("-")]
    stamp = date(parts[0], parts[1], parts[2] if granularity == "day" else 1)
    return stamp.strftime("%d %b" if granularity == "day" else "%b %Y")


def _empty_buckets(date_from: date, date_to: date, granularity: str) -> dict[str, list[int]]:
    """Every bucket in the window, zeroed, in order.

    A trend with holes in it reads as missing data rather than as a quiet day, and a
    dict keyed only by what was found has holes wherever nobody visited.
    """
    keys: dict[str, list[int]] = {}
    if granularity == "day":
        cursor = date_from
        while cursor <= date_to:
            keys[cursor.strftime("%Y-%m-%d")] = [0, 0]
            cursor += timedelta(days=1)
    else:
        year, month = date_from.year, date_from.month
        while (year, month) <= (date_to.year, date_to.month):
            keys[f"{year:04d}-{month:02d}"] = [0, 0]
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return keys


async def visitor_report(
    conditions: dict,
    *,
    date_from: date,
    date_to: date,
    date_field: DateField,
) -> VisitorReport:
    """Every figure on the audit dashboard, from one read of the window.

    Reads through the raw driver collection rather than Beanie so the projection
    actually applies -- hydrating FormSubmission would pull each row's frozen
    template snapshot and answers back over the wire in order to count it.
    """
    granularity = "day" if (date_to - date_from).days <= DAY_GRANULARITY_LIMIT else "month"

    cursor = (
        FormSubmission.get_pymongo_collection()
        .find(conditions, _PROJECTION)
        .limit(MAX_REPORT_ROWS + 1)
    )
    rows = await cursor.to_list(length=MAX_REPORT_ROWS + 1)
    truncated = len(rows) > MAX_REPORT_ROWS
    rows = rows[:MAX_REPORT_ROWS]

    now = utcnow()
    by_status: Counter[str] = Counter()
    by_state: Counter[str] = Counter()
    by_source: Counter[str] = Counter()
    by_department: Counter[str] = Counter()
    buckets = _empty_buckets(date_from, date_to, granularity)
    arrived = no_show = 0
    stay_minutes: list[float] = []

    for row in rows:
        status = row.get("status", "pending")
        state = visit_state_of(
            status,
            row.get("checked_in_at"),
            row.get("checked_out_at"),
            row.get("due_at"),
            now,
        )
        by_status[status] += 1
        by_state[state] += 1
        by_source[row.get("source") or "staff"] += 1
        by_department[row.get("department_name") or "Unrouted"] += 1

        checked_in = as_utc(row.get("checked_in_at"))
        if checked_in:
            arrived += 1
            if checked_out := as_utc(row.get("checked_out_at")):
                stay_minutes.append((checked_out - checked_in).total_seconds() / 60)
        elif state == "not_checked_in":
            # Approved and nobody came. Only a slot that has already passed counts --
            # a visit booked for next week is not a no-show yet.
            slot = as_utc(row.get("scheduled_at")) or as_utc(row.get("created_at"))
            if slot and slot < now:
                no_show += 1

        # A row can only be missing the field the window was measured on when that
        # field is scheduled_at and Mongo matched on... nothing: the window condition
        # excludes nulls. Guarded anyway rather than trusting that reasoning at 3am.
        if moment := _local(row.get(date_field)):
            if bucket := buckets.get(_bucket_key(moment, granularity)):
                bucket[0] += 1
                if checked_in:
                    bucket[1] += 1

    return VisitorReport(
        date_from=date_from,
        date_to=date_to,
        date_field=date_field,
        granularity=granularity,
        total=len(rows),
        by_status=dict(by_status),
        by_state=dict(by_state),
        by_source=dict(by_source),
        arrived=arrived,
        no_show=no_show,
        avg_minutes_on_site=(
            round(sum(stay_minutes) / len(stay_minutes)) if stay_minutes else None
        ),
        buckets=[
            ReportBucket(
                key=key,
                label=_bucket_label(key, granularity),
                total=total,
                arrived=came,
            )
            for key, (total, came) in buckets.items()
        ],
        departments=[
            ReportBucket(key=name, label=name, total=total)
            for name, total in by_department.most_common()
        ],
        truncated=truncated,
    )
