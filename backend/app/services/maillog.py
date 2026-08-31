"""What happened to every message this platform tried to send.

It exists because a failure had nowhere to surface. Delivery is a background task nothing
awaits -- correctly, since no visitor should wait on a mail server -- so a badge that
never arrived left a line in stdout and nothing an operator could reach from inside the
product. "The visitor says they got nothing" was unanswerable.

Three things get recorded that were previously invisible: a message the platform
*declined* to send because a rate cap was reached, a message that could not be sent
because no provider is configured, and the provider's own words on a rejection. Those are
the three answers to the reported bug, and only one of them is a transport failure.

Nothing here raises into a caller. The whole point of services/email.py is that a request
a visitor is waiting on does not fail because a mail server did; a *logging* layer that
could break the send would be a strictly worse version of the problem it exists to
diagnose.
"""

import logging

from beanie import PydanticObjectId

from app.models import MailLog, MailStatus, utcnow

log = logging.getLogger(__name__)

# A provider that answers a rejection with a page of HTML should not put a page of HTML
# into every row of a table somebody has to read.
ERROR_LIMIT = 500


async def record(
    to: str,
    subject: str,
    *,
    cc: list[str] | None = None,
    template_key: str | None = None,
    provider: str | None = None,
    attachments: int = 0,
    status: MailStatus = "queued",
    error: str | None = None,
) -> PydanticObjectId | None:
    """Open a row for one message. Returns its id, or None if the row could not be
    written -- in which case the send still goes ahead unlogged."""
    try:
        row = await MailLog(
            to=to,
            cc=cc or [],
            subject=subject,
            template_key=template_key,
            provider=provider,
            attachments=attachments,
            status=status,
            error=error[:ERROR_LIMIT] if error else None,
            settled_at=utcnow() if status != "queued" else None,
        ).insert()
        return row.id
    except Exception as exc:  # noqa: BLE001 -- see the module docstring
        log.error("mail log write failed: %s", exc)
        return None


async def settle(row_id: PydanticObjectId | None, status: MailStatus, error: str | None = None):
    """Close a row the transport has finished with. A no-op when the row was never
    written, so the caller does not have to branch on that."""
    if row_id is None:
        return
    try:
        row = await MailLog.get(row_id)
        if row is None:
            # The TTL swept it, or somebody cleared the log while a message was in
            # flight. Neither is worth an error.
            return
        row.status = status
        row.error = error[:ERROR_LIMIT] if error else None
        row.settled_at = utcnow()
        await row.save()
    except Exception as exc:  # noqa: BLE001
        log.error("mail log update failed: %s", exc)


# Every status a row can hold. Written out rather than derived from the Literal so the
# tiles have a fixed order and a status at zero still gets a tile -- "failed: 0" is the
# number somebody watches, and a key that appears only once there is bad news is not.
STATUSES: tuple[MailStatus, ...] = ("sent", "failed", "skipped", "queued")


async def counts() -> dict[str, int]:
    """How many rows per status, for the tiles above the table.

    ponytail: four indexed counts rather than one $group. There are four statuses and
    each count is served by the (status, at) index; a pipeline would be one round trip
    instead of four and cannot be tested against the in-memory Mongo the suite uses.
    """
    try:
        return {
            name: await MailLog.find(MailLog.status == name).count() for name in STATUSES
        }
    except Exception as exc:  # noqa: BLE001
        log.error("mail log counts failed: %s", exc)
        return {}


async def recent(
    status: str | None = None, limit: int = 50, offset: int = 0
) -> tuple[list[MailLog], int]:
    """A page of the log, newest first, and the total matching the filter.

    Paged rather than "the last 50 and nothing else", because the question an operator
    arrives with is about a specific morning and the answer may be four hundred rows in.
    """
    query = {"status": status} if status else {}
    total = await MailLog.find(query).count()
    rows = await MailLog.find(query).sort("-at").skip(offset).limit(limit).to_list()
    return rows, total
