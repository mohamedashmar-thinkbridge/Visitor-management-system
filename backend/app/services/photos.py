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
from pydantic import BaseModel

from app.config import settings
from app.models import FieldDef, FileRef, FormSubmission, PhotoPolicy, utcnow
from app.services import audit, faces, storage

log = logging.getLogger(__name__)


class _PhotoRefs(BaseModel):
    """Projection for _referenced_photo_paths: only what can hold a blob path.

    A register that has been running for years is a lot of answers to pull back in order
    to read three fields off each one.
    """

    files: list[FileRef] = []
    data: dict = {}
    template_snapshot: list[FieldDef] = []
    badge_blob_path: str | None = None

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

# The cost bound, checked from the header before a single pixel is decoded. Pillow's
# bomb check above only *warns* between 40MP and 80MP, and a one-colour 8000x8000 PNG is
# ~200KB -- under the photo cap -- yet cost ~18s of CPU per upload (pentest finding #1).
# JPEG is decoded via draft() at a reduced scale, so it can afford a higher ceiling; PNG
# has no such shortcut and pays for every pixel.
MAX_PIXELS = {"JPEG": 50_000_000, "PNG": 16_000_000}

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
    """Not an image we will store, with a reason a visitor can act on.

    `suspicious` says whether the refusal is evidence of somebody probing the upload path
    rather than of somebody using the form wrong. It is read by routers/files.py, which
    records the caller's address for the first kind and nothing at all for the second --
    a visitor who photographed a wall must not appear on a security screen next to
    someone uploading a renamed webshell. Default false, so a new rejection reason has to
    argue for itself before it accuses anyone.
    """

    def __init__(self, message: str, *, suspicious: bool = False):
        super().__init__(message)
        self.suspicious = suspicious


async def current() -> PhotoPolicy:
    """The single policy row, created on first read from the environment defaults.

    ponytail: get-or-create rather than a seeded singleton, so an existing database
    needs no migration -- same trade-off as notify.current(), and the same fix (a
    unique index on a constant key) if two simultaneous first reads ever matter.
    """
    return await PhotoPolicy.find_one({}) or await PhotoPolicy().insert()


# How many photographs may be decoded at once, process-wide.
#
# The bound that matters is memory, not CPU. MAX_IMAGE_PIXELS above allows a 40 megapixel
# image, which is ~120MB of RGB pixels once decoded, and the re-encode loop holds a
# downscaled copy alongside it. asyncio.to_thread hands work to the default executor, which
# sizes itself at min(32, cpu_count + 4) -- so an unguarded upload route could have three
# dozen of those in flight and exhaust a B1 App Service instance's 1.75GB long before it
# saturated its CPU. Four is roughly half a gigabyte of worst-case pixel data.
#
# Created at module scope, which is safe on 3.10+: asyncio primitives no longer capture a
# loop at construction.
_decode_slots = asyncio.Semaphore(1)
_decode_slots_for = 1


def _refuse(waited: int) -> None:
    """No slot available. Logged with the setting to turn, because the only useful response
    to seeing this is deciding whether it was a flood or an under-provisioned instance."""
    log.warning(
        "photo decode queue full: %d slots, waited %ss -- raise PHOTO_DECODE_SLOTS if this "
        "instance has the memory for it",
        settings.photo_decode_slots,
        waited,
    )
    raise PhotoRejected("We are busy processing photos. Please try again in a moment.")


async def decode_off_loop(
    data: bytes, max_bytes: int, *, require_face: bool = False
) -> tuple[bytes, str, str]:
    """decode_and_reencode, on a worker thread, no more than N at a time.

    The queue is bounded as well as the work: a request that cannot get a slot inside the
    timeout is refused rather than left holding a connection open indefinitely. Under a
    flood, "come back in a moment" is a better answer than a container that stops
    responding, and PhotoRejected is what the caller already knows how to turn into a
    message a visitor can act on.
    """
    global _decode_slots, _decode_slots_for
    if _decode_slots_for != settings.photo_decode_slots:
        # Rebuilt rather than read from settings on every call, because a Semaphore's
        # capacity is fixed at construction. Only a test changes this after start-up.
        _decode_slots = asyncio.Semaphore(settings.photo_decode_slots)
        _decode_slots_for = settings.photo_decode_slots

    wait = settings.photo_decode_queue_seconds
    if wait <= 0:
        # "Do not queue at all", handled separately because asyncio.wait_for with a
        # timeout of 0 cancels the acquire before it gets a chance to run -- so routing
        # this through the branch below would refuse every upload even on an idle server.
        # locked() then acquire() is safe with no await between them: acquiring a free
        # Semaphore does not yield.
        if _decode_slots.locked():
            _refuse(wait)
        await _decode_slots.acquire()
    else:
        try:
            await asyncio.wait_for(_decode_slots.acquire(), timeout=wait)
        except TimeoutError:
            _refuse(wait)

    try:
        return await asyncio.to_thread(
            decode_and_reencode, data, max_bytes, require_face=require_face
        )
    finally:
        _decode_slots.release()


def decode_and_reencode(
    data: bytes, max_bytes: int, *, require_face: bool = False
) -> tuple[bytes, str, str]:
    """Verify `data` really is a JPEG or PNG, and return a freshly encoded copy.

    Returns (bytes, content_type, extension). Raises PhotoRejected with a message
    meant for the person holding the phone.

    `require_face` has no default worth guessing at, so it defaults to off and the one
    caller that has the policy row -- routers/files.save_upload -- passes it explicitly.
    See services/faces.py for what the check does and why it fails open.

    The output is always JPEG unless the input was a PNG small enough to keep as one:
    re-encoding a screenshot or a scanned page as JPEG turns crisp text into mush,
    and visitors do photograph documents.

    Every rejection between here and the encode loop is marked `suspicious`: by the time
    this runs, routers/files.py has already sniffed the leading bytes and found one of the
    five headers it knows, so a file that then refuses to decode is one whose header did
    not describe its body. That is a crafted file, not a mistake anybody makes with a
    camera. Truncated uploads from a bad mobile connection land here too, which is why the
    security screen shows a reason and a count rather than a verdict.
    """
    try:
        # verify() on a throwaway copy first: it parses the whole file without
        # decoding pixels, which rejects truncated and malformed images cheaply.
        Image.open(io.BytesIO(data)).verify()
        image = Image.open(io.BytesIO(data))
        source_format = image.format
    except UnidentifiedImageError:
        raise PhotoRejected("That file is not a JPEG or PNG image.", suspicious=True)
    except Image.DecompressionBombError:
        # A file small enough to pass the size cap that decodes to tens of megapixels is
        # a decompression bomb by construction -- there is no innocent version of it.
        raise PhotoRejected("That image's dimensions are too large to process.", suspicious=True)
    except Exception:
        # Pillow raises a wide and undocumented spread on damaged input. Anything
        # that is not a clean open is a rejection, never a 500.
        raise PhotoRejected(
            "That image could not be read. Try taking the photo again.", suspicious=True
        )

    if source_format not in ALLOWED_PHOTO_FORMATS:
        # The sniff said JPEG or PNG and Pillow disagrees, so the two are reading
        # different parts of the same file. That is the polyglot shape.
        raise PhotoRejected("A photo must be a JPEG or PNG image.", suspicious=True)

    width, height = image.size
    if width * height > MAX_PIXELS[source_format]:
        raise PhotoRejected("That image's dimensions are too large to process.", suspicious=True)

    from PIL import ImageOps

    try:
        if source_format == "JPEG":
            # Decode at 1/2, 1/4 or 1/8 scale straight out of the DCT -- whatever still
            # covers MAX_EDGE_PX. Must run before anything touches the pixels.
            image.draft("RGB", (MAX_EDGE_PX, MAX_EDGE_PX))
        # Orientation: a phone writes the sensor's pixels and an EXIF tag saying which way
        # up they are. Dropping the tag on re-encode without applying it is how a portrait
        # photo arrives sideways on the badge.
        image = ImageOps.exif_transpose(image) or image
        if max(image.size) > MAX_EDGE_PX:
            image.thumbnail((MAX_EDGE_PX, MAX_EDGE_PX), Image.LANCZOS)
        image.load()
    except Exception:
        # The pixels are decoded lazily, here -- verify() above does not read the scan
        # data, so a JPEG cut off mid-scan or a broken EXIF block fails on this line.
        # It used to sit outside the try and reached the client as a 500 (pentest #9).
        raise PhotoRejected(
            "That image could not be read. Try taking the photo again.", suspicious=True
        )

    if require_face:
        # After orientation and downscale, before the encode loop: the detector then sees
        # the image the right way up and at a bounded size, and a photo that is going to
        # be refused is refused before anything pays for four re-encodes of it.
        #
        # Not suspicious. A picture of a wall is somebody using the form wrong, and the
        # whole point of the flag is that this case never reaches the security screen.
        try:
            faces.detect_face_or_refuse(image)
        except faces.NoFaceDetected as refused:
            raise PhotoRejected(str(refused)) from refused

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


def _image_answers(fields: list[FieldDef], data: dict) -> list[str]:
    """Blob paths held in `image`-typed answers, including inside a group's rows.

    Asked of the frozen template snapshot by field *type*, the same way badge.py and
    notify.py ask for "the email on this submission" -- a template is user-defined and its
    photo field need not be called `visitor_photo`.

    This is where the visitor's photograph actually lives on a portal submission. The
    portal posts `files: []` and puts the path POST /public/files handed back into the
    answers, so anything reading only `submission.files` sees no photograph at all.
    """
    paths: list[str] = []
    for field in fields:
        value = data.get(field.key)
        if field.type == "image" and isinstance(value, str) and value:
            paths.append(value)
        elif field.type == "group" and isinstance(value, list):
            # One level, which is all the builder allows -- see FieldDef.fields.
            for row in value:
                if isinstance(row, dict):
                    paths.extend(_image_answers(field.fields, row))
    return paths


def _photo_paths(submission: FormSubmission) -> list[str]:
    """Every blob on this submission that holds an image of the visitor.

    Three places, because a photograph reaches a submission by three routes and missing
    any one of them means keeping a face the policy says to delete:

      * `files`, which is what the staff form sends;
      * `image` answers inside `data`, which is what the portal sends -- see _image_answers;
      * the badge, which has the photograph printed into it, so deleting the source and
        keeping the badge deletes nothing.

    De-duplicated, because a staff upload can appear in both `files` and the answers.
    """
    paths = [ref.blob_path for ref in submission.files if ref.content_type.startswith("image/")]
    paths += _image_answers(submission.template_snapshot, submission.data)
    if submission.badge_blob_path:
        paths.append(submission.badge_blob_path)
    return list(dict.fromkeys(paths))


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
    # `photos_purged_at: None` is what keeps this cheap as the register grows -- a record
    # this sweep has already been through never comes back, so the daily run reads only
    # what has newly crossed the window rather than every old record forever.
    #
    # It replaced `$or: [files != [], badge_blob_path != None]`, which was doing the same
    # job and getting it wrong: a portal submission has an empty `files` and, until it is
    # approved, no badge either, so it never matched and its photograph was never deleted.
    # The first sweep after this ships walks every record older than the window once,
    # stamping as it goes; every sweep after that is back to the newly-due few.
    async for submission in FormSubmission.find(
        {"created_at": {"$lt": cutoff}, "photos_purged_at": None}
    ):
        paths = _photo_paths(submission)
        if not paths:
            # Nothing to delete, but it has now been considered -- stamp it so tomorrow's
            # sweep does not read it again.
            submission.photos_purged_at = utcnow()
            await submission.save()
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
        gone = set(paths)
        for key, value in list(submission.data.items()):
            if isinstance(value, str) and value in gone:
                submission.data[key] = ""
            elif isinstance(value, list):
                # A group's rows can hold an image answer each.
                for row in value:
                    if isinstance(row, dict):
                        for row_key, row_value in list(row.items()):
                            if isinstance(row_value, str) and row_value in gone:
                                row[row_key] = ""
        submission.badge_blob_path = None
        submission.photos_purged_at = utcnow()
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


async def purge_orphans(*, now=None) -> int:
    """Delete photograph blobs that no submission points at. Returns how many went.

    The retention sweep above can only delete what a record knows about, which leaves a
    photograph nothing knows about untouched forever. That happens on the ordinary path,
    not an exotic one: the portal uploads the photo as its own request and only sends the
    form afterwards, so every visitor who fills in the photo step and then closes the tab
    leaves a picture of their face in the container with no record that it exists. No
    retention window applies to it, because retention is enforced per record.

    Scoped to `photos/`. Attachments have the same shape of gap, deliberately left alone:
    there is no retention policy for them to be past, and deleting them here would be this
    function inventing one.

    Two things keep it from deleting live data:

      * the grace period, so a photo uploaded while the visitor is still working through
        the form is never a candidate -- the form takes minutes and the default is a day;
      * the referenced set is built from the register *after* the blob listing, so a
        submission that arrives mid-sweep is counted. Getting that order wrong deletes the
        photo of somebody who submitted a second ago.

    Idempotent and delete-if-present, like purge_due.
    """
    policy = await current()
    if not policy.purge_enabled:
        return 0

    cutoff = (now or utcnow()) - timedelta(hours=settings.photo_orphan_grace_hours)

    # Listing is a paged network call against Azure, and set-building is a full projected
    # read of the register. Both off the loop -- this runs in the process serving requests.
    blobs = await asyncio.to_thread(storage.list_blobs, "photos/")
    candidates = {path for path, modified in blobs if modified < cutoff}
    if not candidates:
        return 0

    referenced = await _referenced_photo_paths()
    orphans = candidates - referenced
    if not orphans:
        return 0

    deleted = 0
    for path in sorted(orphans):
        try:
            if await asyncio.to_thread(storage.delete, path):
                deleted += 1
        except Exception:
            # Same reasoning as purge_due: one unreachable blob must not strand the sweep.
            log.exception("retention: could not delete orphan %s", path)

    if deleted:
        log.info("retention: purged %d orphaned photo blobs", deleted)
        await audit.log(
            "photo_orphans_purged",
            "photo_policy",
            str(policy.id),
            blobs_deleted=deleted,
            grace_hours=settings.photo_orphan_grace_hours,
        )
    return deleted


async def _referenced_photo_paths() -> set[str]:
    """Every photo blob path the register points at, from any submission of any age.

    Age is irrelevant here and including it would be a bug: this set exists to protect
    blobs from the orphan sweep, and a photo attached to a record older than the retention
    window is purge_due's business, not this one's. Deleting it here would take the bytes
    without clearing the pointer, leaving the record advertising a photograph that is gone.

    Projected rather than hydrated -- the three fields that can hold a path, and the
    snapshot needed to read them, instead of every answer on every visit ever recorded.
    """
    referenced: set[str] = set()
    async for submission in FormSubmission.find_all().project(_PhotoRefs):
        referenced.update(
            ref.blob_path for ref in submission.files if ref.content_type.startswith("image/")
        )
        referenced.update(_image_answers(submission.template_snapshot, submission.data))
        if submission.badge_blob_path:
            referenced.add(submission.badge_blob_path)
    return referenced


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
        try:
            # Separately guarded, because the two answer different questions and one
            # failing must not cost the other its run. This one reaches storage to list a
            # container, which is the more likely of the two to have a bad day.
            await purge_orphans()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("retention: orphan sweep failed, will retry tomorrow")
        await asyncio.sleep(PURGE_INTERVAL_SECONDS)
