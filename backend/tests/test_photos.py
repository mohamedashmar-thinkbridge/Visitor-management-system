"""Photo size, format and retention.

Three things worth a test here, and they are the three that fail silently otherwise:
what the upload path refuses, what it *stores* after re-encoding, and whether the
retention sweep removes the images without taking the visit record with them.
"""

import asyncio
import io
import os
import time
from datetime import timedelta

import pytest
from beanie import PydanticObjectId
from PIL import Image

from app.config import settings
from app.models import FieldDef, FormSubmission, PhotoPolicy, utcnow
from app.services import photos, storage, visits


def png_bytes(size=(64, 64), colour=(120, 90, 200)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, colour).save(buffer, format="PNG")
    return buffer.getvalue()


def jpeg_bytes(size=(64, 64), colour=(30, 200, 90), quality=90) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, colour).save(buffer, format="JPEG", quality=quality)
    return buffer.getvalue()


def gif_bytes(size=(64, 64)) -> bytes:
    buffer = io.BytesIO()
    Image.new("P", size).save(buffer, format="GIF")
    return buffer.getvalue()


def webp_bytes(size=(64, 64)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (10, 10, 10)).save(buffer, format="WEBP")
    return buffer.getvalue()


def upload(client, data: bytes, name="shot.jpg", content_type="image/jpeg", kind="photos"):
    return client.post(
        f"/files?kind={kind}",
        files={"file": (name, data, content_type)},
    )


# --- what the upload path accepts -------------------------------------------------


async def test_jpeg_and_png_photos_are_accepted(admin):
    for data, name, declared in (
        (jpeg_bytes(), "shot.jpg", "image/jpeg"),
        (png_bytes(), "shot.png", "image/png"),
    ):
        response = await upload(admin, data, name, declared)
        assert response.status_code == 201, response.text
        assert response.json()["content_type"] in ("image/jpeg", "image/png")


@pytest.mark.parametrize(
    "data,name,declared",
    [
        (gif_bytes(), "shot.gif", "image/gif"),
        (webp_bytes(), "shot.webp", "image/webp"),
    ],
)
async def test_gif_and_webp_are_refused_as_photos(admin, data, name, declared):
    """These two used to reach storage: only PDF was turned away for a photo."""
    response = await upload(admin, data, name, declared)
    assert response.status_code == 415
    assert "JPEG or PNG" in response.json()["detail"]


async def test_declared_content_type_is_ignored(admin):
    """A GIF that claims to be a JPEG is still a GIF. The sniff decides, not the client."""
    response = await upload(admin, gif_bytes(), "sneaky.jpg", "image/jpeg")
    assert response.status_code == 415


async def test_text_pretending_to_be_a_photo_is_refused(admin):
    response = await upload(admin, b"#!/bin/sh\nrm -rf /\n", "shot.jpg", "image/jpeg")
    assert response.status_code == 415


async def test_photo_over_the_policy_cap_is_refused(admin):
    """The cap is the policy's, not MAX_UPLOAD_MB -- 2MB of JPEG is fine as an
    attachment and far too big as a photo."""
    policy = await photos.current()
    policy.max_photo_kb = 64
    await policy.save()

    # Noise, not flat colour: a solid image compresses to almost nothing whatever its
    # dimensions, and would sail under any cap.
    import os

    noisy = Image.frombytes("RGB", (900, 900), os.urandom(900 * 900 * 3))
    buffer = io.BytesIO()
    noisy.save(buffer, format="JPEG", quality=95)
    assert len(buffer.getvalue()) > 64 * 1024

    response = await upload(admin, buffer.getvalue())
    assert response.status_code in (413, 415)


async def test_empty_file_is_refused(admin):
    response = await upload(admin, b"")
    assert response.status_code == 400


async def test_attachments_still_take_pdf(admin):
    """The photo rules must not have narrowed attachments: a visitor's ID document
    arrives as a PDF, and that path is unchanged."""
    response = await upload(admin, b"%PDF-1.4\n%%EOF\n", "id.pdf", "application/pdf", "attachments")
    assert response.status_code == 201, response.text
    assert response.json()["content_type"] == "application/pdf"


# --- what re-encoding actually does ------------------------------------------------


def test_trailing_payload_is_stripped_by_reencoding():
    """The security claim, stated as a test. A valid JPEG with a megabyte of something
    else appended passes a magic-byte sniff; it must not survive being stored."""
    smuggled = b"<?php system($_GET['c']); ?>" * 2000
    hostile = jpeg_bytes() + smuggled
    assert smuggled in hostile

    encoded, content_type, ext = photos.decode_and_reencode(hostile, 1024 * 1024)

    assert smuggled not in encoded
    assert content_type == "image/jpeg"
    assert ext == ".jpg"
    # And what comes out is a real image, not just shorter bytes.
    assert Image.open(io.BytesIO(encoded)).format == "JPEG"


def test_exif_is_not_carried_into_the_stored_copy():
    """GPS coordinates and device serials are personal data with no use here."""
    source = Image.new("RGB", (80, 80), (200, 10, 10))
    buffer = io.BytesIO()
    exif = source.getexif()
    exif[0x010F] = "TestCameraMaker"
    source.save(buffer, format="JPEG", exif=exif)
    assert b"TestCameraMaker" in buffer.getvalue()

    encoded, _, _ = photos.decode_and_reencode(buffer.getvalue(), 1024 * 1024)
    assert b"TestCameraMaker" not in encoded


def test_oversized_dimensions_are_downscaled():
    encoded, _, _ = photos.decode_and_reencode(jpeg_bytes(size=(4000, 3000)), 1024 * 1024)
    assert max(Image.open(io.BytesIO(encoded)).size) <= photos.MAX_EDGE_PX


def test_a_large_png_photo_falls_back_to_jpeg():
    """A photograph saved as PNG is enormous for no benefit. Rather than reject it,
    the encoder drops to JPEG -- the visitor should not have to know the difference.

    Blurred noise, because the input has to behave like a photograph for this to test
    anything: flat colour and smooth gradients compress to nothing as PNG, and raw noise
    is the one thing JPEG cannot compress either, which would exercise the downscale path
    instead of this one. Blurred noise is bulky as PNG (~600KB) and cheap as JPEG (~70KB).
    """
    import os

    from PIL import ImageFilter

    photo_like = Image.frombytes("RGB", (700, 700), os.urandom(700 * 700 * 3)).filter(
        ImageFilter.GaussianBlur(2)
    )
    buffer = io.BytesIO()
    photo_like.save(buffer, format="PNG")
    assert len(buffer.getvalue()) > 200 * 1024

    encoded, content_type, ext = photos.decode_and_reencode(buffer.getvalue(), 200 * 1024)
    assert content_type == "image/jpeg"
    assert ext == ".jpg"
    assert len(encoded) <= 200 * 1024
    # And it did not need to shrink the image to get there.
    assert max(Image.open(io.BytesIO(encoded)).size) == 700


def test_transparent_png_is_flattened_not_crashed():
    """RGBA has no JPEG representation. Pillow raises unless it is flattened first, so
    this is tested at the encoder rather than through decode_and_reencode -- a small
    transparent PNG fits the cap as a PNG and never reaches the JPEG path."""
    encoded = photos._encode_jpeg(Image.new("RGBA", (80, 80), (255, 0, 0, 0)), 85)
    stored = Image.open(io.BytesIO(encoded))
    assert stored.format == "JPEG"
    assert stored.mode == "RGB"
    # Flattened onto white, because a badge is printed on white paper.
    assert stored.getpixel((40, 40)) == (255, 255, 255)


def test_an_incompressible_photo_is_downscaled_until_it_fits():
    """Quality steps alone cannot meet a small cap on a noisy image. The encoder must
    shrink it rather than reject something the visitor cannot fix."""
    import os

    noisy = Image.frombytes("RGB", (1200, 1200), os.urandom(1200 * 1200 * 3))
    buffer = io.BytesIO()
    noisy.save(buffer, format="JPEG", quality=95)

    encoded, content_type, _ = photos.decode_and_reencode(buffer.getvalue(), 60 * 1024)
    assert content_type == "image/jpeg"
    assert len(encoded) <= 60 * 1024
    stored = Image.open(io.BytesIO(encoded))
    assert max(stored.size) < 1200
    assert max(stored.size) >= photos.MIN_EDGE_PX


def test_truncated_image_is_rejected_not_a_500():
    with pytest.raises(photos.PhotoRejected):
        photos.decode_and_reencode(jpeg_bytes()[:40], 1024 * 1024)


def test_image_truncated_mid_scan_is_rejected_not_a_500():
    """Pentest #9. verify() passes a JPEG cut inside its scan data -- the header is
    intact -- and the decode that then fails is the lazy one in exif_transpose/thumbnail,
    which used to sit outside the try and surface as a 500."""
    data = jpeg_bytes(size=(400, 400))
    with pytest.raises(photos.PhotoRejected):
        photos.decode_and_reencode(data[: int(len(data) * 0.6)], 1024 * 1024)


def test_malformed_exif_is_rejected_or_accepted_never_a_500():
    """Pentest #9: an APP1 'Exif' block whose TIFF header is garbage."""
    data = jpeg_bytes(size=(400, 400))
    payload = b"Exif\x00\x00HelloWorld benign comment"
    crafted = data[:2] + b"\xff\xe1" + (len(payload) + 2).to_bytes(2, "big") + payload + data[2:]
    try:
        photos.decode_and_reencode(crafted, 1024 * 1024)
    except photos.PhotoRejected:
        pass


def test_a_huge_canvas_is_refused_before_it_is_decoded():
    """Pentest #1: an 8000x8000 PNG of one colour is ~200KB on the wire, under the
    photo cap, and used to cost ~18s of CPU to decode. Refused from the header alone."""
    big = png_bytes(size=(8000, 8000))
    assert len(big) < 300 * 1024
    started = time.perf_counter()
    with pytest.raises(photos.PhotoRejected):
        photos.decode_and_reencode(big, 300 * 1024)
    assert time.perf_counter() - started < 1.0


def test_a_large_jpeg_is_decoded_at_reduced_scale():
    """A 24MP JPEG -- a real phone photo that bypassed the browser downscale -- is
    still accepted, and decoded via draft() rather than at full resolution."""
    encoded, _, _ = photos.decode_and_reencode(jpeg_bytes(size=(6000, 4000)), 1024 * 1024)
    assert max(Image.open(io.BytesIO(encoded)).size) <= photos.MAX_EDGE_PX


# --- the policy screen -------------------------------------------------------------


async def test_super_admin_can_change_the_policy(admin):
    response = await admin.patch("/photo-policy", json={"retention_days": 30})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["retention_days"] == 30
    assert body["updated_by_email"] == "admin@example.com"
    assert body["max_photo_kb_ceiling"] == 1024


async def test_photo_cap_cannot_be_raised_past_the_ceiling(admin):
    response = await admin.patch("/photo-policy", json={"max_photo_kb": 5000})
    assert response.status_code == 422


async def test_retention_cannot_be_set_to_zero_days(admin):
    """A badge carries the photograph, so same-day deletion breaks the flow. Use
    purge_enabled to turn retention off instead."""
    response = await admin.patch("/photo-policy", json={"retention_days": 0})
    assert response.status_code == 422


async def test_department_admin_can_read_but_not_write(hr):
    assert (await hr.get("/photo-policy")).status_code == 200
    assert (await hr.patch("/photo-policy", json={"retention_days": 7})).status_code == 403


async def test_receptionist_cannot_write(desk):
    assert (await desk.patch("/photo-policy", json={"retention_days": 7})).status_code == 403


async def test_policy_needs_a_session(anon):
    assert (await anon.get("/photo-policy")).status_code == 401


async def test_public_limit_exposes_only_the_size(public):
    response = await public.get("/public/photo-limit")
    assert response.status_code == 200
    assert response.json() == {"max_photo_kb": 200}


# --- retention ---------------------------------------------------------------------


async def _submission_with_photo(*, age_days: int) -> tuple[FormSubmission, str, str]:
    photo_path = storage.build_path("photos", ".jpg")
    badge_path = storage.build_path("badges", ".png")
    storage.upload(photo_path, jpeg_bytes(), "image/jpeg")
    storage.upload(badge_path, png_bytes(), "image/png")

    # A reference, because this builds a submission directly rather than through
    # routing.create_submission -- the one writer in the app, and the thing that stamps
    # one. Two rows sharing a null would collide on the unique index.
    submission = await FormSubmission(
        template_id="t1",
        template_name="Visitor Registration",
        template_snapshot=[],
        reference=visits.reference_of(PydanticObjectId()),
        data={"visitor_name": "Ada Lovelace", "photo": photo_path},
        files=[
            {
                "field_key": "photo",
                "blob_path": photo_path,
                "filename": "shot.jpg",
                "size": 100,
                "content_type": "image/jpeg",
            }
        ],
        badge_blob_path=badge_path,
        created_at=utcnow() - timedelta(days=age_days),
    ).insert()
    return submission, photo_path, badge_path


async def test_purge_removes_photos_past_the_window(db):
    policy = await photos.current()
    policy.retention_days = 30
    await policy.save()

    old, old_photo, old_badge = await _submission_with_photo(age_days=40)
    recent, new_photo, _ = await _submission_with_photo(age_days=5)

    deleted = await photos.purge_due()
    assert deleted == 2  # the photo and the badge

    assert not (storage._LOCAL_ROOT / old_photo).exists()
    assert not (storage._LOCAL_ROOT / old_badge).exists()
    # Inside the window, untouched.
    assert (storage._LOCAL_ROOT / new_photo).exists()

    # The register survives. This is the whole point of purging images rather than rows.
    kept = await FormSubmission.get(old.id)
    assert kept is not None
    assert kept.data["visitor_name"] == "Ada Lovelace"
    assert kept.data["photo"] == ""
    assert kept.files == []
    assert kept.badge_blob_path is None

    still_there = await FormSubmission.get(recent.id)
    assert still_there.badge_blob_path is not None


async def test_purge_is_idempotent(db):
    policy = await photos.current()
    policy.retention_days = 1
    await policy.save()
    await _submission_with_photo(age_days=10)

    assert await photos.purge_due() == 2
    # Second run finds nothing left to do, and does not raise on the missing blobs.
    assert await photos.purge_due() == 0


async def test_purge_respects_the_off_switch(db):
    policy = await photos.current()
    policy.retention_days = 1
    policy.purge_enabled = False
    await policy.save()
    _, photo_path, _ = await _submission_with_photo(age_days=99)

    assert await photos.purge_due() == 0
    assert (storage._LOCAL_ROOT / photo_path).exists()


async def test_purge_records_when_it_last_ran(db):
    await photos.purge_due()
    policy = await PhotoPolicy.find_one({})
    assert policy.last_purge_at is not None


async def test_purge_endpoint_is_super_admin_only(hr, admin):
    assert (await hr.post("/photo-policy/purge")).status_code == 403
    assert (await admin.post("/photo-policy/purge")).status_code == 200


async def test_attachments_survive_the_purge(db):
    """Only images go. A PDF the visitor attached is a business record, not a photograph
    of a person, and nothing in this policy says to delete it."""
    policy = await photos.current()
    policy.retention_days = 1
    await policy.save()

    pdf_path = storage.build_path("attachments", ".pdf")
    storage.upload(pdf_path, b"%PDF-1.4\n", "application/pdf")
    submission = await FormSubmission(
        template_id="t1",
        template_name="V",
        template_snapshot=[],
        reference=visits.reference_of(PydanticObjectId()),
        data={"id_doc": pdf_path},
        files=[
            {
                "field_key": "id_doc",
                "blob_path": pdf_path,
                "filename": "id.pdf",
                "size": 9,
                "content_type": "application/pdf",
            }
        ],
        created_at=utcnow() - timedelta(days=30),
    ).insert()

    await photos.purge_due()

    kept = await FormSubmission.get(submission.id)
    assert len(kept.files) == 1
    assert (storage._LOCAL_ROOT / pdf_path).exists()


# --- the photo the sweep could not see ----------------------------------------------
#
# A portal submission carries no `files` at all: the browser uploads the photograph as its
# own request and puts the path it gets back into the answers, then posts the form with
# `files: []`. The sweep read `files` and the badge and nothing else, so every one of those
# photographs was kept for the life of the storage account -- and the record was not even a
# candidate, because the query filtered on having files or a badge.


def _age(blob_path: str, *, hours: int) -> None:
    """Backdate a stored blob. The sweep reads the file's own timestamp, because
    build_path writes only the year and month into the name."""
    target = storage._LOCAL_ROOT / blob_path
    when = (utcnow() - timedelta(hours=hours)).timestamp()
    os.utime(target, (when, when))


async def _portal_submission_with_photo(*, age_days: int, approved: bool = False):
    """Exactly what routers/public.py stores: the photo path is an `image` answer."""
    photo_path = storage.build_path("photos", ".jpg")
    storage.upload(photo_path, jpeg_bytes(), "image/jpeg")
    submission = await FormSubmission(
        template_id="t1",
        template_name="Visitor Registration",
        template_snapshot=[
            FieldDef(key="visitor_name", type="text", label="Name", order=1),
            FieldDef(key="visitor_photo", type="image", label="Photo", order=2),
        ],
        reference=visits.reference_of(PydanticObjectId()),
        data={"visitor_name": "Ada Lovelace", "visitor_photo": photo_path},
        files=[],
        source="public",
        badge_blob_path=storage.build_path("badges", ".png") if approved else None,
        created_at=utcnow() - timedelta(days=age_days),
    ).insert()
    return submission, photo_path


async def test_a_portal_photo_is_deleted_past_the_window(db):
    """The regression. On the code as it was, this deleted nothing at all."""
    policy = await photos.current()
    policy.retention_days = 30
    await policy.save()

    submission, photo_path = await _portal_submission_with_photo(age_days=40)
    assert (storage._LOCAL_ROOT / photo_path).exists()

    assert await photos.purge_due() == 1
    assert not (storage._LOCAL_ROOT / photo_path).exists()

    kept = await FormSubmission.get(submission.id)
    assert kept.data["visitor_name"] == "Ada Lovelace"  # the register survives
    assert kept.data["visitor_photo"] == ""  # the pointer does not


async def test_a_portal_photo_inside_the_window_is_kept(db):
    policy = await photos.current()
    policy.retention_days = 30
    await policy.save()
    _, photo_path = await _portal_submission_with_photo(age_days=5)

    assert await photos.purge_due() == 0
    assert (storage._LOCAL_ROOT / photo_path).exists()


async def test_an_image_answer_inside_a_group_is_found(db):
    """A group row can hold an image each, and a photograph one level down is still a face."""
    policy = await photos.current()
    policy.retention_days = 1
    await policy.save()

    inner = storage.build_path("photos", ".jpg")
    storage.upload(inner, jpeg_bytes(), "image/jpeg")
    await FormSubmission(
        template_id="t1",
        template_name="V",
        template_snapshot=[
            FieldDef(
                key="devices",
                type="group",
                label="Devices",
                order=1,
                fields=[FieldDef(key="device_photo", type="image", label="Photo", order=1)],
            )
        ],
        reference=visits.reference_of(PydanticObjectId()),
        data={"devices": [{"device_photo": inner}]},
        created_at=utcnow() - timedelta(days=10),
    ).insert()

    assert await photos.purge_due() == 1
    assert not (storage._LOCAL_ROOT / inner).exists()


async def test_the_sweep_does_not_reread_records_it_has_finished_with(db):
    """The stamp is what keeps a daily sweep from walking the whole register forever. It
    replaced a filter that looked equivalent and silently excluded every portal photo."""
    policy = await photos.current()
    policy.retention_days = 1
    await policy.save()
    submission, _ = await _portal_submission_with_photo(age_days=10)

    await photos.purge_due()
    assert (await FormSubmission.get(submission.id)).photos_purged_at is not None

    # A record with nothing to delete is stamped too, or it is re-read every day to do
    # nothing, which is the cost the old filter existed to avoid.
    plain = await FormSubmission(
        template_id="t1",
        template_name="V",
        template_snapshot=[],
        reference=visits.reference_of(PydanticObjectId()),
        data={"visitor_name": "No Photo"},
        created_at=utcnow() - timedelta(days=10),
    ).insert()
    await photos.purge_due()
    assert (await FormSubmission.get(plain.id)).photos_purged_at is not None


# --- orphans: a photograph nothing has a record of ----------------------------------


async def test_an_abandoned_photo_is_deleted(db, monkeypatch):
    """Uploaded at the photo step, then the visitor closed the tab. No submission exists, so
    no retention window applies to it and the record-driven sweep can never reach it."""
    monkeypatch.setattr(settings, "photo_orphan_grace_hours", 24)
    orphan = storage.build_path("photos", ".jpg")
    storage.upload(orphan, jpeg_bytes(), "image/jpeg")
    _age(orphan, hours=48)

    assert await photos.purge_orphans() == 1
    assert not (storage._LOCAL_ROOT / orphan).exists()


async def test_a_photo_still_being_filled_in_is_not_touched(db, monkeypatch):
    """The grace period. Deleting a photo uploaded four minutes ago takes the picture out of
    a badge somebody is waiting for."""
    monkeypatch.setattr(settings, "photo_orphan_grace_hours", 24)
    fresh = storage.build_path("photos", ".jpg")
    storage.upload(fresh, jpeg_bytes(), "image/jpeg")

    assert await photos.purge_orphans() == 0
    assert (storage._LOCAL_ROOT / fresh).exists()


async def test_a_photo_attached_to_a_visit_is_never_an_orphan(db, monkeypatch):
    """Including one on a record older than the retention window -- that is purge_due's
    business. Deleting it here would take the bytes and leave the pointer behind."""
    monkeypatch.setattr(settings, "photo_orphan_grace_hours", 1)
    _, portal_photo = await _portal_submission_with_photo(age_days=400)
    _, staff_photo, badge = await _submission_with_photo(age_days=400)
    for path in (portal_photo, staff_photo, badge):
        _age(path, hours=48)

    assert await photos.purge_orphans() == 0
    for path in (portal_photo, staff_photo, badge):
        assert (storage._LOCAL_ROOT / path).exists()


async def test_the_orphan_sweep_respects_the_off_switch(db, monkeypatch):
    monkeypatch.setattr(settings, "photo_orphan_grace_hours", 1)
    policy = await photos.current()
    policy.purge_enabled = False
    await policy.save()

    orphan = storage.build_path("photos", ".jpg")
    storage.upload(orphan, jpeg_bytes(), "image/jpeg")
    _age(orphan, hours=48)

    assert await photos.purge_orphans() == 0
    assert (storage._LOCAL_ROOT / orphan).exists()


async def test_the_orphan_sweep_leaves_attachments_alone(db, monkeypatch):
    """Scoped to photos/ deliberately: there is no retention policy for an attachment to be
    past, so deleting one here would be this sweep inventing one."""
    monkeypatch.setattr(settings, "photo_orphan_grace_hours", 1)
    pdf = storage.build_path("attachments", ".pdf")
    storage.upload(pdf, b"%PDF-1.4\n", "application/pdf")
    _age(pdf, hours=48)

    assert await photos.purge_orphans() == 0
    assert (storage._LOCAL_ROOT / pdf).exists()


# --- decoding is bounded -------------------------------------------------------------


async def test_only_a_few_photos_decode_at_once(monkeypatch):
    """Unbounded, asyncio.to_thread runs up to min(32, cpu + 4) Pillow decodes at once, and
    a 40MP image is ~120MB of pixels once decoded -- enough to exhaust a small instance's
    memory well before its CPU. The peak is the number that matters."""
    monkeypatch.setattr(settings, "photo_decode_slots", 3)
    photos._decode_slots_for = -1  # force the semaphore to be rebuilt at this size
    live = 0
    peak = 0
    real = photos.decode_and_reencode

    def slow(data, max_bytes, **kwargs):
        nonlocal live, peak
        live += 1
        peak = max(peak, live)
        try:
            time.sleep(0.05)
            return real(data, max_bytes, **kwargs)
        finally:
            live -= 1

    monkeypatch.setattr(photos, "decode_and_reencode", slow)
    await asyncio.gather(*(photos.decode_off_loop(jpeg_bytes(), 200_000) for _ in range(15)))

    assert peak <= 3, f"{peak} decodes ran at once"
    assert peak > 1, "everything serialised, which would be a throughput bug not a fix"


async def test_a_photo_that_cannot_get_a_slot_is_told_to_come_back(monkeypatch):
    """The queue is bounded as well as the work. Holding connections open indefinitely under
    a flood is how a container stops answering."""
    monkeypatch.setattr(settings, "photo_decode_slots", 1)
    monkeypatch.setattr(settings, "photo_decode_queue_seconds", 1)
    photos._decode_slots_for = -1

    slow_release = asyncio.Event()
    real = photos.decode_and_reencode

    def slow(data, max_bytes, **kwargs):
        # Blocks in a worker thread until the test lets go, so the one slot stays taken.
        while not slow_release.is_set():
            time.sleep(0.01)
        return real(data, max_bytes, **kwargs)

    monkeypatch.setattr(photos, "decode_and_reencode", slow)
    holder = asyncio.create_task(photos.decode_off_loop(jpeg_bytes(), 200_000))
    await asyncio.sleep(0.05)  # let it take the slot

    with pytest.raises(photos.PhotoRejected, match="busy"):
        await photos.decode_off_loop(jpeg_bytes(), 200_000)

    slow_release.set()
    await holder


async def test_no_queue_still_serves_an_idle_server(monkeypatch):
    """A deployment that sets the wait to zero means "do not queue", not "refuse
    everything". asyncio.wait_for(timeout=0) cancels before the acquire runs, so routing
    that value through the timeout path would have taken every upload down."""
    monkeypatch.setattr(settings, "photo_decode_slots", 2)
    monkeypatch.setattr(settings, "photo_decode_queue_seconds", 0)
    photos._decode_slots_for = -1

    data, content_type, _ = await photos.decode_off_loop(jpeg_bytes(), 200_000)
    assert content_type == "image/jpeg" and data
