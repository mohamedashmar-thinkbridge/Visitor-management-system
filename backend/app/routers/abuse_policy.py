"""Spam & abuse protection for the public portal. Super admin writes, any signed-in
user reads -- same split as every other cross-department setting.

The one difference from site-settings/notifications/photo-policy: a write here also
emails every other super admin. See models.AbusePolicy for why an editable version of
these controls needed that concession before it was safe to build at all.
"""

from fastapi import APIRouter, Depends, Request

from app.auth import current_user, require_super_admin
from app.models import (
    MAX_EMAIL_QUOTA_MINUTES,
    MAX_PUBLIC_HOURLY_CEILING,
    MAX_VISITOR_EMAIL_HOURLY_CAP,
    AbusePolicy,
    User,
    use_abuse_policy,
    utcnow,
)
from app.schemas import AbusePolicyIn, AbusePolicyOut
from app.services import abuse, audit, notify, reputation

router = APIRouter(prefix="/abuse-policy", tags=["abuse-policy"])


def _out(p: AbusePolicy) -> AbusePolicyOut:
    return AbusePolicyOut(
        public_email_quota=p.public_email_quota,
        public_email_quota_minutes=p.public_email_quota_minutes,
        visitor_email_hourly_cap=p.visitor_email_hourly_cap,
        public_hourly_ceiling=p.public_hourly_ceiling,
        public_ceiling_quiet_fraction=p.public_ceiling_quiet_fraction,
        block_disposable_email=p.block_disposable_email,
        blocked_email_domains_extra=p.blocked_email_domains_extra,
        updated_at=p.updated_at,
        updated_by_email=p.updated_by_email,
        max_email_quota_minutes=MAX_EMAIL_QUOTA_MINUTES,
        max_public_hourly_ceiling=MAX_PUBLIC_HOURLY_CEILING,
        max_visitor_email_hourly_cap=MAX_VISITOR_EMAIL_HOURLY_CAP,
    )


@router.get("", response_model=AbusePolicyOut)
async def read_policy(user: User = Depends(current_user)):
    return _out(await abuse.current())


@router.patch("", response_model=AbusePolicyOut)
async def update_policy(
    payload: AbusePolicyIn,
    request: Request,
    actor: User = Depends(require_super_admin),
):
    row = await abuse.current()
    changes = payload.model_dump(exclude_unset=True, exclude_none=True)
    for key, value in changes.items():
        setattr(row, key, value)
    row.updated_at = utcnow()
    row.updated_by_email = actor.email
    await row.save()
    # Publish it to this process -- redundant with the aliasing above, same as
    # site.update_settings, and for the same reason: stated rather than relied on.
    use_abuse_policy(row)
    # The disposable-domain block is a cached, derived set (see reputation.DOMAINS),
    # not read fresh off the policy each call -- so a change to the extra-domains
    # list needs its own republish, the same way use_abuse_policy republishes the
    # rest of this row.
    reputation.refresh()

    await audit.log(
        "abuse_policy_updated",
        "abuse_policy",
        str(row.id),
        actor=actor,
        request=request,
        **changes,
    )
    # The concession that makes this screen safe to have at all: a change made from a
    # compromised super-admin session is loud, not silent. See models.AbusePolicy.
    await notify.announce_abuse_policy_change(actor, changes)
    return _out(row)
