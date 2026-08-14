import asyncio

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status
from fastapi.responses import RedirectResponse, Response

from app.auth import current_user
from app.config import settings
from app.models import User, site
from app.schemas import FileUploadOut
from app.services import audit, photos, storage
from app.validation import BLOB_PATH_RE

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

# One pattern, shared with the validator's `image` case -- the two were separate and
# the copy here was the stricter of them. See validation.BLOB_PATH_RE.
SAFE_PATH = BLOB_PATH_RE


def _sniff(head: bytes) -> tuple[str, str] | None:
    for magic, content_type, ext in SIGNATURES:
        if head.startswith(magic):
            return content_type, ext
    # WEBP is RIFF....WEBP -- the marker is at offset 8, not 0.
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp", ".webp"
    return None


async def save_upload(
    file: UploadFile,
    kind: str,
    request: Request,
    user: User | None,
    *,
    images_only: bool = False,
) -> FileUploadOut:
    """Cap, sniff, store, audit. Shared with the unauthenticated portal upload in
    routers/public.py -- content sniffing is exactly the code that must not exist
    in two places, because the copy is the one that rots.

    `user` is None for a public upload; audit.log records an anonymous actor.
    """
    if kind not in ("photos", "attachments"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "kind must be photos or attachments")

    is_photo = kind == "photos" or images_only

    # A photo has its own, much smaller ceiling, set by a super admin on the Photos
    # screen and bounded at 1MB. Read before the body, so an oversized photo is
    # refused after one kilobyte rather than after ten megabytes of upload.
    if is_photo:
        policy = await photos.current()
        cap = policy.max_photo_kb * 1024
        over = f"A photo must be under {policy.max_photo_kb}KB"
    else:
        limits = site()
        cap = limits.max_upload_bytes
        over = f"File exceeds the {limits.max_upload_mb}MB limit"

    # Read with a cap rather than trusting the declared size.
    data = await file.read(cap + 1)
    if len(data) > cap:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, over)
    if not data:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "File is empty")

    sniffed = _sniff(data[:16])
    if sniffed is None:
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            "Only JPEG, PNG, GIF, WEBP and PDF files are accepted",
        )
    content_type, ext = sniffed

    if is_photo:
        # Two separate checks, and the order matters. The sniff above rejects anything
        # whose header is not one of the five known types; this rejects the three of
        # those that are not a visitor photograph. GIF and WEBP used to reach storage
        # here -- only PDF was turned away -- and an animated GIF on a printed badge is
        # not a thing anybody asked for.
        if content_type not in ("image/jpeg", "image/png"):
            raise HTTPException(
                status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "A photo must be a JPEG or PNG image"
            )
        try:
            # Off the event loop, and no more than a few at a time. This is Pillow decoding
            # the pixels and then re-encoding them up to four times, walking the quality
            # steps down until the result fits the policy -- the heaviest work in the
            # application, on the path a visitor standing at a reception tablet is waiting
            # on. On the loop it stalls every other request for its duration, which is the
            # same reasoning as the badge render in routers/submissions.py; unbounded across
            # threads it exhausts the container's memory, which is why decode_off_loop and
            # not a bare to_thread.
            data, content_type, ext = await photos.decode_off_loop(data, cap)
        except photos.PhotoRejected as rejected:
            raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, str(rejected))

    blob_path = storage.build_path(kind, ext)
    # Likewise: a blob upload is a network round trip to Azure, and the SDK is sync.
    await asyncio.to_thread(storage.upload, blob_path, data, content_type)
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


@router.post("", response_model=FileUploadOut, status_code=status.HTTP_201_CREATED)
async def upload_file(
    request: Request,
    file: UploadFile = File(...),
    kind: str = "attachments",
    user: User = Depends(current_user),
):
    return await save_upload(file, kind, request, user)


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
        return await _stream_local(path)
    return RedirectResponse(url)


@router.get("/local/{path:path}")
async def local_file(path: str, user: User = Depends(current_user)):
    """Dev-only passthrough for the local-disk storage fallback."""
    if not SAFE_PATH.match(path):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid file path")
    return await _stream_local(path)


async def _stream_local(path: str) -> Response:
    try:
        data = await asyncio.to_thread(storage.download, path)
    except FileNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "File not found")
    ext = "." + path.rsplit(".", 1)[-1]
    content_type = next((ct for _, ct, e in SIGNATURES if e == ext), "application/octet-stream")
    return Response(data, media_type=content_type)
