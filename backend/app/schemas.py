from datetime import datetime
from typing import Any

from pydantic import BaseModel, EmailStr, Field

from app.models import FieldDef, FileRef, FormStatus, Role, SubmissionStatus


# --- auth ---
class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


class UserOut(BaseModel):
    id: str
    email: EmailStr
    full_name: str
    role: Role
    is_active: bool


# --- users ---
class UserCreateIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=256)
    full_name: str = Field(min_length=1, max_length=200)
    role: Role = "receptionist"


class UserUpdateIn(BaseModel):
    full_name: str | None = Field(default=None, max_length=200)
    role: Role | None = None
    is_active: bool | None = None
    password: str | None = Field(default=None, min_length=8, max_length=256)


# --- form templates ---
class FormTemplateIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    slug: str = Field(pattern=r"^[a-z0-9-]+$", max_length=80)
    description: str | None = None
    fields: list[FieldDef] = []


class FormTemplateUpdateIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    fields: list[FieldDef] | None = None


class FormTemplateOut(BaseModel):
    id: str
    name: str
    slug: str
    description: str | None
    status: FormStatus
    fields: list[FieldDef]
    created_at: datetime
    updated_at: datetime


# --- submissions ---
class SubmissionIn(BaseModel):
    template_id: str
    data: dict[str, Any] = {}
    files: list[FileRef] = []


class ReviewIn(BaseModel):
    note: str | None = Field(default=None, max_length=2000)


class SubmissionOut(BaseModel):
    id: str
    template_id: str
    template_name: str
    template_snapshot: list[FieldDef]
    data: dict[str, Any]
    files: list[FileRef]
    status: SubmissionStatus
    submitted_by_email: str | None
    reviewed_by_email: str | None
    reviewed_at: datetime | None
    review_note: str | None
    badge_blob_path: str | None
    created_at: datetime


class SubmissionListItem(BaseModel):
    """Trimmed row for the table -- no snapshot, no file blobs."""

    id: str
    template_name: str
    status: SubmissionStatus
    submitted_by_email: str | None
    created_at: datetime
    summary: dict[str, Any]


class Page(BaseModel):
    items: list[Any]
    total: int
    page: int
    page_size: int


# --- files ---
class FileUploadOut(BaseModel):
    blob_path: str
    filename: str
    size: int
    content_type: str
