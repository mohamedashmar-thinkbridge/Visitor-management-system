"""Approving and rejecting a request. One module, because there are now two callers.

The Requests screen decides with a signed-in approver behind `require_approver`. A
host decides by tapping a button on a Teams card, where there is no session, no User
row, and no department membership to check. Both have to leave the same record --
same status, same badge, same visitor email, same audit row -- or "approved" means
one thing on the dashboard and something subtly different in the register.

This module does **no authorisation**. Deciding *who may act* is the caller's job and
is a genuinely different question in each: routers/submissions.py has
`_authorize_decision` and the department gate; routers/teams_bot.py has the tapper's
Entra identity, asserted by Teams, matched against the host address the visitor
actually named. What arrives here is an already-authorised decider and an
instruction to record what they chose.
"""

import asyncio
import logging
from dataclasses import dataclass

from fastapi import Request

from app.models import FormSubmission, User, site, utcnow
from app.services import audit, badge, email, notify, teams_chat, visits
from app.validation import first_value

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Decider:
    """Who is recording a decision, in the two shapes this platform has.

    `user` is None for a host acting from a Teams card: a visitor named them by
    address and they have no account here, which is the entire point of the
    unlisted-host flow. The address is the identity in both shapes -- it is what the
    submission and the audit row keep -- so it is required and the User is not.

    `via` is stamped onto the audit row. "who approved this" was previously answerable
    from actor_email alone; with two routes in, "and from where" is the question asked
    when a decision is disputed, and a Teams tap has no IP worth recording.
    """

    email: str
    name: str
    user: User | None = None
    via: str = "portal"


def within_the_ceiling(minutes: int | None) -> int:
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


def already_decided(submission: FormSubmission) -> str | None:
    """The status blocking a decision, or None if this request is still open.

    Split out so a caller can answer "is this still actionable?" without catching an
    exception to find out. The Teams handler needs exactly that: a second tap on a card
    that is still sitting in the chat should redraw as "already approved", which is an
    ordinary outcome, not an error.

    ponytail: this is a read, so the check and the write below are not atomic -- two
    taps landing in the same instant can both pass it. The loser costs a wasted badge
    render, not a wrong record, since both writes set the same status. Make the write a
    conditional update on {"status": "pending"} if concurrent deciders ever become real.
    """
    return None if submission.status == "pending" else submission.status


async def approve(
    submission: FormSubmission,
    decider: Decider,
    note: str | None = None,
    allowed_minutes: int | None = None,
    request: Request | None = None,
) -> FormSubmission:
    """Approve, render the badge, tell the visitor. Returns the saved submission.

    The caller has already established that this decider may act, and should already
    have consulted `already_decided`.
    """
    submission.status = "approved"
    submission.reviewed_by = str(decider.user.id) if decider.user else None
    submission.reviewed_by_email = decider.email
    submission.reviewed_at = utcnow()
    submission.review_note = note
    # Set before rendering: the badge prints its own validity window.
    submission.allowed_minutes = within_the_ceiling(allowed_minutes)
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
        actor=decider.user,
        request=request,
        allowed_minutes=submission.allowed_minutes,
        # Carried explicitly because audit.log reads actor_email off the User, and a
        # Teams decider has no User -- without this the row would record the approval
        # with no actor at all, which is the one thing an audit trail may not do.
        decided_by=decider.email,
        via=decider.via,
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
            decider.name,
            note,
            when=visits.display_date(submission.scheduled_at),
        )

    # The card in the host's chat still offers Accept and Reject until the stored message
    # itself is rewritten -- whichever door this decision came through. See
    # teams_chat.notify_card_decided.
    teams_chat.notify_card_decided(submission)
    return submission


async def reject(
    submission: FormSubmission,
    decider: Decider,
    note: str | None = None,
    request: Request | None = None,
) -> FormSubmission:
    """Reject, and tell the visitor. Returns the saved submission."""
    submission.status = "rejected"
    submission.reviewed_by = str(decider.user.id) if decider.user else None
    submission.reviewed_by_email = decider.email
    submission.reviewed_at = utcnow()
    submission.review_note = note
    await submission.save()

    await audit.log(
        "submission_rejected",
        "form_submission",
        str(submission.id),
        actor=decider.user,
        request=request,
        note=note,
        decided_by=decider.email,
        via=decider.via,
    )

    prefs = await notify.current()
    if (
        visitor_email := first_value(submission.template_snapshot, submission.data, "email")
    ) and prefs.notify_visitor_on_decision:
        await email.send_rejection(
            visitor_email,
            first_value(submission.template_snapshot, submission.data, "text") or "",
            submission.template_name,
            note,
            when=visits.display_date(submission.scheduled_at),
        )

    # Same as approve: the card that offered this choice has to stop offering it.
    teams_chat.notify_card_decided(submission)
    return submission
