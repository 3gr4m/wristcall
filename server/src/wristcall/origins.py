"""Which browser pages may open a call (the WebSocket has no CORS: the server checks `Origin` itself)."""

from urllib.parse import urlsplit

from wristcall_common.audience import is_loopback


def origin_allowed(origin: str | None, host: str | None, allowed: frozenset[str]) -> bool:
    """No `Origin` (a native app) passes; a listed origin (`public_urls`, `cors_origins`) passes; so does a page on
    this server's own loopback address (http://localhost:8080 with nothing configured). Everything else, `null`
    included, is refused."""
    if origin is None:
        return True
    origin = origin.strip().lower()
    if origin in allowed:
        return True
    try:
        parts = urlsplit(origin)
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not parts.netloc or not host or parts.path:
        return False
    try:
        return parts.netloc == host.strip().lower() and is_loopback(origin)
    except ValueError:
        return False
