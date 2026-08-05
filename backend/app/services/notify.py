"""Who gets told about a new request, and whether they get told at all.

One module for two reasons. The staff form and the public portal both create
submissions and must not drift on who hears about it; and every toggle is read in
one place, so "did this send?" has a single answer rather than one per call site.

Nothing here raises. A request the platform has already accepted must not fail
because a mail server did -- email.send swallows its own errors for the same
reason, and the audit log is what actually records that the request exists.
"""

import asyncio
import logging

from app.config import settings
from app.models import FormSubmission, NotificationSettings, User, as_utc, site_zone
from app.services import email
from app.services.routing import approvers_for
from app.validation import first_value

log = logging.getLogger(__name__)


async def current() -> NotificationSettings:
    """The single settings row, created on first read with the built-in defaults.

    ponytail: get-or-create rather than a seeded singleton, so an existing database
    needs no migration. Two simultaneous first reads could insert two rows; the
    reader below would then pick one arbitrarily. Harmless at this size -- add a
    unique index on a constant key if that ever stops being true.
    """
    return await NotificationSettings.find_one({}) or await NotificationSettings().insert()


def _when(submission: FormSubmission) -> str | None:
    """The visit time as the site reads it. scheduled_at is UTC; an approver in the
    office wants the wall clock they will be standing under."""
    at = as_utc(submission.scheduled_at)
    return at.astimezone(site_zone()).strftime("%d %b %Y, %H:%M") if at else None


async def announce_new_request(submission: FormSubmission) -> int:
    """Email whoever can act on a new request. Returns how many messages went out.

    The request lands on the Requests dashboard either way -- these toggles only
    decide whether it also arrives in an inbox.
    """
    prefs = await current()

    # Keyed by address: a super admin who is also an admin for the department would
    # otherwise get the same request twice.
    recipients: dict[str, User] = {}
    if prefs.notify_department_admins and submission.department_id:
        for admin in await approvers_for(submission.department_id):
            recipients[admin.email] = admin
    if prefs.notify_super_admins:
        for owner in await User.find({"role": "super_admin", "is_active": True}).to_list():
            recipients[owner.email] = owner
    if not recipients:
        return 0

    visitor = first_value(submission.template_snapshot, submission.data, "text") or "A visitor"
    review_url = f"{settings.public_app_url.rstrip('/')}/submissions/{submission.id}"
    when = _when(submission)

    # Concurrently, because the visitor is sitting on the submit button waiting for
    # this: four admins in series is four SMTP round trips added to their POST.
    await asyncio.gather(
        *(
            email.send_request_alert(
                address,
                person.full_name,
                visitor,
                submission.department_name,
                when,
                review_url,
            )
            for address, person in recipients.items()
        )
    )
    return len(recipients)
