"""Idempotent seed: first super admin, the starter departments, and the built-in
Visitor Registration template.

Safe to re-run after an upgrade -- it is also the migration path onto the
three-role model, promoting the original seeded admin to super_admin.

    uv run python -m app.seed
"""

import asyncio

from app.auth import hash_password
from app.config import settings
from app.db import close_db, init_db
from app.models import Department, FieldDef, FormTemplate, ShowIf, User

# Starter set. A super admin adds the rest from the Departments screen; these are
# just enough for the platform to be usable the minute it comes up.
DEPARTMENTS = [
    ("HR", "hr", "People, recruitment and interviews."),
    ("ISMS", "isms", "Information security and compliance visits."),
    ("SDLC", "sdlc", "Engineering and delivery."),
]

# Shown under "Request a visit" on the public portal, so it is addressed to the
# visitor rather than to whoever is on the desk.
PUBLIC_FORM_DESCRIPTION = (
    "Tell us who you are and pick the person you are visiting. Their department reviews "
    "the request and emails your badge."
)

# Earlier copy, superseded when the department picker became a single Host dropdown --
# the visitor no longer chooses a department, so "the department you choose" was a lie.
# Matched exactly so the migration replaces this and nothing an admin has written.
_ROUTED_BY_DEPARTMENT_DESCRIPTION = (
    "Tell us who you are and who you are visiting. The department you choose reviews "
    "the request and emails your badge."
)

# One "what exactly are you carrying" gate + group per category. Gadgets covers
# laptop/tablet/camera-and-similar under one question and one two-field row (Brand &
# Model, Serial Number) -- reception doesn't need three separate yes/no taps to learn
# a visitor has a laptop, a tablet and a camera, just a place to list each one.
# Storage stays its own question: a USB stick or pen drive is a data-exfiltration
# concern a laptop isn't, and conflating the two would bury it in the gadgets list.
#
# No defaults on either gate. Pre-ticking "No" saves the empty-handed visitor a tap
# and costs a real declaration: somebody skimming would submit "No" with a laptop in
# their bag. Required with no default forces an actual answer.
GADGETS_FIELD = FieldDef(
    key="has_gadgets", type="boolean", label="Do you carry any gadgets?",
    required=True, order=12,
    description="Laptop, tablet, camera or similar. Reception checks it in on "
                 "arrival and back out when you leave.",
)
GADGETS_GROUP = FieldDef(
    key="gadgets", type="group", label="Gadgets", order=13, max_items=5,
    # Answering "yes" has to mean at least one entry, or the declaration says
    # nothing and reception has nothing to check belongings against.
    required=True,
    description="Each gadget you are bringing on site.",
    show_if=ShowIf(field="has_gadgets", equals=True),
    fields=[
        FieldDef(key="gadget_type", type="text", label="Gadget Type", required=True,
                 max_length=60, order=1, placeholder="e.g. Laptop, Tablet, Camera"),
        FieldDef(key="model_name", type="text", label="Model Name", required=True,
                 max_length=100, order=2, placeholder="e.g. Dell XPS 13"),
        FieldDef(key="serial_number", type="text", label="Serial Number", max_length=80, order=3),
    ],
)
STORAGE_GATE_FIELD = FieldDef(
    key="has_storage_device", type="boolean",
    label="Do you have any storage device?", required=True, order=14,
    description="USB stick, pen drive, external hard drive, memory card.",
)
STORAGE_GROUP = FieldDef(
    key="storage_devices", type="group", label="Storage device details", order=15, max_items=5,
    required=True,
    description="Anything that can carry data in or out of the building.",
    show_if=ShowIf(field="has_storage_device", equals=True),
    fields=[
        FieldDef(key="type_capacity", type="text", label="Type & Capacity", required=True,
                 max_length=60, order=1, placeholder="e.g. Pen drive, 64 GB"),
        FieldDef(key="serial_number", type="text", label="Serial Number", max_length=80, order=2),
    ],
)
ELECTRONICS_FIELDS = [GADGETS_FIELD, GADGETS_GROUP, STORAGE_GATE_FIELD, STORAGE_GROUP]

# The gate -> details pairing, in the order the visitor meets them. The migration
# below and the tests both read this rather than re-listing the keys.
ELECTRONICS_PAIRS = [
    ("has_gadgets", "gadgets"),
    ("has_storage_device", "storage_devices"),
]

# Asked once, on the form, because it is the visitor who knows whether they will be
# stepping out -- and because it changes what the badge is worth: a single-entry badge
# is good for the minutes the approver allows, a multiple-entry one for the rest of the
# working day. Named as a constant so the migration below can add it to a template that
# predates it without re-listing every field.
MULTIPLE_ENTRY_FIELD = FieldDef(
    key="multiple_entry",
    type="boolean",
    label="Do you need multiple entries today?",
    required=True,
    order=7,
    description=(
        "No: a single badge for one visit. Yes: check in and out as many times as "
        f"you need, until the site closes at {settings.site_close_time}."
    ),
)

# Free-text elaboration when Purpose of Visit is "Other" -- the dropdown option exists
# so a visitor is never blocked from submitting, but "Other" alone tells the approver
# nothing. Ordered right after Purpose so the box that only appears for that one answer
# sits next to the question that reveals it.
PURPOSE_OTHER_FIELD = FieldDef(
    key="purpose_other", type="text", label="Please specify", required=True,
    max_length=200, order=6, placeholder="Tell us the purpose of your visit",
    show_if=ShowIf(field="purpose", equals="Other"),
)

VISITOR_FIELDS = [
    FieldDef(key="visitor_name", type="text", label="Visitor Name", required=True,
             placeholder="Full name", min_length=2, max_length=120, order=1),
    FieldDef(key="email", type="email", label="Email", required=True,
             placeholder="name@company.com", order=2,
             description="The badge and acknowledgement are sent here."),
    FieldDef(key="phone", type="phone", label="Phone", required=True,
             placeholder="98765 43210", order=3),
    FieldDef(key="company", type="text", label="Company", max_length=120, order=4),
    FieldDef(key="purpose", type="dropdown", label="Purpose of Visit", required=True, order=5,
             options=["Meeting", "Interview", "Delivery", "Maintenance",
                      "Audit", "Training", "Other"]),
    PURPOSE_OTHER_FIELD,
    MULTIPLE_ENTRY_FIELD,
    # No `host` field. The host *is* the department admin the visitor picks, and the
    # portal's one Host dropdown sets department_id and requested_approver_id from
    # that choice -- so asking for the name as free text as well would be the same
    # question twice, once unvalidated.
    #
    # No free-text "Description"/notes field either -- Purpose of Visit plus the
    # Other/purpose_other follow-up already captures why the visitor is here.
    FieldDef(key="visit_date", type="date", label="Visit Date", required=True, order=9),
    FieldDef(key="visit_time", type="time", label="Visit Time", required=True, order=10),
    FieldDef(key="visitor_photo", type="image", label="Visitor Photo", order=11,
             description="Printed on the badge."),
    *ELECTRONICS_FIELDS,
]


# The Phase 1 description, which was addressed to whoever was on the desk. Matched
# exactly so the migration below replaces that copy and nothing an admin has written.
_PHASE1_DESCRIPTION = "Register a visitor at reception and request approval."


def _migrate_public_form(template: FormTemplate) -> list[str]:
    """Bring the built-in template up to the current shape. Returns what it changed.

    Every step is guarded on the specific old state, so re-running is a no-op and an
    admin's own edits are never clobbered.
    """
    changed: list[str] = []

    if not template.is_public:
        template.is_public = True
        changed.append("flagged public")

    if template.description in (
        None,
        "",
        _PHASE1_DESCRIPTION,
        _ROUTED_BY_DEPARTMENT_DESCRIPTION,
    ):
        if template.description != PUBLIC_FORM_DESCRIPTION:
            template.description = PUBLIC_FORM_DESCRIPTION
            changed.append("description now points at the Host dropdown")

    if _drop_free_text_host(template):
        changed.append("free-text Host removed -- the Host dropdown routes the request")

    if _split_electronics_by_device(template):
        changed.append("electronics split into gadgets / storage")

    if _add_multiple_entry(template):
        changed.append("multiple-entry question added")

    if _reword_multiple_entry(template):
        changed.append("multiple-entry question reworded")

    if _add_purpose_other(template):
        changed.append("purpose-other follow-up added")

    if _consolidate_gadgets(template):
        changed.append("laptop / tablet / other-electronics folded into one Gadgets question")

    if _shrink_storage_device_fields(template):
        changed.append("storage device details cut down to two fields")

    if _split_gadget_identity(template):
        changed.append("gadget Brand & Model split into Gadget Type and Model Name")

    if _drop_description_field(template):
        changed.append("free-text Description/notes field removed")

    if _update_phone_placeholder(template):
        changed.append("phone placeholder dropped +91 -- it is now a fixed prefix, not typed text")

    return changed


def _add_multiple_entry(template: FormTemplate) -> bool:
    """Add the multiple-entry question to a template that predates it.

    Guarded on the key alone, not the type: if an admin has already built their own
    `multiple_entry` field, theirs is the one `visits.is_multi_entry` will read, and
    quietly adding a second would give the visitor the same question twice.
    """
    if any(f.key == MULTIPLE_ENTRY_FIELD.key for f in template.fields):
        return False
    # Ordered past everything already there, not at the constant's own order. On the
    # built-in form order 6 puts it just after Purpose; on a template somebody else
    # built, that same number drops it into the middle of whatever occupies 5 and 7 --
    # it landed between the laptop and tablet questions on the legacy form.
    last = max((f.order for f in template.fields), default=0)
    template.fields.append(MULTIPLE_ENTRY_FIELD.model_copy(update={"order": last + 1}))
    return True


_OLD_MULTIPLE_ENTRY_LABEL = "Will you need to come and go during the day?"


def _reword_multiple_entry(template: FormTemplate) -> bool:
    """Replace the original badge-mechanics phrasing with a direct question.

    Guarded on the label still matching the original text exactly, so an admin who
    has already rewritten this copy in the builder keeps their own wording.
    """
    field = next((f for f in template.fields if f.key == MULTIPLE_ENTRY_FIELD.key), None)
    if field is None or field.label != _OLD_MULTIPLE_ENTRY_LABEL:
        return False
    field.label = MULTIPLE_ENTRY_FIELD.label
    field.description = MULTIPLE_ENTRY_FIELD.description
    return True


def _add_purpose_other(template: FormTemplate) -> bool:
    """Add the free-text follow-up for "Purpose of Visit: Other" to a template that
    predates it, seated immediately after Purpose rather than appended at the end --
    the box that only appears when Purpose is "Other" has to sit next to the question
    that reveals it, or a visitor who picks Other meets an unrelated blank field
    somewhere else on the page.

    Guarded on the key alone: if an admin has already built their own
    `purpose_other` field, theirs is the one `visible()` reads.
    """
    if any(f.key == PURPOSE_OTHER_FIELD.key for f in template.fields):
        return False
    purpose = next((f for f in template.fields if f.key == "purpose"), None)
    if purpose is None:
        return False  # no Purpose field on this template -- nothing to hang it off
    for f in template.fields:
        if f.order > purpose.order:
            f.order += 1
    template.fields.append(PURPOSE_OTHER_FIELD.model_copy(update={"order": purpose.order + 1}))
    return True


def _consolidate_gadgets(template: FormTemplate) -> bool:
    """Fold has_laptop/laptops, has_tablet/tablets and has_other_electronics/
    other_electronics into one has_gadgets/gadgets pair.

    Guarded on the old `has_laptop` gate being present *and* `has_gadgets` being
    absent, so a re-seed is a no-op and an admin who has already reworked this
    survives it. Existing submissions are untouched: each one carries the
    template_snapshot it was filled in against, so an old record -- pending or
    already decided -- still renders and approves off its own four-question shape.
    """
    if not any(f.key == "has_laptop" for f in template.fields):
        return False
    if any(f.key == GADGETS_FIELD.key for f in template.fields):
        return False

    dropped = {"has_laptop", "laptops", "has_tablet", "tablets",
               "has_other_electronics", "other_electronics"}
    template.fields = [f for f in template.fields if f.key not in dropped]

    base = max((f.order for f in template.fields), default=0)
    first = min(f.order for f in (GADGETS_FIELD, GADGETS_GROUP))
    template.fields += [
        f.model_copy(update={"order": base + 1 + f.order - first})
        for f in (GADGETS_FIELD, GADGETS_GROUP)
    ]
    return True


def _shrink_storage_device_fields(template: FormTemplate) -> bool:
    """Cut storage_devices from four child fields to two: replace device_type and
    capacity with one free-text Type & Capacity, and drop quantity. serial_number,
    and anything an admin added of their own inside this group, keep their place.

    Guarded on `device_type` being present among the group's children -- not on
    has_laptop/has_gadgets -- so this fires independently of the gadgets
    consolidation, and a template that already lacks device_type (already migrated,
    or an admin's own reshaping) is left alone.
    """
    storage = next((f for f in template.fields if f.key == "storage_devices"), None)
    if storage is None:
        return False
    if not any(c.key == "device_type" for c in storage.fields):
        return False

    dropped = {"device_type", "capacity", "quantity"}
    kept = [c.model_copy(update={"order": c.order + 1})
            for c in storage.fields if c.key not in dropped]
    storage.fields = [
        FieldDef(key="type_capacity", type="text", label="Type & Capacity", required=True,
                 max_length=60, order=1, placeholder="e.g. Pen drive, 64 GB"),
        *kept,
    ]
    return True


def _split_gadget_identity(template: FormTemplate) -> bool:
    """Split the gadgets group's `brand_model` child into `gadget_type` and
    `model_name` -- one combined "Brand & Model" box read as two different
    questions and visitors typed the type into it as often as the model.

    Guarded on `brand_model` being present among the group's children, so a
    re-seed is a no-op and an admin's own reshaping is left alone. Existing
    submissions are untouched: each carries the template_snapshot it was filled
    in against, so an old record still renders its old two-field row.
    """
    gadgets = next((f for f in template.fields if f.key == "gadgets"), None)
    if gadgets is None:
        return False
    if not any(c.key == "brand_model" for c in gadgets.fields):
        return False

    kept = [c.model_copy(update={"order": c.order + 2})
            for c in gadgets.fields if c.key != "brand_model"]
    gadgets.fields = [
        FieldDef(key="gadget_type", type="text", label="Gadget Type", required=True,
                 max_length=60, order=1, placeholder="e.g. Laptop, Tablet, Camera"),
        FieldDef(key="model_name", type="text", label="Model Name", required=True,
                 max_length=100, order=2, placeholder="e.g. Dell XPS 13"),
        *kept,
    ]
    return True


def _drop_description_field(template: FormTemplate) -> bool:
    """Remove the seeded free-text `description` ("Notes") field. Purpose of Visit,
    plus the purpose_other follow-up, already says why the visitor is here -- a
    second open-ended box asked nothing a visitor hadn't already answered.

    Guarded on the type as well as the key so a `description` field an admin
    built for some other purpose is left alone.
    """
    field = next((f for f in template.fields if f.key == "description" and f.type == "textarea"), None)
    if field is None:
        return False
    template.fields.remove(field)
    return True


def _update_phone_placeholder(template: FormTemplate) -> bool:
    """The Phone field's input now renders a fixed "+91" prefix beside the box (see
    PhoneControl in frontend/components/field-registry.tsx), so a placeholder that
    still includes "+91" doubles it up on screen.

    Guarded on the placeholder still matching the original text exactly, so an admin
    who has already rewritten it keeps their own wording.
    """
    field = next((f for f in template.fields if f.key == "phone" and f.type == "phone"), None)
    if field is None or field.placeholder != "+91 98765 43210":
        return False
    field.placeholder = "98765 43210"
    return True


def _drop_free_text_host(template: FormTemplate) -> bool:
    """Remove the seeded `host` text field. The Host dropdown on the portal is the
    same question, answered against real department admins.

    Guarded on the type as well as the key so a `host` field an admin built for some
    other purpose -- a dropdown of meeting rooms, say -- is left alone.
    """
    host = next((f for f in template.fields if f.key == "host" and f.type == "text"), None)
    if host is None:
        return False
    template.fields.remove(host)
    return True


def _split_electronics_by_device(template: FormTemplate) -> bool:
    """Replace the single Electronic Items group with the four per-device sections.

    Guarded on the old group being present *and* the new gates being absent, so a
    re-seed is a no-op and an admin who has already reworked this survives it.
    Existing submissions are untouched: each one carries the template_snapshot it was
    filled in against, so an old record still renders its old Electronic Items rows.
    """
    old_keys = {"has_electronics", "electronic_items"}
    if not any(f.key == "electronic_items" for f in template.fields):
        return False
    if any(f.key == GADGETS_FIELD.key for f in template.fields):
        return False

    template.fields = [f for f in template.fields if f.key not in old_keys]
    # Append after whatever is left rather than reusing the old slots: an admin may
    # have added fields of their own below the electronics block, and shuffling them
    # is not this migration's business.
    base = max((f.order for f in template.fields), default=0)
    first = min(f.order for f in ELECTRONICS_FIELDS)
    template.fields += [
        f.model_copy(update={"order": base + 1 + f.order - first}) for f in ELECTRONICS_FIELDS
    ]
    return True


async def main() -> None:
    await init_db()

    email = settings.seed_admin_email.lower()
    owner = await User.find_one(User.email == email)
    if owner is None:
        await User(
            email=email,
            password_hash=await hash_password(settings.seed_admin_password),
            full_name=settings.seed_admin_name,
            role="super_admin",
        ).insert()
        print(f"super admin created: {email}")
    elif owner.role != "super_admin":
        # The upgrade path from the two-role model: whoever owned the platform
        # before still owns it. Any other pre-existing "admin" stays an admin and
        # is now department-scoped, which is the intent -- a super admin assigns
        # them a department from the Users screen.
        owner.role = "super_admin"
        await owner.save()
        print(f"super admin promoted: {email}")
    else:
        print(f"super admin exists: {email}")

    for name, slug, description in DEPARTMENTS:
        if await Department.find_one(Department.slug == slug):
            print(f"department exists: {slug}")
        else:
            await Department(name=name, slug=slug, description=description).insert()
            print(f"department created: {slug}")

    existing = await FormTemplate.find_one(FormTemplate.slug == "visitor-registration")
    if existing:
        print(f"template exists: visitor-registration ({existing.status})")
        if changes := _migrate_public_form(existing):
            await existing.save()
            for change in changes:
                print(f"  migrated: {change}")
    else:
        await FormTemplate(
            name="Visitor Registration",
            slug="visitor-registration",
            description=PUBLIC_FORM_DESCRIPTION,
            status="published",
            is_public=True,
            fields=VISITOR_FIELDS,
        ).insert()
        print("template created: visitor-registration (published, public)")

    await close_db()


if __name__ == "__main__":
    asyncio.run(main())
