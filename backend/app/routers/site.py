"""How the site runs. Super admin writes, any signed-in user reads.

Same split as the notification switchboard and the photo policy, for the same reason:
a receptionist who wants to know when the site closes, or a department admin wondering
why a badge expired at seven, should be able to read the answer without asking the
platform owner.
"""

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.auth import current_user, require_super_admin
from app.models import SiteSettings, User, utcnow
from app.schemas import SiteSettingsIn, SiteSettingsOut
from app.services import audit, site

router = APIRouter(prefix="/site-settings", tags=["site-settings"])


def _out(s: SiteSettings) -> SiteSettingsOut:
    return SiteSettingsOut(
        org_name=s.org_name,
        site_timezone=s.site_timezone,
        site_close_time=s.site_close_time,
        default_visit_minutes=s.default_visit_minutes,
        max_visit_minutes=s.max_visit_minutes,
        max_upload_mb=s.max_upload_mb,
        session_hours=s.session_hours,
        updated_at=s.updated_at,
        updated_by_email=s.updated_by_email,
    )


@router.get("", response_model=SiteSettingsOut)
async def read_settings(user: User = Depends(current_user)):
    return _out(await site.current())


@router.patch("", response_model=SiteSettingsOut)
async def update_settings(
    payload: SiteSettingsIn,
    request: Request,
    actor: User = Depends(require_super_admin),
):
    row = await site.current()
    changes = payload.model_dump(exclude_unset=True, exclude_none=True)

    # Checked against the merged values, not the payload alone: the screen saves one card
    # at a time, so raising the default without raising the ceiling arrives as a PATCH
    # that looks fine on its own. A default above the ceiling would silently hand every
    # visitor more time than an approver is allowed to grant.
    #
    # Merged into locals rather than onto `row` first, because `row` *is* the object the
    # process reads its live settings from -- assigning before the check would leave a
    # refused value in force until the next read.
    new_default = changes.get("default_visit_minutes", row.default_visit_minutes)
    new_max = changes.get("max_visit_minutes", row.max_visit_minutes)
    if new_default > new_max:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"The default visit length ({new_default} min) cannot be longer than the "
            f"maximum ({new_max} min). Raise the maximum first.",
        )

    for key, value in changes.items():
        setattr(row, key, value)
    row.updated_at = utcnow()
    row.updated_by_email = actor.email
    await row.save()
    # Publish it to this process. Redundant today -- `row` is the object site.current()
    # already cached, so mutating it above updated the cache too -- and stated anyway,
    # because "the new closing time takes effect" should not rest on that aliasing
    # holding true the next time somebody edits this function.
    site.use_site(row)

    # Audited with the values: "who moved closing time, and when" is the question asked
    # after a visitor was stamped out earlier than anyone expected.
    await audit.log(
        "site_settings_updated",
        "site_settings",
        str(row.id),
        actor=actor,
        request=request,
        **changes,
    )
    return _out(row)
