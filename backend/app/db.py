from beanie import init_beanie
from pymongo import AsyncMongoClient

from app.config import settings
from app.models import ALL_DOCUMENTS

# Beanie 2.x uses PyMongo's native async driver, not Motor. Motor is not a
# dependency of this project -- importing it here is what breaks Atlas.
_client: AsyncMongoClient | None = None


async def init_db(client: AsyncMongoClient | None = None) -> None:
    """Connect and register Beanie documents. Pass a client to inject a fake in tests."""
    global _client
    _client = client or AsyncMongoClient(settings.mongo_uri)
    await init_beanie(database=_client[settings.mongo_db], document_models=ALL_DOCUMENTS)


async def close_db() -> None:
    global _client
    if _client is not None:
        await _client.close()
        _client = None
