"""Dynamic submission validator.

An explicit loop over field definitions, not pydantic.create_model: runtime model
synthesis is clever, and mapping its errors back to field keys is exactly the code
someone has to decode at 3am. A loop gives precise per-field messages for free.

This is authoritative. The frontend builds an equivalent Zod schema for instant
feedback, but that is UX -- never trusted.
"""

import logging
import re
from datetime import date, time
from typing import Any

from app.models import BLOB_PATH_PATTERN, FieldDef

log = logging.getLogger(__name__)

# No whitespace on either side of the @, which is load-bearing beyond looking right: this
# value becomes the `To` header of an email whose recipient an anonymous caller chose, so
# a pattern that admitted "\n" would admit "a@b.com\nBcc: victim@example.com". Keep the
# \s exclusions if this is ever relaxed to accept quoted local parts.
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s.]+\.[^@\s]+$")
# Indian mobile numbers only: +91, then a 10-digit number starting 6-9 (India does
# not issue mobile numbers starting 0-5). This platform is single-tenant and
# India-only (see PhoneControl in frontend/components/field-registry.tsx, which
# renders the +91 as a fixed prefix so a submitted value always has this shape).
PHONE_RE = re.compile(r"^\+91[6-9]\d{9}$")

# A blob path as the server itself generates one -- see services/storage.build_path.
# An `image` answer is a path POST /files handed back, so anything not of this shape is
# wrong by construction. This replaced a deny-list of "..", leading slashes and "://",
# which let a drive-anchored Windows path through: pathlib discards the base when the
# right operand has a drive, so `Path(".local-blob") / "C:/Windows/win.ini"` is
# `C:/Windows/win.ini`, and the local-disk storage fallback would read it.
#
# The pattern itself lives on models.FileRef, which enforces the same shape on the
# `files` array of a submission body. One string, two boundaries.
BLOB_PATH_RE = re.compile(BLOB_PATH_PATTERN)

# Ceilings for a template that does not set its own. Unbounded text on a public form is
# a storage and bandwidth cost any anonymous caller can impose, five times an hour, and
# every byte is echoed back into submission lists and badge renders forever. An explicit
# max_length in the builder still wins -- this is only the floor under a field nobody
# thought about.
DEFAULT_MAX_LENGTH = 500
DEFAULT_TEXTAREA_MAX_LENGTH = 5000
DEFAULT_MAX_ITEMS = 20

# Quantifier applied to a group that already contains one: `(a+)+`, `(x*)*`, `(\d+){2,}`.
# The signature of catastrophic backtracking, rejected when a template is saved.
#
# ponytail: a heuristic, not a proof -- it will miss exotic patterns and may refuse a
# harmless one. It costs one regex and it stops the shapes people actually paste in.
# The real fix is a backtracking-free engine (google-re2); add it if the form builder
# ever needs to accept arbitrary patterns.
NESTED_QUANTIFIER_RE = re.compile(r"\([^)]*[+*}][^)]*\)\s*[+*{]")

_EMPTY = (None, "", [])
_TRUE = {"true", "yes", "on", "1"}
_FALSE = {"false", "no", "off", "0", ""}


def as_bool(raw: Any) -> bool | None:
    """Coerce a yes/no answer. None when it is not recognisably either.

    HTML forms and JSON clients disagree about what a boolean looks like -- true,
    "true", "yes", "on", 1 all mean the same thing to a person filling in a form.
    """
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return bool(raw)
    if isinstance(raw, str):
        text = raw.strip().lower()
        if text in _TRUE:
            return True
        if text in _FALSE:
            return False
    return None


def visible(field: FieldDef, payload: dict[str, Any]) -> bool:
    """Is this field shown, given the answers on the form?

    Evaluated against the raw payload rather than the cleaned data being built up,
    so it does not matter whether the controlling field comes before or after this
    one in the template's order.

    A condition naming a field that does not exist resolves to hidden. That is the
    safe direction: a typo in the builder leaves a field out of the form, which is
    visible immediately, rather than silently making a required field impossible to
    satisfy.
    """
    if field.show_if is None:
        return True
    actual = payload.get(field.show_if.field)
    expected = field.show_if.equals
    if isinstance(expected, bool):
        return as_bool(actual) is expected
    return str(actual) == str(expected)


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

        if not visible(field, payload):
            # Hidden: never required, and the answer is discarded rather than stored.
            # Otherwise a visitor who ticks "yes", fills in three laptops, then
            # switches to "no" still submits the laptops.
            cleaned[field.key] = [] if field.type == "group" else None
            continue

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
    max_items = field.max_items if field.max_items is not None else DEFAULT_MAX_ITEMS
    if len(raw) > max_items:
        return [], {field.key: f"{field.label} allows at most {max_items} entries"}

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

        case "boolean":
            value = as_bool(raw)
            if value is None:
                return None, f"{label} must be yes or no"
            return value, None

        case "dropdown":
            value = str(raw)
            if field.options and value not in field.options:
                return None, f"{label} must be one of: {', '.join(field.options)}"
            return value, None

        case "image":
            # The value is a blob path produced by POST /files, so it must look like one
            # the server generated. Allow-list, not deny-list -- see BLOB_PATH_RE.
            value = str(raw)
            # And it must be a *photo* upload: only those went through decode and face
            # detection. An attachment key has the same shape and used to pass, which let
            # a non-face file stand in as the visitor's photo (pentest #10).
            if not BLOB_PATH_RE.match(value) or not value.startswith("photos/"):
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
            max_length = field.max_length or (
                DEFAULT_TEXTAREA_MAX_LENGTH if field.type == "textarea" else DEFAULT_MAX_LENGTH
            )
            if len(value) > max_length:
                return None, f"{label} must be at most {max_length} characters"
            if field.regex:
                try:
                    if not re.match(field.regex, value):
                        return None, f"{label} is not in the expected format"
                except re.error as exc:
                    # A broken regex saved by an admin should not reject valid input --
                    # accepting the value is the deliberate choice here. Logged because
                    # this path is fail-open: the field's format constraint is silently
                    # skipped, and pattern_problem() below should have refused this
                    # pattern at save time, so reaching here means a pattern predates
                    # that guard or slipped past it. Worth knowing about; not worth
                    # blocking a visitor over.
                    log.warning(
                        "field %r has an uncompilable regex, format check skipped: %s",
                        field.key,
                        exc,
                    )
            return value, None


def pattern_problem(pattern: str) -> str | None:
    """Why this field regex must not be saved, or None. Called from the form builder.

    Checked at save time because it cannot be checked safely at match time: Python's `re`
    has no timeout and no backtracking budget, so a pattern like `(a+)+$` on a field of
    the public form turns every submission into an event-loop stall -- and a single
    uvicorn process means the whole API stops answering, not just that request.
    """
    try:
        re.compile(pattern)
    except re.error as exc:
        return f"is not a valid regular expression ({exc.msg})"
    if NESTED_QUANTIFIER_RE.search(pattern):
        return (
            "nests one repetition inside another, which can take exponential time to "
            "match. Rewrite it without a quantifier directly around a repeating group"
        )
    return None


def flatten(fields: list[FieldDef]) -> dict[str, FieldDef]:
    """key -> FieldDef for top-level fields. Used to pick display values off a snapshot."""
    return {f.key: f for f in fields}


def first_field(
    fields: list[FieldDef], data: dict[str, Any], *types: str
) -> tuple[str, str] | None:
    """(key, value) for the first non-empty answer of one of the given types.

    Same lookup as first_value, returning the key as well. A caller that wants to refuse
    an answer needs it: ValidationFailed maps messages to field keys so the form can pin
    each one to its own input, and a template's email field need not be called "email".
    """
    for field in sorted(fields, key=lambda f: f.order):
        if field.type in types and not _is_empty(data.get(field.key)):
            return field.key, str(data[field.key])
    return None


def first_value(fields: list[FieldDef], data: dict[str, Any], *types: str) -> str | None:
    """First non-empty value whose field has one of the given types.

    Lets badge and email code ask for "the email on this submission" without
    hardcoding that the field is called `email` -- templates are user-defined.
    """
    found = first_field(fields, data, *types)
    return found[1] if found else None


def first_value_in_groups(fields: list[FieldDef], data: dict[str, Any], *types: str) -> str | None:
    """Same as first_value, but also looks inside group rows.

    Deliberately not merged into first_value: several callers (approval/rejection
    email routing among them) depend on first_value staying top-level-only, since a
    group can hold answers about someone other than the primary visitor -- a template
    with an "additional visitors" group, say. Only a caller that, like a photo, has
    exactly one meaningful instance of the type anywhere on the form should use this.
    """
    for field in sorted(fields, key=lambda f: f.order):
        if field.type in types and not _is_empty(data.get(field.key)):
            return str(data[field.key])
        if field.type == "group" and isinstance(data.get(field.key), list):
            for row in data[field.key]:
                if isinstance(row, dict):
                    found = first_value_in_groups(field.fields, row, *types)
                    if found:
                        return found
    return None
