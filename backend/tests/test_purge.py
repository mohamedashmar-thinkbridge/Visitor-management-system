"""Deleting visit records for a date window.

The one operation on this platform that destroys a visit record rather than a
photograph of one, so the three things worth proving are the three that would be
expensive to be wrong about: it deletes exactly the window asked for, it takes the
stored files with it, and nobody but a super admin can run it.
"""

import io
from datetime import date, timedelta

from beanie import PydanticObjectId
from PIL import Image

from app.models import AuditLog, FieldDef, FormSubmission, utcnow
from app.services import storage, visits


def jpeg_bytes() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (32, 32), (30, 200, 90)).save(buffer, format="JPEG")
    return buffer.getvalue()


async def _submission_on(day: date, *, with_files: bool = False) -> tuple[FormSubmission, str]:
    """One record stamped with a created_at inside `day`, and the blob it points at.

    Built directly rather than through routing.create_submission -- that stamps
    created_at with now, and the whole question here is which day a record falls on.
    The reference is minted by hand for the same reason test_photos.py does: it is
    uniquely indexed, and two rows sharing a null would collide.
    """
    photo_path = storage.build_path("photos", ".jpg")
    storage.upload(photo_path, jpeg_bytes(), "image/jpeg")

    submission = await FormSubmission(
        template_id="t1",
        template_name="Visitor Registration",
        # A real snapshot, not an empty one: the portal stores its photograph as an
        # `image` answer, and the only way to know `data["photo"]` is a blob rather than
        # a string is to ask the snapshot what type that field was.
        template_snapshot=[FieldDef(key="photo", type="image", label="Photograph")],
        reference=visits.reference_of(PydanticObjectId()),
        data={"visitor_name": "Ada Lovelace", "photo": photo_path},
        files=(
            [
                {
                    "field_key": "photo",
                    "blob_path": photo_path,
                    "filename": "shot.jpg",
                    "size": 100,
                    "content_type": "image/jpeg",
                }
            ]
            if with_files
            else []
        ),
        badge_blob_path=None,
        # Midday, so neither end of the window is decided by a timezone offset the
        # test cannot see.
        created_at=utcnow().replace(
            year=day.year, month=day.month, day=day.day, hour=12, minute=0
        ),
    ).insert()
    return submission, photo_path


async def test_purge_deletes_only_the_window_asked_for(admin):
    today = utcnow().date()
    inside, inside_photo = await _submission_on(today - timedelta(days=3))
    edge, _ = await _submission_on(today - timedelta(days=5))  # the `from` day itself
    outside, outside_photo = await _submission_on(today - timedelta(days=10))

    response = await admin.post(
        "/submissions/purge",
        json={
            "date_from": str(today - timedelta(days=5)),
            "date_to": str(today - timedelta(days=1)),
            "confirm": True,
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["deleted"] == 2

    assert await FormSubmission.get(inside.id) is None
    assert await FormSubmission.get(edge.id) is None, "the window is closed at both ends"
    assert await FormSubmission.get(outside.id) is not None

    # The bytes go with the record. Left behind, they are a photograph of a visitor
    # that nothing in the platform knows exists any more.
    assert not (storage._LOCAL_ROOT / inside_photo).exists()
    assert (storage._LOCAL_ROOT / outside_photo).exists()


async def test_purge_deletes_an_uploaded_attachment_too(admin):
    """Wider than the photo sweep, which keeps non-image files because it keeps the
    record they hang off. Here the record goes, so anything only it points at would be
    orphaned in the container forever."""
    today = utcnow().date()
    _, path = await _submission_on(today, with_files=True)

    response = await admin.post(
        "/submissions/purge",
        json={"date_from": str(today), "date_to": str(today), "confirm": True},
    )
    assert response.status_code == 200, response.text
    # One blob, not two: the same path is both an answer and a file ref.
    assert response.json()["blobs_deleted"] == 1
    assert not (storage._LOCAL_ROOT / path).exists()


async def test_purge_is_recorded_in_the_audit_log(admin):
    today = utcnow().date()
    await _submission_on(today)
    await admin.post(
        "/submissions/purge",
        json={"date_from": str(today), "date_to": str(today), "confirm": True},
    )

    entry = await AuditLog.find_one({"action": "submissions_purged"})
    assert entry is not None, "a deletion nobody can trace is worse than no deletion"
    assert entry.actor_email == "admin@example.com"
    assert entry.meta["deleted"] == 1
    assert entry.meta["date_from"] == str(today)


async def test_only_a_super_admin_may_purge(hr, desk):
    """A department admin already reads these rows, so this is not about secrecy. It is
    that deleting them is irreversible and platform-wide."""
    today = str(utcnow().date())
    body = {"date_from": today, "date_to": today, "confirm": True}
    for client in (hr, desk):
        refused = await client.post("/submissions/purge", json=body)
        assert refused.status_code == 403, refused.text


async def test_purge_refuses_an_unconfirmed_or_backwards_window(admin):
    today = utcnow().date()
    submission, _ = await _submission_on(today)

    unconfirmed = await admin.post(
        "/submissions/purge",
        json={"date_from": str(today), "date_to": str(today), "confirm": False},
    )
    assert unconfirmed.status_code == 400

    missing = await admin.post(
        "/submissions/purge", json={"date_from": str(today), "date_to": str(today)}
    )
    assert missing.status_code == 422, "an incomplete body must not be able to delete"

    backwards = await admin.post(
        "/submissions/purge",
        json={
            "date_from": str(today),
            "date_to": str(today - timedelta(days=1)),
            "confirm": True,
        },
    )
    assert backwards.status_code == 400

    assert await FormSubmission.get(submission.id) is not None
