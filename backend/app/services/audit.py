import logging
from typing import Any

from fastapi import Request

from app.models import AuditLog, User

log = logging.getLogger(__name__)


async def log(
    action: str,
    entity_type: str,
    entity_id: str | None = None,
    actor: User | None = None,
    request: Request | None = None,
    **meta: Any,
) -> None:
    """Write one append-only audit row. Never raises into the caller's path --
    a failed audit write must not roll back the action the user asked for."""
    try:
        await AuditLog(
            actor_id=str(actor.id) if actor else None,
            actor_email=actor.email if actor else None,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            meta=meta,
            ip=request.client.host if request and request.client else None,
        ).insert()
    except Exception as exc:  # noqa: BLE001
        # Still swallowed -- a failed audit write must not roll back the action the user
        # asked for. But not silently: an audit trail that can go quietly empty is worse
        # than one that fails loudly, so the failure lands in the application log even
        # when it cannot land in the collection.
        log.error("audit write failed action=%s entity=%s err=%s", action, entity_type, exc)
