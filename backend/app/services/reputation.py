"""Is this address a throwaway inbox?

The weakest control on the portal, and worth being honest about why it is here at all.
It stops nobody determined: a domain costs a few pounds, `ada+1@gmail.com` costs nothing,
and the list can never be complete. What it does is make the visitor register mean
something -- an address that stops existing within the hour is not a way to reach the
person who walked into the building, and a badge emailed to one is a badge nobody
collects.

So it is a data-quality control that happens to raise the cost of casual spam, not a
security boundary, and it is applied only on the public portal. Reception can still
register a walk-in with whatever address that person actually has; refusing them at the
desk would trade a real visitor for a theoretical one.

The list is a bundled file rather than a package or a DNS lookup. A package would be a new
runtime dependency whose entire content is somebody else's text file, refreshed by a
version bump -- no better than the file, with a supply chain attached. An MX lookup fails
in the wrong direction: mailinator publishes perfectly good MX records, while plenty of
real small companies have none at their apex.
"""

import logging
from pathlib import Path

from app.models import abuse_policy

log = logging.getLogger(__name__)

# Alongside assets/logo.png, loaded the same way, so packaging is a solved problem rather
# than a new one -- see services/badge.LOGO_PATH.
BLOCKLIST_PATH = Path(__file__).resolve().parent.parent / "assets" / "disposable_domains.txt"


def _load_bundled() -> frozenset[str]:
    """Read once at import -- the file ships with the build and never changes at
    runtime. A missing file is a packaging failure, not a reason to refuse every
    visitor or to crash the app: log it loudly and fall through to nothing bundled,
    leaving whatever AbusePolicy.blocked_email_domains_extra adds on top."""
    try:
        lines = BLOCKLIST_PATH.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        log.error("disposable domain list not readable at %s (%s)", BLOCKLIST_PATH, exc)
        lines = []
    return frozenset(
        stripped.lower()
        for line in lines
        if (stripped := line.strip()) and not stripped.startswith("#")
    )


_BUNDLED = _load_bundled()
# Recomputed by refresh() below -- called once at start-up (main.py) and again after
# every AbusePolicy write, same as models.use_abuse_policy publishes the rest of that
# row. Cached rather than read fresh per call because is_disposable is on the hot path
# of every public submission and the extra list changes rarely.
DOMAINS: frozenset[str] = _BUNDLED


def refresh() -> None:
    """Recompute DOMAINS from the bundled file plus the current policy's extra list."""
    global DOMAINS
    extra = {d.strip().lower().lstrip("@") for d in abuse_policy().blocked_email_domains_extra if d.strip()}
    DOMAINS = _BUNDLED | extra


def is_disposable(address: str) -> bool:
    """True when the address's host is a listed domain, or a subdomain of one.

    The subdomain walk matters: several of these services hand out per-user hosts, so
    `ada@ada.mailinator.com` reaches the same public inbox as `ada@mailinator.com` and an
    exact-match check would miss it. Walking labels off the right is at most a handful of
    set lookups, against scanning a list of hundreds.
    """
    if not abuse_policy().block_disposable_email or not DOMAINS:
        return False

    host = address.strip().lower().rpartition("@")[2]
    if not host:
        return False

    labels = host.split(".")
    # Stop at two labels: a single label is not a domain, and checking it would mean asking
    # whether "com" is disposable.
    for index in range(len(labels) - 1):
        if ".".join(labels[index:]) in DOMAINS:
            return True
    return False
