"""Who a request is from, for the purpose of throttling it and logging it.

ponytail: one limiter. Rate limiting everything is a middleware framework; rate
limiting the credential endpoint and the anonymous portal is the part that matters.
"""

from fastapi import Request
from slowapi import Limiter


def client_ip(request: Request) -> str:
    """The caller's address, taken from the *rightmost* X-Forwarded-For entry.

    Not `slowapi.util.get_remote_address`, and not uvicorn's rewritten
    `request.client`, because both of those are forgeable on this deployment. The
    container runs with `--proxy-headers --forwarded-allow-ips="*"` (see the
    Dockerfile), and uvicorn's ProxyHeadersMiddleware short-circuits that wildcard to
    `x_forwarded_for_hosts[0]` -- the *leftmost* entry, which is whatever the caller
    chose to send. So every per-IP limit could be bypassed with one header, and every
    audit row could name an address of the caller's choosing.

    Verified against the pinned uvicorn (0.52.1): given "1.2.3.4, 203.0.113.77",
    `_TrustedHosts("*").get_trusted_client_address` returns 1.2.3.4. The version is named
    because it is a fact about somebody else's code, not ours -- but `pyproject.toml` pins
    only `>=0.34`, so do not rely on a future release keeping that shape. This function
    reads the header itself and is unaffected either way.

    A proxy appends, so the address the proxy itself observed is the last one in the
    list and anything injected by the client sits to its left. Azure App Service is a
    single appending hop in front of this container, which is what makes the rightmost
    entry the real client here.

    That reasoning is topology-specific and does not travel: it holds for exactly one
    appending proxy in front. Two hops (a CDN in front of App Service) makes the
    rightmost entry the *middle* hop, and a container reachable without any proxy has
    no trustworthy entry at all -- in either case the fix is
    `--forwarded-allow-ips=<the proxy addresses>` rather than the wildcard, which makes
    uvicorn walk the chain in reverse and skip the hops it knows.

    Falls back to the socket address, which is what local development has.
    """
    forwarded = request.headers.getlist("x-forwarded-for")
    if forwarded:
        # Last header line, last entry within it: proxies append either way, and taking
        # the end of both means an injected header line cannot win by arriving first.
        candidate = forwarded[-1].rsplit(",", 1)[-1].strip()
        if host := _host(candidate):
            return host
    return request.client.host if request.client else "unknown"


def _host(value: str) -> str:
    """The address out of a forwarded entry, dropping any port.

    App Service writes `1.2.3.4:56789`, other proxies write a bare address, and IPv6
    arrives bracketed as `[2001:db8::1]:443`. An unbracketed IPv6 address has colons of
    its own and must not be truncated at the first one.
    """
    value = value.strip()
    if value.startswith("["):
        return value[1 : value.index("]")] if "]" in value else ""
    return value.split(":")[0] if value.count(":") == 1 else value


limiter = Limiter(key_func=client_ip)
