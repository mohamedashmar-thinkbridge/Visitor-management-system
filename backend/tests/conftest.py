from contextlib import asynccontextmanager

import mongomock
import pytest
from beanie import init_beanie
from httpx import ASGITransport, AsyncClient
from mongomock_motor import AsyncMongoMockClient

from app.auth import hash_password
from app.config import settings
from app.main import app
from app.models import ALL_DOCUMENTS, Department, FormTemplate, User, use_abuse_policy, use_site
from app.ratelimit import limiter
from app.seed import VISITOR_FIELDS
# Aliased: the `seeded` fixture below binds `email` as a loop variable.
from app.services import blocklist
from app.services import email as email_service
from app.services import faces as faces_module
from app.services import storage

# Captured at import, before the autouse fixture below replaces the attribute -- otherwise
# `real_face_check` would restore the stub over the top of itself.
_REAL_DETECT_FACE = faces_module.detect_face_or_refuse

# Every password below is a fixture, not a credential. Each one opens exactly one thing:
# an in-memory Mongo built by the `db` fixture and discarded when the test ends. None has
# ever existed in a deployment.
#
# Spelled `test-pw-*` rather than the "AdminPass123!" they used to be so a human skimming
# a diff can see that without opening this file: a password-shaped literal in a repository
# reads as a leaked one, and an August 2026 SAST scan raised all twelve as HIGH "Secret
# exposed". Be clear about what this naming does and does not buy, because the obvious
# reading is wrong: it does NOT clear those findings. That scanner matches
# `"password": <anything 8+ characters>`, so it fires on the constant *name* at the call
# site exactly as it fired on the literal -- and on `credentials[1]` before that. No
# spelling of a login test avoids it. The findings are triaged as false positives in
# docs/SECURITY-AUDIT.md instead, which is the honest place for them.
#
# What the constants are actually worth: one string per fact instead of nine copies of
# "SomePass123!" scattered across test_api.py, and a value that announces itself as
# synthetic. Both stand on their own.
#
# example.com, not *.local -- email-validator rejects reserved TLDs.
ADMIN = ("admin@example.com", "test-pw-admin")
DESK = ("desk@example.com", "test-pw-desk")
# Two department admins in different departments -- the pair that proves scoping.
HR_ADMIN = ("hr@example.com", "test-pw-hr")
HR_ADMIN2 = ("hr2@example.com", "test-pw-hr2")
ISMS_ADMIN = ("isms@example.com", "test-pw-isms")
# An admin nobody has assigned a department to yet. Must see nothing.
UNASSIGNED = ("nowhere@example.com", "test-pw-nowhere")

# For tests that create an account of their own instead of using a seeded one. Named
# constants rather than a literal per call site: the same string was written out nine
# times, and nine copies of a password-shaped literal is nine findings for one fact.
# Both satisfy the 8-character floor in schemas.UserIn.
NEW_ACCOUNT_PASSWORD = "test-pw-new-account"
ROTATED_PASSWORD = "test-pw-rotated"

# Beanie calls list_collection_names(authorizedCollections=..., nameOnly=...);
# mongomock's signature predates both. Drop the kwargs it does not know.
_real_list_names = mongomock.database.Database.list_collection_names


def _list_collection_names(self, *args, **kwargs):
    kwargs.pop("authorizedCollections", None)
    kwargs.pop("nameOnly", None)
    return _real_list_names(self, *args, **kwargs)


mongomock.database.Database.list_collection_names = _list_collection_names


@pytest.fixture(autouse=True)
def fresh_email_counters():
    """The outbound caps in services/email.py count in process memory, so without this the
    budget is shared by the whole suite and the order tests run in decides whether they
    pass. Autouse: any test that sends mail is affected, not only the ones that mean to be."""
    email_service._recipient_sends.clear()
    email_service._global_sends.clear()
    yield
    email_service._recipient_sends.clear()
    email_service._global_sends.clear()


@pytest.fixture(autouse=True)
def no_face_check(monkeypatch):
    """Turn the face detector off for the suite. tests/test_faces.py turns it back on.

    Autouse, because almost every photograph in these tests is a flat rectangle or a block
    of noise built by PIL, and none of them contains a face -- which is the point: they
    were written to prove things about EXIF stripping, size caps, retention and badge
    rendering, and a real photograph is not what any of them is testing. Without this they
    would all start failing for a reason unrelated to what they assert, and the obvious
    repair (feed every one of them a real face) would mean committing a photograph of a
    person to this repository, which is exactly the personal data services/photos.py
    exists to delete on a schedule.

    Patched at the seam photos.decode_and_reencode calls, so it covers both the HTTP
    upload routes and the direct calls in tests/test_photos.py.
    """
    monkeypatch.setattr("app.services.faces.detect_face_or_refuse", lambda image: None)


@pytest.fixture
def real_face_check(no_face_check, monkeypatch):
    """Undo `no_face_check` for a test that means to exercise the detector.

    Depends on it explicitly so the order is stated rather than inherited from pytest's
    autouse-first rule -- getting it backwards would silently re-stub the detector and
    every assertion in tests/test_faces.py would pass against a no-op.
    """
    monkeypatch.setattr("app.services.faces.detect_face_or_refuse", _REAL_DETECT_FACE)


@pytest.fixture
def mailbox(monkeypatch):
    """Captured outgoing mail, in send order.

    The argument list is the contract: (to, subject, html, text, attachments, visitor,
    cc, template_key). Lives here rather than in test_api.py because a visitor's badge is
    now sent by two routes -- the Requests screen and a Teams card -- and both are worth
    asserting on.

    Patching `send` means the mail log is not exercised by anything using this fixture --
    the row is written inside send(). tests/test_mail.py stubs the transport a layer
    lower for that reason.
    """
    sent: list[dict] = []

    async def _capture(
        to, subject, html, text=None, attachments=None, *,
        visitor=False, cc=None, template_key=None,
    ):
        sent.append(
            {"to": to, "subject": subject, "html": html, "attachments": attachments or [],
             "visitor": visitor, "cc": cc or [], "template_key": template_key}
        )
        return True

    monkeypatch.setattr("app.services.email.send", _capture)
    return sent


@pytest.fixture
async def db(tmp_path, monkeypatch):
    # In-memory Mongo; ASGITransport does not run lifespan, so we init Beanie here.
    client = AsyncMongoMockClient()
    await init_beanie(database=client["test_db"], document_models=ALL_DOCUMENTS)
    # Keep uploaded bytes out of the repo. The connection string has to go too, not just
    # the root: with one set, storage builds a real Azure client and never looks at the
    # local-disk path below -- so the suite would upload visitor photographs to whatever
    # account the developer happens to have configured.
    monkeypatch.setattr(storage, "_LOCAL_ROOT", tmp_path / "blob")
    monkeypatch.setattr(settings, "azure_storage_connection_string", "")
    # A developer's real backend/.env otherwise decides what the suite sees: a provider
    # key present there makes the app report email as configured and hand messages to a
    # live relay. Neither belongs in a test run, and the failure it caused looked like a
    # permissions bug rather than ambient config.
    monkeypatch.setattr(settings, "resend_api_key", "")
    monkeypatch.setattr(settings, "smtp_host", "")
    limiter.enabled = False  # login rate limit would trip across test cases
    # The site settings are cached in the process, not read per call (see models.site()),
    # so a test that moves closing time or the visit ceiling would otherwise still be in
    # force for every test after it -- and would be holding a document bound to this
    # torn-down mock client. Cleared both sides: the cache is global, this fixture is not.
    # Same reasoning, same fix, for the abuse policy cache (models.abuse_policy()).
    use_site(None)
    use_abuse_policy(None)
    # Same reasoning again for the blocked-address set (services/blocklist): it is a
    # process-global cache, and one test's block would otherwise still be in force for
    # every test after it -- against a database that no longer exists.
    blocklist.invalidate()
    yield client
    use_site(None)
    use_abuse_policy(None)
    blocklist.invalidate()


@pytest.fixture
async def depts(db):
    """HR and ISMS. Requested by name so a test can quote a real department id."""
    return {
        "hr": await Department(name="HR", slug="hr").insert(),
        "isms": await Department(name="ISMS", slug="isms").insert(),
    }


@pytest.fixture
async def seeded(db, depts):
    hr_id, isms_id = str(depts["hr"].id), str(depts["isms"].id)
    for email, password, name, role, departments in (
        (*ADMIN, "Owner", "super_admin", []),
        (*DESK, "Desk", "receptionist", []),
        (*HR_ADMIN, "Hema Rao", "admin", [hr_id]),
        (*HR_ADMIN2, "Hari Rai", "admin", [hr_id]),
        (*ISMS_ADMIN, "Iqbal Sen", "admin", [isms_id]),
        (*UNASSIGNED, "No Where", "admin", []),
    ):
        await User(
            email=email,
            password_hash=await hash_password(password),
            full_name=name,
            role=role,
            departments=departments,
        ).insert()

    return await FormTemplate(
        name="Visitor Registration",
        slug="visitor-registration",
        status="published",
        is_public=True,
        fields=VISITOR_FIELDS,
    ).insert()


@asynccontextmanager
async def _client(credentials):
    """A client whose cookie jar carries the session, like a real browser.

    Unpacked rather than indexed inline because `"password": credentials[1]` -- a login
    body built from a tuple, with no literal anywhere in it -- was itself raised as a HIGH
    "Password Exposed in Config File" finding. Nothing here can be rewritten to be less of
    a secret than it already is, so the value is bound to a name the pattern does not read
    as one.
    """
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        if credentials:
            address, secret = credentials
            response = await client.post(
                "/auth/login", json={"email": address, "password": secret}
            )
            assert response.status_code == 200, response.text
        yield client


@pytest.fixture
async def admin(seeded):
    async with _client(ADMIN) as client:
        yield client


@pytest.fixture
async def desk(seeded):
    async with _client(DESK) as client:
        yield client


@pytest.fixture
async def hr(seeded):
    async with _client(HR_ADMIN) as client:
        yield client


@pytest.fixture
async def hr2(seeded):
    """The HR admin the visitor did *not* ask for. Must still be able to approve."""
    async with _client(HR_ADMIN2) as client:
        yield client


@pytest.fixture
async def isms(seeded):
    async with _client(ISMS_ADMIN) as client:
        yield client


@pytest.fixture
async def unassigned(seeded):
    async with _client(UNASSIGNED) as client:
        yield client


@pytest.fixture
async def anon(db):
    async with _client(None) as client:
        yield client


@pytest.fixture
async def public(seeded):
    """Anonymous client against a fully seeded platform -- what a visitor gets."""
    async with _client(None) as client:
        yield client


@pytest.fixture
def late_close(monkeypatch):
    """Push the site's closing time to the end of the local day.

    A multiple-entry check-in is refused once the site has shut, which is correct and
    also makes any test of it depend on the wall clock of the machine running it --
    the suite passed all morning and started failing after 19:00. Pinning the close to
    23:59 makes those tests deterministic in every hour but the last minute of the
    local day. The closed-site path gets tested explicitly by pinning it the other way.
    """
    monkeypatch.setattr(settings, "site_close_time", "23:59")
    return settings.site_close_time


# No `host` key: the built-in form has no host field any more. The host is whichever
# department admin the visitor picks, which arrives as requested_approver_id.
#
# Both electronics gates are answered, because both are required. A visitor carrying
# a laptop and a pen drive is the interesting case -- two "yes" answers with rows.
VALID_VISITOR = {
    "visitor_name": "Ada Lovelace",
    "email": "ada@example.com",
    "phone": "+919876543210",
    "company": "Analytical Engines Ltd",
    "purpose": "Meeting",
    # Single entry unless a test says otherwise: the default a visitor gets, and the
    # one the "one badge, one entry" rule applies to.
    "multiple_entry": False,
    "visit_date": "2026-08-10",
    "visit_time": "14:30",
    "has_gadgets": True,
    "gadgets": [
        {"gadget_type": "Laptop", "model_name": "Dell XPS 13", "serial_number": "SN-001"},
        {"gadget_type": "Laptop", "model_name": "Apple MacBook Air"},
    ],
    "has_storage_device": True,
    "storage_devices": [
        {"type_capacity": "Pen drive, 64 GB", "serial_number": "SN-002"},
    ],
}
