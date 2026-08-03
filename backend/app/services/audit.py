from typing import Any

from fastapi import Request

from app.models import AuditLog, User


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
    except Exception:  # noqa: BLE001
        # ponytail: swallow + carry on. Wire this to structured logging when
        # there is a log aggregator to send it to.
        pass
