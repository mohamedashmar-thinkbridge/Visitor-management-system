"""What bounds abuse of the visitor portal, once you stop trusting the caller's address.

`slowapi` throttles per IP and is kept, but an IP is the weakest key available here: the
container sits behind a proxy, and even with the address read correctly (see
ratelimit.client_ip) a determined caller changes networks more easily than the platform
changes its mind. So the two controls that actually bound damage are counted out of the
submissions collection itself -- no new state, no counter to keep in sync, and they hold
across a restart and across replicas, which nothing in-process does.

Three checks, in the order the route runs them:

  * `pressure()`   -- how busy the portal is overall, which is the only thing that sees a
                      caller rotating email addresses;
  * `duplicate_of` -- the same request arriving twice, which is a double-tapped Send far
                      more often than it is an attack;
  * `over_quota`   -- one address using the portal more than a visitor plausibly would.

What is deliberately absent: any attempt to canonicalise the address before counting.
Stripping Gmail's dots merges mailboxes that are genuinely separate on Exchange and
Fastmail, and `+` addressing is something real people use. So `ada+1@` does defeat
`over_quota`, and it is the per-recipient cap in services/email.py -- keyed on the inbox,
which the abuser has to name to reach -- that holds against it instead.
"""

import logging
from datetime import timedelta
from typing import Literal

from app.config import settings
from app.models import AbusePolicy, FormSubmission, abuse_policy, use_abuse_policy, utcnow

log = logging.getLogger(__name__)

# open: nothing unusual. quiet: still accepting requests, sending no email. closed: not
# accepting requests at all.
Pressure = Literal["open", "quiet", "closed"]


async def current() -> AbusePolicy:
    """The single policy row, created on first read from the environment defaults.

    ponytail: get-or-create rather than a seeded singleton, same trade-off as
    site.current() and photos.current().
    """
    row = await AbusePolicy.find_one({}) or await AbusePolicy().insert()
    # Every read refreshes the cache that pressure()/over_quota() below and
    # reputation.is_disposable/email._over_cap (both synchronous) actually consult --
    # see models.abuse_policy for why that has to be a cache rather than an await.
    use_abuse_policy(row)
    return row


async def pressure() -> Pressure:
    """How close the portal is to its hourly ceiling, across every address.

    Two stages rather than one. The emails are the amplified half -- one submission sends
    an acknowledgement plus one alert per department admin -- and they are the half that
    cannot be taken back, so they stop first while the register keeps recording. Refusing
    writes is the heavier move and waits for the ceiling proper.

    503 rather than 429 at the top, in the caller: "we are over capacity" is both true and
    says nothing about the caller, where "you have done this too often" would be a claim
    about them that is false.

    ponytail: a fixed ceiling, not a rate learned from history. A ceiling any stranger can
    trip for an hour is a self-inflicted outage if it is set anywhere near real traffic,
    which is why the default has an order of magnitude of headroom over a busy lobby.
    Narrow it once you have a month of numbers to narrow it against.
    """
    policy = abuse_policy()
    ceiling = policy.public_hourly_ceiling
    if ceiling <= 0:
        return "open"

    recent = await FormSubmission.find(
        {"source": "public", "created_at": {"$gte": utcnow() - timedelta(hours=1)}}
    ).count()

    if recent >= ceiling:
        return "closed"
    if recent >= ceiling * policy.public_ceiling_quiet_fraction:
        return "quiet"
    return "open"


async def duplicate_of(
    email: str,
    template_id: str,
    data: dict,
    *,
    department_id: str | None,
    approver_id: str | None,
    host_email: str | None = None,
) -> FormSubmission | None:
    """The request this one is a resubmission of, if it is one.

    The submit button disables itself while a request is in flight, which covers the
    common double-tap and nothing else: a lost response, a reload of a form the browser
    re-posts, or an impatient visitor on a slow connection all still arrive twice. Two
    visits, two references and two acknowledgements for one person is a wrong register
    before it is an abuse problem, so the second one is handed the first one's reference
    instead of being refused. Invisible when it works, which is the intent.

    **Everything the visitor chose is part of the key** -- the form, the answers, the
    department and person they picked, and the address they typed if they named an
    unlisted host instead. Collapsing on the address alone looks equivalent and is not,
    three times over: somebody booking Tuesday and then Wednesday, booking HR and then
    ISMS, or naming one colleague and then a different one, would be told their second
    visit was booked and would have no second visit -- and in the last case the second
    colleague is never told anyone is coming to see them. The routing is a separate
    argument rather than part of `data` because it does not live in the answers -- it is
    its own set of fields on the submission, and leaving any of them out of the
    comparison is exactly the bug this paragraph exists to stop somebody reintroducing.

    A register that silently loses a booking it confirmed is the one failure mode worth
    being paranoid about here, so when in doubt this returns None and a second row is
    written.
    """
    window = settings.public_duplicate_window_seconds
    if window <= 0:
        return None

    # The whole window, not find_one: the answers have to be compared too, and Mongo cannot
    # do that for us without depending on the key order of a stored document. The
    # per-address quota bounds how many rows can be here, so this is a handful at most.
    recent = (
        await FormSubmission.find(
            {
                "submitted_by_email": email,
                "template_id": template_id,
                "department_id": department_id,
                "requested_approver_id": approver_id,
                "requested_host_email": host_email,
                "source": "public",
                "created_at": {"$gte": utcnow() - timedelta(seconds=window)},
            }
        )
        .sort("-created_at")
        .to_list()
    )
    return next((s for s in recent if s.data == data), None)


async def over_quota(email: str) -> bool:
    """Has this address used the portal more than a visitor plausibly would?

    The window is short on purpose, and the reason is privacy rather than tuning. Refusing
    over a long window tells whoever asked that the address has requested a visit
    recently -- and "has this person been to that building" is exactly what the narrow
    public response shapes in routers/public.py exist to withhold. A ten-minute window
    leaks a fact ten minutes old, keeps the flood protection, and keeps the row count per
    address bounded.

    Only `source == "public"` counts. Reception legitimately re-registers the same
    contractor from the desk several times a week, and letting the desk's own records
    consume a visitor's quota would lock the building's most frequent guests out of the
    portal.

    ponytail: count-then-insert, so two simultaneous requests can both see room and both
    take it. Overshoot is bounded by how many requests are in flight at once -- tens on
    one worker, against a quota measured in single digits -- and the sustained flood this
    exists to stop is still stopped. A findAndModify counter document would close it, and
    would be the only transactional write in the codebase. Revisit if the register ever
    shows a burst that matters.
    """
    policy = abuse_policy()
    quota = policy.public_email_quota
    if quota <= 0:
        return False

    window = timedelta(minutes=policy.public_email_quota_minutes)
    recent = await FormSubmission.find(
        {
            "submitted_by_email": email,
            "source": "public",
            "created_at": {"$gte": utcnow() - window},
        }
    ).count()
    return recent >= quota
