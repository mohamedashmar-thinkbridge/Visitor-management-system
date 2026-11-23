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
from app.models import FormSubmission, NotificationSettings, User
from app.services import email, teams, teams_chat, visits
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


async def office_admin_cc(prefs: NotificationSettings) -> tuple[list[str], str] | None:
    """Where an unlisted-host notice is Cc'd, and what to call that recipient.

    Two configurations, one answer -- a named super admin, or a distribution list. The
    list is the one most offices actually want: an unlisted-host request has no
    department queue behind it, so routing it at a single person makes their inbox the
    only path a visitor has, and their leave day the outage.

    None means there is nobody to Cc: the feature was never configured, or the user who
    was named has since been deactivated. Callers treat that as "do not send", not as a
    reason to guess a fallback -- nobody in either case has the standing to act on the
    request, so the mail would be a dead end.
    """
    if prefs.office_admin_email:
        # The address doubles as the name. A distribution list is not a person, and the
        # address is what a host would have to write to anyway.
        return [prefs.office_admin_email], prefs.office_admin_email
    if not prefs.office_admin_user_id:
        return None
    person = await User.get(prefs.office_admin_user_id)
    if not person or not person.is_active:
        return None
    return [person.email], person.full_name


def _when(submission: FormSubmission) -> str | None:
    """The visit time as the site reads it. scheduled_at is UTC; an approver in the
    office wants the wall clock they will be standing under."""
    return visits.display_datetime(submission.scheduled_at)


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
        # The person the visitor named, who may not be a department admin at all: a
        # super admin listed as a host is not in approvers_for, and would otherwise
        # never hear that someone is coming to see them.
        if submission.requested_approver_id:
            host = await User.get(submission.requested_approver_id)
            if host is not None and host.is_active:
                recipients[host.email] = host
    if prefs.notify_super_admins:
        for owner in await User.find({"role": "super_admin", "is_active": True}).to_list():
            recipients[owner.email] = owner

    visitor = first_value(submission.template_snapshot, submission.data, "text") or "A visitor"
    review_url = f"{settings.public_app_url.rstrip('/')}/submissions/{submission.id}"
    when = _when(submission)

    # Teams before the no-recipients return, not after: the chat is its own channel,
    # not a copy of the email. A site that watches the Reception Desk chat and has
    # turned the admin alerts off wants the card and no mail, and reading the email
    # toggles to decide whether a chat message posts would silently deny them that.
    #
    # Except for an unlisted host, where announce_unlisted_host posts a card for the
    # same visit carrying strictly more -- the address that was named, and the same
    # review link. Both routes call both functions, so without this the chat gets two
    # cards for one arrival, the first of them the less useful.
    if prefs.teams_enabled and not submission.requested_host_email:
        await teams.notify_new_request(visitor, submission.department_name, when, review_url)

    # The one-to-one card, to each approver who could act on this from the Requests
    # screen anyway -- the same people the email above goes to, so a site that has
    # turned those emails off has said it does not want them told, and this respects
    # that. The unlisted-host case is announce_unlisted_host's, not this one's: there
    # is no approver list behind it, and that function has the address to write to.
    if prefs.teams_host_chat_enabled and not submission.requested_host_email:
        for address in recipients:
            teams_chat.notify_host_request(address, submission, review_url)
    if not recipients:
        return 0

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


async def announce_unlisted_host(submission: FormSubmission) -> int:
    """Email the host a visitor named who is not a registered approver, Cc'd to the
    office admin -- one super admin or a distribution list. Returns 1 if it went out,
    0 otherwise. See office_admin_cc for when there is nobody to Cc.
    """
    if not submission.requested_host_email:
        return 0
    prefs = await current()

    visitor = first_value(submission.template_snapshot, submission.data, "text") or "A visitor"
    when = _when(submission)

    # Its own channel, not a copy of the email -- see announce_new_request. This one
    # matters most of the three: an unlisted host is precisely the request with no
    # department queue behind it, so the desk watching the chat may be the only place
    # anybody sees it.
    review_url = f"{settings.public_app_url.rstrip('/')}/submissions/{submission.id}"
    if prefs.teams_enabled:
        await teams.notify_unlisted_host(visitor, submission.requested_host_email, when, review_url)

    # The card that carries the decision. This is the case the whole one-to-one feature
    # was built for: the host has no account, no department queue and no dashboard, so
    # an inbox was previously the only way they could answer -- and answering meant
    # finding somebody who could act for them.
    #
    # Deliberately outside the notify_host_email_on_request check below. That toggle
    # governs whether an *email* goes to the host; a site can reasonably want the chat
    # and not the mail, and reading an email switch to decide whether a chat message
    # sends would deny them that silently. Same reasoning as teams_enabled above.
    if prefs.teams_host_chat_enabled:
        teams_chat.notify_host_request(submission.requested_host_email, submission, review_url)

    if not prefs.notify_host_email_on_request:
        return 0
    destination = await office_admin_cc(prefs)
    if destination is None:
        return 0
    cc, office_admin_name = destination

    await email.send_host_visit_notice(
        submission.requested_host_email,
        cc,
        visitor,
        when,
        office_admin_name,
    )
    return 1


async def announce_checkin(submission: FormSubmission) -> int:
    """Email the host this visitor picked, the moment they check in. Returns how many
    messages went out.

    Routing normally names one host or the other -- a registered approver, or an ad-hoc
    address -- so this is normally 0 or 1. It is a count rather than a bool because
    nothing in the model forbids both being set, and a visit that somehow named two
    hosts should tell both rather than silently pick one.

    A template with its own free-text `host` answer (see services.visits.host_of)
    names somebody with no address to send to either way, so that case stays a no-op.
    """
    prefs = await current()
    visitor = first_value(submission.template_snapshot, submission.data, "text") or "A visitor"

    # Its own channel, not a copy of the email -- see announce_new_request.
    if prefs.teams_enabled:
        # Denormalised names already on the submission -- no second User lookup
        # needed just to label a chat message.
        host_label = (
            submission.requested_approver_name or submission.requested_host_email or "their host"
        )
        await teams.notify_checkin(visitor, host_label)

    # Lands in the same one-to-one chat the request card was decided in, because the
    # conversation between the bot and a given host is one conversation -- so the host
    # sees "you approved this" and "they have arrived" as one thread rather than two
    # unrelated notifications. See teams_chat._conversation_with.
    if prefs.teams_host_chat_enabled:
        if submission.requested_host_email:
            teams_chat.notify_host_checkin(submission.requested_host_email, submission)
        elif submission.requested_approver_id:
            approver = await User.get(submission.requested_approver_id)
            if approver and approver.is_active:
                teams_chat.notify_host_checkin(approver.email, submission)

    if not prefs.notify_host_on_checkin:
        return 0
    sent = 0
    if submission.requested_approver_id:
        host = await User.get(submission.requested_approver_id)
        if host and host.is_active:
            await email.send_checkin_alert(host.email, host.full_name, visitor)
            sent += 1
    if submission.requested_host_email:
        # No name to greet them by -- an ad-hoc host was named by address alone. The
        # template already falls back to "there", so the wording lives in one place.
        await email.send_checkin_alert(submission.requested_host_email, "", visitor)
        sent += 1
    return sent


async def announce_abuse_policy_change(actor: User, changes: dict) -> int:
    """Email every *other* super admin when the spam/abuse controls change.

    This is the concession that makes an editable control safe on the reasoning it
    otherwise gives up: a change made from a compromised super-admin session is loud
    rather than silent. See models.AbusePolicy for the trade-off this exists to cover.
    Excludes the actor -- nobody needs to be told about the change they just made.
    """
    if not changes:
        return 0
    owners = await User.find({"role": "super_admin", "is_active": True}).to_list()
    recipients = [owner for owner in owners if owner.email != actor.email]
    if not recipients:
        return 0
    await asyncio.gather(
        *(email.send_abuse_policy_changed(owner.email, actor.email, changes) for owner in recipients)
    )
    return len(recipients)
