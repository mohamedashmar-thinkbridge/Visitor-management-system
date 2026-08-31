"""Photo size and retention policy. Super admin writes, any signed-in user reads.

Same split as the notification switchboard, for the same reason: a department admin
whose visitor's photograph has vanished should be able to see the window it was deleted
under without needing the platform owner to read it out to them.
"""

from fastapi import APIRouter, Depends, Request

from app.auth import current_user, require_super_admin
from app.models import (
    MAX_PHOTO_KB_CEILING,
    MAX_RETENTION_DAYS,
    MIN_RETENTION_DAYS,
    PhotoPolicy,
    User,
    utcnow,
)
from app.schemas import PhotoPolicyIn, PhotoPolicyOut
from app.services import audit, photos

router = APIRouter(prefix="/photo-policy", tags=["photo-policy"])


def _out(p: PhotoPolicy) -> PhotoPolicyOut:
    return PhotoPolicyOut(
        retention_days=p.retention_days,
        max_photo_kb=p.max_photo_kb,
        require_face=p.require_face,
        purge_enabled=p.purge_enabled,
        last_purge_at=p.last_purge_at,
        last_purge_count=p.last_purge_count,
        updated_at=p.updated_at,
        updated_by_email=p.updated_by_email,
        max_photo_kb_ceiling=MAX_PHOTO_KB_CEILING,
        min_retention_days=MIN_RETENTION_DAYS,
        max_retention_days=MAX_RETENTION_DAYS,
    )


@router.get("", response_model=PhotoPolicyOut)
async def read_policy(user: User = Depends(current_user)):
    return _out(await photos.current())


@router.patch("", response_model=PhotoPolicyOut)
async def update_policy(
    payload: PhotoPolicyIn,
    request: Request,
    actor: User = Depends(require_super_admin),
):
    row = await photos.current()
    changes = payload.model_dump(exclude_unset=True, exclude_none=True)
    for key, value in changes.items():
        setattr(row, key, value)
    row.updated_at = utcnow()
    row.updated_by_email = actor.email
    await row.save()

    # Audited with the values. Shortening the retention window destroys personal data
    # on the next sweep, so "who set it to 7 days, and when" is the question a data
    # protection request actually asks.
    await audit.log(
        "photo_policy_updated",
        "photo_policy",
        str(row.id),
        actor=actor,
        request=request,
        **changes,
    )
    return _out(row)


@router.post("/purge", response_model=PhotoPolicyOut)
async def purge_now(request: Request, actor: User = Depends(require_super_admin)):
    """Run the retention sweep immediately, instead of waiting for the daily one.

    Here because a policy nobody can watch work is a policy nobody trusts: this is how
    a super admin confirms the window is real, and how an operator satisfies a deletion
    request today rather than within 24 hours.

    Runs both halves, because an operator answering a deletion request means "delete this
    person's photograph", and a photograph abandoned at the upload step is one nothing has
    a record of -- it would survive a sweep that only walked the register.
    """
    deleted = await photos.purge_due()
    orphans = await photos.purge_orphans()
    await audit.log(
        "photos_purge_requested",
        "photo_policy",
        actor=actor,
        request=request,
        blobs_deleted=deleted,
        orphans_deleted=orphans,
    )
    return _out(await photos.current())
