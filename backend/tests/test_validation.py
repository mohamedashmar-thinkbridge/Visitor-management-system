"""The dynamic validator is the platform. If these pass, any template validates."""

from app.models import FieldDef
from app.seed import VISITOR_FIELDS
from app.validation import first_value, validate_submission

from .conftest import VALID_VISITOR


def test_accepts_valid_payload_and_coerces():
    cleaned, errors = validate_submission(VISITOR_FIELDS, {**VALID_VISITOR, "email": "ADA@Example.COM"})
    assert errors == {}
    assert cleaned["email"] == "ada@example.com"  # normalised
    assert cleaned["electronic_items"][1]["quantity"] == 2
    assert cleaned["company"] == "Analytical Engines Ltd"


def test_missing_required_field():
    payload = {k: v for k, v in VALID_VISITOR.items() if k != "host"}
    _, errors = validate_submission(VISITOR_FIELDS, payload)
    assert errors == {"host": "Host is required"}


def test_optional_field_absent_is_fine():
    payload = {k: v for k, v in VALID_VISITOR.items() if k != "company"}
    cleaned, errors = validate_submission(VISITOR_FIELDS, payload)
    assert errors == {}
    assert cleaned["company"] is None


def test_rejects_bad_types_and_values():
    _, errors = validate_submission(
        VISITOR_FIELDS,
        {
            **VALID_VISITOR,
            "email": "not-an-email",
            "phone": "abc",
            "purpose": "Party",  # not in options
            "visit_date": "10-08-2026",  # wrong format
            "visit_time": "2pm",
        },
    )
    assert set(errors) == {"email", "phone", "purpose", "visit_date", "visit_time"}
    assert "one of" in errors["purpose"]


def test_number_range_inside_repeating_group():
    _, errors = validate_submission(
        VISITOR_FIELDS,
        {**VALID_VISITOR, "electronic_items": [{"device_type": "Laptop", "quantity": 500}]},
    )
    assert errors == {"electronic_items.0.quantity": "Quantity must be at most 99"}


def test_group_row_missing_required_child():
    _, errors = validate_submission(
        VISITOR_FIELDS, {**VALID_VISITOR, "electronic_items": [{"brand": "Dell", "quantity": 1}]}
    )
    assert "electronic_items.0.device_type" in errors


def test_group_max_items():
    rows = [{"device_type": "Laptop", "quantity": 1}] * 11
    _, errors = validate_submission(VISITOR_FIELDS, {**VALID_VISITOR, "electronic_items": rows})
    assert "at most 10" in errors["electronic_items"]


def test_length_and_regex_constraints():
    fields = [
        FieldDef(key="code", type="text", label="Code", required=True, regex=r"^[A-Z]{3}$"),
        FieldDef(key="note", type="text", label="Note", min_length=5),
    ]
    _, errors = validate_submission(fields, {"code": "abcd", "note": "hi"})
    assert "expected format" in errors["code"]
    assert "at least 5" in errors["note"]

    cleaned, errors = validate_submission(fields, {"code": "ABC", "note": "hello there"})
    assert errors == {}


def test_broken_admin_regex_does_not_reject_input():
    # A malformed pattern saved by an admin must not lock users out of the form.
    fields = [FieldDef(key="x", type="text", label="X", regex="([unclosed")]
    cleaned, errors = validate_submission(fields, {"x": "anything"})
    assert errors == {}
    assert cleaned["x"] == "anything"


def test_image_field_rejects_path_traversal():
    fields = [FieldDef(key="photo", type="image", label="Photo")]
    for hostile in ["../../etc/passwd", "/etc/passwd", "https://evil.test/x.png"]:
        _, errors = validate_submission(fields, {"photo": hostile})
        assert errors, f"{hostile} should have been rejected"


def test_unknown_payload_keys_are_dropped():
    cleaned, errors = validate_submission(
        VISITOR_FIELDS, {**VALID_VISITOR, "is_admin": True, "injected": "x"}
    )
    assert errors == {}
    assert "is_admin" not in cleaned and "injected" not in cleaned


def test_first_value_is_template_agnostic():
    # Badge and email code must not hardcode field names.
    assert first_value(VISITOR_FIELDS, VALID_VISITOR, "text") == "Ada Lovelace"
    assert first_value(VISITOR_FIELDS, VALID_VISITOR, "email") == "ada@example.com"
    assert first_value(VISITOR_FIELDS, {}, "email") is None
