"""The email screen: what the messages say, and what happened to each one sent.

Super admin only, both halves, and unlike the rest of the Settings page nothing here is
shown read-only to a department admin. The templates are the words this organisation
sends under its own name, and the log is a list of every recipient address the platform
has written to -- which is personal data about visitors, not a policy value somebody came
to look up.

Two things are deliberately not offered. There is no route to edit or delete a log row:
it is a record of what the transport did, and an operator who can rewrite it cannot use
it to answer "was this actually sent". And a template save is validated rather than
trusted -- see services/mail_templates.problems for why a typo has to be caught while
somebody is standing there to be told.
"""

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from app.auth import require_super_admin
from app.models import MailTemplate, User, utcnow
from app.schemas import MailLogPage, MailLogRow, MailTemplateIn, MailTemplateOut
from app.services import audit, mail_templates, maillog

router = APIRouter(prefix="/mail", tags=["mail"])


def _out(builtin: mail_templates.Builtin, row: MailTemplate | None) -> MailTemplateOut:
    """One template as the screen needs it: what is live, what shipped, and the
    placeholders it may use.

    The built-in copy is returned alongside the override rather than only when there is
    none, so the editor can offer "revert" without a second round trip and can show what
    was changed away from.
    """
    return MailTemplateOut(
        key=builtin.key,
        label=builtin.label,
        audience=builtin.audience,
        description=builtin.description,
        subject=row.subject if row else builtin.subject,
        heading=row.heading if row else builtin.heading,
        body=row.body if row else builtin.body,
        default_subject=builtin.subject,
        default_heading=builtin.heading,
        default_body=builtin.body,
        placeholders=list(builtin.placeholders),
        required=list(builtin.required),
        blocks=[name for name in builtin.placeholders if name in mail_templates.BLOCKS],
        is_customised=row is not None,
        updated_at=row.updated_at if row else None,
        updated_by_email=row.updated_by_email if row else None,
    )


@router.get("/templates", response_model=list[MailTemplateOut])
async def list_templates(_: User = Depends(require_super_admin)):
    """Every email this platform sends, in the order a visit happens."""
    saved = await mail_templates.overrides()
    return [_out(builtin, saved.get(builtin.key)) for builtin in mail_templates.BUILTINS]


@router.put("/templates/{key}", response_model=MailTemplateOut)
async def save_template(
    key: str,
    payload: MailTemplateIn,
    request: Request,
    actor: User = Depends(require_super_admin),
):
    builtin = mail_templates.BY_KEY.get(key)
    if builtin is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such email")

    if found := mail_templates.problems(
        builtin, payload.subject, payload.heading, payload.body
    ):
        # 422 with the whole list, not the first one: somebody rewriting a template has
        # usually made two mistakes, and fixing them one round trip at a time is how a
        # person gives up and pastes the default back.
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, " ".join(found))

    row = await MailTemplate.find_one(MailTemplate.key == key)
    if row is None:
        row = MailTemplate(key=key, subject="", heading="", body="")
    row.subject = payload.subject
    row.heading = payload.heading
    row.body = payload.body
    row.updated_at = utcnow()
    row.updated_by_email = actor.email
    await row.save()

    # Audited with the text. These are the words this organisation sends to visitors
    # under its own name, so "who changed the approval email, and to what" is a question
    # that gets asked after somebody receives something odd.
    await audit.log(
        "mail_template_updated",
        "mail_template",
        key,
        actor=actor,
        request=request,
        subject=payload.subject,
        heading=payload.heading,
        body=payload.body,
    )
    return _out(builtin, row)


@router.delete("/templates/{key}", response_model=MailTemplateOut)
async def revert_template(
    key: str, request: Request, actor: User = Depends(require_super_admin)
):
    """Back to the copy the platform ships. A delete rather than a restore, because the
    built-in lives in code -- so reverting picks up whatever the current release says
    rather than a snapshot of the defaults taken when the override was made."""
    builtin = mail_templates.BY_KEY.get(key)
    if builtin is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such email")

    row = await MailTemplate.find_one(MailTemplate.key == key)
    if row is not None:
        await row.delete()
        await audit.log(
            "mail_template_reverted", "mail_template", key, actor=actor, request=request
        )
    return _out(builtin, None)


@router.get("/log", response_model=MailLogPage)
async def read_log(
    _: User = Depends(require_super_admin),
    status_filter: str | None = Query(None, alias="status"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
):
    """Every message the platform tried to send, newest first.

    `status` narrows to one of queued/sent/failed/skipped. The counts come back whatever
    the filter is, because the tiles they feed are how somebody notices there are
    failures at all -- computing them from the filtered page would make the "failed" tile
    read zero as soon as you filtered to "sent".
    """
    if status_filter and status_filter not in ("queued", "sent", "failed", "skipped"):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Unknown status")

    rows, total = await maillog.recent(status_filter, page_size, (page - 1) * page_size)
    counts = await maillog.counts()
    return MailLogPage(
        items=[
            MailLogRow(
                id=str(row.id),
                to=row.to,
                cc=row.cc,
                subject=row.subject,
                template_key=row.template_key,
                provider=row.provider,
                status=row.status,
                error=row.error,
                attachments=row.attachments,
                at=row.at,
                settled_at=row.settled_at,
            )
            for row in rows
        ],
        total=total,
        page=page,
        page_size=page_size,
        counts=counts,
    )
