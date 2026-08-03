"""Idempotent seed: first admin + the built-in Visitor Registration template.

    uv run python -m app.seed
"""

import asyncio

from app.auth import hash_password
from app.config import settings
from app.db import close_db, init_db
from app.models import FieldDef, FormTemplate, User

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
    FieldDef(key="host", type="text", label="Host", required=True, order=6,
             placeholder="Who are they here to see?", max_length=120),
    FieldDef(key="description", type="textarea", label="Description", max_length=1000, order=7,
             placeholder="Any additional detail about the visit"),
    FieldDef(key="visit_date", type="date", label="Visit Date", required=True, order=8),
    FieldDef(key="visit_time", type="time", label="Visit Time", required=True, order=9),
    FieldDef(key="visitor_photo", type="image", label="Visitor Photo", order=10,
             description="Printed on the badge."),
    FieldDef(
        key="electronic_items", type="group", label="Electronic Items", order=11, max_items=10,
        description="Devices the visitor is bringing on site.",
        fields=[
            FieldDef(key="device_type", type="dropdown", label="Device Type", required=True, order=1,
                     options=["Laptop", "Mobile Phone", "Tablet", "Camera",
                              "Hard Drive", "Tool Kit", "Other"]),
            FieldDef(key="brand", type="text", label="Brand", max_length=60, order=2),
            FieldDef(key="model", type="text", label="Model", max_length=60, order=3),
            FieldDef(key="serial_number", type="text", label="Serial Number", max_length=80, order=4),
            FieldDef(key="quantity", type="number", label="Quantity", required=True,
                     default=1, min_value=1, max_value=99, order=5),
        ],
    ),
]


async def main() -> None:
    await init_db()

    email = settings.seed_admin_email.lower()
    if await User.find_one(User.email == email):
        print(f"admin exists: {email}")
    else:
        await User(
            email=email,
            password_hash=hash_password(settings.seed_admin_password),
            full_name=settings.seed_admin_name,
            role="admin",
        ).insert()
        print(f"admin created: {email}")

    existing = await FormTemplate.find_one(FormTemplate.slug == "visitor-registration")
    if existing:
        print(f"template exists: visitor-registration ({existing.status})")
    else:
        await FormTemplate(
            name="Visitor Registration",
            slug="visitor-registration",
            description="Register a visitor at reception and request approval.",
            status="published",
            fields=VISITOR_FIELDS,
        ).insert()
        print("template created: visitor-registration (published)")

    await close_db()


if __name__ == "__main__":
    asyncio.run(main())
