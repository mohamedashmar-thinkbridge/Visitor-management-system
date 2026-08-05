"""The one row that says how the site runs, and the cache that makes it readable.

Thin on purpose: the interesting part is in models.SiteSettings, and the reason the
cache exists is written on models.site(). Everything that reads a site setting goes
through models.site(); everything that writes one goes through here, so there is one
place where a change is published to the running process.
"""

from app.models import SiteSettings, use_site


async def current() -> SiteSettings:
    """The single settings row, created on first read from the environment defaults.

    ponytail: get-or-create rather than a seeded singleton, so an existing database
    needs no migration -- same trade-off as notify.current() and photos.current(), and
    the same fix (a unique index on a constant key) if two simultaneous first reads
    ever matter.
    """
    row = await SiteSettings.find_one({}) or await SiteSettings().insert()
    # Every read refreshes the cache, so a replica that missed a write picks the change
    # up the next time anyone opens the Settings screen on it.
    use_site(row)
    return row
