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
from pymongo.errors import DuplicateKeyError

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


def reference_of(submission_id) -> str:
    """The code, from the id alone -- see `reference` for what it is and why it is signed.

    Split out so find_by_reference can match against ids read with a projection instead
    of hydrating a full submission per candidate. Same rule, one copy, same reasoning as
    models.visit_state_of.
    """
    digest = hmac.new(settings.badge_key.encode(), str(submission_id).encode(), sha256).digest()
    return base64.b32encode(digest)[:8].decode()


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

    Base32 of an HMAC instead: 40 bits, unguessable without the key. Base32 rather than
    hex so 8 characters carry more entropy, and its alphabet (A-Z, 2-7) has no 0/O or
    1/I to misread down a phone line.

    Reads the stored field, falling back to the derivation for a row written before the
    code was stored -- reachable only in the moment before the start-up backfill gets to
    it. One string, one source, so the badge and the lookup cannot disagree.
    """
    return submission.reference or reference_of(submission.id)


def display_date(dt: datetime | None) -> str | None:
    """The site's calendar date for a UTC timestamp, e.g. `13 Aug 2026` -- what an
    email subject or a badge shows a visitor, not what Mongo stores."""
    at = as_utc(dt)
    return at.astimezone(site_zone()).strftime("%d %b %Y") if at else None


def display_datetime(dt: datetime | None) -> str | None:
    """The same, with the wall clock: `13 Aug 2026, 14:30`.

    Here rather than in services/notify.py, where it started, because the Teams cards
    need it too and importing a private helper out of the notification module to get it
    would have been the wrong shape. A host reading either an email or a card wants the
    clock they will be standing under, not UTC.
    """
    at = as_utc(dt)
    return at.astimezone(site_zone()).strftime("%d %b %Y, %H:%M") if at else None


async def find_by_reference(code: str) -> FormSubmission | None:
    """Resolve a visitor-typed code, whatever day the visit is for.

    One indexed seek on the stored `reference`. This used to read a day's ids and match
    the HMAC in Python, which bounded the scan by scoping it to today -- and that is
    exactly what made a visitor unable to check on a request before the morning they
    arrived. Any-date matching over a Python scan would have grown to the whole
    collection on an unauthenticated route, so the code is stored and indexed instead
    (models.FormSubmission.reference).

    Same derivation as before, so codes already printed on badges and sitting in inboxes
    still resolve. The HMAC is what makes a code unguessable; the date scope was
    defence in depth on top of it, and losing it is the trade this change makes
    deliberately. What did not move: the write routes still refuse a visit that is not
    scheduled for today -- see routers/public.py -- so a code found early reads a status
    and cannot stamp an arrival.
    """
    wanted = code.strip().upper()
    if not wanted:
        return None
    return await FormSubmission.find_one(FormSubmission.reference == wanted)


async def backfill_references() -> int:
    """Stamp `reference` onto submissions written before it was a stored field.

    Runs at start-up because the alternative is a manual step that, if skipped, silently
    breaks every code already in a visitor's inbox -- the lookup would find nothing and
    read exactly like the bug this change fixes. Idempotent: it only touches rows where
    the field is absent or null, so the second boot is a no-op.

    ponytail: one query plus one update per legacy row, on a collection holding a site's
    visit history. If that ever means tens of thousands of rows, run it once as a script
    (`python -m app.seed` is the precedent) and delete the call from the lifespan.
    """
    collection = FormSubmission.get_pymongo_collection()
    stamped = 0
    # `None` matches missing and null alike, which is what a pre-existing row looks like.
    async for row in collection.find({"reference": None}, {"_id": 1}):
        try:
            await collection.update_one(
                {"_id": row["_id"]}, {"$set": {"reference": reference_of(row["_id"])}}
            )
        except DuplicateKeyError:
            # Two ids whose HMACs collide. 40 bits means the birthday bound bites around
            # a million submissions, so this is remote rather than impossible -- and the
            # row it would refuse is historical. Leaving it null costs that one visitor a
            # code lookup; raising here would refuse to start the whole platform.
            continue
        stamped += 1
    return stamped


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
    changes = {"checked_out_at": None, "checked_out_by_email": None, "due_at": due}
    if not submission.checked_in_at:
        changes |= {"checked_in_at": now, "checked_in_by_email": by_email}
    # The checks above are re-asserted inside the write, so of several simultaneous scans
    # exactly one lands -- read-then-save let all of them through (pentest #7).
    still_admissible = {"checked_in_at": None}
    if multi:
        still_admissible = {"$or": [still_admissible, {"checked_out_at": {"$ne": None}}]}
    await _transition(
        submission,
        {"status": "approved", **still_admissible},
        changes,
        "This badge is already checked in",
    )
    return submission


async def _transition(submission: FormSubmission, guard: dict, changes: dict, refused: str) -> None:
    """Apply `changes` only if the stored record still matches `guard`, atomically.

    ponytail: a conditional update_one rather than a lock -- Mongo evaluates the filter
    and the write as one operation on a single document, which is all a state flip needs.
    """
    result = await FormSubmission.get_pymongo_collection().update_one(
        {"_id": submission.id, **guard}, {"$set": changes}
    )
    if result.modified_count == 0:
        raise HTTPException(status.HTTP_409_CONFLICT, refused)
    # Re-read rather than setattr: Mongo keeps milliseconds and drops the zone, and the
    # response has to show what was stored, not what this process meant to store.
    await submission.sync()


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
    # Nobody who arrived today can be stamped out before the site has actually closed, so
    # until then the only candidates are stragglers from an earlier day -- normally none
    # at all. That cutoff is what makes this affordable on the /overdue poll: every
    # signed-in client hits that route once a minute, and without it each of those reads
    # back every visit currently in the building, snapshots and answers and all.
    #
    # After closing time the cutoff opens up to `now` and everyone still on site is
    # considered, which is when the sweep has work to do. The per-visit loop below still
    # decides using that visitor's own closing instant; this only skips the rows whose
    # answer cannot yet be "stamp them out".
    close = close_of_day(now)
    cutoff = now if close is None or now >= close else close_of_day(now - timedelta(days=1))
    if cutoff is None:
        return 0

    # Bounded by the number of people currently in the building, not by history.
    on_site = await FormSubmission.find(
        {
            "status": "approved",
            "checked_in_at": {"$ne": None, "$lt": cutoff},
            "checked_out_at": None,
        }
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

    await _transition(
        submission,
        {"checked_out_at": None},
        {"checked_out_at": utcnow(), "checked_out_by_email": by_email},
        "This visit is already checked out",
    )
    return submission


def was_overdue(submission: FormSubmission) -> bool:
    """Did this visit run past its allowed time? Read after check_out, for the audit
    entry -- the desk and the portal both record it."""
    due = as_utc(submission.due_at)
    out = as_utc(submission.checked_out_at) or datetime.now(UTC)
    return bool(due and out > due)
