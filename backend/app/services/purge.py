"""Deleting visit records outright, which nothing else in the platform does.

The retention sweep in services/photos.py deletes a visitor's photograph and keeps the
record, because a register has to answer "who was in the building on the 3rd" years
later. This is the opposite operation, and it exists for one reason: a deployment being
tested accumulates rows that were never real visits, and nobody wants those in the
register on the day it goes live.

Super admin only, audited with the window, and irreversible -- see routers/submissions.
"""

import asyncio
import logging
from datetime import date, datetime, time

from app.models import FormSubmission
from app.services import photos, storage

log = logging.getLogger(__name__)


def _blob_paths(submission: FormSubmission) -> list[str]:
    """Every blob this submission points at: uploads, image answers and the badge.

    Wider than photos._photo_paths, which is images only because retention keeps the
    record and its non-image attachments with it. Here the record goes too, so anything
    only it knows about would be left in the container with nothing pointing at it.
    """
    paths = [ref.blob_path for ref in submission.files]
    # The portal's photograph lives in the answers rather than in `files` -- same reason
    # photos._photo_paths asks the snapshot by field type, so ask it the same way.
    paths += photos._image_answers(submission.template_snapshot, submission.data)
    if submission.badge_blob_path:
        paths.append(submission.badge_blob_path)
    return list(dict.fromkeys(paths))


async def purge_range(date_from: date, date_to: date) -> tuple[int, int]:
    """Delete every submission created in [date_from, date_to]. Returns (records, blobs).

    Naive bounds, the same convention as services/reporting.submission_conditions: BSON
    stores no timezone, so a stored UTC timestamp reads back naive and an aware bound
    would never compare equal.
    """
    window = {
        "created_at": {
            "$gte": datetime.combine(date_from, time.min),
            "$lte": datetime.combine(date_to, time.max),
        }
    }

    records = 0
    blobs = 0
    async for submission in FormSubmission.find(window):
        for path in _blob_paths(submission):
            try:
                # Off the loop: a sync blob delete per photo would hold the event loop
                # for the length of the whole purge, and this runs inside the process
                # serving requests.
                if await asyncio.to_thread(storage.delete, path):
                    blobs += 1
            except Exception:
                # One unreachable blob must not strand the rest of the purge, and the
                # record still goes: keeping it back to preserve a pointer to bytes
                # nobody can delete helps nothing, and photos.purge_orphans sweeps
                # whatever is left behind.
                log.exception("purge: could not delete %s", path)
        await submission.delete()
        records += 1

    if records:
        log.info("purge: deleted %d submissions and %d blobs", records, blobs)
    return records, blobs
