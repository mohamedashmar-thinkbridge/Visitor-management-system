import logging
from typing import Any

from fastapi import Request

from app.models import AuditLog, User
from app.ratelimit import client_ip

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
            # The same address the rate limiter buckets on, so "who was throttled" and
            # "who did this" cannot disagree. Was request.client.host, which on this
            # deployment is whatever the caller put in X-Forwarded-For -- see
            # ratelimit.client_ip. An audit trail that records an attacker-chosen
            # address is worse than one that records none, because it reads as evidence.
            ip=client_ip(request) if request else None,
        ).insert()
    except Exception as exc:  # noqa: BLE001
        # Still swallowed -- a failed audit write must not roll back the action the user
        # asked for. But not silently: an audit trail that can go quietly empty is worse
        # than one that fails loudly, so the failure lands in the application log even
        # when it cannot land in the collection.
        log.error("audit write failed action=%s entity=%s err=%s", action, entity_type, exc)
