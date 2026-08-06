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

def _device_group(
    key: str,
    label: str,
    gate: str,
    order: int,
    *,
    description: str,
    fields: list[FieldDef],
) -> FieldDef:
    """One "what exactly are you carrying" section, shown only when its gate is yes.

    Every category has the same shape -- a few identifying fields and a quantity --
    so the four of them are built from one function rather than written out four
    times and drifting apart.
    """
    return FieldDef(
        key=key, type="group", label=label, order=order, max_items=5,
        # Answering "yes" has to mean at least one entry, or the declaration says
        # nothing and reception has nothing to check belongings against.
        required=True,
        description=description,
        show_if=ShowIf(field=gate, equals=True),
        fields=[
            *fields,
            FieldDef(key="quantity", type="number", label="Quantity", required=True,
                     default=1, min_value=1, max_value=99, order=90),
        ],
    )


def _identity_fields(*, model: bool = True) -> list[FieldDef]:
    """Brand / model / serial -- what reception writes down to hand the thing back."""
    return [
        FieldDef(key="brand", type="text", label="Brand", max_length=60, order=1),
        *([FieldDef(key="model", type="text", label="Model", max_length=60, order=2)] if model else []),
        FieldDef(key="serial_number", type="text", label="Serial Number", max_length=80, order=3),
    ]


# One yes/no per category rather than a single "any electronics?" gate in front of a
# generic repeating group. A visitor thinks "I have my laptop and a pen drive", not
# "I have two Electronic Items, of types Laptop and Hard Drive" -- and four direct
# questions are far harder to skim past than one group somebody can leave empty.
#
# No defaults on any of the gates. Pre-ticking "No" saves the empty-handed visitor a
# tap and costs a real declaration: somebody skimming would submit "No" with a laptop
# in their bag. Required with no default forces an actual answer.
ELECTRONICS_FIELDS = [
    FieldDef(key="has_laptop", type="boolean", label="Do you have a laptop?",
             required=True, order=11,
             description="Reception checks it in on arrival and back out when you leave."),
    _device_group(
        "laptops", "Laptop details", "has_laptop", 12,
        description="Each laptop you are bringing on site.",
        fields=_identity_fields(),
    ),
    FieldDef(key="has_tablet", type="boolean", label="Do you have a tablet?",
             required=True, order=13,
             description="iPad, Android tablet, e-reader or similar."),
    _device_group(
        "tablets", "Tablet details", "has_tablet", 14,
        description="Each tablet you are bringing on site.",
        fields=_identity_fields(),
    ),
    FieldDef(key="has_storage_device", type="boolean",
             label="Do you have any storage device?", required=True, order=15,
             description="USB stick, pen drive, external hard drive, memory card."),
    _device_group(
        "storage_devices", "Storage device details", "has_storage_device", 16,
        description="Anything that can carry data in or out of the building.",
        fields=[
            FieldDef(key="device_type", type="dropdown", label="Type", required=True, order=1,
                     options=["USB stick", "Pen drive", "External hard drive",
                              "Memory card", "Other"]),
            FieldDef(key="capacity", type="text", label="Capacity", max_length=40, order=2,
                     placeholder="64 GB"),
            FieldDef(key="serial_number", type="text", label="Serial Number", max_length=80, order=3),
        ],
    ),
    FieldDef(key="has_other_electronics", type="boolean",
             label="Any other electronics?", required=True, order=17,
             description="Camera, projector, tool kit, test equipment."),
    _device_group(
        "other_electronics", "Other electronics", "has_other_electronics", 18,
        description="Anything else electronic that reception should log.",
        fields=[
            FieldDef(key="item", type="text", label="What is it?", required=True,
                     max_length=80, order=1, placeholder="DSLR camera"),
            *_identity_fields(model=False),
        ],
    ),
]

# The gate -> details pairing, in the order the visitor meets them. The migration
# below and the tests both read this rather than re-listing the keys.
ELECTRONICS_PAIRS = [
    ("has_laptop", "laptops"),
    ("has_tablet", "tablets"),
    ("has_storage_device", "storage_devices"),
    ("has_other_electronics", "other_electronics"),
]

# Asked once, on the form, because it is the visitor who knows whether they will be
# stepping out -- and because it changes what the badge is worth: a single-entry badge
# is good for the minutes the approver allows, a multiple-entry one for the rest of the
# working day. Named as a constant so the migration below can add it to a template that
# predates it without re-listing every field.
MULTIPLE_ENTRY_FIELD = FieldDef(
    key="multiple_entry",
    type="boolean",
    label="Will you need to come and go during the day?",
    required=True,
    order=6,
    description=(
        "No: your badge is valid once, for the time your host allows. "
        f"Yes: check in and out as often as you need, until the site closes at "
        f"{settings.site_close_time}."
    ),
)

VISITOR_FIELDS = [
    FieldDef(key="visitor_name", type="text", label="Visitor Name", required=True,
             placeholder="Full name", min_length=2, max_length=120, order=1),
    FieldDef(key="email", type="email", label="Email", required=True,
             placeholder="name@company.com", order=2,
             description="The badge and acknowledgement are sent here."),
    FieldDef(key="phone", type="phone", label="Phone", required=True,
             placeholder="+91 98765 43210", order=3),
    FieldDef(key="company", type="text", label="Company", max_length=120, order=4),
    FieldDef(key="purpose", type="dropdown", label="Purpose of Visit", required=True, order=5,
             options=["Meeting", "Interview", "Delivery", "Maintenance",
                      "Audit", "Training", "Other"]),
    MULTIPLE_ENTRY_FIELD,
    # No `host` field. The host *is* the department admin the visitor picks, and the
    # portal's one Host dropdown sets department_id and requested_approver_id from
    # that choice -- so asking for the name as free text as well would be the same
    # question twice, once unvalidated.
    FieldDef(key="description", type="textarea", label="Description", max_length=1000, order=7,
             placeholder="Any additional detail about the visit"),
    FieldDef(key="visit_date", type="date", label="Visit Date", required=True, order=8),
    FieldDef(key="visit_time", type="time", label="Visit Time", required=True, order=9),
    FieldDef(key="visitor_photo", type="image", label="Visitor Photo", order=10,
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
        changed.append("electronics split into laptop / tablet / storage / other")

    if _add_multiple_entry(template):
        changed.append("multiple-entry question added")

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
    if any(f.key == "has_laptop" for f in template.fields):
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
