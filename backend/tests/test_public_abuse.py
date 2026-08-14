"""What stops somebody using the visitor portal as a spam box.

Kept apart from test_security.py, which is bound to the numbered findings in
docs/SECURITY-AUDIT.md. These cover services/abuse.py and services/reputation.py: limits
counted out of the submissions collection, so they hold without trusting the caller's IP
address -- which is the thing the portal's slowapi limits ultimately rest on and which
conftest disables for the whole suite anyway.

Every test here asserts the *refusal*, because that is the only observable behaviour a
limit has. The one that matters most is the last assertion of the ceiling test: reception
must keep working while the portal is shut, or the control is an outage with a nicer name.
"""

import pytest

from app.config import settings
from app.models import AuditLog, FormSubmission
from app.services import email, notify, reputation

from .conftest import VALID_VISITOR
from .test_api import _request_from_visitor


@pytest.fixture
def no_mail(monkeypatch):
    """Count the two messages a new request sends, without sending them. Returns the list
    of recipients, so a test can assert on silence as well as on delivery."""
    sent: list[str] = []

    async def acknowledgement(to, *_args, **_kwargs):
        sent.append(to)
        return True

    async def announce(_submission):
        sent.append("approvers")
        return 1

    monkeypatch.setattr(email, "send_acknowledgement", acknowledgement)
    monkeypatch.setattr(notify, "announce_new_request", announce)
    return sent


# --- one address ------------------------------------------------------------------


async def test_the_same_address_cannot_flood_the_portal(public, seeded, depts, monkeypatch):
    monkeypatch.setattr(settings, "public_email_quota", 2)
    # Off, or the second request would be collapsed into the first and never reach the
    # quota. The two controls guard different things and the test has to isolate one.
    monkeypatch.setattr(settings, "public_duplicate_window_seconds", 0)

    await _request_from_visitor(public, seeded, depts, email="ada@example.com")
    await _request_from_visitor(public, seeded, depts, email="ada@example.com", company="Second")
    await _request_from_visitor(
        public, seeded, depts, email="ada@example.com", company="Third", expect=429
    )

    assert await FormSubmission.find({"submitted_by_email": "ada@example.com"}).count() == 2


async def test_the_quota_is_case_insensitive(public, seeded, depts, monkeypatch):
    """The lowercasing lives in validation.py, a different file from the check, so this is
    also a test that the quota reads the *cleaned* answer and not the raw body."""
    monkeypatch.setattr(settings, "public_email_quota", 1)
    monkeypatch.setattr(settings, "public_duplicate_window_seconds", 0)

    await _request_from_visitor(public, seeded, depts, email="ada@example.com")
    await _request_from_visitor(public, seeded, depts, email="  ADA@Example.COM ", expect=429)


async def test_the_desks_own_records_do_not_eat_a_visitors_quota(
    public, seeded, depts, monkeypatch
):
    """Reception re-registers the same contractor week after week. Counting those against
    the portal's quota would lock the building's most frequent guests out of it.

    The row is written directly because the staff route stamps the *receptionist's*
    address, not the visitor's -- so going through it would prove nothing about the
    `source` filter. Written this way, removing that filter fails this test.
    """
    monkeypatch.setattr(settings, "public_email_quota", 1)
    for index in range(3):
        await FormSubmission(
            template_id=str(seeded.id),
            template_name=seeded.name,
            template_snapshot=seeded.fields,
            data=dict(VALID_VISITOR),
            submitted_by_email="ada@example.com",
            # Unique: `reference` carries a unique index, and three rows sharing None
            # collide on it rather than on anything this test is about.
            reference=f"DESK{index}",
            source="staff",
        ).insert()

    await _request_from_visitor(public, seeded, depts, email="ada@example.com")


async def test_a_double_click_does_not_create_two_requests(public, seeded, depts):
    """Two visits, two references and two acknowledgements for one person is a wrong
    register before it is an abuse problem. The second press gets the first reference."""
    first = await _request_from_visitor(public, seeded, depts, email="ada@example.com")
    second = await _request_from_visitor(public, seeded, depts, email="ada@example.com")

    assert second["reference"] == first["reference"]
    assert second["id"] == first["id"]
    assert await FormSubmission.find_all().count() == 1


async def test_two_genuinely_different_visits_are_both_booked(public, seeded, depts):
    """The collapse compares every answer, not just the address. Somebody booking Tuesday
    and then Wednesday a minute apart must end up with two visits -- telling them the
    second one is booked and then not booking it is the one failure a register cannot
    have."""
    first = await _request_from_visitor(
        public, seeded, depts, email="ada@example.com", visit_date="2026-09-01"
    )
    second = await _request_from_visitor(
        public, seeded, depts, email="ada@example.com", visit_date="2026-09-02"
    )

    assert first["reference"] != second["reference"]
    assert await FormSubmission.find_all().count() == 2


async def test_naming_two_different_unlisted_hosts_books_two_visits(
    public, admin, seeded, depts
):
    """The host a visitor types is a choice like any other, so it belongs in the collapse
    key. Without it the second request is handed the first one's reference and the second
    colleague is never told anybody is coming to see them -- a confirmed visit that does
    not exist, which is the failure test_two_genuinely_different_visits_are_both_booked
    exists to prevent, reached by a different road."""
    users = (await admin.get("/users")).json()
    office_admin_id = next(u["id"] for u in users if u["email"] == "admin@example.com")
    await admin.patch("/notifications/settings", json={"office_admin_user_id": office_admin_id})

    async def request_naming(host: str) -> dict:
        response = await public.post(
            "/public/submissions",
            json={
                "template_id": str(seeded.id),
                "requested_host_email": host,
                "data": {**VALID_VISITOR, "email": "ada@example.com"},
            },
        )
        assert response.status_code == 201, response.text
        return response.json()

    first = await request_naming("grace.hopper@thinkbridge.in")
    second = await request_naming("alan.turing@thinkbridge.in")

    assert first["reference"] != second["reference"]
    assert await FormSubmission.find_all().count() == 2


# --- everyone at once -------------------------------------------------------------


async def test_the_portal_goes_quiet_before_it_closes(
    public, seeded, depts, monkeypatch, no_mail
):
    """The emails are the amplified half and the half that cannot be recalled, so they stop
    first. The request is still recorded -- it is on the Requests dashboard either way."""
    monkeypatch.setattr(settings, "public_hourly_ceiling", 4)
    monkeypatch.setattr(settings, "public_ceiling_quiet_fraction", 0.5)
    monkeypatch.setattr(settings, "public_duplicate_window_seconds", 0)

    await _request_from_visitor(public, seeded, depts, email="one@example.com")
    assert no_mail == ["one@example.com", "approvers"]

    await _request_from_visitor(public, seeded, depts, email="two@example.com")
    # Two rows now, which is the quiet threshold, so this third one is recorded silently.
    created = await _request_from_visitor(public, seeded, depts, email="three@example.com")

    assert "three@example.com" not in no_mail
    assert await FormSubmission.find({"submitted_by_email": "three@example.com"}).count() == 1
    assert await AuditLog.find_one(
        {"action": "public_notifications_suppressed", "entity_id": created["id"]}
    )


async def test_the_portal_stops_accepting_over_the_hourly_ceiling(
    public, desk, seeded, depts, monkeypatch, no_mail
):
    monkeypatch.setattr(settings, "public_hourly_ceiling", 2)
    monkeypatch.setattr(settings, "public_duplicate_window_seconds", 0)

    await _request_from_visitor(public, seeded, depts, email="one@example.com")
    await _request_from_visitor(public, seeded, depts, email="two@example.com")

    refused = await public.post(
        "/public/submissions",
        json={
            "template_id": str(seeded.id),
            "department_id": str(depts["hr"].id),
            "requested_approver_id": None,
            "data": {**VALID_VISITOR, "email": "three@example.com"},
        },
    )
    assert refused.status_code in (422, 503)
    body = await _request_from_visitor(
        public, seeded, depts, email="three@example.com", expect=503
    )
    # 503 says the portal is busy. A 429 would be a claim about this caller, and naming
    # the address back would confirm to a stranger that it reached us.
    assert "three@example.com" not in str(body)

    # The one that matters: the desk is not a public caller and must keep working while
    # the portal is shut, or this ceiling is an outage anybody can trigger.
    walk_in = await desk.post(
        "/submissions", json={"template_id": str(seeded.id), "data": VALID_VISITOR}
    )
    assert walk_in.status_code == 201, walk_in.text


async def test_the_ceiling_can_be_switched_off(public, seeded, depts, monkeypatch):
    monkeypatch.setattr(settings, "public_hourly_ceiling", 0)
    monkeypatch.setattr(settings, "public_duplicate_window_seconds", 0)
    for index in range(3):
        await _request_from_visitor(public, seeded, depts, email=f"v{index}@example.com")


# --- throwaway inboxes ------------------------------------------------------------


async def test_a_disposable_address_is_refused_on_its_own_field(
    public, seeded, depts, monkeypatch
):
    """422 with the message keyed to `email`, not a bare 400: that is what lets the portal
    pin it to the input the visitor typed it into rather than to an alert at the top."""
    body = await _request_from_visitor(
        public, seeded, depts, email="throwaway@mailinator.com", expect=422
    )
    assert "email" in body["errors"]
    assert await FormSubmission.find_all().count() == 0

    monkeypatch.setattr(settings, "block_disposable_email", False)
    await _request_from_visitor(public, seeded, depts, email="throwaway@mailinator.com")


async def test_a_subdomain_of_a_blocked_domain_is_refused(public, seeded, depts):
    """Several of these services hand out a host per user, so an exact-match check would
    miss the address that reaches the same public inbox."""
    await _request_from_visitor(
        public, seeded, depts, email="ada@ada.mailinator.com", expect=422
    )


async def test_a_real_address_is_not_refused(public, seeded, depts):
    """The counterfactual. A blocklist that turns away a real contractor costs more than
    the bounced acknowledgement it saves."""
    await _request_from_visitor(public, seeded, depts, email="ada@thinkbridge.in")


def test_the_blocklist_file_was_actually_loaded():
    """Separate from the tests above, which would all still pass if the check were
    hardcoded. This one fails on a packaging regression -- the asset not shipping in the
    image -- which is the realistic way this control disappears."""
    assert "mailinator.com" in reputation.DOMAINS
    assert len(reputation.DOMAINS) > 50
    assert not any(d.startswith("#") for d in reputation.DOMAINS)
    # Alias forwarders reach a real permanent inbox, so listing them would refuse visitors
    # who do receive their badge. See the header of the asset file.
    assert "duck.com" not in reputation.DOMAINS
    assert "anonaddy.com" not in reputation.DOMAINS


def test_extra_blocked_domains_come_from_the_environment(monkeypatch):
    """The "block one more today" case, which should not need a code change."""
    monkeypatch.setattr(settings, "blocked_email_domains_extra", ["spam.example"])
    original = reputation.DOMAINS
    try:
        reputation.refresh()
        assert reputation.is_disposable("a@spam.example")
        assert reputation.is_disposable("a@sub.spam.example")
    finally:
        reputation.DOMAINS = original


# --- the silent-no-op guard -------------------------------------------------------


async def test_the_public_form_cannot_lose_its_email_field(admin, seeded):
    """Every per-address limit is keyed on the visitor's email, found by type rather than
    by key. Remove the field and all of them start matching nothing, with no error and no
    log line. That has to be loud at the moment somebody does it."""
    form = (await admin.get(f"/forms/{seeded.id}")).json()
    without_email = [f for f in form["fields"] if f["type"] != "email"]

    refused = await admin.patch(f"/forms/{seeded.id}", json={"fields": without_email})
    assert refused.status_code == 400, refused.text
    assert "email" in refused.json()["detail"].lower()

    # Still intact, so the portal's limits still apply.
    assert any(f["type"] == "email" for f in (await admin.get("/public/form")).json()["fields"])


async def test_an_internal_form_needs_no_email_field(admin, seeded):
    """The guard is about the *public* form. A staff-only template is reception's business
    and may ask whatever it likes."""
    internal = await admin.post(
        "/forms",
        json={
            "name": "Contractor sign-off",
            "slug": "contractor-sign-off",
            "fields": [{"key": "who", "label": "Who", "type": "text", "order": 1}],
        },
    )
    assert internal.status_code == 201, internal.text
    published = await admin.post(f"/forms/{internal.json()['id']}/publish")
    assert published.status_code == 200, published.text
