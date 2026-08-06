"""The Azure half of services/storage.py, which no other test reaches.

The suite runs with AZURE_STORAGE_CONNECTION_STRING blanked (see conftest), which is
right -- a test run must not upload visitor photographs to whatever account a developer
happens to have configured -- but it means every line past the `svc is None` check is
never executed. Both things this file pins are round-trip savings on that path, and both
fail in a way the local-disk fallback cannot show: a client rebuilt per call is a TLS
handshake per blob, and a container check repeated per upload is a round trip per upload.

Fakes rather than a real account, because what is being asserted is how often this module
calls the SDK, not what the SDK does.
"""

from app.services import storage


class _FakeContainer:
    def __init__(self, *, exists: bool):
        self._exists = exists
        self.exists_calls = 0
        self.create_calls = 0

    def exists(self) -> bool:
        self.exists_calls += 1
        return self._exists

    def create_container(self) -> None:
        self.create_calls += 1


class _FakeService:
    def __init__(self, container: _FakeContainer):
        self.container = container

    def get_container_client(self, name: str) -> _FakeContainer:
        return self.container


def test_a_missing_container_is_created_once_and_then_not_checked_again(monkeypatch):
    # The set is process-global, so give this test its own rather than depending on
    # whether something else ran first.
    monkeypatch.setattr(storage, "_ensured", set())
    container = _FakeContainer(exists=False)
    service = _FakeService(container)

    assert storage._container(service) is container
    assert (container.exists_calls, container.create_calls) == (1, 1)

    # Every upload after the first: no exists() round trip, and no second attempt to
    # create a container that is now known to be there.
    storage._container(service)
    storage._container(service)
    assert (container.exists_calls, container.create_calls) == (1, 1)


def test_an_existing_container_is_never_created(monkeypatch):
    monkeypatch.setattr(storage, "_ensured", set())
    container = _FakeContainer(exists=True)

    storage._container(_FakeService(container))
    assert container.create_calls == 0, "an existing container was recreated"
    assert container.exists_calls == 1


def test_the_blob_client_is_built_once_per_connection_string(monkeypatch):
    built: list[str] = []

    def fake_from_connection_string(connection_string: str) -> object:
        built.append(connection_string)
        return object()

    monkeypatch.setattr(
        storage.BlobServiceClient,
        "from_connection_string",
        staticmethod(fake_from_connection_string),
    )
    storage._client_for.cache_clear()
    try:
        first = storage._client_for("account-one")
        assert storage._client_for("account-one") is first, "the client was rebuilt"

        # Keyed on the string, not cached bare: a test or a deployment pointed somewhere
        # else must not be handed the previous account's client.
        assert storage._client_for("account-two") is not first
        assert built == ["account-one", "account-two"]

        # Unconfigured stays the local-disk fallback, and costs no client at all.
        assert storage._client_for("") is None
        assert built == ["account-one", "account-two"]
    finally:
        # The cache outlives this test, and the objects in it are fakes.
        storage._client_for.cache_clear()
