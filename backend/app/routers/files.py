import asyncio

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status
from fastapi.responses import RedirectResponse, Response

from app.auth import current_user
from app.config import settings
from app.models import User, safe_filename, site
from app.schemas import FileUploadOut
from app.services import audit, photos, storage
from app.validation import BLOB_PATH_RE

router = APIRouter(prefix="/files", tags=["files"])

# Extensions that mean "this was meant to run somewhere", in any position in the name.
# Nothing here is ever stored -- storage.build_path names every blob from a UUID and the
# sniffed extension -- so this is not what stops a webshell. It is what *notices* one:
# `image.php.jpg` is a probe whether or not its bytes are a real JPEG, because no visitor
# photographing themselves at a reception desk produces that name by accident.
#
# Checked against every dot-segment, not just the last, which is the entire point: the
# double extension is the technique.
SCRIPT_EXTENSIONS = frozenset(
    {
        "php", "phtml", "php3", "php4", "php5", "php7", "php8", "phar",
        "jsp", "jspx", "asp", "aspx", "ashx", "cshtml",
        "cgi", "pl", "py", "rb", "sh", "bash", "bat", "cmd", "ps1",
        "exe", "dll", "so", "jar", "war",
        "js", "mjs", "cjs", "html", "htm", "xhtml", "svg", "xml",
        "htaccess", "config", "ini",
    }
)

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


def _script_extension(raw_filename: str | None) -> str | None:
    """The runnable extension hiding in this filename, or None.

    Reads the name the client sent, before safe_filename touches it: the whole question is
    what they tried to call it.
    """
    segments = (raw_filename or "").lower().replace("\\", "/").rpartition("/")[2].split(".")
    # [1:] because the stem is not an extension -- a visitor legitimately called Ruby, or
    # a file genuinely named "sh", should not trip this.
    return next((part for part in segments[1:] if part in SCRIPT_EXTENSIONS), None)


async def _refuse(
    status_code: int,
    message: str,
    *,
    reason: str | None,
    request: Request,
    user: User | None,
    filename: str | None,
    kind: str,
) -> HTTPException:
    """Turn a refusal into the exception to raise, recording it first when it looks like
    probing rather than like somebody using the form wrong.

    `reason` is None for the second kind and nothing is written. That split is the point of
    this function: the security screen is only useful if a visitor who photographed a wall
    never appears on it, so the default for a new rejection has to be silence.

    The filename is sanitised before it is stored, because it is about to be rendered in a
    table -- see models.safe_filename.
    """
    if reason is not None:
        await audit.log(
            "upload_refused",
            "file",
            None,
            actor=user,
            request=request,
            reason=reason,
            filename=safe_filename(filename),
            kind=kind,
        )
    return HTTPException(status_code, message)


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

    # Before anything is read. A name is free to check and it is the clearest probe signal
    # this route sees -- and refusing here means a scanner working through a wordlist never
    # gets to find out how many megabytes it can make the server hold.
    if extension := _script_extension(file.filename):
        raise await _refuse(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            "That file type is not accepted.",
            reason=f"script_extension:{extension}",
            request=request,
            user=user,
            filename=file.filename,
            kind=kind,
        )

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
        # Per-kind, because the old single message was wrong on the photo endpoint: it
        # advertised GIF, WEBP and PDF to a route that has only ever stored JPEG and PNG,
        # which is what a penetration test reported. Nothing is being concealed here --
        # telling somebody which formats a form takes is the form working.
        raise await _refuse(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            "A photo must be a JPEG or PNG image"
            if is_photo
            else "Only JPEG, PNG, GIF, WEBP and PDF files are accepted",
            # Not one of the five headers this route knows, so the bytes are not any
            # document somebody meant to send.
            reason="unknown_format",
            request=request,
            user=user,
            filename=file.filename,
            kind=kind,
        )
    content_type, ext = sniffed

    if is_photo:
        # Two separate checks, and the order matters. The sniff above rejects anything
        # whose header is not one of the five known types; this rejects the three of
        # those that are not a visitor photograph. GIF and WEBP used to reach storage
        # here -- only PDF was turned away -- and an animated GIF on a printed badge is
        # not a thing anybody asked for.
        if content_type not in ("image/jpeg", "image/png"):
            # Not recorded: picking a GIF off a phone's gallery is an honest mistake, and
            # every one of the three formats turned away here is a real image somebody
            # could plausibly have meant to send.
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
            data, content_type, ext = await photos.decode_off_loop(
                data, cap, require_face=policy.require_face
            )
        except photos.PhotoRejected as rejected:
            # The exception says whether this was a crafted file or a bad photograph --
            # see photos.PhotoRejected. "No face in the picture" must never reach the
            # security screen; a JPEG header with something else behind it must.
            raise await _refuse(
                status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                str(rejected),
                reason="malformed_image" if rejected.suspicious else None,
                request=request,
                user=user,
                filename=file.filename,
                kind=kind,
            )

    blob_path = storage.build_path(kind, ext)
    # Likewise: a blob upload is a network round trip to Azure, and the SDK is sync.
    await asyncio.to_thread(storage.upload, blob_path, data, content_type)
    await audit.log(
        "file_uploaded", "file", blob_path, actor=user, request=request, size=len(data), kind=kind
    )
    return FileUploadOut(
        blob_path=blob_path,
        # Display only; storage uses the generated path. Actually sanitised now -- the
        # line this replaced only truncated, and truncated from the left at that. See
        # models.safe_filename.
        filename=safe_filename(file.filename),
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
