"""Regressions for every finding in docs/SECURITY-AUDIT.md.

One test per finding, each written so it fails on the code as it was. Kept apart from
test_api.py because the reason these exist is not the reason the rest exist: they are
not describing the product, they are pinning shut a hole somebody found.
"""

import io
import re
from pathlib import Path

import pytest
from fastapi import Request
from PIL import Image

from app.config import INSECURE_JWT_SECRET, Settings, production_secret_problem, settings
from app.main import app, lifespan
from app.models import FieldDef, FormSubmission, safe_filename
from app.ratelimit import client_ip
from app.routers.public import devtools_allowed
from app.services import visits
from app.validation import (
    EMAIL_RE,
    NESTED_QUANTIFIER_RE,
    pattern_problem,
    validate_submission,
)

from .conftest import ROTATED_PASSWORD, VALID_VISITOR
from .test_api import _request_from_visitor, _today_local


def _prod(**overrides) -> Settings:
    # _env_file=None: a real backend/.env would otherwise supply a strong secret and
    # the test would pass without the guard doing anything.
    return Settings(_env_file=None, environment="production", **overrides)


# --- finding 1: guessable visitor reference codes (high) ---


async def test_reference_codes_are_not_derived_from_the_submission_id(public, seeded, depts):
    """Codes came off the tail of the ObjectId, and those last four bytes are a
    per-process random byte plus a counter that ticks once per insert. Consecutive
    requests therefore got consecutive codes, and a visitor holding their own could
    work out their neighbour's."""
    # Two different visitors, not the same one twice: identical answers from one address
    # inside the duplicate window are now collapsed into a single request on purpose, which
    # would leave this test comparing a reference with itself. See services/abuse.py.
    first = await _request_from_visitor(
        public, seeded, depts, email="ada@example.com", visit_date=_today_local()
    )
    second = await _request_from_visitor(
        public, seeded, depts, email="grace@example.com", visit_date=_today_local()
    )

    # The ids really do sit next to each other -- the property the old scheme exposed.
    assert int(second["id"][-8:], 16) - int(first["id"][-8:], 16) < 100

    for body in (first, second):
        assert body["reference"] != body["id"][-8:].upper()
        assert body["reference"] not in str(body["id"]).upper()
        # Base32, so no 0/O or 1/I to misread down a phone line.
        assert all(c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567" for c in body["reference"])
    assert first["reference"] != second["reference"]


async def test_a_visitor_cannot_stamp_a_neighbours_visit(public, hr, seeded, depts):
    """The attack the old codes allowed: submit one request of your own, then check
    another visitor out while they are still in the building."""
    mine = await _request_from_visitor(public, seeded, depts, visit_date=_today_local())
    theirs = await _request_from_visitor(public, seeded, depts, visit_date=_today_local())
    for body in (mine, theirs):
        await hr.post(f"/submissions/{body['id']}/approve", json={})
    entered = await public.post("/public/visit/check-in", json={"code": theirs["reference"]})
    assert entered.status_code == 200

    # Everything derivable from my own code and my own id, which is all I am ever given.
    mine_ref = mine["reference"]
    for code in (
        theirs["id"][-8:].upper(),
        mine["id"][-8:].upper(),
        mine_ref[:-1] + chr(ord(mine_ref[-1]) + 1),
        mine_ref[:-1] + chr(ord(mine_ref[-1]) - 1),
    ):
        forged = await public.post("/public/visit/check-out", json={"code": code})
        assert forged.status_code == 404, code

    # The other visitor is still on site, and their own code still works on it.
    assert (await FormSubmission.get(theirs["id"])).checked_out_at is None
    left = await public.post("/public/visit/check-out", json={"code": theirs["reference"]})
    assert left.status_code == 200


async def test_the_badge_prints_the_code_the_portal_accepts(public, hr, seeded, depts):
    """One code for the whole journey. The badge derived its printed ID separately,
    which is the copy that silently drifts once the derivation changes."""
    body = await _request_from_visitor(public, seeded, depts, visit_date=_today_local())
    await hr.post(f"/submissions/{body['id']}/approve", json={})

    submission = await FormSubmission.get(body["id"])
    assert visits.reference(submission) == body["reference"]
    accepted = await public.post("/public/visit", json={"code": visits.reference(submission)})
    assert accepted.status_code == 200


async def test_rotating_the_badge_secret_does_not_touch_sessions(admin, monkeypatch):
    """Badge signatures keyed on jwt_secret, so neither key could be rotated without
    invalidating the other's artefacts. badge_secret is now separate, defaulting to
    jwt_secret so an existing deployment is unaffected by the change itself."""
    from app.config import settings
    from app.services import badge

    before = badge.sign("6a71cdcf0b3c0df5e4a195d7")
    assert (await admin.get("/auth/me")).status_code == 200

    monkeypatch.setattr(settings, "badge_secret", "y" * 48)
    assert badge.sign("6a71cdcf0b3c0df5e4a195d7") != before
    # The session cookie was minted under jwt_secret and is untouched by the rotation.
    assert (await admin.get("/auth/me")).status_code == 200


# --- finding 2: check-in, check-out and extend skipped the department gate ---


async def test_a_department_admin_cannot_stamp_another_departments_visit(
    public, hr, isms, desk, seeded, depts
):
    """These three took a bare id and ran no scope check at all, so any admin could
    act on any visit in the building -- the isolation _authorize_decision enforces
    for approve/reject. Reception keeps the whole building, because that is their
    job."""
    body = await _request_from_visitor(public, seeded, depts, visit_date=_today_local())
    await hr.post(f"/submissions/{body['id']}/approve", json={})

    for route in ("check-in", "check-out", "extend"):
        blocked = await isms.post(f"/submissions/{body['id']}/{route}", json={"minutes": 30})
        assert blocked.status_code == 404, route
    assert (await FormSubmission.get(body["id"])).checked_in_at is None

    assert (await desk.post(f"/submissions/{body['id']}/check-in")).status_code == 200
    extended = await hr.post(f"/submissions/{body['id']}/extend", json={"minutes": 30})
    assert extended.status_code == 200


# --- finding 3: unescaped HTML in outbound email ---


async def test_a_visitor_name_cannot_inject_html_into_the_email(
    public, seeded, depts, monkeypatch
):
    """The visitor supplies both the name and the recipient address, so an unescaped
    body turns the platform into a relay for organisation-branded HTML sent from its
    own domain and sending reputation."""
    sent: list[tuple[str, str]] = []

    async def _capture(to, subject, html, text=None, attachments=None, **_kwargs):
        sent.append((to, html))
        return True

    monkeypatch.setattr("app.services.email.send", _capture)
    hostile = '<a href="https://evil.test">Verify your visit</a>'
    await _request_from_visitor(public, seeded, depts, visitor_name=hostile)

    assert sent, "no acknowledgement was sent"
    _, html = sent[0]
    # Asserted against the visitor's own string rather than "the body contains no
    # <a href at all": the acknowledgement now carries a legitimate link to the
    # portal, and a rule about anchor tags in general would fail on ours while
    # saying nothing about theirs.
    assert hostile not in html, "the visitor's markup reached the body as markup"
    assert "&lt;a href=&quot;https://evil.test&quot;&gt;" in html
    assert "evil.test</a>" not in html


async def test_a_rejection_note_is_escaped_too(public, hr, seeded, depts, monkeypatch):
    sent: list[str] = []

    async def _capture(to, subject, html, text=None, attachments=None, **_kwargs):
        sent.append(html)
        return True

    body = await _request_from_visitor(public, seeded, depts)
    monkeypatch.setattr("app.services.email.send", _capture)
    await hr.post(f"/submissions/{body['id']}/reject", json={"note": "<script>x</script>"})

    assert sent and "<script>" not in sent[0]
    assert "&lt;script&gt;" in sent[0]


# --- finding 4: no production start-up guard ---


def test_a_settings_repr_carries_no_credentials():
    """pytest prints the whole model when an assertion anywhere near a settings object
    fails, so a plain repr put the live database password, the mail relay password and
    the signing keys into a terminal -- and from there into a CI log or a pasted
    traceback. Asserted on the repr rather than on each Field(repr=False), because it is
    the printed output that leaks and a future field added without the flag should fail
    this rather than pass a spelling check."""
    secrets = Settings(
        _env_file=None,
        jwt_secret="jwt-canary-value",
        badge_secret="badge-canary-value",
        ms_client_secret="ms-canary-value",
        mongo_uri="mongodb+srv://user:mongo-canary-value@cluster.example.net",
        azure_storage_connection_string="azure-canary-value",
        resend_api_key="resend-canary-value",
        smtp_password="smtp-canary-value",
        teams_webhook_url="https://example.com/teams-canary-value",
        seed_admin_password="seed-canary-value",
    )
    printed = repr(secrets)
    assert "canary" not in printed, f"a credential reached the repr: {printed}"
    # The values are hidden, not lost -- everything still reads back for real use.
    assert secrets.smtp_password == "smtp-canary-value"
    assert secrets.badge_key == "badge-canary-value"


def test_production_settings_must_carry_a_real_secret():
    """The one misconfiguration that leaves no symptom to notice later: the app comes
    up, logins work, and every session cookie and badge code on it is forgeable."""
    strong = "x" * 48
    assert production_secret_problem(Settings(_env_file=None, environment="development")) is None
    assert production_secret_problem(_prod(jwt_secret=strong)) is None
    # An unset BADGE_SECRET is fine -- badge_key falls back to the vetted jwt_secret.
    assert production_secret_problem(_prod(jwt_secret=strong, badge_secret="")) is None

    default = production_secret_problem(_prod(jwt_secret=INSECURE_JWT_SECRET))
    assert default and "JWT_SECRET" in default

    short = production_secret_problem(_prod(jwt_secret="tooshort"))
    assert short and "shorter than" in short

    badge = production_secret_problem(_prod(jwt_secret=strong, badge_secret="alsoshort"))
    assert badge and "BADGE_SECRET" in badge


async def test_startup_refuses_to_serve_production_on_a_development_secret(monkeypatch):
    """The guard is wired into lifespan, not merely defined beside it."""
    from app.config import settings

    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "jwt_secret", INSECURE_JWT_SECRET)
    with pytest.raises(RuntimeError, match="Refusing to start"):
        async with lifespan(app):
            pass


# --- finding 5 and 6: unbounded input, and ReDoS from an admin-authored pattern ---


def test_text_answers_have_a_ceiling_without_one_in_the_template():
    """A field nobody set max_length on accepted megabytes, five times an hour, from
    anyone on the internet -- and every byte is stored and re-rendered forever."""
    fields = [
        FieldDef(key="note", type="text", label="Note"),
        FieldDef(key="story", type="textarea", label="Story"),
    ]
    _, errors = validate_submission(fields, {"note": "a" * 501, "story": "b" * 5001})
    assert "at most 500" in errors["note"]
    assert "at most 5000" in errors["story"]

    cleaned, errors = validate_submission(fields, {"note": "a" * 500, "story": "b" * 5000})
    assert errors == {}

    # An explicit limit in the builder still wins, in both directions.
    tighter = [FieldDef(key="note", type="text", label="Note", max_length=10)]
    _, errors = validate_submission(tighter, {"note": "a" * 11})
    assert "at most 10" in errors["note"]

    looser = [FieldDef(key="note", type="text", label="Note", max_length=2000)]
    _, errors = validate_submission(looser, {"note": "a" * 1500})
    assert errors == {}


def test_groups_have_a_row_ceiling_without_one_in_the_template():
    group = FieldDef(
        key="items",
        type="group",
        label="Items",
        fields=[FieldDef(key="name", type="text", label="Name")],
    )
    _, errors = validate_submission([group], {"items": [{"name": "x"}] * 21})
    assert "at most 20" in errors["items"]


def test_catastrophic_patterns_are_rejected_at_save_time():
    """`re` has no timeout and no backtracking budget, so a nested quantifier on a
    public form field stalls the event loop -- and one uvicorn process is the whole
    API, not just that request."""
    for hostile in (r"^(a+)+$", r"(x*)*", r"(\d+){2,}"):
        problem = pattern_problem(hostile)
        assert problem and "exponential" in problem, hostile

    assert pattern_problem("([unclosed") is not None
    for fine in (r"^[A-Z]{3}$", r"^\d{4}-\d{2}-\d{2}$", r"^[a-z0-9_]+$"):
        assert pattern_problem(fine) is None, fine


def test_the_clients_redos_guard_has_not_drifted_from_this_one():
    """`rulesFor` in frontend/lib/rhf-rules.ts re-applies this same pattern before it
    hands a template's regex to `new RegExp`, because the two blast radii are different:
    here a nested quantifier stalls the event loop, there it freezes a reception tablet
    with a visitor standing at it.

    Two copies of one regex in two languages is the arrangement, so the failure mode is
    drift -- someone tightens this one, the client keeps the loose one, and the guard
    that reads as present is a guard that stopped covering the new case. Asserted by
    reading the file rather than by a JS test runner, which the frontend does not have
    and which this does not justify installing.
    """
    source = (
        Path(__file__).resolve().parents[2] / "frontend" / "lib" / "rhf-rules.ts"
    ).read_text(encoding="utf-8")
    declared = re.search(r"^const NESTED_QUANTIFIER = /(.+)/;$", source, re.M)
    assert declared, "NESTED_QUANTIFIER is gone from rhf-rules.ts, or was renamed"
    # JS regex literals escape the delimiter as `\/`; Python's pattern does not.
    assert declared.group(1).replace(r"\/", "/") == NESTED_QUANTIFIER_RE.pattern

    # And it is actually wired in -- a constant nothing consults would pass the check above.
    assert "NESTED_QUANTIFIER.test(field.regex)" in source


async def test_the_form_builder_refuses_a_catastrophic_pattern(admin):
    def _form(pattern):
        return {
            "name": "Pattern",
            "slug": "pattern",
            "fields": [{"key": "code", "type": "text", "label": "Code", "regex": pattern}],
        }

    refused = await admin.post("/forms", json=_form(r"^(a+)+$"))
    assert refused.status_code == 400
    assert "exponential" in refused.json()["detail"]

    assert (await admin.post("/forms", json=_form("([unclosed"))).status_code == 400
    assert (await admin.post("/forms", json=_form(r"^[A-Z]{3}$"))).status_code == 201


# --- finding 8: image answers were checked against a deny-list ---


def test_image_answers_must_look_like_a_path_the_server_generated():
    """The deny-list caught "..", leading slashes and "://" and let a drive-anchored
    Windows path through -- pathlib drops the base when the right operand has a drive,
    so Path(".local-blob") / "C:/Windows/win.ini" is C:/Windows/win.ini, which the
    local-disk storage fallback would then read."""
    fields = [FieldDef(key="photo", type="image", label="Photo")]
    hostile = [
        "../../etc/passwd",
        "/etc/passwd",
        "https://evil.test/x.png",
        "C:/Windows/win.ini",
        r"C:\Windows\win.ini",
        "photos/2026/08/deadbeef.jpg",  # right shape, wrong length of hex
        "secrets/2026/08/" + "a" * 32 + ".png",  # not a prefix the server issues
        # Real prefixes, wrong kind: an attachment never passed face detection and a
        # badge is the server's own output (pentest 2026-11-29 #10).
        "attachments/2026/08/" + "a" * 32 + ".png",
        "badges/2026/08/" + "a" * 32 + ".png",
    ]
    for value in hostile:
        _, errors = validate_submission(fields, {"photo": value})
        assert errors, f"{value} should have been rejected"

    good = "photos/2026/08/" + "a" * 32 + ".png"
    cleaned, errors = validate_submission(fields, {"photo": good})
    assert errors == {} and cleaned["photo"] == good


async def test_an_uploaded_photo_still_passes_the_stricter_check(desk, seeded, admin):
    """The allow-list has to accept what POST /files actually hands back, or the fix
    quietly breaks every submission carrying a photo."""
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (10, 10), (1, 2, 3)).save(buf, format="PNG")
    upload = await desk.post(
        "/files", params={"kind": "photos"}, files={"file": ("me.png", buf.getvalue(), "image/png")}
    )
    blob_path = upload.json()["blob_path"]

    fields = [FieldDef(key="photo", type="image", label="Photo")]
    cleaned, errors = validate_submission(fields, {"photo": blob_path})
    assert errors == {} and cleaned["photo"] == blob_path
    assert (await desk.get("/files/url", params={"path": blob_path})).status_code == 200


# --- finding 9: a malformed id was a 500 ---


async def test_a_malformed_id_is_a_404_not_a_500(desk, seeded):
    """A 500 for "not an ObjectId" against a 404 for "an ObjectId that does not exist"
    is a weak oracle for what a real id looks like, and it inflates error alarms."""
    bad = "not-an-object-id"
    for path in (f"/submissions/{bad}", f"/submissions/{bad}/badge", f"/forms/{bad}"):
        assert (await desk.get(path)).status_code == 404, path
    for path in (f"/submissions/{bad}/check-in", f"/submissions/{bad}/check-out"):
        assert (await desk.post(path)).status_code == 404, path

    extended = await desk.post(f"/submissions/{bad}/extend", json={"minutes": 30})
    assert extended.status_code == 404
    created = await desk.post("/submissions", json={"template_id": bad, "data": {}})
    assert created.status_code == 404


# --- finding 11: stateless sessions outlived the credentials behind them ---


async def test_changing_a_password_ends_the_sessions_already_issued(admin, desk, seeded):
    """A reset that leaves the old cookie working has not reset anything. is_active
    covered deactivation only."""
    me = await desk.get("/auth/me")
    assert me.status_code == 200

    changed = await admin.patch(f"/users/{me.json()['id']}", json={"password": ROTATED_PASSWORD})
    assert changed.status_code == 200

    assert (await desk.get("/auth/me")).status_code == 401
    assert (await desk.get("/submissions")).status_code == 401


async def test_demoting_an_admin_ends_their_session(admin, hr, seeded, depts):
    """An admin demoted at 10am must not keep approving until their cookie expires."""
    me = await hr.get("/auth/me")
    assert me.status_code == 200

    await admin.patch(f"/users/{me.json()['id']}", json={"role": "receptionist"})
    assert (await hr.get("/auth/me")).status_code == 401


async def test_an_unrelated_edit_leaves_the_session_alone(admin, desk, seeded):
    """Renaming somebody is not a credential change. Logging them out for it would
    make the guard the sort of thing an administrator learns to avoid using."""
    me = await desk.get("/auth/me")
    await admin.patch(f"/users/{me.json()['id']}", json={"full_name": "Desk Renamed"})
    assert (await desk.get("/auth/me")).status_code == 200


# --- finding 12: response hardening ---


async def test_responses_carry_the_hardening_headers(desk):
    response = await desk.get("/submissions")
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    # A JSON API should never load a script, a style or a frame.
    assert response.headers["Content-Security-Policy"] == "default-src 'none'; frame-ancestors 'none'"


async def test_hsts_follows_the_scheme_not_only_the_environment(desk):
    """`is_prod` alone failed open: a deployment that forgets ENVIRONMENT serves over
    TLS with no HSTS and hands out session cookies without Secure."""
    plain = await desk.get("/health")
    assert "Strict-Transport-Security" not in plain.headers

    secure = await desk.get("https://test/health")
    assert "Strict-Transport-Security" in secure.headers


def test_relay_choice_prefers_resend_and_defaults_to_logging():
    """Which provider carries the mail is a key, not a code path. Pinned because a stray
    RESEND_API_KEY left in a production environment silently moves every visitor email
    onto the test provider, where anything but the account owner's address is refused."""
    assert Settings(_env_file=None).mail_provider is None
    assert Settings(_env_file=None, smtp_host="smtp.example.com").mail_provider == "smtp"
    assert (
        Settings(_env_file=None, resend_api_key="re", smtp_host="smtp.example.com").mail_provider
        == "resend"
    )


async def test_an_unresolvable_site_timezone_stops_the_app_starting(monkeypatch):
    """It used to surface as a 500 on the first submission and on /public/today while
    logins and list reads kept working -- one wrong variable reading as a broken app."""
    monkeypatch.setattr(settings, "site_timezone", "Not/AZone")
    with pytest.raises(RuntimeError, match="SITE_TIMEZONE"):
        async with lifespan(app):
            pass


# --- the submission body itself ---


async def test_a_submitted_file_reference_must_look_like_one_the_server_made(
    public, seeded, depts
):
    """`files` was written through to the document untouched. Reads re-check the shape, but
    the photo retention sweep does not: it hands blob_path straight to storage.delete, so on
    the local-disk fallback an unvalidated `../../..` is Path.unlink() on a file of the
    caller's choosing, ninety days after they chose it."""
    refused = await public.post(
        "/public/submissions",
        json={
            "template_id": str(seeded.id),
            "department_id": str(depts["hr"].id),
            "requested_approver_id": None,
            "data": VALID_VISITOR,
            "files": [
                {
                    "field_key": "photo",
                    "blob_path": "photos/2026/08/../../../../etc/passwd",
                    "filename": "x.jpg",
                    "size": 10,
                    "content_type": "image/jpeg",
                }
            ],
        },
    )
    assert refused.status_code == 422, refused.text
    assert await FormSubmission.find_all().count() == 0


async def test_the_files_array_is_bounded(public, seeded, depts):
    """Unbounded, one anonymous request could store a document up to Mongo's 16MB ceiling."""
    one = {
        "field_key": "photo",
        "blob_path": "photos/2026/08/" + "a" * 32 + ".jpg",
        "filename": "x.jpg",
        "size": 10,
        "content_type": "image/jpeg",
    }
    refused = await public.post(
        "/public/submissions",
        json={
            "template_id": str(seeded.id),
            "department_id": str(depts["hr"].id),
            "requested_approver_id": None,
            "data": VALID_VISITOR,
            "files": [one] * 21,
        },
    )
    assert refused.status_code == 422, refused.text


async def test_an_oversized_body_is_refused_before_it_is_parsed(public, seeded):
    """The cheapest attack on the portal was never a clever one: a 100MB JSON body was
    parsed into Python objects in full before any check in the route ran."""
    huge = await public.post(
        "/public/submissions",
        content=b"{}",
        headers={"content-type": "application/json", "content-length": str(200 * 1024 * 1024)},
    )
    assert huge.status_code == 413


def test_a_validated_email_cannot_carry_a_second_header():
    """EMAIL_RE excluding whitespace is load-bearing, not cosmetic: the address becomes the
    To header of a message whose recipient an anonymous caller chose. Pinned because a PR
    relaxing this regex to accept quoted local parts would reopen it silently."""
    assert not EMAIL_RE.match("a@b.com\nBcc: victim@example.com")
    assert not EMAIL_RE.match("a@b.com\r\nBcc: victim@example.com")
    assert not EMAIL_RE.match("a@b.com Bcc: victim@example.com")
    assert EMAIL_RE.match("ada@example.com")


def test_the_rate_limit_key_is_not_the_callers_to_choose(monkeypatch):
    """slowapi's own key_func reads request.client.host, which uvicorn rewrites from the
    *leftmost* X-Forwarded-For entry when --forwarded-allow-ips is "*" -- i.e. from a value
    the caller sent. Every per-IP limit on the portal, and every audit row's ip, rested on
    that. A proxy appends, so the address it observed is the last one."""

    def request_with(headers: list[tuple[bytes, bytes]], client=("10.0.0.4", 1234)):
        return Request({"type": "http", "headers": headers, "client": client})

    spoofed = request_with([(b"x-forwarded-for", b"1.2.3.4, 203.0.113.9:5001")])
    assert client_ip(spoofed) == "203.0.113.9"

    # A second header line does not win by arriving first either.
    two_lines = request_with(
        [(b"x-forwarded-for", b"1.2.3.4"), (b"x-forwarded-for", b"203.0.113.9")]
    )
    assert client_ip(two_lines) == "203.0.113.9"

    # No proxy in front: the socket is all there is, which is what local development has.
    assert client_ip(request_with([])) == "10.0.0.4"
    # IPv6 arrives bracketed with a port, and has colons of its own to not truncate at.
    v6 = request_with([(b"x-forwarded-for", b"[2001:db8::1]:443")])
    assert client_ip(v6) == "2001:db8::1"


def test_the_devtools_allow_list_matches_addresses_and_ranges(monkeypatch):
    """The list is operator-typed, so the two things that must not happen are a typo
    taking the route down and a near-miss address being let through."""
    monkeypatch.setattr(
        settings, "devtools_allow_ips", ["127.0.0.1", "203.0.113.0/24", "2001:db8::/32"]
    )

    assert devtools_allowed("127.0.0.1")
    assert devtools_allowed("203.0.113.77")  # inside the range
    assert devtools_allowed("2001:db8::5")  # v6 range, v6 caller
    assert not devtools_allowed("203.0.114.1")  # neighbouring range, not this one
    assert not devtools_allowed("::1")  # loopback, but v6 and not listed
    assert not devtools_allowed("unknown")  # what client_ip reports with no socket

    # A typo is skipped, not raised: the rest of the list still works and the bad entry
    # matches nothing. A 500 here would blank the page for every visitor at once.
    monkeypatch.setattr(settings, "devtools_allow_ips", ["not-an-address", "127.0.0.1"])
    assert devtools_allowed("127.0.0.1")
    assert not devtools_allowed("10.0.0.1")

    # Empty list: nobody is exempt, which is what "lock it down" has to mean.
    monkeypatch.setattr(settings, "devtools_allow_ips", [])
    assert not devtools_allowed("127.0.0.1")


# --- finding: the filename was echoed and stored as the caller wrote it ---
#
# routers/files.py did `(file.filename or "upload")[-120:]` under a comment saying it was
# sanitised. Truncation is not sanitisation, and truncating from the *left* keeps the tail
# an attacker controls while discarding the part a real filename identifies itself by.
# models.FileRef bounded the length and nothing else, and POST /public/submissions writes
# that array through untouched -- so an anonymous caller chose the string outright.


@pytest.mark.parametrize(
    "sent,expected",
    [
        # The whole path goes, not just its separators: what is left is the name.
        ("../../etc/passwd", "passwd"),
        (r"..\..\windows\win.ini", "win.ini"),
        ("/absolute/path/photo.png", "photo.png"),
        ('quote".jpg', "quote_.jpg"),
        # CR/LF and the header punctuation with it, so this can never end a quoted
        # Content-Disposition value and start something of its own.
        ("head\r\nSet-Cookie: a=b.jpg", "head_Set-Cookie_ a_b.jpg"),
        ("nul\x00byte.jpg", "nul_byte.jpg"),
        ("...hidden.jpg", "hidden.jpg"),
        ("trailing.jpg...  ", "trailing.jpg"),
        ("", "upload"),
        ("...", "upload"),
        (None, "upload"),
    ],
)
def test_a_filename_is_reshaped_into_one_the_server_would_have_written(sent, expected):
    assert safe_filename(sent) == expected


def test_a_filename_cannot_grow_without_bound():
    assert len(safe_filename("a" * 5000 + ".jpg")) == 120


async def test_the_upload_response_echoes_a_safe_name(desk):
    buf = io.BytesIO()
    Image.new("RGB", (10, 10), (1, 2, 3)).save(buf, format="PNG")
    response = await desk.post(
        "/files",
        params={"kind": "photos"},
        files={"file": ("../../../etc/shadow.png", buf.getvalue(), "image/png")},
    )
    assert response.status_code == 201, response.text
    assert response.json()["filename"] == "shadow.png"


async def test_a_filename_on_a_submitted_file_reference_is_sanitised(public, seeded, depts):
    """The boundary that had nothing at all. The upload response being clean is worth
    little on its own -- the client is free not to send that value back, and this array is
    what actually reaches the database."""
    hostile = "../../evil\r\n<script>.jpg"
    department_id = str(depts["hr"].id)
    approvers = (await public.get(f"/public/departments/{department_id}/approvers")).json()
    created = await public.post(
        "/public/submissions",
        json={
            "template_id": str(seeded.id),
            "department_id": department_id,
            "requested_approver_id": approvers[0]["id"],
            "data": VALID_VISITOR,
            "files": [
                {
                    "field_key": "photo",
                    "blob_path": "photos/2026/08/" + "a" * 32 + ".jpg",
                    "filename": hostile,
                    "size": 10,
                    "content_type": "image/jpeg",
                }
            ],
        },
    )
    assert created.status_code == 201, created.text

    stored = await FormSubmission.find_one({})
    name = stored.files[0].filename
    assert name == "evil_script_.jpg"
    for forbidden in ("..", "/", "\\", "\r", "\n", "<", ">"):
        assert forbidden not in name


# --- finding: the two early returns in security_headers bypassed CORS ---
#
# Starlette's add_middleware inserts at index 0 and the stack is built in reverse, so the
# LAST middleware registered is the OUTERMOST. security_headers was registered after
# CORSMiddleware, which put it outside -- and a response it returns itself never reaches
# CORSMiddleware, so it went back with no Access-Control-Allow-Origin. The browser then
# refuses to let the page read the body, and a real 413/403 with a sentence explaining
# itself arrived in the frontend as an opaque "Failed to fetch".
#
# Found in a browser, not here: both responses are correct at the HTTP level and only a
# CORS-enforcing client can tell the difference.


@pytest.mark.parametrize("origin", ["http://localhost:3000"])
async def test_a_blocked_address_can_still_read_why_it_was_refused(public, seeded, admin, origin):
    from app.models import BlockedIP
    from app.services import blocklist

    await BlockedIP(ip="203.0.113.5", reason="probing", blocked_by_email="a@b.com").insert()
    blocklist.invalidate()

    refused = await public.get(
        "/public/departments",
        headers={"origin": origin, "x-forwarded-for": "10.0.0.1, 203.0.113.5"},
    )
    assert refused.status_code == 403
    # Without this header the browser discards the body and the visitor sees a network
    # error rather than the sentence above.
    assert refused.headers.get("access-control-allow-origin") == origin


async def test_an_oversized_body_can_still_read_why_it_was_refused(public, seeded):
    """The same bug, on the guard that predates the blocklist."""
    refused = await public.post(
        "/public/submissions",
        headers={
            "origin": "http://localhost:3000",
            "content-type": "application/json",
            "content-length": str(500 * 1024 * 1024),
        },
        content=b"{}",
    )
    assert refused.status_code == 413
    assert refused.headers.get("access-control-allow-origin") == "http://localhost:3000"


# --- pentest 2026-11-29: B. malformed numbers and unhandled errors ---


@pytest.mark.parametrize(
    "path, body",
    [
        ("/public/visit", '{"code":1e999}'),
        ("/public/visit/badge", '{"code":-1e999}'),
        ("/public/submissions", "1e999"),
    ],
)
async def test_a_non_finite_number_is_a_422_not_a_500(public, path, body):
    """Python's json reads 1e999 as inf; the default 422 handler then failed to
    serialise it and the request died as a bare 500 (pentest #8, #11)."""
    response = await public.post(path, content=body, headers={"content-type": "application/json"})
    assert response.status_code == 422


async def test_a_non_finite_number_on_a_staff_route_is_a_422(desk, seeded):
    response = await desk.post(
        "/submissions/verify", content='{"code":1e999}', headers={"content-type": "application/json"}
    )
    assert response.status_code == 422
    extended = await desk.post(
        "/submissions/zzz/extend", content='{"minutes":1e999}', headers={"content-type": "application/json"}
    )
    assert extended.status_code == 422


async def test_an_unhandled_error_is_json_with_headers_and_a_request_id(desk, seeded, monkeypatch):
    """Pentest #5, #14: a crash used to escape the header middleware -- bare text/plain,
    no hardening headers, nothing to correlate it with the log line."""

    async def boom(code):
        raise RuntimeError("simulated failure")

    monkeypatch.setattr(visits, "find_by_reference", boom)
    response = await desk.post("/submissions/verify", json={"code": "not-a-badge"})
    assert response.status_code == 500
    assert response.json()["detail"] == "Internal server error"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Content-Security-Policy"] == "default-src 'none'; frame-ancestors 'none'"
    assert re.fullmatch(r"[0-9a-f]{32}", response.headers["X-Request-ID"])
    assert response.json()["request_id"] == response.headers["X-Request-ID"]


async def test_every_response_carries_a_request_id(desk):
    assert re.fullmatch(r"[0-9a-f]{32}", (await desk.get("/health")).headers["X-Request-ID"])


# --- pentest 2026-11-29: C. logout ends the session server-side ---


async def test_logout_revokes_the_token_not_just_the_cookie(desk, seeded):
    """Pentest #13: logout only cleared the cookie, so a copied token kept working."""
    token = desk.cookies.get("vl_session")
    assert (await desk.post("/auth/logout")).status_code == 204
    desk.cookies.set("vl_session", token)
    assert (await desk.get("/auth/me")).status_code == 401


async def test_logging_back_in_after_logout_works(desk, seeded):
    from .conftest import DESK

    await desk.post("/auth/logout")
    address, secret = DESK
    assert (await desk.post("/auth/login", json={"email": address, "password": secret})).status_code == 200
    assert (await desk.get("/auth/me")).status_code == 200


async def test_logout_without_a_session_is_still_a_204(anon):
    assert (await anon.post("/auth/logout")).status_code == 204


# --- pentest 2026-11-29: H. no API map for anonymous visitors in production ---


def test_api_docs_are_off_in_production():
    """Pentest #16: /openapi.json and /docs listed all 58 routes to anyone."""
    from app.main import api_docs_urls

    assert api_docs_urls(Settings(environment="production")) == {
        "docs_url": None,
        "redoc_url": None,
        "openapi_url": None,
    }
    assert api_docs_urls(Settings(environment="development")) == {}


async def test_api_docs_stay_on_outside_production(anon):
    assert (await anon.get("/openapi.json")).status_code == 200
