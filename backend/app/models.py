from datetime import UTC, datetime
from typing import Any, Literal

import pymongo
from beanie import Document
from pydantic import BaseModel, EmailStr, Field

Role = Literal["admin", "receptionist"]
FormStatus = Literal["draft", "published", "archived"]
SubmissionStatus = Literal["pending", "approved", "rejected"]

# The single source of truth for field types on the backend. Its twin lives in
# frontend/lib/field-registry.ts -- adding a type means touching both.
FieldType = Literal[
    "text",
    "email",
    "phone",
    "number",
    "date",
    "time",
    "textarea",
    "dropdown",
    "image",
    "group",
]


def utcnow() -> datetime:
    return datetime.now(UTC)


class FieldDef(BaseModel):
    """A single field in a form template. Embedded, never its own collection."""

    key: str = Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)
    type: FieldType
    label: str = Field(max_length=200)
    placeholder: str | None = None
    description: str | None = None
    tooltip: str | None = None
    required: bool = False
    read_only: bool = False
    default: Any = None
    order: int = 0

    # Validation
    regex: str | None = None
    min_length: int | None = None
    max_length: int | None = None
    min_value: float | None = None
    max_value: float | None = None

    options: list[str] = []  # dropdown only

    # group only. ponytail: exactly one level of nesting -- deeper needs a
    # recursive renderer and validator, and nothing asks for it yet.
    fields: list["FieldDef"] = []
    max_items: int | None = None


class FileRef(BaseModel):
    field_key: str
    blob_path: str
    filename: str
    size: int
    content_type: str


class User(Document):
    email: EmailStr
    password_hash: str
    full_name: str
    role: Role = "receptionist"
    is_active: bool = True
    created_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "users"
        indexes = [
            pymongo.IndexModel([("email", pymongo.ASCENDING)], unique=True),
        ]


class FormTemplate(Document):
    name: str
    slug: str = Field(pattern=r"^[a-z0-9-]+$")
    description: str | None = None
    status: FormStatus = "draft"
    fields: list[FieldDef] = []
    created_by: str | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "form_templates"
        indexes = [
            pymongo.IndexModel([("slug", pymongo.ASCENDING)], unique=True),
            pymongo.IndexModel([("status", pymongo.ASCENDING)]),
        ]


class FormSubmission(Document):
    template_id: str
    template_name: str
    # The reason this platform works: submissions carry the field definitions
    # they were rendered from, so editing a template can never rewrite history.
    template_snapshot: list[FieldDef]

    data: dict[str, Any] = {}
    files: list[FileRef] = []

    status: SubmissionStatus = "pending"
    submitted_by: str | None = None
    submitted_by_email: str | None = None
    reviewed_by: str | None = None
    reviewed_by_email: str | None = None
    reviewed_at: datetime | None = None
    review_note: str | None = None

    badge_blob_path: str | None = None
    created_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "form_submissions"
        indexes = [
            pymongo.IndexModel([("status", pymongo.ASCENDING), ("created_at", pymongo.DESCENDING)]),
            pymongo.IndexModel([("template_id", pymongo.ASCENDING)]),
            pymongo.IndexModel([("submitted_by", pymongo.ASCENDING)]),
            # Search hooks for the two fields reception actually looks people up by.
            pymongo.IndexModel([("data.visitor_name", pymongo.ASCENDING)]),
            pymongo.IndexModel([("data.email", pymongo.ASCENDING)]),
        ]


class AuditLog(Document):
    """Append-only. No update or delete route exists for this collection.

    ponytail: append-only is not the same as immutable -- MongoDB gives no
    write-once guarantee without Atlas-side controls. Enable those if the audit
    trail ever needs to survive a compromised admin credential.
    """

    actor_id: str | None = None
    actor_email: str | None = None
    action: str
    entity_type: str
    entity_id: str | None = None
    meta: dict[str, Any] = {}
    ip: str | None = None
    at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "audit_logs"
        indexes = [
            pymongo.IndexModel([("at", pymongo.DESCENDING)]),
            pymongo.IndexModel([("entity_type", pymongo.ASCENDING), ("entity_id", pymongo.ASCENDING)]),
        ]


ALL_DOCUMENTS = [User, FormTemplate, FormSubmission, AuditLog]
