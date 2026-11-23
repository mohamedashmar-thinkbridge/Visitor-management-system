from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from app.auth import current_user, require_super_admin
from app.models import FieldDef, FormStatus, FormTemplate, HostRule, User, utcnow
from app.schemas import FormTemplateIn, FormTemplateOut, FormTemplateUpdateIn
from app.services import audit
from app.validation import pattern_problem

router = APIRouter(prefix="/forms", tags=["forms"])


def _out(t: FormTemplate) -> FormTemplateOut:
    return FormTemplateOut(
        id=str(t.id),
        name=t.name,
        slug=t.slug,
        description=t.description,
        status=t.status,
        is_public=t.is_public,
        fields=sorted(t.fields, key=lambda f: f.order),
        host_rules=t.host_rules,
        created_at=t.created_at,
        updated_at=t.updated_at,
    )


def _check_host_rules(rules: list[HostRule], fields: list[FieldDef]) -> None:
    """A rule must watch a dropdown on this form and name one of its options -- a typo
    here would silently never match, leaving the picker unrestricted."""
    dropdowns = {f.key: f.options for f in fields if f.type == "dropdown"}
    for rule in rules:
        if rule.field not in dropdowns:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                f'Host rule: "{rule.field}" is not a dropdown on this form',
            )
        if rule.equals not in dropdowns[rule.field]:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                f'Host rule: "{rule.equals}" is not an option of "{rule.field}"',
            )


def _check_keys(fields: list[FieldDef]) -> None:
    """Duplicate keys would silently overwrite answers -- reject at the boundary."""
    seen: set[str] = set()
    for field in fields:
        if field.key in seen:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Duplicate field key: {field.key}")
        seen.add(field.key)
        if field.regex and (problem := pattern_problem(field.regex)):
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, f"Pattern for '{field.label}' {problem}"
            )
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

    # show_if references, checked after the pass above so a condition may name a
    # field that appears later in the template. A dangling reference hides the field
    # on every submission, which is a broken form nobody would notice until a
    # visitor could not fill it in.
    keys = {field.key for field in fields}
    for field in fields:
        if field.show_if is None:
            continue
        if field.show_if.field not in keys:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                f"'{field.label}' is shown conditionally on '{field.show_if.field}', "
                "which is not a field on this form",
            )
        if field.show_if.field == field.key:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, f"'{field.label}' cannot depend on itself"
            )


def _check_public_email(template: FormTemplate, fields: list[FieldDef]) -> None:
    """The live visitor form must have a required email field. Refuse to make one live
    without it.

    `fields` is passed in rather than read off `template`, because update_form assigns the
    request's raw dicts onto the document and pydantic does not re-parse on assignment --
    so template.fields is a list of dicts there and typed FieldDefs everywhere else.

    Not a form-design opinion. Everything that limits abuse of the public portal is keyed
    on the address the visitor gave -- the per-address quota, the duplicate collapse, the
    disposable-domain refusal, the per-recipient mail cap -- and all of them are reached
    through `first_value(..., "email")`, which returns None when no email-typed field holds
    a value. Remove the field and every one of those checks starts matching nothing, with
    no error, no log line and no visible change: the portal simply stops being protected.

    A silent no-op is the worst failure a control can have, so it is converted into a loud
    one here, at the single moment a human is looking at the screen. The acknowledgement
    email and the badge need the address anyway; without it the visitor gets neither.
    """
    if not (template.is_public and template.status == "published"):
        return
    if not any(f.type == "email" and f.required for f in fields):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "The public visitor form needs a required email field. The badge and the "
            "acknowledgement are emailed to the visitor, and the portal's abuse limits "
            "are counted per address.",
        )


@router.get("", response_model=list[FormTemplateOut])
async def list_forms(
    status_filter: FormStatus | None = Query(default=None, alias="status"),
    user: User = Depends(current_user),
):
    # Receptionists only ever see what they are allowed to fill in. Department
    # admins do not build forms but do fill them in, so they get the same view.
    effective = status_filter if user.role == "super_admin" else "published"
    query = FormTemplate.find(FormTemplate.status == effective) if effective else FormTemplate.find_all()
    return [_out(t) for t in await query.sort("+name").to_list()]


@router.get("/{form_id}", response_model=FormTemplateOut)
async def get_form(form_id: str, user: User = Depends(current_user)):
    try:
        template = await FormTemplate.get(form_id)
    except Exception:  # noqa: BLE001 -- malformed ObjectId in the path
        template = None
    if template is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Form not found")
    if user.role != "super_admin" and template.status != "published":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Form not found")
    return _out(template)


@router.post("", response_model=FormTemplateOut, status_code=status.HTTP_201_CREATED)
async def create_form(
    payload: FormTemplateIn, request: Request, actor: User = Depends(require_super_admin)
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
    actor: User = Depends(require_super_admin),
):
    template = await FormTemplate.get(form_id)
    if template is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Form not found")
    if template.status == "archived":
        raise HTTPException(status.HTTP_409_CONFLICT, "Archived forms cannot be edited")

    changes = payload.model_dump(exclude_unset=True)
    changes.pop("host_rules", None)  # assigned below as models, not the dicts model_dump makes
    if changes.get("fields") is not None:
        _check_keys(payload.fields)
    # Against the state this save would leave behind: rules and fields can each be the
    # half of the pair this request changes.
    rules = payload.host_rules if payload.host_rules is not None else template.host_rules
    _check_host_rules(rules, payload.fields if payload.fields is not None else template.fields)
    template.host_rules = rules
    for key, value in changes.items():
        setattr(template, key, value)
    # Against the state this save would leave behind, not the one it started from: the
    # break is "is_public with no email field", and either half of that pair can be the
    # half this request changes.
    _check_public_email(
        template, payload.fields if changes.get("fields") is not None else template.fields
    )
    template.updated_at = utcnow()
    await template.save()

    # Exactly one form can be the public one. Enforced by clearing the others
    # rather than rejecting the change: "make this the visitor form" is what the
    # admin means, and an error telling them to go and untick the old one first is
    # a chore, not a safeguard.
    if changes.get("is_public"):
        await FormTemplate.find(
            {"is_public": True, "_id": {"$ne": template.id}}
        ).update({"$set": {"is_public": False}})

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
async def publish_form(form_id: str, request: Request, actor: User = Depends(require_super_admin)):
    template = await FormTemplate.get(form_id)
    if template is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Form not found")
    if not template.fields:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Cannot publish a form with no fields")
    template.status = "published"
    _check_public_email(template, template.fields)
    template.updated_at = utcnow()
    await template.save()
    await audit.log("form_published", "form_template", str(template.id), actor=actor, request=request)
    return _out(template)


@router.post("/{form_id}/archive", response_model=FormTemplateOut)
async def archive_form(form_id: str, request: Request, actor: User = Depends(require_super_admin)):
    template = await FormTemplate.get(form_id)
    if template is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Form not found")
    template.status = "archived"
    template.updated_at = utcnow()
    await template.save()
    await audit.log("form_archived", "form_template", str(template.id), actor=actor, request=request)
    return _out(template)
