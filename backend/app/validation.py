"""Dynamic submission validator.

An explicit loop over field definitions, not pydantic.create_model: runtime model
synthesis is clever, and mapping its errors back to field keys is exactly the code
someone has to decode at 3am. A loop gives precise per-field messages for free.

This is authoritative. The frontend builds an equivalent Zod schema for instant
feedback, but that is UX -- never trusted.
"""

import re
from datetime import date, time
from typing import Any

from app.models import FieldDef

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s.]+\.[^@\s]+$")
# Deliberately permissive: digits, spaces, +, -, (), 7-20 chars. Phone formats
# vary by country and a strict pattern rejects real numbers.
PHONE_RE = re.compile(r"^\+?[\d\s\-()]{7,20}$")

_EMPTY = (None, "", [])


class ValidationFailed(Exception):
    """Per-field errors. main.py turns this into a 422 with an `errors` map so the
    frontend can pin each message to its own input."""

    def __init__(self, errors: dict[str, str]):
        self.errors = errors
        super().__init__(f"{len(errors)} field(s) failed validation")


def validate_submission(
    fields: list[FieldDef], payload: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, str]]:
    """Returns (cleaned_data, errors_by_field_key). Unknown payload keys are dropped."""
    cleaned: dict[str, Any] = {}
    errors: dict[str, str] = {}

    for field in fields:
        raw = payload.get(field.key)

        if field.type == "group":
            value, group_errors = _validate_group(field, raw)
            cleaned[field.key] = value
            errors.update(group_errors)
            continue

        if _is_empty(raw):
            if field.required:
                errors[field.key] = f"{field.label} is required"
            else:
                cleaned[field.key] = None
            continue

        value, error = _validate_scalar(field, raw)
        if error:
            errors[field.key] = error
        else:
            cleaned[field.key] = value

    return cleaned, errors


def _is_empty(value: Any) -> bool:
    return value in _EMPTY or (isinstance(value, str) and not value.strip())


def _validate_group(field: FieldDef, raw: Any) -> tuple[list[dict], dict[str, str]]:
    errors: dict[str, str] = {}
    if _is_empty(raw):
        if field.required:
            errors[field.key] = f"{field.label} needs at least one entry"
        return [], errors
    if not isinstance(raw, list):
        return [], {field.key: f"{field.label} must be a list of entries"}
    if field.max_items is not None and len(raw) > field.max_items:
        return [], {field.key: f"{field.label} allows at most {field.max_items} entries"}

    rows: list[dict] = []
    for index, row in enumerate(raw):
        if not isinstance(row, dict):
            errors[f"{field.key}.{index}"] = "Each entry must be a set of values"
            continue
        # One level of nesting only -- FieldDef.fields of a group holds scalars.
        row_clean, row_errors = validate_submission(field.fields, row)
        rows.append(row_clean)
        for key, message in row_errors.items():
            errors[f"{field.key}.{index}.{key}"] = message
    return rows, errors


def _validate_scalar(field: FieldDef, raw: Any) -> tuple[Any, str | None]:
    label = field.label

    match field.type:
        case "number":
            try:
                value: Any = float(raw)
            except (TypeError, ValueError):
                return None, f"{label} must be a number"
            if value.is_integer():
                value = int(value)
            if field.min_value is not None and value < field.min_value:
                return None, f"{label} must be at least {field.min_value:g}"
            if field.max_value is not None and value > field.max_value:
                return None, f"{label} must be at most {field.max_value:g}"
            return value, None

        case "date":
            try:
                date.fromisoformat(str(raw))
            except ValueError:
                return None, f"{label} must be a date (YYYY-MM-DD)"
            return str(raw), None

        case "time":
            try:
                time.fromisoformat(str(raw))
            except ValueError:
                return None, f"{label} must be a time (HH:MM)"
            return str(raw), None

        case "dropdown":
            value = str(raw)
            if field.options and value not in field.options:
                return None, f"{label} must be one of: {', '.join(field.options)}"
            return value, None

        case "image":
            # The value is a blob path produced by POST /files. Reject anything
            # that looks like a client-supplied path or a traversal attempt.
            value = str(raw)
            if ".." in value or value.startswith(("/", "\\")) or "://" in value:
                return None, f"{label} is not a valid uploaded file reference"
            return value, None

        case _:
            value = str(raw).strip()
            if field.type == "email":
                value = value.lower()
                if not EMAIL_RE.match(value):
                    return None, f"{label} must be a valid email address"
            elif field.type == "phone" and not PHONE_RE.match(value):
                return None, f"{label} must be a valid phone number"

            if field.min_length is not None and len(value) < field.min_length:
                return None, f"{label} must be at least {field.min_length} characters"
            if field.max_length is not None and len(value) > field.max_length:
                return None, f"{label} must be at most {field.max_length} characters"
            if field.regex:
                try:
                    if not re.match(field.regex, value):
                        return None, f"{label} is not in the expected format"
                except re.error:
                    # A broken regex saved by an admin should not reject valid input.
                    pass
            return value, None


def flatten(fields: list[FieldDef]) -> dict[str, FieldDef]:
    """key -> FieldDef for top-level fields. Used to pick display values off a snapshot."""
    return {f.key: f for f in fields}


def first_value(fields: list[FieldDef], data: dict[str, Any], *types: str) -> str | None:
    """First non-empty value whose field has one of the given types.

    Lets badge and email code ask for "the email on this submission" without
    hardcoding that the field is called `email` -- templates are user-defined.
    """
    for field in sorted(fields, key=lambda f: f.order):
        if field.type in types and not _is_empty(data.get(field.key)):
            return str(data[field.key])
    return None
