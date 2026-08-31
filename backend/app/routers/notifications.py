"""The notification switchboard. Super admin only, one row, two routes.

Read is open to any signed-in user so a department admin can see why they are or
are not getting request alerts; writing is the platform owner's call, like every
other cross-department setting.
"""

from fastapi import APIRouter, Depends, Request

from app.auth import current_user, require_super_admin
from app.config import settings
from app.models import NotificationSettings, User, utcnow
from app.schemas import NotificationSettingsIn, NotificationSettingsOut
from app.services import audit, notify, teams_chat

router = APIRouter(prefix="/notifications", tags=["notifications"])

# Fields a PATCH may set back to null. Everything else on this row is a bool whose
# only legitimate values are true and false, so a null there is a malformed body and
# writing it through would leave `if prefs.notify_...` quietly false forever.
#
# The office admin is the exception because clearing it is a real administrative act:
# setting one turns the unlisted-host option on for every visitor (see
# routers/public.public_portal_options), so a super admin has to be able to turn it
# back off from the same screen that turned it on. Dropping every null treated that
# as a no-op and answered 200 -- the screen said saved, the feature stayed on, and it
# only surfaced on a reload.
CLEARABLE = {"office_admin_user_id", "office_admin_email"}


def _out(s: NotificationSettings) -> NotificationSettingsOut:
    return NotificationSettingsOut(
        notify_visitor_on_request=s.notify_visitor_on_request,
        notify_visitor_on_decision=s.notify_visitor_on_decision,
        notify_department_admins=s.notify_department_admins,
        notify_super_admins=s.notify_super_admins,
        notify_host_on_checkin=s.notify_host_on_checkin,
        notify_host_email_on_request=s.notify_host_email_on_request,
        office_admin_user_id=s.office_admin_user_id,
        office_admin_email=s.office_admin_email,
        allowed_host_email_domains=s.allowed_host_email_domains,
        teams_enabled=s.teams_enabled,
        teams_host_chat_enabled=s.teams_host_chat_enabled,
        updated_at=s.updated_at,
        updated_by_email=s.updated_by_email,
        email_configured=settings.mail_provider is not None,
        teams_configured=bool(settings.teams_webhook_url),
        teams_bot_configured=teams_chat.configured(),
    )


@router.get("/settings", response_model=NotificationSettingsOut)
async def read_settings(user: User = Depends(current_user)):
    return _out(await notify.current())


@router.patch("/settings", response_model=NotificationSettingsOut)
async def update_settings(
    payload: NotificationSettingsIn,
    request: Request,
    actor: User = Depends(require_super_admin),
):
    row = await notify.current()
    changes = {
        key: value
        for key, value in payload.model_dump(exclude_unset=True).items()
        if value is not None or key in CLEARABLE
    }

    # One destination for an unlisted-host notice, never two: naming an address clears
    # the named user and vice versa. Enforced here rather than left to a precedence rule
    # downstream, because the screen would then show a super admin selected while the
    # mail quietly went somewhere else -- and every future reader of the row would have
    # to know which of the two wins.
    if changes.get("office_admin_email"):
        changes["office_admin_user_id"] = None
    elif changes.get("office_admin_user_id"):
        changes["office_admin_email"] = None

    for key, value in changes.items():
        setattr(row, key, value)
    row.updated_at = utcnow()
    row.updated_by_email = actor.email
    await row.save()

    # Audited with the values, not just the field names: "who turned the approver
    # alerts off, and when" is the question asked after a request sits unread.
    await audit.log(
        "notification_settings_updated",
        "notification_settings",
        str(row.id),
        actor=actor,
        request=request,
        **changes,
    )
    return _out(row)
