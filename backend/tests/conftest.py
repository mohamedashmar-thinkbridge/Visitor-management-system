from contextlib import asynccontextmanager

import mongomock
import pytest
from beanie import init_beanie
from httpx import ASGITransport, AsyncClient
from mongomock_motor import AsyncMongoMockClient

from app.auth import hash_password
from app.config import settings
from app.main import app
from app.models import ALL_DOCUMENTS, Department, FormTemplate, User, use_site
from app.ratelimit import limiter
from app.seed import VISITOR_FIELDS
from app.services import storage

# example.com, not *.local -- email-validator rejects reserved TLDs.
ADMIN = ("admin@example.com", "AdminPass123!")
DESK = ("desk@example.com", "DeskPass123!")
# Two department admins in different departments -- the pair that proves scoping.
HR_ADMIN = ("hr@example.com", "HrPass123!")
HR_ADMIN2 = ("hr2@example.com", "Hr2Pass123!")
ISMS_ADMIN = ("isms@example.com", "IsmsPass123!")
# An admin nobody has assigned a department to yet. Must see nothing.
UNASSIGNED = ("nowhere@example.com", "NowherePass123!")

# Beanie calls list_collection_names(authorizedCollections=..., nameOnly=...);
# mongomock's signature predates both. Drop the kwargs it does not know.
_real_list_names = mongomock.database.Database.list_collection_names


def _list_collection_names(self, *args, **kwargs):
    kwargs.pop("authorizedCollections", None)
    kwargs.pop("nameOnly", None)
    return _real_list_names(self, *args, **kwargs)


mongomock.database.Database.list_collection_names = _list_collection_names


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
    monkeypatch.setattr(settings, "sendgrid_api_key", "")
    limiter.enabled = False  # login rate limit would trip across test cases
    # The site settings are cached in the process, not read per call (see models.site()),
    # so a test that moves closing time or the visit ceiling would otherwise still be in
    # force for every test after it -- and would be holding a document bound to this
    # torn-down mock client. Cleared both sides: the cache is global, this fixture is not.
    use_site(None)
    yield client
    use_site(None)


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
    """A client whose cookie jar carries the session, like a real browser."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        if credentials:
            response = await client.post(
                "/auth/login", json={"email": credentials[0], "password": credentials[1]}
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
# Every electronics gate is answered, because all four are required. A visitor
# carrying a laptop and a pen drive is the interesting case -- two "yes" answers with
# rows, two "no" answers whose groups the validator then discards.
VALID_VISITOR = {
    "visitor_name": "Ada Lovelace",
    "email": "ada@example.com",
    "phone": "+91 98765 43210",
    "company": "Analytical Engines Ltd",
    "purpose": "Meeting",
    # Single entry unless a test says otherwise: the default a visitor gets, and the
    # one the "one badge, one entry" rule applies to.
    "multiple_entry": False,
    "visit_date": "2026-08-10",
    "visit_time": "14:30",
    "has_laptop": True,
    "laptops": [
        {"brand": "Dell", "model": "XPS 13", "serial_number": "SN-001", "quantity": 1},
        {"brand": "Apple", "model": "MacBook Air", "quantity": 2},
    ],
    "has_tablet": False,
    "has_storage_device": True,
    "storage_devices": [
        {"device_type": "Pen drive", "capacity": "64 GB", "serial_number": "SN-002", "quantity": 1},
    ],
    "has_other_electronics": False,
}
