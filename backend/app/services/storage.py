"""Azure Blob storage. Container stays private -- reads go through short-lived SAS.

If AZURE_STORAGE_CONNECTION_STRING is empty the module writes to ./.local-blob/
instead, so the app runs on a laptop without an Azure account. Same interface
either way. ponytail: the fallback is ~20 lines and removes the only hard
external dependency from local dev; drop it if you ever get a shared dev storage
account.
"""

import uuid
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path

from azure.storage.blob import BlobSasPermissions, BlobServiceClient, generate_blob_sas

from app.config import settings
from app.models import utcnow

_LOCAL_ROOT = Path(".local-blob")


@lru_cache(maxsize=2)
def _client_for(connection_string: str) -> BlobServiceClient | None:
    """One client per connection string, for the life of the process.

    Cached because from_connection_string builds a whole HTTP pipeline, and a fresh one
    means a fresh TCP connection and TLS handshake: every badge render, every upload and
    every signed URL was paying for one. Keyed on the string rather than cached bare so
    a test that points the module somewhere else still gets its own client.
    """
    if not connection_string:
        return None
    return BlobServiceClient.from_connection_string(connection_string)


def _client() -> BlobServiceClient | None:
    return _client_for(settings.azure_storage_connection_string)


# Containers this process has already confirmed exist. The exists() check below is a
# network round trip, and it was on the path of every single upload to answer a question
# whose answer cannot change back.
_ensured: set[str] = set()


def _container(svc: BlobServiceClient):
    container = svc.get_container_client(settings.azure_blob_container)
    if settings.azure_blob_container not in _ensured:
        if not container.exists():
            container.create_container()  # private by default -- no public access
        _ensured.add(settings.azure_blob_container)
    return container


def build_path(prefix: str, ext: str) -> str:
    """Server-generated path. The client's filename never reaches storage.

    `ext` comes from magic-byte sniffing (see routers/files.py), not from the
    uploaded filename.
    """
    return f"{prefix}/{utcnow():%Y/%m}/{uuid.uuid4().hex}{ext}"


def upload(blob_path: str, data: bytes, content_type: str) -> str:
    svc = _client()
    if svc is None:
        target = _LOCAL_ROOT / blob_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return blob_path

    from azure.storage.blob import ContentSettings

    _container(svc).get_blob_client(blob_path).upload_blob(
        data, overwrite=True, content_settings=ContentSettings(content_type=content_type)
    )
    return blob_path


def download(blob_path: str) -> bytes:
    svc = _client()
    if svc is None:
        return (_LOCAL_ROOT / blob_path).read_bytes()
    return (
        svc.get_container_client(settings.azure_blob_container)
        .get_blob_client(blob_path)
        .download_blob()
        .readall()
    )


def delete(blob_path: str) -> bool:
    """Remove a blob. True if it was there, False if it had already gone.

    A missing blob is not an error: the retention sweep is idempotent by design, and
    a half-finished previous run must not be able to wedge the next one.
    """
    svc = _client()
    if svc is None:
        target = _LOCAL_ROOT / blob_path
        if not target.exists():
            return False
        target.unlink()
        return True

    from azure.core.exceptions import ResourceNotFoundError

    try:
        svc.get_container_client(settings.azure_blob_container).delete_blob(blob_path)
        return True
    except ResourceNotFoundError:
        return False


def list_blobs(prefix: str) -> list[tuple[str, datetime]]:
    """Every blob under `prefix`, as (path, last modified in UTC).

    Exists for the orphan sweep in services/photos.py, which has to answer a question no
    database row can: what is in the container that nothing points at. The timestamp comes
    from storage rather than from the path -- build_path only writes the year and month, so
    a blob's own age is not recoverable from its name.

    Returns a list, not an iterator: the caller runs this on a worker thread and then does
    set arithmetic against the register, so the paging has to finish inside the thread.
    """
    svc = _client()
    if svc is None:
        root = _LOCAL_ROOT / prefix
        if not root.exists():
            return []
        return [
            (
                path.relative_to(_LOCAL_ROOT).as_posix(),
                datetime.fromtimestamp(path.stat().st_mtime, UTC),
            )
            for path in root.rglob("*")
            if path.is_file()
        ]

    container = svc.get_container_client(settings.azure_blob_container)
    return [
        (blob.name, blob.last_modified.astimezone(UTC))
        for blob in container.list_blobs(name_starts_with=prefix)
        if blob.last_modified is not None
    ]


def signed_url(blob_path: str, minutes: int | None = None) -> str:
    """Read-only URL that expires. Never hand out a bare blob path -- those are
    permanent and enumerable."""
    ttl = minutes or settings.sas_ttl_minutes
    svc = _client()
    if svc is None:
        # Local fallback: the /files route streams the bytes itself.
        return f"/files/local/{blob_path}"

    token = generate_blob_sas(
        account_name=svc.account_name,
        container_name=settings.azure_blob_container,
        blob_name=blob_path,
        account_key=svc.credential.account_key,
        permission=BlobSasPermissions(read=True),
        expiry=utcnow() + timedelta(minutes=ttl),
    )
    return (
        f"{svc.primary_endpoint.rstrip('/')}/"
        f"{settings.azure_blob_container}/{blob_path}?{token}"
    )
