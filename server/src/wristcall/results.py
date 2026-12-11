"""One-way results in memory: how a call ended, read by its client with the call's `result_token`.

Nothing is written to disk. A result stays until `ttl_s` after it is final (15 minutes by default), and at most
`max_results` are kept (the oldest goes first). A server restart loses them, which is accepted: whoever wants
another try calls again. The token is kept only as its SHA-256 and compared in constant time; a wrong token and an
unknown call get the same answer.
"""

import hashlib
import hmac
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from wristcall_common.protocol import FINAL_STATUSES


def _digest(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).digest()


@dataclass(frozen=True)
class CallResult:
    id: str
    call_type: str
    status: str
    created_at: float
    error: str | None = None
    text: str | None = None
    attempts: int = 0
    last_http_status: int | None = None
    ended_at: float | None = None
    finished_at: float | None = None

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "call_type": self.call_type,
            "status": self.status,
            "error": self.error,
            "text": self.text,
            "attempts": self.attempts,
            "last_http_status": self.last_http_status,
            "ended_at": self.ended_at,
            "finished_at": self.finished_at,
        }


@dataclass
class _Slot:
    result: CallResult
    token: bytes
    expires_at: float | None = None


class ResultStore:
    def __init__(
        self, *, ttl_s: float = 900, max_results: int = 1000, now: Callable[[], float] = time.time
    ) -> None:
        self._ttl = ttl_s
        self._max = max_results
        self._now = now
        self._slots: OrderedDict[str, _Slot] = OrderedDict()

    def open(self, result: CallResult, token: str) -> None:
        self._expire()
        self._slots[result.id] = _Slot(result, _digest(token))
        while len(self._slots) > self._max:
            self._slots.popitem(last=False)

    def update(self, call_id: str, **fields: Any) -> CallResult | None:
        slot = self._slots.get(call_id)
        if slot is None:
            return None
        slot.result = replace(slot.result, **fields)
        if slot.result.status in FINAL_STATUSES and slot.expires_at is None:
            slot.expires_at = self._now() + self._ttl
        return slot.result

    def get(self, call_id: str, token: str) -> CallResult | None:
        """The result when the token is this call's; None otherwise (unknown, expired or wrong token)."""
        self._expire()
        slot = self._slots.get(call_id)
        if slot is None or not hmac.compare_digest(slot.token, _digest(token)):
            return None
        return slot.result

    def __len__(self) -> int:
        return len(self._slots)

    def _expire(self) -> None:
        now = self._now()
        for call_id in [k for k, s in self._slots.items() if s.expires_at is not None and s.expires_at <= now]:
            del self._slots[call_id]


@dataclass
class CallLog:
    """What one call collects while it happens: its result (one-way) and its utterances (for the callback)."""

    result: CallResult
    store: ResultStore | None = None
    entries: list[dict[str, Any]] = field(default_factory=list)
    now: Callable[[], float] = time.time

    @property
    def id(self) -> str:
        return self.result.id

    async def add(self, role: str, text: str | None, error: str | None = None) -> None:
        self.entries.append({"role": role, "text": text, "error": error, "at": self.now()})

    async def save(self, *, finished: bool = False, **fields: Any) -> CallResult:
        if finished:
            fields["finished_at"] = self.now()
        self.result = replace(self.result, **fields)
        if self.store is not None:
            self.store.update(self.result.id, **fields)
        return self.result
