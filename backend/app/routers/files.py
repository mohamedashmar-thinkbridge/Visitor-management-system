import re

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status
from fastapi.responses import RedirectResponse, Response

from app.auth import current_user
from app.config import settings
from app.models import User
from app.schemas import FileUploadOut
from app.services import audit, storage

router = APIRouter(prefix="/files", tags=["files"])

# Content type is decided by the file's own leading bytes, never by the extension
# or the client-supplied Content-Type -- both are attacker-controlled.
SIGNATURES: list[tuple[bytes, str, str]] = [
    (b"\xff\xd8\xff", "image/jpeg", ".jpg"),
    (b"\x89PNG\r\n\x1a\n", "image/png", ".png"),
    (b"GIF87a", "image/gif", ".gif"),
    (b"GIF89a", "image/gif", ".gif"),
    (b"%PDF-", "application/pdf", ".pdf"),
]

SAFE_PATH = re.compile(r"^(photos|attachments|badges)/\d{4}/\d{2}/[0-9a-f]{32}\.[a-z0-9]{1,8}$")


def _sniff(head: bytes) -> tuple[str, str] | None:
    for magic, content_type, ext in SIGNATURES:
        if head.startswith(magic):
            return content_type, ext
    # WEBP is RIFF....WEBP -- the marker is at offset 8, not 0.
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp", ".webp"
    return None


@router.post("", response_model=FileUploadOut, status_code=status.HTTP_201_CREATED)
async def upload_file(
    request: Request,
    file: UploadFile = File(...),
    kind: str = "attachments",
    user: User = Depends(current_user),
):
    if kind not in ("photos", "attachments"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "kind must be photos or attachments")

    # Read with a cap rather than trusting the declared size.
    data = await file.read(settings.max_upload_bytes + 1)
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            f"File exceeds the {settings.max_upload_mb}MB limit",
        )
    if not data:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "File is empty")

    sniffed = _sniff(data[:16])
    if sniffed is None:
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            "Only JPEG, PNG, GIF, WEBP and PDF files are accepted",
        )
    content_type, ext = sniffed
    if kind == "photos" and content_type == "application/pdf":
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "A photo must be an image")

    blob_path = storage.build_path(kind, ext)
    storage.upload(blob_path, data, content_type)
    await audit.log(
        "file_uploaded", "file", blob_path, actor=user, request=request, size=len(data), kind=kind
    )
    return FileUploadOut(
        blob_path=blob_path,
        # Echo a sanitised name for display only; storage uses the generated path.
        filename=(file.filename or "upload")[-120:],
        size=len(data),
        content_type=content_type,
    )


@router.get("/url")
async def file_url(path: str, user: User = Depends(current_user)):
    """Hand back a short-lived signed URL. Authentication required to get one."""
    if not SAFE_PATH.match(path):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid file path")
    return {"url": storage.signed_url(path), "expires_minutes": settings.sas_ttl_minutes}


@router.get("/view")
async def view_file(path: str, user: User = Depends(current_user)):
    if not SAFE_PATH.match(path):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid file path")
    url = storage.signed_url(path)
    if url.startswith("/files/local/"):
        return _stream_local(path)
    return RedirectResponse(url)


@router.get("/local/{path:path}")
async def local_file(path: str, user: User = Depends(current_user)):
    """Dev-only passthrough for the local-disk storage fallback."""
    if not SAFE_PATH.match(path):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid file path")
    return _stream_local(path)


def _stream_local(path: str) -> Response:
    try:
        data = storage.download(path)
    except FileNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "File not found")
    ext = "." + path.rsplit(".", 1)[-1]
    content_type = next((ct for _, ct, e in SIGNATURES if e == ext), "application/octet-stream")
    return Response(data, media_type=content_type)
