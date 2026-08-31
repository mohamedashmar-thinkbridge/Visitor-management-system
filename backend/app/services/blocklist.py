"""Which addresses are shut out of the public portal.

Read on every anonymous request, so it is a cached set rather than a query -- but not the
same cache as models._live_site and models._live_abuse. Those are published on write and
therefore only correct on a single replica, which is stated in their comment and is fine
for a closing time. It is not fine here: a blocklist that reaches one container and not the
next is a blocklist that does not work, and the moment somebody actually needs this is the
moment traffic is being spread across whatever is running.

So the set reloads itself when it is older than RELOAD_SECONDS. That is the whole design.

ponytail: a poll, with the propagation delay written down -- a block takes effect
everywhere within thirty seconds, and the admin's own screen sees it immediately because
the write path invalidates directly. The upgrade, if that ever has to be instant, is a
Mongo change stream or a Redis pub/sub channel; neither is worth a new moving part for a
screen that gets opened a few times a year.
"""

import logging
import time

from app.models import BlockedIP

log = logging.getLogger(__name__)

# How stale the cached set may get. Long enough that a flood does not turn into a query per
# request, short enough that "I blocked them" and "they are blocked" are the same sentence.
RELOAD_SECONDS = 30

_blocked: frozenset[str] = frozenset()
# monotonic, not wall clock: a clock adjustment must not freeze the cache for hours.
# -inf so the first call always loads.
_loaded_at: float = float("-inf")


async def is_blocked(ip: str) -> bool:
    """Is this address shut out? Reloads the set when it has gone stale."""
    global _blocked, _loaded_at

    if time.monotonic() - _loaded_at > RELOAD_SECONDS:
        try:
            rows = await BlockedIP.find_all().to_list()
            _blocked = frozenset(row.ip for row in rows)
        except Exception as exc:  # noqa: BLE001 -- any driver error, on the request path
            # Fail open, and say so. The alternative is that a database hiccup refuses
            # every visitor at the door, which is a worse outage than a blocked address
            # getting through for another thirty seconds. Not silent: a blocklist that has
            # quietly stopped loading looks exactly like a blocklist with nothing in it.
            log.error("blocklist reload failed, serving the previous set (%s)", exc)
            # Stamped anyway, so a database that is down does not turn into a reload
            # attempt on every single request.
            _loaded_at = time.monotonic()
            return ip in _blocked
        _loaded_at = time.monotonic()

    return ip in _blocked


def invalidate() -> None:
    """Force the next is_blocked() to reload. Called by the write path so a super admin
    who has just clicked Block does not spend half a minute watching the old answer."""
    global _loaded_at
    _loaded_at = float("-inf")
