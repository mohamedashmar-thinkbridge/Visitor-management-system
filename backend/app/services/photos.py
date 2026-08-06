"""Visitor photographs: what the server will accept, and when it throws them away.

Two halves that belong together because they are the same policy read twice. The
upload path asks "is this an image, and is it small enough"; the retention sweep asks
"is this image old enough to delete". Both read one row, so a super admin changing the
number on the Photos screen changes both at once.

The normalisation in `decode_and_reencode` is the security control, not the magic-byte
sniff in routers/files.py. Sniffing proves the first eight bytes look like a PNG. It
says nothing about the rest of the file, and a JPEG header followed by a megabyte of
something else is a real technique -- polyglots, appended archives, payloads in EXIF.
Decoding the pixels and writing a fresh file out of them means whatever arrives, what
reaches storage is an image this process produced.
"""

import asyncio
import io
import logging
from datetime import timedelta

from PIL import Image, UnidentifiedImageError

from app.models import FormSubmission, PhotoPolicy, utcnow
from app.services import audit, storage

log = logging.getLogger(__name__)

# What a photo may be, in and out. Keys are Pillow's format names.
ALLOWED_PHOTO_FORMATS = {
    "JPEG": ("image/jpeg", ".jpg"),
    "PNG": ("image/png", ".png"),
}

# Decompression-bomb guard. A 50MB PNG can decode to tens of gigabytes of pixels, so
# the size cap on the *file* is not a bound on the memory it takes to open. Pillow
# warns past its own default and raises past twice it; this makes the limit ours and
# deliberate. 40MP is well above any camera a visitor will hold up to a tablet.
Image.MAX_IMAGE_PIXELS = 40_000_000

# Longest edge the server keeps. The client downscales before uploading, so this is
# the backstop for anything that did not come through the browser path.
MAX_EDGE_PX = 1600

# Floor for the downscale-and-retry below. A 320px head-and-shoulders shot is still a
# face reception can match to the person in front of them, which is the only job this
# image has. Below that it stops being identification.
MIN_EDGE_PX = 320

# Quality steps for the re-encode, walked downwards until the result fits the policy.
# Stops at 60: below that a face starts to smear, and past this point shrinking the
# image beats degrading it further.
JPEG_QUALITY_STEPS = (85, 75, 65, 60)

# How often the sweep wakes up. Retention is measured in days, so anything shorter is
# just noise in the log.
PURGE_INTERVAL_SECONDS = 24 * 60 * 60


class PhotoRejected(Exception):
    """Not an image we will store, with a reason a visitor can act on."""


async def current() -> PhotoPolicy:
    """The single policy row, created on first read from the environment defaults.

    ponytail: get-or-create rather than a seeded singleton, so an existing database
    needs no migration -- same trade-off as notify.current(), and the same fix (a
    unique index on a constant key) if two simultaneous first reads ever matter.
    """
    return await PhotoPolicy.find_one({}) or await PhotoPolicy().insert()


def decode_and_reencode(data: bytes, max_bytes: int) -> tuple[bytes, str, str]:
    """Verify `data` really is a JPEG or PNG, and return a freshly encoded copy.

    Returns (bytes, content_type, extension). Raises PhotoRejected with a message
    meant for the person holding the phone.

    The output is always JPEG unless the input was a PNG small enough to keep as one:
    re-encoding a screenshot or a scanned page as JPEG turns crisp text into mush,
    and visitors do photograph documents.
    """
    try:
        # verify() on a throwaway copy first: it parses the whole file without
        # decoding pixels, which rejects truncated and malformed images cheaply.
        Image.open(io.BytesIO(data)).verify()
        image = Image.open(io.BytesIO(data))
        source_format = image.format
    except UnidentifiedImageError:
        raise PhotoRejected("That file is not a JPEG or PNG image.")
    except Image.DecompressionBombError:
        raise PhotoRejected("That image's dimensions are too large to process.")
    except Exception:
        # Pillow raises a wide and undocumented spread on damaged input. Anything
        # that is not a clean open is a rejection, never a 500.
        raise PhotoRejected("That image could not be read. Try taking the photo again.")

    if source_format not in ALLOWED_PHOTO_FORMATS:
        raise PhotoRejected("A photo must be a JPEG or PNG image.")

    # Orientation: a phone writes the sensor's pixels and an EXIF tag saying which way
    # up they are. Dropping the tag on re-encode without applying it is how a portrait
    # photo arrives sideways on the badge.
    from PIL import ImageOps

    image = ImageOps.exif_transpose(image) or image

    if max(image.size) > MAX_EDGE_PX:
        image.thumbnail((MAX_EDGE_PX, MAX_EDGE_PX), Image.LANCZOS)

    if source_format == "PNG":
        encoded = _encode_png(image)
        if len(encoded) <= max_bytes:
            return encoded, "image/png", ".png"
        # Too big as a PNG. Fall through to JPEG rather than reject: a photograph
        # saved as PNG is the common case here, and it is enormous for no benefit.

    # Quality first, then dimensions. Dropping quality is invisible on a badge photo up
    # to a point; past it, a smaller sharp image beats a large smeared one.
    #
    # The retry loop is what makes the cap a guarantee rather than a hope. Quality steps
    # alone are not enough: a noisy, detailed photograph is close to incompressible, and
    # at 1600px it can sit above a 200KB cap even at quality 60. Without this, a visitor
    # holding up a busy photo gets a rejection they cannot act on.
    while True:
        for quality in JPEG_QUALITY_STEPS:
            encoded = _encode_jpeg(image, quality)
            if len(encoded) <= max_bytes:
                return encoded, "image/jpeg", ".jpg"
        if max(image.size) <= MIN_EDGE_PX:
            break
        target = max(MIN_EDGE_PX, int(max(image.size) * 0.75))
        image.thumbnail((target, target), Image.LANCZOS)

    # Only reachable with a cap set absurdly low -- a 320px JPEG at quality 60 is a few
    # kilobytes. Says which number is the problem, because at this point it is the policy.
    raise PhotoRejected(
        f"This photo cannot be compressed under the {max_bytes // 1024}KB limit. "
        "Ask an administrator to raise the photo size limit."
    )


def _encode_jpeg(image: Image.Image, quality: int) -> bytes:
    buffer = io.BytesIO()
    # RGBA and P have no representation in JPEG; flatten onto white rather than let
    # Pillow raise. White because a badge is printed on white paper.
    if image.mode in ("RGBA", "LA", "P"):
        flattened = Image.new("RGB", image.size, (255, 255, 255))
        converted = image.convert("RGBA")
        flattened.paste(converted, mask=converted.split()[-1])
        image = flattened
    elif image.mode != "RGB":
        image = image.convert("RGB")
    # No exif= argument, so the fresh file carries none: GPS coordinates and device
    # serial numbers are personal data this platform has no use for.
    image.save(buffer, format="JPEG", quality=quality, optimize=True, progressive=True)
    return buffer.getvalue()


def _encode_png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


# --- retention -------------------------------------------------------------------


def _photo_paths(submission: FormSubmission) -> list[str]:
    """Every blob on this submission that holds an image of the visitor.

    The badge counts: it has the photograph printed into it, so deleting the source
    and keeping the badge deletes nothing.
    """
    paths = [ref.blob_path for ref in submission.files if ref.content_type.startswith("image/")]
    if submission.badge_blob_path:
        paths.append(submission.badge_blob_path)
    return paths


async def purge_due(*, now=None) -> int:
    """Delete photographs past the retention window. Returns how many blobs went.

    The visit record itself is kept. That is the whole point of the split: a visitor
    register has to be able to answer "who was in the building on the 3rd" years
    later, and it can do that without keeping their face. Only the images and the
    pointers to them are removed.

    Idempotent, so a crashed run is fixed by the next one rather than by a human.
    """
    policy = await current()
    if not policy.purge_enabled:
        return 0

    cutoff = (now or utcnow()) - timedelta(days=policy.retention_days)
    deleted = 0
    cleared = 0

    # created_at, not checked_out_at: the retention clock starts when the platform took
    # the photograph, which is the moment that created the obligation. A visit that was
    # never approved still has a photo on it.
    #
    # The second half of the filter is why this stays cheap as the register grows: a
    # submission whose photographs have already gone has nothing left to delete, and it
    # matches the date window forever. Without it every sweep read back every record older
    # than the retention days -- eventually the whole collection, every day, to do nothing.
    async for submission in FormSubmission.find(
        {
            "created_at": {"$lt": cutoff},
            "$or": [{"files": {"$ne": []}}, {"badge_blob_path": {"$ne": None}}],
        }
    ):
        paths = _photo_paths(submission)
        if not paths:
            continue

        failed = False
        for path in paths:
            try:
                # Off the loop: the sweep runs as a background task inside the same
                # process that is serving requests, and a sync blob delete per photo would
                # hold the loop for the length of the whole purge.
                if await asyncio.to_thread(storage.delete, path):
                    deleted += 1
            except Exception:
                # One unreachable blob must not strand the rest of the sweep, and must
                # not cost this submission its pointers either -- those are the only
                # record of what is still out there to delete. Skip it; tomorrow's run
                # picks it up.
                log.exception("retention: could not delete %s", path)
                failed = True
        if failed:
            continue

        # Pointers go only once the bytes are gone, so a crash mid-way leaves a record
        # that still knows what it was pointing at.
        submission.files = [
            ref for ref in submission.files if not ref.content_type.startswith("image/")
        ]
        for key, value in list(submission.data.items()):
            if isinstance(value, str) and value in paths:
                submission.data[key] = ""
        submission.badge_blob_path = None
        await submission.save()
        cleared += 1

    if deleted or cleared:
        log.info("retention: purged %d photo blobs from %d submissions", deleted, cleared)
        # Audited without an actor: the sweep is the platform acting on its own policy,
        # and "why is this visitor's photo gone" needs an answer that names the window
        # it was deleted under.
        await audit.log(
            "photos_purged",
            "photo_policy",
            str(policy.id),
            blobs_deleted=deleted,
            submissions=cleared,
            retention_days=policy.retention_days,
        )
    return await _finish(policy, deleted)


async def _finish(policy: PhotoPolicy, deleted: int) -> int:
    policy.last_purge_at = utcnow()
    policy.last_purge_count = deleted
    await policy.save()
    return deleted


async def purge_loop() -> None:
    """Daily sweep, started by the app's lifespan.

    ponytail: an asyncio task rather than a cron service or a scheduler dependency.
    It runs on whichever container is up, needs no deployment of its own, and works
    the same on Railway and App Service. The known ceiling: with more than one
    replica, every replica sweeps. That is harmless because the work is idempotent
    and delete-if-present, but it is wasted effort -- move to a single scheduled
    trigger if this ever scales out.
    """
    while True:
        try:
            await purge_due()
        except asyncio.CancelledError:
            raise
        except Exception:
            # Never let the sweep's failure take the app down with it.
            log.exception("retention: sweep failed, will retry tomorrow")
        await asyncio.sleep(PURGE_INTERVAL_SECONDS)
