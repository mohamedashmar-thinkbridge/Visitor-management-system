"""Who has been probing the upload path, and who has been shut out for it.

Super admin on every route, read included -- unlike site-settings, photo-policy and the
rest, where any signed-in user may look. Two reasons. The list is a set of network
addresses attached to accusations, which is not something a receptionist needs; and the
screen's whole purpose is the Block button next to each one. The settings page hides this
section outright rather than disabling it, the same way it hides Templates, Delivery and
Delete records.

What this deliberately does not do is decide anything on its own. Refusals are counted and
shown; a person reads them and blocks an address, or does not. An automatic threshold was
considered and left out: the addresses here arrive through whatever NAT and proxy sit in
front of the building (see ratelimit.client_ip), so "fifteen bad uploads from one address"
can be one attacker or one office, and a control that cannot tell the difference should not
be the one pulling the trigger.
"""

import logging
from collections import Counter
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.auth import require_super_admin
from app.models import (
    UPLOAD_REFUSAL_WINDOW_DAYS,
    AuditLog,
    BlockedIP,
    User,
    utcnow,
)
from app.schemas import (
    BlockedIPIn,
    BlockedIPOut,
    UploadRefusalOut,
    UploadRefusalsOut,
)
from app.services import audit, blocklist

log = logging.getLogger(__name__)

router = APIRouter(prefix="/security", tags=["security"])

# How many audit rows the refusal summary will read before it stops. A ceiling rather than
# an unbounded scan because this is a screen, and a flood is exactly the moment somebody
# opens it -- pulling a million rows into the process to count them would make the outage
# worse. `truncated` on the response says when it bit, so a partial answer never reads as a
# complete one.
REFUSAL_SCAN_LIMIT = 2000

# How many of the attempted names to keep per address. Enough to see a pattern, few enough
# that one address cannot make the response huge.
FILENAMES_PER_IP = 5


def _out(row: BlockedIP) -> BlockedIPOut:
    return BlockedIPOut(
        id=str(row.id),
        ip=row.ip,
        reason=row.reason,
        blocked_by_email=row.blocked_by_email,
        at=row.at,
    )


@router.get("/upload-refusals", response_model=UploadRefusalsOut)
async def upload_refusals(actor: User = Depends(require_super_admin)):
    """Refused uploads over the last week, grouped by the address that sent them.

    Grouped in Python rather than in an aggregation pipeline. Same choice, and the same
    reasoning, as services/abuse.duplicate_of: the window and the row cap bound how much
    comes back, the query stays one that the (action, at) index answers directly, and the
    test suite runs against mongomock, which is not a dependable aggregation target.
    """
    since = utcnow() - timedelta(days=UPLOAD_REFUSAL_WINDOW_DAYS)
    rows = (
        await AuditLog.find({"action": "upload_refused", "at": {"$gte": since}})
        .sort("-at")
        .limit(REFUSAL_SCAN_LIMIT)
        .to_list()
    )

    truncated = len(rows) == REFUSAL_SCAN_LIMIT
    if truncated:
        log.warning(
            "upload refusal summary hit its %d-row ceiling -- the screen is showing a "
            "slice of the last %d days, not all of it",
            REFUSAL_SCAN_LIMIT,
            UPLOAD_REFUSAL_WINDOW_DAYS,
        )

    blocked = {row.ip for row in await BlockedIP.find_all().to_list()}

    grouped: dict[str, dict] = {}
    for row in rows:
        # Rows written before client_ip could resolve an address are not attributable to
        # anyone, so there is nothing to show and nothing to block.
        if not row.ip:
            continue
        entry = grouped.setdefault(
            row.ip,
            {"attempts": 0, "first_at": row.at, "last_at": row.at, "reasons": Counter(), "filenames": []},
        )
        entry["attempts"] += 1
        # The rows arrive newest first, so `last_at` is whatever setdefault captured and
        # `first_at` walks backwards to the oldest as the loop goes on.
        entry["first_at"] = row.at
        entry["reasons"][str(row.meta.get("reason", "unknown"))] += 1
        name = row.meta.get("filename")
        if name and len(entry["filenames"]) < FILENAMES_PER_IP and name not in entry["filenames"]:
            entry["filenames"].append(str(name))

    items = [
        UploadRefusalOut(
            ip=ip,
            attempts=entry["attempts"],
            first_at=entry["first_at"],
            last_at=entry["last_at"],
            reasons=dict(entry["reasons"]),
            filenames=entry["filenames"],
            blocked=ip in blocked,
        )
        for ip, entry in grouped.items()
    ]
    # Busiest first: the screen exists to answer "who is doing this the most".
    items.sort(key=lambda item: (item.attempts, item.last_at), reverse=True)
    return UploadRefusalsOut(items=items, truncated=truncated)


@router.get("/blocked-ips", response_model=list[BlockedIPOut])
async def list_blocked(actor: User = Depends(require_super_admin)):
    return [_out(row) for row in await BlockedIP.find_all().sort("-at").to_list()]


@router.post("/blocked-ips", response_model=BlockedIPOut, status_code=status.HTTP_201_CREATED)
async def block(
    payload: BlockedIPIn,
    request: Request,
    actor: User = Depends(require_super_admin),
):
    """Shut one address out of the public portal.

    Not out of the whole application -- see models.BlockedIP for why that scope, and why
    widening it is a decision with a lockout attached rather than a stricter setting.
    """
    if await BlockedIP.find_one({"ip": payload.ip}):
        raise HTTPException(status.HTTP_409_CONFLICT, "That address is already blocked")

    row = await BlockedIP(
        ip=payload.ip, reason=payload.reason, blocked_by_email=actor.email
    ).insert()
    # Directly, so the super admin who just clicked Block sees it take effect now rather
    # than at the end of the poll interval. See services/blocklist.
    blocklist.invalidate()
    await audit.log(
        "ip_blocked", "blocked_ip", str(row.id), actor=actor, request=request,
        blocked_ip=row.ip, reason=row.reason,
    )
    return _out(row)


@router.delete("/blocked-ips/{block_id}", status_code=status.HTTP_204_NO_CONTENT)
async def unblock(
    block_id: str,
    request: Request,
    actor: User = Depends(require_super_admin),
):
    try:
        row = await BlockedIP.get(block_id)
    except Exception:  # noqa: BLE001 -- malformed ObjectId in the path
        # Same reasoning as routers/submissions._load_any: a 500 for "not an ObjectId"
        # against a 404 for "an ObjectId that does not exist" is a weak oracle for what a
        # real id looks like.
        row = None
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "That address is not blocked")
    await row.delete()
    blocklist.invalidate()
    await audit.log(
        "ip_unblocked", "blocked_ip", block_id, actor=actor, request=request, blocked_ip=row.ip
    )
