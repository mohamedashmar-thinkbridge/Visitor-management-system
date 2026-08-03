from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from app.auth import current_user, require_admin
from app.models import FieldDef, FormStatus, FormTemplate, User, utcnow
from app.schemas import FormTemplateIn, FormTemplateOut, FormTemplateUpdateIn
from app.services import audit

router = APIRouter(prefix="/forms", tags=["forms"])


def _out(t: FormTemplate) -> FormTemplateOut:
    return FormTemplateOut(
        id=str(t.id),
        name=t.name,
        slug=t.slug,
        description=t.description,
        status=t.status,
        fields=sorted(t.fields, key=lambda f: f.order),
        created_at=t.created_at,
        updated_at=t.updated_at,
    )


def _check_keys(fields: list[FieldDef]) -> None:
    """Duplicate keys would silently overwrite answers -- reject at the boundary."""
    seen: set[str] = set()
    for field in fields:
        if field.key in seen:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Duplicate field key: {field.key}")
        seen.add(field.key)
        if field.type == "dropdown" and not field.options:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, f"Dropdown '{field.label}' needs at least one option"
            )
        if field.type == "group":
            if not field.fields:
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST, f"Group '{field.label}' needs at least one field"
                )
            if any(sub.type == "group" for sub in field.fields):
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST, "Groups cannot be nested inside groups"
                )
            _check_keys(field.fields)


@router.get("", response_model=list[FormTemplateOut])
async def list_forms(
    status_filter: FormStatus | None = Query(default=None, alias="status"),
    user: User = Depends(current_user),
):
    # Receptionists only ever see what they are allowed to fill in.
    effective = status_filter if user.role == "admin" else "published"
    query = FormTemplate.find(FormTemplate.status == effective) if effective else FormTemplate.find_all()
    return [_out(t) for t in await query.sort("+name").to_list()]


@router.get("/{form_id}", response_model=FormTemplateOut)
async def get_form(form_id: str, user: User = Depends(current_user)):
    template = await FormTemplate.get(form_id)
    if template is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Form not found")
    if user.role != "admin" and template.status != "published":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Form not found")
    return _out(template)


@router.post("", response_model=FormTemplateOut, status_code=status.HTTP_201_CREATED)
async def create_form(
    payload: FormTemplateIn, request: Request, actor: User = Depends(require_admin)
):
    _check_keys(payload.fields)
    if await FormTemplate.find_one(FormTemplate.slug == payload.slug):
        raise HTTPException(status.HTTP_409_CONFLICT, "A form with that slug already exists")

    template = await FormTemplate(
        **payload.model_dump(), created_by=str(actor.id)
    ).insert()
    await audit.log("form_created", "form_template", str(template.id), actor=actor, request=request)
    return _out(template)


@router.patch("/{form_id}", response_model=FormTemplateOut)
async def update_form(
    form_id: str,
    payload: FormTemplateUpdateIn,
    request: Request,
    actor: User = Depends(require_admin),
):
    template = await FormTemplate.get(form_id)
    if template is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Form not found")
    if template.status == "archived":
        raise HTTPException(status.HTTP_409_CONFLICT, "Archived forms cannot be edited")

    changes = payload.model_dump(exclude_unset=True)
    if changes.get("fields") is not None:
        _check_keys(payload.fields)
    for key, value in changes.items():
        setattr(template, key, value)
    template.updated_at = utcnow()
    await template.save()

    # Editing a published form is safe here only because submissions carry their
    # own field snapshot -- see FormSubmission.template_snapshot.
    await audit.log(
        "form_updated",
        "form_template",
        str(template.id),
        actor=actor,
        request=request,
        was_published=template.status == "published",
    )
    return _out(template)


@router.post("/{form_id}/publish", response_model=FormTemplateOut)
async def publish_form(form_id: str, request: Request, actor: User = Depends(require_admin)):
    template = await FormTemplate.get(form_id)
    if template is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Form not found")
    if not template.fields:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Cannot publish a form with no fields")
    template.status = "published"
    template.updated_at = utcnow()
    await template.save()
    await audit.log("form_published", "form_template", str(template.id), actor=actor, request=request)
    return _out(template)


@router.post("/{form_id}/archive", response_model=FormTemplateOut)
async def archive_form(form_id: str, request: Request, actor: User = Depends(require_admin)):
    template = await FormTemplate.get(form_id)
    if template is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Form not found")
    template.status = "archived"
    template.updated_at = utcnow()
    await template.save()
    await audit.log("form_archived", "form_template", str(template.id), actor=actor, request=request)
    return _out(template)
