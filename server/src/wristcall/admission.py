"""Admission: counts the calls open at once per kind against `limits.max_concurrent_calls`.

Synchronous on purpose: every call runs on one event loop and there is no `await` between checking a count and
adding to it, so no lock is needed."""

from collections.abc import Callable
from typing import Literal

from wristcall_common.agent_spec import ONE_WAY

from .config import ConcurrentCallsConfig, PerCallerConfig

CallKind = Literal["conversation", "one_way"]

# What a refused or cut call tells the user (the WebSocket `error` message).
BUSY = "This server is busy; try again in a minute."


def call_kind(call_type: str) -> CallKind:
    return "one_way" if call_type in ONE_WAY else "conversation"


class Slot:
    """One admitted call. `release()` gives the place back once, however many times it is called."""

    def __init__(self, kind: CallKind, free: Callable[[CallKind], None]) -> None:
        self.kind = kind
        self._free = free
        self._released = False

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        self._free(self.kind)


class CallSlots:
    def __init__(self, limits: ConcurrentCallsConfig) -> None:
        self._limits: dict[CallKind, int | None] = {"conversation": limits.conversation, "one_way": limits.one_way}
        self._reserved = limits.reserved_for_fixed
        self._active: dict[CallKind, int] = {"conversation": 0, "one_way": 0}

    def try_acquire(self, kind: CallKind, *, fixed: bool = True) -> Slot | None:
        """A slot for one more call of this kind, or None when the kind is at its limit (for callers other than
        fixed tokens, the limit less the slots reserved for fixed tokens)."""
        limit = self._limits[kind]
        if limit is not None and not fixed:
            limit = max(0, limit - self._reserved)
        if limit is not None and self._active[kind] >= limit:
            return None
        self._active[kind] += 1
        return Slot(kind, self._free)

    def active(self) -> dict[CallKind, int]:
        return dict(self._active)

    def _free(self, kind: CallKind) -> None:
        self._active[kind] = max(0, self._active[kind] - 1)


class CallerLimits:
    """Per caller identity: calls open at once and calls opened in the last hour. There is no time quota: the Cloud
    caps the length of its calls with `max_s` in the call token.

    A call counts from its authenticated handshake, before its first frame: a caller cannot hold sockets open for
    free while it waits to send `session.start`.
    """

    def __init__(self, cfg: "PerCallerConfig", now: Callable[[], float]) -> None:
        self._cfg = cfg
        self._now = now
        self._open: dict[str, int] = {}
        self._opened: dict[str, list[float]] = {}

    def try_open(self, identity: str) -> tuple[str | None, Callable[[], None]]:
        """(None, release) when the caller may open one more call; (error code, no-op) otherwise."""
        now = self._now()
        recent = [t for t in self._opened.get(identity, []) if t > now - 3600]
        self._opened[identity] = recent
        if self._open.get(identity, 0) >= self._cfg.concurrent_calls:
            return "busy", lambda: None
        if len(recent) >= self._cfg.calls_per_hour:
            return "rate_limited", lambda: None
        recent.append(now)
        self._open[identity] = self._open.get(identity, 0) + 1
        released = False

        def release() -> None:
            nonlocal released
            if not released:
                released = True
                self._open[identity] = max(0, self._open.get(identity, 0) - 1)
                if not self._open[identity]:
                    del self._open[identity]

        if len(self._opened) > 10_000:  # forget idle identities
            self._opened = {k: v for k, v in self._opened.items() if v and v[-1] > now - 3600}
        return None, release
