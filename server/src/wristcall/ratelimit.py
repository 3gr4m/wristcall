"""In-memory rate limit per key (a client address), sliding window.

An address key counts for its whole network block: an IPv6 address for its /64 (one subscriber usually holds a whole
/64, so each of its addresses must not be a fresh key), an IPv4 address (or one mapped into IPv6) for itself. Keys
that are not addresses (`"all"`) count as they are. Idle keys are dropped once per window, not on every call.
"""

import ipaddress
import time
from collections import deque
from collections.abc import Callable


def bucket(key: str) -> str:
    """The key an address counts under: its /64 for IPv6, the address itself for IPv4; anything else unchanged."""
    try:
        ip = ipaddress.ip_address(key.split("%", 1)[0])
    except ValueError:
        return key
    if ip.version == 6:
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        return str(ipaddress.IPv6Network((ip, 64), strict=False))
    return str(ip)


class RateLimiter:
    def __init__(self, limit: int, window_s: float, now: Callable[[], float] = time.monotonic) -> None:
        self._limit = limit
        self._window = window_s
        self._now = now
        self._hits: dict[str, deque[float]] = {}
        self._next_prune = now() + window_s

    def peek(self, key: str = "all") -> bool:
        """Whether `allow(key)` would pass now, without counting a hit."""
        t = self._now()
        q = self._hits.get(bucket(key))
        if not q:
            return True
        return sum(1 for hit in q if hit > t - self._window) < self._limit

    def allow(self, key: str) -> bool:
        t = self._now()
        if t >= self._next_prune:
            self._prune(t)
        q = self._hits.setdefault(bucket(key), deque())
        while q and q[0] <= t - self._window:
            q.popleft()
        if len(q) >= self._limit:
            return False
        q.append(t)
        return True

    def _prune(self, t: float) -> None:
        # Once per window: every hit older than a window is spent, so a key whose last hit is that old is idle.
        self._hits = {k: q for k, q in self._hits.items() if q and q[-1] > t - self._window}
        self._next_prune = t + self._window

    def __len__(self) -> int:
        return len(self._hits)
