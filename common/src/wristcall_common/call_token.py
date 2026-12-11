"""Call tokens: the Cloud's single-use authorization for one call on one server.

The Cloud signs it (`typ: wc-call+jwt`) for an account that may call a registered server; the server checks it
against the Cloud's published keys (JWKS), with no secret and no call to the Cloud API. Both sides use this module,
so what one signs is exactly what the other accepts.

| Claim | Value | Server check |
|---|---|---|
| `iss` | the Cloud's issuer URL | equals `cloud.issuer` |
| `aud` | the server URL, canonical (`audience.normalize_audience`), a single string | one of `server.public_urls` |
| `srv` | `srv_` + 16 base32 | equals `cloud.server_id` |
| `sub` | the account (a pseudonym) | the caller is `cloud:<sub>` |
| `call` | `c_` + 26 base32 | becomes the call id; single use |
| `agent` | the account's agent id, or `shared:<slug>` | `shared:<slug>` must match `session.start` |
| `max_s` | most seconds this call may last | the call is cut at `min(max_s, the type's limit)` |
| `iat`, `exp` | `exp - iat` at most 180 s (the Cloud uses 120) | a window to OPEN a call; 60 s clock leeway |

Only ES256 and ML-DSA (44, 65, 87) are accepted; the header's `alg` must match the key's (OidcVerifier), and the
key id is required. The Cloud should sign with ES256 or ML-DSA-44: larger signatures overflow proxies' header
buffers once the token travels in `Sec-WebSocket-Protocol`.
"""

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

from .audience import normalize_audience
from .ids import CALL_ID, SERVER_ID
from .oidc import OidcError, OidcVerifier

TYP = "wc-call+jwt"
ALGORITHMS = frozenset({"ES256", "ML-DSA-44", "ML-DSA-65", "ML-DSA-87"})
MAX_LIFETIME_S = 180
LIFETIME_S = 120
_AGENT = re.compile(r"^(shared:[a-z0-9][a-z0-9-]{0,31}|[A-Za-z0-9_-]{1,64})$")


@dataclass(frozen=True)
class CallGrant:
    """What a valid call token allows: one call, by one account, for at most `max_s` seconds."""

    subject: str
    call_id: str
    agent: str
    max_s: int
    expires_at: float

    @property
    def shared_slug(self) -> str | None:
        return self.agent.removeprefix("shared:") if self.agent.startswith("shared:") else None


def call_claims(
    *, issuer: str, audience: str, server_id: str, subject: str, call_id: str, agent: str, max_s: int,
    now: float | None = None, lifetime_s: int = LIFETIME_S,
) -> dict[str, Any]:
    """The claims of a call token (the Cloud signs them with `typ: wc-call+jwt` and a `kid`)."""
    issued = int(time.time() if now is None else now)
    claims = {
        "iss": issuer, "aud": normalize_audience(audience), "srv": server_id, "sub": subject, "call": call_id,
        "agent": agent, "max_s": max_s, "iat": issued, "exp": issued + lifetime_s,
    }
    check_claims(claims, server_id=server_id, audiences=[claims["aud"]])
    return claims


def check_claims(claims: dict[str, Any], *, server_id: str, audiences: list[str]) -> CallGrant:
    """The call-specific rules (signature, issuer, time and key already checked). Raises OidcError."""
    aud = claims.get("aud")
    if not isinstance(aud, str) or aud not in audiences:
        raise OidcError("token is for another server URL")
    if claims.get("srv") != server_id or not SERVER_ID.fullmatch(str(server_id)):
        raise OidcError("token is for another server")
    call_id, agent, max_s = claims.get("call"), claims.get("agent"), claims.get("max_s")
    if not isinstance(call_id, str) or not CALL_ID.fullmatch(call_id):
        raise OidcError("token has no valid call id")
    if not isinstance(agent, str) or not _AGENT.fullmatch(agent):
        raise OidcError("token has no valid agent")
    if isinstance(max_s, bool) or not isinstance(max_s, int) or not 1 <= max_s <= 86_400:
        raise OidcError("token has no valid max_s")
    iat, exp = claims.get("iat"), claims.get("exp")
    if not isinstance(iat, (int, float)) or not isinstance(exp, (int, float)) or not 0 < exp - iat <= MAX_LIFETIME_S:
        raise OidcError("token lifetime is too long")
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject or len(subject) > 255:
        raise OidcError("invalid subject")
    return CallGrant(subject=subject, call_id=call_id, agent=agent, max_s=max_s, expires_at=float(exp))


class CallTokenVerifier:
    """Checks call tokens for one server. `audiences`: the server's public URLs (canonical form)."""

    def __init__(
        self, issuer: str, server_id: str, audiences: list[str], http: httpx.AsyncClient, *,
        now: Callable[[], float] = time.time, user_agent: str | None = None,
    ) -> None:
        if not SERVER_ID.fullmatch(server_id):
            raise ValueError("server_id must be srv_ followed by 16 base32 characters")
        if not audiences:
            raise ValueError("a call token needs the server's public URLs")
        self.server_id = server_id
        self._audiences = [normalize_audience(a) for a in audiences]
        extra = {"user_agent": user_agent} if user_agent else {}
        self._oidc = OidcVerifier(
            issuer, self._audiences, http, now=now, typ=TYP, algorithms=ALGORITHMS, **extra,
        )

    @property
    def cached_key_ids(self) -> list[str]:
        return self._oidc.cached_key_ids

    async def fetch_key_ids(self) -> list[str]:
        """Fetches the issuer's keys now (`wristcall check`). Raises OidcUnavailable."""
        await self._oidc._refresh()
        return self.cached_key_ids

    async def verify(self, token: str) -> CallGrant:
        """Raises OidcError (not acceptable) or OidcUnavailable (keys cannot be fetched; nothing cached)."""
        _, claims = await self._oidc.verify_claims(token)
        return check_claims(claims, server_id=self.server_id, audiences=self._audiences)
