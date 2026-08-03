from contextlib import asynccontextmanager

import mongomock
import pytest
from beanie import init_beanie
from httpx import ASGITransport, AsyncClient
from mongomock_motor import AsyncMongoMockClient

from app.auth import hash_password
from app.main import app
from app.models import ALL_DOCUMENTS, FormTemplate, User
from app.ratelimit import limiter
from app.seed import VISITOR_FIELDS
from app.services import storage

# example.com, not *.local -- email-validator rejects reserved TLDs.
ADMIN = ("admin@example.com", "AdminPass123!")
DESK = ("desk@example.com", "DeskPass123!")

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
    # Keep uploaded bytes out of the repo.
    monkeypatch.setattr(storage, "_LOCAL_ROOT", tmp_path / "blob")
    limiter.enabled = False  # login rate limit would trip across test cases
    yield client


@pytest.fixture
async def seeded(db):
    await User(
        email=ADMIN[0], password_hash=hash_password(ADMIN[1]), full_name="Admin", role="admin"
    ).insert()
    await User(
        email=DESK[0], password_hash=hash_password(DESK[1]), full_name="Desk", role="receptionist"
    ).insert()
    return await FormTemplate(
        name="Visitor Registration",
        slug="visitor-registration",
        status="published",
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
async def anon(db):
    async with _client(None) as client:
        yield client


VALID_VISITOR = {
    "visitor_name": "Ada Lovelace",
    "email": "ada@example.com",
    "phone": "+91 98765 43210",
    "company": "Analytical Engines Ltd",
    "purpose": "Meeting",
    "host": "R Patel",
    "visit_date": "2026-08-10",
    "visit_time": "14:30",
    "electronic_items": [
        {"device_type": "Laptop", "brand": "Dell", "model": "XPS 13",
         "serial_number": "SN-001", "quantity": 1},
        {"device_type": "Mobile Phone", "brand": "Pixel", "quantity": 2},
    ],
}
