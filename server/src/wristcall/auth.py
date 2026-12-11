"""Who is calling. A caller is identified by its credential only; nothing about it is ever written.

Credentials are sent as `Authorization: Bearer <token>` (REST) or in the `wristcall.bearer.<token>` WebSocket
subprotocol (a browser cannot set headers on a WebSocket). The server never uses cookies, so there is no request a
third-party page can make with the caller's credential.
"""

import hashlib
import hmac
import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Literal

from wristcall_common.call_token import CallGrant, CallTokenVerifier
from wristcall_common.ids import TOKEN_PREFIX, new_server_token
from wristcall_common.oidc import OidcError, OidcUnavailable
from wristcall_common.protocol import BEARER_SUBPROTOCOL

from .config import AppConfig
from .store import PairedTokens

log = logging.getLogger("wristcall.auth")

CallerKind = Literal["fixed", "paired", "cloud"]
MAX_CREDENTIAL = 8192
# A used call id is remembered until its token's expiry plus the clock leeway.
_USED_GRACE_S = 60.0


@dataclass(frozen=True)
class Caller:
    """`identity` (`fixed:<name>`, `paired:<token id>`, `cloud:<sub>`) goes in limits and logs, never to disk."""

    kind: CallerKind
    identity: str
    admin: bool = False
    # Cloud callers only: what the call token allows.
    grant: CallGrant | None = None


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()


def new_token() -> tuple[str, str]:
    """A new server token and its SHA-256 (hex)."""
    token = new_server_token()
    return token, hash_token(token)


def bearer(authorization: str | None) -> str | None:
    if not authorization or not authorization[:7].lower() == "bearer ":
        return None
    token = authorization[7:].strip()
    return token if 0 < len(token) <= MAX_CREDENTIAL else None


def websocket_credential(authorization: str | None, subprotocols: Iterable[str]) -> str | None:
    """The call's credential: the `Authorization` header when present, else the first `wristcall.bearer.<token>`
    subprotocol offered."""
    if authorization is not None:
        return bearer(authorization)
    for offered in subprotocols:
        if offered.startswith(BEARER_SUBPROTOCOL):
            token = offered[len(BEARER_SUBPROTOCOL):]
            return token if 0 < len(token) <= MAX_CREDENTIAL else None
    return None


class Authenticator:
    def __init__(
        self, config: AppConfig, paired: PairedTokens, cloud: CallTokenVerifier | None = None, *,
        now: Callable[[], float] = time.time,
    ) -> None:
        self._fixed = [(t.sha256, Caller("fixed", f"fixed:{t.name}", admin=t.admin)) for t in config.access.tokens]
        self._paired = paired
        self._cloud = cloud
        self._now = now
        # Call ids of Cloud tokens already used to open a call (memory only: a restart forgets them, accepted).
        self._used: dict[str, float] = {}

    async def authenticate(self, token: str | None, *, consume: bool = False) -> Caller | None:
        """The caller of a credential, or None when it is not acceptable. `consume`: a Cloud call token is spent
        (the call socket); REST reads accept it without spending it."""
        if token is None:
            return None
        if not token.startswith(TOKEN_PREFIX):
            return await self._cloud_caller(token, consume) if self._cloud is not None else None
        if token.startswith(TOKEN_PREFIX):
            digest = hash_token(token)
            for known, caller in self._fixed:
                if hmac.compare_digest(known, digest):
                    return caller
            paired = self._paired.by_hash(digest)
            if paired is not None:
                return Caller("paired", f"paired:{paired.id}")
        return None

    async def _cloud_caller(self, token: str, consume: bool) -> Caller | None:
        assert self._cloud is not None
        try:
            grant = await self._cloud.verify(token)
        except OidcError:
            return None
        except OidcUnavailable:
            # Unverifiable is refused like invalid: nothing is read from a caller the server cannot check.
            log.warning("Cloud keys unavailable; call token not accepted")
            return None
        now = self._now()
        self._used = {c: until for c, until in self._used.items() if until > now}
        if grant.call_id in self._used:
            return None
        if consume:
            self._used[grant.call_id] = grant.expires_at + _USED_GRACE_S
        return Caller("cloud", f"cloud:{grant.subject}", grant=grant)
