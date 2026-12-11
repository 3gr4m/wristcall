"""Validates tokens issued by the central account (OIDC, decision 17) against the issuer's JWKS.

The server never calls the issuer's APIs with the token: it checks the signature with the published keys,
the issuer, the audience and the time claims. Keys are cached; an unknown key id triggers at most one
refetch per `refetch_min_s` so a stream of forged tokens cannot turn the server into a request amplifier.
"""

import asyncio
import json
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import httpx
import jwt

from . import __version__
from .jose_mldsa import ALGORITHMS as MLDSA_ALGORITHMS
from .jose_mldsa import KEY_TYPE as AKP
from .jose_mldsa import PublicJWK

# Asymmetric only: never `none` or HS*. ML-DSA (RFC 9964) when cryptography has it (see jose_mldsa).
ALGORITHMS = frozenset({"RS256", "RS384", "RS512", "ES256", "ES384", "EdDSA", *MLDSA_ALGORITHMS})
MAX_TOKEN_LENGTH = 8192
# The discovery document and the JWKS: at most this many bytes each, and at most MAX_KEYS keys.
MAX_RESPONSE_BYTES = 64 * 1024
MAX_KEYS = 16
# Callers name themselves (the server, the Cloud) so the issuer's logs tell them apart.
DEFAULT_USER_AGENT = f"wristcall-common/{__version__}"
REQUIRED_CLAIMS = ["exp", "iat", "iss", "sub", "aud"]


class OidcError(Exception):
    """The token is not acceptable (bad format, signature, issuer, audience or time). Never carries the token."""


class OidcUnavailable(Exception):
    """The issuer's discovery document or keys could not be fetched and nothing usable is cached."""


@dataclass(frozen=True)
class Identity:
    issuer: str
    subject: str
    client_id: str | None
    expires_at: float
    issued_at: float = 0.0
    # Device claims (spec 5.2): Cloud-signed tokens carry them, the self-hosted server ignores them.
    did: str | None = None
    plt: str | None = None
    jti: str | None = None


def _short_str(value: object) -> str | None:
    """A claim worth keeping: a string of 1 to 255 characters, anything else is ignored."""
    return value if isinstance(value, str) and 0 < len(value) <= 255 else None


def normalize_issuer(issuer: str) -> str:
    return issuer.rstrip("/")


class OidcVerifier:
    def __init__(
        self,
        issuer: str,
        audiences: Sequence[str],
        http: httpx.AsyncClient,
        *,
        now: Callable[[], float] = time.time,
        jwks_ttl_s: float = 3600,
        refetch_min_s: float = 60,
        leeway_s: float = 60,
        clients: Sequence[str] | None = None,
        typ: str | None = None,
        user_agent: str = DEFAULT_USER_AGENT,
        algorithms: frozenset[str] | None = None,
    ) -> None:
        if not audiences:
            raise ValueError("at least one audience is required")
        # Accepted signing algorithms: a subset of ALGORITHMS (a token of another algorithm is refused unread).
        self._algorithms = ALGORITHMS if algorithms is None else frozenset(algorithms) & ALGORITHMS
        self.issuer = normalize_issuer(issuer)
        self._audiences = list(audiences)
        # With clients set, the token must also have been issued to one of them (client_id or azp claim).
        self._clients = set(clients) if clients is not None else None
        # When set, the JWT header's `typ` must be exactly this (a per-server token, not any token of the issuer).
        self._typ = typ
        self._headers = {"User-Agent": user_agent, "Accept": "application/json"}
        self._http = http
        self._now = now
        self._ttl = jwks_ttl_s
        self._refetch_min = refetch_min_s
        self._leeway = leeway_s
        self._keys: dict[str, jwt.PyJWK | PublicJWK] = {}
        self._fetched_at: float | None = None
        self._attempted_at: float | None = None
        self._lock = asyncio.Lock()

    async def verify(self, token: str) -> Identity:
        return (await self.verify_claims(token))[0]

    async def verify_claims(self, token: str) -> tuple[Identity, dict[str, Any]]:
        """The identity and every claim of a valid token (for callers that check claims of their own)."""
        if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LENGTH or token.count(".") != 2:
            raise OidcError("malformed token")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise OidcError("malformed token") from None
        if self._typ is not None and header.get("typ") != self._typ:
            raise OidcError("unexpected token type")
        alg, kid = header.get("alg"), header.get("kid")
        if alg not in self._algorithms:
            raise OidcError("unsupported signing algorithm")
        if not isinstance(kid, str) or not kid:
            raise OidcError("token has no key id")
        key = await self._key(kid)
        if key is None:
            raise OidcError("unknown signing key")
        # The key must be meant for this algorithm: an RSA key cannot be reused with a different family.
        if key.algorithm_name != alg:
            raise OidcError("signing algorithm does not match the key")
        try:
            claims = jwt.decode(
                token,
                key.key,
                algorithms=[alg],
                audience=self._audiences,
                issuer=self.issuer,
                leeway=self._leeway,
                options={"require": REQUIRED_CLAIMS},
            )
        except jwt.ExpiredSignatureError:
            raise OidcError("token expired") from None
        except jwt.ImmatureSignatureError:
            raise OidcError("token not valid yet; check the server clock") from None
        except jwt.InvalidAudienceError:
            raise OidcError("token is not meant for this server") from None
        except jwt.InvalidIssuerError:
            raise OidcError("token comes from another issuer") from None
        except jwt.PyJWTError:
            raise OidcError("invalid token") from None
        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject or len(subject) > 255:
            raise OidcError("invalid subject")
        # ID tokens are signed by the same keys; only access tokens are credentials for this server.
        if "nonce" in claims or "at_hash" in claims:
            raise OidcError("ID tokens are not accepted; send an access token")
        client_id = claims.get("client_id", claims.get("azp"))
        if self._clients is not None and client_id not in self._clients:
            raise OidcError("token was issued to another client")
        return Identity(
            issuer=self.issuer,
            subject=subject,
            client_id=client_id if isinstance(client_id, str) else None,
            expires_at=float(claims["exp"]),
            issued_at=float(claims["iat"]),
            did=_short_str(claims.get("did")),
            plt=_short_str(claims.get("plt")),
            jti=_short_str(claims.get("jti")),
        ), claims

    @property
    def cached_key_ids(self) -> list[str]:
        """The key ids fetched last (for an operator checking a key rotation)."""
        return sorted(self._keys)

    def _fresh(self) -> bool:
        return self._fetched_at is not None and self._now() - self._fetched_at < self._ttl

    async def _key(self, kid: str) -> jwt.PyJWK | PublicJWK | None:
        if self._fresh() and kid in self._keys:
            return self._keys[kid]
        async with self._lock:
            # Another request may have refreshed the keys while this one waited.
            if self._fresh() and kid in self._keys:
                return self._keys[kid]
            # One attempt per refetch_min_s, successful or not: neither forged key ids nor an issuer outage
            # turn into a stream of requests (or a queue of 10 s timeouts) against the issuer.
            if self._attempted_at is None or self._now() - self._attempted_at >= self._refetch_min:
                self._attempted_at = self._now()
                try:
                    await self._refresh()
                except OidcUnavailable:
                    # Stale keys beat no keys: the issuer being down must not lock every device out.
                    if kid in self._keys:
                        return self._keys[kid]
                    raise
            elif not self._keys:
                raise OidcUnavailable("issuer unavailable; retrying later")
        return self._keys.get(kid)

    async def _refresh(self) -> None:
        discovery = await self._get_json(f"{self.issuer}/.well-known/openid-configuration")
        if normalize_issuer(str(discovery.get("issuer", ""))) != self.issuer:
            raise OidcUnavailable("discovery document names another issuer")
        jwks_uri = discovery.get("jwks_uri")
        if not isinstance(jwks_uri, str) or not _same_origin(jwks_uri, self.issuer):
            # The keys come from the issuer itself: a discovery document cannot send the server elsewhere.
            raise OidcUnavailable("discovery document has no usable jwks_uri")
        jwks = await self._get_json(jwks_uri)
        entries = jwks.get("keys", []) if isinstance(jwks.get("keys"), list) else []
        if len(entries) > MAX_KEYS:
            raise OidcUnavailable("issuer published too many keys")
        keys: dict[str, jwt.PyJWK | PublicJWK] = {}
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("use", "sig") != "sig" or not entry.get("kid"):
                continue
            # A JWKS may hold keys of several algorithms (one per kid); a key this server cannot use is skipped.
            try:
                keys[str(entry["kid"])] = PublicJWK.from_dict(entry) if entry.get("kty") == AKP else jwt.PyJWK(entry)
            except (jwt.PyJWTError, ValueError):
                continue
        if not keys:
            raise OidcUnavailable("issuer published no usable signing keys")
        self._keys = keys
        self._fetched_at = self._now()

    async def _get_json(self, url: str) -> dict[str, Any]:
        """GET of a small JSON document: no redirect, at most MAX_RESPONSE_BYTES, 10 s in all."""
        try:
            async with asyncio.timeout(10.0):
                async with self._http.stream(
                    "GET", url, headers=self._headers, timeout=10.0, follow_redirects=False
                ) as r:
                    if r.status_code != 200:
                        raise OidcUnavailable(f"issuer responded {r.status_code}")
                    raw = bytearray()
                    async for chunk in r.aiter_bytes():
                        raw.extend(chunk)
                        if len(raw) > MAX_RESPONSE_BYTES:
                            raise OidcUnavailable("issuer response too large")
        except (httpx.HTTPError, TimeoutError) as e:
            raise OidcUnavailable(f"issuer unreachable: {type(e).__name__}") from None
        try:
            body = json.loads(bytes(raw))
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise OidcUnavailable("issuer sent invalid JSON") from None
        if not isinstance(body, dict):
            raise OidcUnavailable("issuer sent invalid JSON")
        return body


def _same_origin(url: str, issuer: str) -> bool:
    try:
        a, b = httpx.URL(url), httpx.URL(issuer)
    except (httpx.InvalidURL, TypeError):
        return False
    default = {"https": 443, "http": 80}
    return (a.scheme, a.host, a.port or default.get(a.scheme)) == (b.scheme, b.host, b.port or default.get(b.scheme))
