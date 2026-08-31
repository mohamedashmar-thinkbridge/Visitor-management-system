"""The dynamic validator is the platform. If these pass, any template validates."""

import pytest

from app.models import FieldDef, ShowIf
from app.seed import ELECTRONICS_PAIRS, VISITOR_FIELDS
from app.validation import first_value, validate_submission

from .conftest import VALID_VISITOR


def test_accepts_valid_payload_and_coerces():
    cleaned, errors = validate_submission(VISITOR_FIELDS, {**VALID_VISITOR, "email": "ADA@Example.COM"})
    assert errors == {}
    assert cleaned["email"] == "ada@example.com"  # normalised
    assert cleaned["gadgets"][1]["model_name"] == "Apple MacBook Air"
    assert cleaned["company"] == "Analytical Engines Ltd"


def test_missing_required_field():
    payload = {k: v for k, v in VALID_VISITOR.items() if k != "visitor_name"}
    _, errors = validate_submission(VISITOR_FIELDS, payload)
    assert errors == {"visitor_name": "Visitor Name is required"}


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


def test_phone_must_be_a_ten_digit_indian_mobile_number():
    for bad in ("+91 98765 43210", "+9198765432", "919876543210", "+915876543210", "9876543210"):
        _, errors = validate_submission(VISITOR_FIELDS, {**VALID_VISITOR, "phone": bad})
        assert "phone" in errors, bad

    cleaned, errors = validate_submission(VISITOR_FIELDS, {**VALID_VISITOR, "phone": "+919876543210"})
    assert "phone" not in errors
    assert cleaned["phone"] == "+919876543210"


def test_number_range_inside_repeating_group():
    group = FieldDef(
        key="items", type="group", label="Items", order=1,
        fields=[FieldDef(key="count", type="number", label="Count", max_value=99, order=1)],
    )
    _, errors = validate_submission([group], {"items": [{"count": 500}]})
    assert errors == {"items.0.count": "Count must be at most 99"}


def test_group_row_missing_required_child():
    _, errors = validate_submission(
        VISITOR_FIELDS,
        {**VALID_VISITOR, "gadgets": [{"serial_number": "SN-1"}]},
    )
    assert "gadgets.0.gadget_type" in errors


def test_group_max_items():
    rows = [{"gadget_type": "Laptop", "model_name": "Dell XPS 13"}] * 6
    _, errors = validate_submission(VISITOR_FIELDS, {**VALID_VISITOR, "gadgets": rows})
    assert "at most 5" in errors["gadgets"]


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


# --- yes/no fields and conditional visibility ---

GATE = FieldDef(key="has_items", type="boolean", label="Bringing anything?", required=True, order=1)
GATED = FieldDef(
    key="serial", type="text", label="Serial number", required=True, order=2,
    show_if=ShowIf(field="has_items", equals=True),
)


def test_boolean_accepts_what_a_form_actually_sends():
    for raw, expected in [
        (True, True), (False, False),
        ("true", True), ("false", False),
        ("yes", True), ("no", False),
        ("on", True), (1, True), (0, False),
    ]:
        cleaned, errors = validate_submission([GATE], {"has_items": raw})
        assert errors == {}, (raw, errors)
        assert cleaned["has_items"] is expected, raw


def test_boolean_rejects_nonsense_and_requires_an_answer():
    _, errors = validate_submission([GATE], {"has_items": "maybe"})
    assert errors == {"has_items": "Bringing anything? must be yes or no"}
    # Unanswered is not the same as "no" -- a required yes/no must be answered.
    _, errors = validate_submission([GATE], {})
    assert errors == {"has_items": "Bringing anything? is required"}


def test_hidden_field_is_not_required():
    """The whole point of the gate: answer "no" and you can submit without filling in
    the fields behind it."""
    cleaned, errors = validate_submission([GATE, GATED], {"has_items": False})
    assert errors == {}
    assert cleaned["serial"] is None


def test_shown_field_is_required_again():
    _, errors = validate_submission([GATE, GATED], {"has_items": True})
    assert errors == {"serial": "Serial number is required"}
    cleaned, errors = validate_submission([GATE, GATED], {"has_items": True, "serial": "SN-1"})
    assert errors == {} and cleaned["serial"] == "SN-1"


def test_hidden_answers_are_discarded():
    """A visitor who ticks yes, fills three laptops in, then switches to no must not
    submit the laptops. The server drops them rather than trusting the UI to."""
    cleaned, errors = validate_submission(
        [GATE, GATED], {"has_items": False, "serial": "SN-LEFTOVER"}
    )
    assert errors == {}
    assert cleaned["serial"] is None


@pytest.mark.parametrize(("gate", "group"), ELECTRONICS_PAIRS)
def test_every_electronics_gate_works_both_ways(gate, group):
    """Each of the two device questions, on its own. "No" discards whatever rows were
    left behind; "yes" with nothing listed is a mistake, not a declaration."""
    stripped = {k: v for k, v in VALID_VISITOR.items() if k != group}

    cleaned, errors = validate_submission(VISITOR_FIELDS, {**stripped, gate: False})
    assert errors == {}
    assert cleaned[group] == []

    _, errors = validate_submission(VISITOR_FIELDS, {**stripped, gate: True})
    assert "needs at least one entry" in errors[group]


def test_answering_no_to_everything_is_a_valid_submission():
    """The empty-handed visitor. Two taps, no groups, no errors."""
    bare = {
        k: v
        for k, v in VALID_VISITOR.items()
        if k not in {group for _, group in ELECTRONICS_PAIRS}
    }
    cleaned, errors = validate_submission(
        VISITOR_FIELDS, {**bare, **{gate: False for gate, _ in ELECTRONICS_PAIRS}}
    )
    assert errors == {}
    assert all(cleaned[group] == [] for _, group in ELECTRONICS_PAIRS)


def test_an_unanswered_gate_is_not_a_no():
    """The whole reason the gates carry no default: skipping the question has to fail,
    or a visitor with a laptop in their bag submits a clean declaration by inertia."""
    unanswered = {k: v for k, v in VALID_VISITOR.items() if k != "has_storage_device"}
    _, errors = validate_submission(VISITOR_FIELDS, unanswered)
    assert errors == {"has_storage_device": "Do you have any storage device? is required"}


def test_a_condition_can_name_a_later_field():
    """Order-independent: the gate is evaluated against the raw payload, so a
    template that lists the dependent field first still works."""
    cleaned, errors = validate_submission([GATED, GATE], {"has_items": True, "serial": "SN-2"})
    assert errors == {}
    assert cleaned["serial"] == "SN-2"


def test_a_dangling_condition_hides_the_field():
    """Fails safe. A typo in the builder leaves the field out of the form -- visible
    at once -- rather than making a required field impossible to satisfy."""
    orphan = FieldDef(
        key="orphan", type="text", label="Orphan", required=True, order=1,
        show_if=ShowIf(field="nonexistent", equals=True),
    )
    cleaned, errors = validate_submission([orphan], {})
    assert errors == {}
    assert cleaned["orphan"] is None


def test_purpose_other_is_required_only_when_purpose_is_other():
    _, errors = validate_submission(VISITOR_FIELDS, {**VALID_VISITOR, "purpose": "Other"})
    assert errors == {"purpose_other": "Please specify is required"}

    cleaned, errors = validate_submission(
        VISITOR_FIELDS, {**VALID_VISITOR, "purpose": "Other", "purpose_other": "Vendor onboarding"}
    )
    assert errors == {}
    assert cleaned["purpose_other"] == "Vendor onboarding"

    # A leftover answer from a visitor who picked Other and then changed their mind
    # must not be stored -- same discard-when-hidden rule as the electronics groups.
    cleaned, errors = validate_submission(
        VISITOR_FIELDS, {**VALID_VISITOR, "purpose": "Meeting", "purpose_other": "leftover"}
    )
    assert errors == {}
    assert cleaned["purpose_other"] is None


def test_a_condition_can_match_a_dropdown_value():
    choice = FieldDef(key="reason", type="dropdown", label="Reason", order=1,
                      options=["Interview", "Delivery"])
    detail = FieldDef(
        key="courier", type="text", label="Courier", required=True, order=2,
        show_if=ShowIf(field="reason", equals="Delivery"),
    )
    _, errors = validate_submission([choice, detail], {"reason": "Interview"})
    assert errors == {}
    _, errors = validate_submission([choice, detail], {"reason": "Delivery"})
    assert errors == {"courier": "Courier is required"}
