"""The on-site visit lifecycle: today's window, and the two state transitions.

Two surfaces drive a visit now -- the reception desk, which scans a badge, and the
visitor portal, where somebody types the code from their own badge email. They have
to agree on what "already checked in" means, so the transitions live here rather
than inline in whichever router got there first.
"""

import base64
import hmac
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from fastapi import HTTPException, status

from app.config import settings
from app.models import FormSubmission, as_utc, local_to_utc, site, site_zone, utcnow


def today_window() -> tuple[datetime, datetime]:
    """The site-local day, as the UTC instants either side of it.

    scheduled_at is stored as UTC, but "today" means today at the door -- so the
    boundaries come from the wall clock in `SITE_TIMEZONE` and are converted, using
    the same helper that put scheduled_at there in the first place. On a site east
    of UTC these bounds straddle two UTC dates, which is exactly the point.
    """
    today = datetime.now(site_zone()).date().isoformat()
    start = local_to_utc(today, "00:00")
    assert start is not None  # an ISO date built from a date object always parses
    return start, start + timedelta(days=1)


def today_conditions() -> dict:
    """Mongo filter for "planned for today, and still live" -- the list the desk and
    the portal both show. Rejected visits are not planned for anything."""
    start, end = today_window()
    return {
        "status": {"$in": ["pending", "approved"]},
        "scheduled_at": {"$gte": start, "$lt": end},
    }


def host_of(submission: FormSubmission) -> str | None:
    """Who is expecting this visitor.

    On the built-in form the host *is* the department admin they picked, so there is
    no `host` answer to read -- the portal's Host dropdown writes the choice to
    requested_approver_name instead. A template that does carry its own host field
    still wins, and a form with neither gets None rather than a guess.
    """
    answer = submission.data.get("host")
    return str(answer) if answer else submission.requested_approver_name


def reference(submission: FormSubmission) -> str:
    """The short code a visitor quotes: what the request confirmation returns, what the
    badge prints as `ID XXXXXXXX`, and what the portal accepts to check somebody in.
    One code for the whole journey, so there is nothing extra to issue or email.

    Signed, not derived. This was the last 8 characters of the ObjectId, and those are
    a per-process random byte followed by a counter that increments once per inserted
    document -- so consecutive requests got consecutive codes:

        6a71cdcf0b3c0df5e4a195d7 -> E4A195D7
        6a71cdcf0b3c0df5e4a195d8 -> E4A195D8

    A visitor is handed their own code three ways, and three unauthenticated routes act
    on one. Anybody who submitted a request could therefore compute their neighbours'
    codes and check other visitors in or out -- forging an arrival, or clearing somebody
    off the on-site register while they were still in the building.

    Base32 of an HMAC instead: 40 bits, unguessable without the key, no stored field and
    no index, because every caller already goes through this function. Base32 rather than
    hex so 8 characters carry more entropy, and its alphabet (A-Z, 2-7) has no 0/O or
    1/I to misread down a phone line.
    """
    digest = hmac.new(settings.badge_key.encode(), str(submission.id).encode(), sha256).digest()
    return base64.b32encode(digest)[:8].decode()


async def find_by_reference(code: str) -> FormSubmission | None:
    """Resolve a visitor-typed code against today's visits only.

    The code is a suffix of the ObjectId, so there is no index to seek on it and the
    match happens in Python over a bounded set. That is also the security property:
    guessing is confined to the handful of visits scheduled today rather than every
    record the platform has ever held.

    ponytail: fine while a day's traffic is in the hundreds. If a site ever plans
    thousands of visits a day, store a generated code with a unique index instead.
    """
    wanted = code.strip().upper()
    if not wanted:
        return None
    rows = await FormSubmission.find(today_conditions()).limit(500).to_list()
    return next((s for s in rows if reference(s) == wanted), None)


def is_multi_entry(submission: FormSubmission) -> bool:
    """Did this visitor ask to come and go during the day?

    Read by key, the same convention as `company` on the built-in template: a form
    that does not ask the question simply gets single entry, which is the safe
    default -- a badge that lets somebody back in should be something they were
    granted, never something a missing field granted them by accident.
    """
    return bool(submission.data.get("multiple_entry"))


def close_of_day(moment: datetime) -> datetime | None:
    """The site's closing instant on the day `moment` falls in, as UTC.

    Off the wall clock in SITE_TIMEZONE, not off UTC: "we close at seven" means seven
    at the door. Taken from the visit's own day rather than today's, so a sweep that
    runs late still stamps somebody out at the hour they should have left.
    """
    local_day = moment.astimezone(site_zone()).date().isoformat()
    return local_to_utc(local_day, site().site_close_time)


async def check_in(submission: FormSubmission, by_email: str | None) -> FormSubmission:
    if submission.status != "approved":
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"This visit is {submission.status}, not approved"
        )

    now = utcnow()
    multi = is_multi_entry(submission)
    if submission.checked_in_at and not (multi and submission.checked_out_at):
        # One badge, one entry -- unless the visitor asked for multiple entry and has
        # already checked out. A second scan on a single-entry badge is either a
        # duplicate or a badge being passed around, and both need a human to look at it.
        raise HTTPException(status.HTTP_409_CONFLICT, "This badge is already checked in")

    if multi:
        # No minute budget: a multiple-entry badge is good until the site closes,
        # however many times they come and go before then.
        due = close_of_day(now)
        if due is None or due <= now:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"The site is closed for today (after {site().site_close_time}). "
                "Please see reception.",
            )
    else:
        due = now + timedelta(minutes=submission.allowed_minutes or site().default_visit_minutes)

    # First arrival wins on the way in, latest exit wins on the way out, so a
    # multiple-entry record reads "on site from 09:12 until 18:40" rather than only
    # holding the last leg. Every individual leg is in the audit log.
    if not submission.checked_in_at:
        submission.checked_in_at = now
        submission.checked_in_by_email = by_email
    submission.checked_out_at = None
    submission.checked_out_by_email = None
    # Stored rather than derived so the overdue sweep is one indexed range query.
    submission.due_at = due
    await submission.save()
    return submission


async def close_out_the_day(limit: int = 500) -> int:
    """Stamp out everyone still on site after closing time. Returns how many.

    Nobody is left "on site" overnight: an open check-in is a fire-register entry
    saying a person is in the building, and one that is wrong by morning makes the
    whole register untrustworthy. The stamp is the site's closing instant on the
    visitor's own day, not the moment this happens to run, so the record says when
    they should have left however late the sweep fires.

    ponytail: driven off GET /submissions/overdue, which every signed-in client
    already polls once a minute -- no scheduler, no extra process, and idempotent, so
    running it a hundred times a day costs one small query. The ceiling: with nobody
    signed in at closing time the write lands at the next poll instead. Move it to a
    real scheduled job if the record has to be closed on the hour.
    """
    now = utcnow()
    # Bounded by the number of people currently in the building, not by history.
    on_site = await FormSubmission.find(
        {"status": "approved", "checked_in_at": {"$ne": None}, "checked_out_at": None}
    ).limit(limit).to_list()

    closed = 0
    for submission in on_site:
        entered = as_utc(submission.checked_in_at)
        close = close_of_day(entered) if entered else None
        # Somebody who arrived after closing time -- a late single-entry visit the desk
        # let in -- has a close instant that falls *before* their own arrival. Stamping
        # that would write a visit that ended before it began; they belong to the next
        # closing time instead.
        if close is not None and close <= entered:
            close = close_of_day(entered + timedelta(days=1))
        if close is None or close > now:
            continue
        submission.checked_out_at = close
        # Left blank deliberately: nobody did this. The audit entry says the platform
        # did, and an invented address in the record would read as a real person.
        submission.checked_out_by_email = None
        await submission.save()
        closed += 1
    return closed


async def check_out(submission: FormSubmission, by_email: str | None) -> FormSubmission:
    if not submission.checked_in_at:
        raise HTTPException(status.HTTP_409_CONFLICT, "This visit was never checked in")
    if submission.checked_out_at:
        raise HTTPException(status.HTTP_409_CONFLICT, "This visit is already checked out")

    submission.checked_out_at = utcnow()
    submission.checked_out_by_email = by_email
    await submission.save()
    return submission


def was_overdue(submission: FormSubmission) -> bool:
    """Did this visit run past its allowed time? Read after check_out, for the audit
    entry -- the desk and the portal both record it."""
    due = as_utc(submission.due_at)
    out = as_utc(submission.checked_out_at) or datetime.now(UTC)
    return bool(due and out > due)
