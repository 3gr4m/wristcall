"""Public URLs only, plus the operator's private allowlist: the rule for callers' own endpoints, and an HTTP client
that enforces it.

A URL is public when it uses https, its host is not a local or internal name, and every address the host resolves
to is a global unicast address (an IPv4 address embedded in IPv6 counts too). `check_public_url` checks syntax and
name when a URL is saved; `public_http_client` checks every address again each time it opens a connection and
connects to the address it checked, so a name that resolves somewhere else later (DNS rebinding) gets nowhere. TLS
still validates the certificate against the name. Errors never carry the URL, host or address.

An `Allowlist` (the entries of `network.allow_private` that a caller may use) lets some private addresses through:
an address in an entry (and on its port, when the entry has one) passes, and only then is plain http accepted (every
address the host resolves to must be in the allowlist). The check happens where the connection is opened
(`connect_tcp`), with the caller's allowlist bound to that call's client.
"""

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpcore
import httpx

Resolver = Callable[[str, int], Awaitable[list[str]]]

NOT_HTTPS = "the URL must use https"
LOCAL_NAME = "the host is a local or internal name"
PRIVATE_ADDRESS = "the host is a private or internal address"
NO_ADDRESS = "the host does not resolve"
RESOLVES_PRIVATE = "the host resolves to a private or internal address"

LOCAL_NAMES = frozenset({"localhost"})
LOCAL_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")
NAT64 = ipaddress.ip_network("64:ff9b::/96")
# Deprecated IPv4-compatible IPv6 (RFC 4291 2.5.5.1); nothing public uses it, so the whole block is refused.
IPV4_COMPATIBLE = ipaddress.ip_network("::/96")


Network = ipaddress.IPv4Network | ipaddress.IPv6Network


@dataclass(frozen=True)
class AllowRule:
    network: Network
    port: int | None = None

    def matches(self, address: str, port: int) -> bool:
        try:
            ip = ipaddress.ip_address(address.split("%", 1)[0])
        except ValueError:
            return False
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        return ip in self.network and (self.port is None or self.port == port)


@dataclass(frozen=True)
class Allowlist:
    rules: tuple[AllowRule, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.rules)

    def allows(self, address: str, port: int) -> bool:
        return any(rule.matches(address, port) for rule in self.rules)


NONE = Allowlist()


class NotPublic(Exception):
    """A URL or host that is not public; the message is one of the fixed phrases above."""


class UrlNotPublic(httpx.ConnectError):
    """Raised by the public client when it refuses a connection: an httpx.HTTPError like any failed connection."""


async def system_resolver(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


def is_public_ip(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if ip.version == 6:
        if ip in IPV4_COMPATIBLE:
            return False
        embedded = [ip.ipv4_mapped, ip.sixtofour, *(ip.teredo or ())]
        if ip in NAT64:
            embedded.append(ipaddress.IPv4Address(int(ip) & 0xFFFF_FFFF))
        if any(e is not None and not is_public_ip(str(e)) for e in embedded):
            return False
    return ip.is_global and not ip.is_multicast


def _ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return False
    return True


def check_public_url(url: str, allow: Allowlist = NONE) -> tuple[str, int]:
    """Syntax and name only (no DNS): returns (host in lower case without a trailing dot, port). With an allowlist,
    an IP literal in it passes and http is left for the address check (`check_url`) to decide."""
    host, port, _ = _parse(url, allow)
    return host, port


def _parse(url: str, allow: Allowlist) -> tuple[str, int, str]:
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise NotPublic(PRIVATE_ADDRESS) from None
    if parts.scheme not in ("https", "http") or (parts.scheme == "http" and not allow):
        raise NotPublic(NOT_HTTPS)
    host = (host or "").rstrip(".")
    if not host:
        raise NotPublic(PRIVATE_ADDRESS)
    port = (443 if parts.scheme == "https" else 80) if port is None else port
    if _ip_literal(host):
        if not is_public_ip(host) and not allow.allows(host, port):
            raise NotPublic(PRIVATE_ADDRESS)
    elif "." not in host or host in LOCAL_NAMES or host.endswith(LOCAL_SUFFIXES):
        raise NotPublic(LOCAL_NAME)
    return host, port, parts.scheme


async def check_url(url: str, resolver: Resolver, allow: Allowlist = NONE, *, timeout_s: float = 5.0) -> None:
    """The whole rule for one URL, DNS included. http only when every address is in the allowlist. Raises NotPublic."""
    host, port, scheme = _parse(url, allow)
    addresses = await resolve_public(host, port, resolver, timeout_s=timeout_s, allow=allow)
    if scheme == "http" and not all(allow.allows(a, port) for a in addresses):
        raise NotPublic(NOT_HTTPS)


def _all_allowed(addresses: list[str], port: int, allow: Allowlist) -> bool:
    try:
        return all(is_public_ip(a) or allow.allows(a, port) for a in addresses)
    except ValueError:
        return False


async def resolve_public(
    host: str, port: int, resolver: Resolver, *, timeout_s: float = 5.0, allow: Allowlist = NONE,
) -> list[str]:
    """The host's addresses, each public or in the allowlist; an IP literal comes back as is. Raises NotPublic."""
    host = host.removeprefix("[").removesuffix("]")
    if _ip_literal(host):
        if not _all_allowed([host], port, allow):
            raise NotPublic(PRIVATE_ADDRESS)
        return [host]
    try:
        async with asyncio.timeout(timeout_s):
            addresses = list(await resolver(host, port))
    except (OSError, TimeoutError, ValueError):
        raise NotPublic(NO_ADDRESS) from None
    if not addresses:
        raise NotPublic(NO_ADDRESS)
    if not _all_allowed(addresses, port, allow):
        raise NotPublic(RESOLVES_PRIVATE)
    return addresses


class PublicOnlyBackend(httpcore.AsyncNetworkBackend):
    """Resolves the host itself, checks every address, and connects to a checked one (each in order).

    `plain_http`: the backend of plain http connections, where every address must also be in the allowlist (checked
    again here, at connection time, so a name that resolves elsewhere after the URL was checked goes nowhere)."""

    def __init__(
        self,
        resolver: Resolver,
        inner: httpcore.AsyncNetworkBackend | None = None,
        allow: Allowlist = NONE,
        *,
        plain_http: bool = False,
    ) -> None:
        self._resolver = resolver
        self._inner = inner or httpcore.AnyIOBackend()
        self._allow = allow
        self._plain_http = plain_http

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        try:
            addresses = await resolve_public(host, port, self._resolver, allow=self._allow)
        except NotPublic as e:
            raise UrlNotPublic(str(e)) from None
        if self._plain_http and not all(self._allow.allows(a, port) for a in addresses):
            raise UrlNotPublic(NOT_HTTPS)
        last: Exception | None = None
        for address in addresses:
            try:
                return await self._inner.connect_tcp(
                    address, port, timeout=timeout, local_address=local_address, socket_options=socket_options
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout, OSError) as e:
                last = e
        assert last is not None  # resolve_public never returns an empty list
        raise last

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        raise UrlNotPublic(LOCAL_NAME)

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class _CheckedTransport(httpx.AsyncHTTPTransport):
    # Swaps httpx's private pool for one on the checking backend, with httpx's default limits.
    # test_netguard's client tests catch an httpx update that renames or stops using `_pool`.
    def __init__(self, resolver: Resolver, allow: Allowlist, *, plain_http: bool) -> None:
        super().__init__()
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=httpx.create_ssl_context(trust_env=False),
            network_backend=PublicOnlyBackend(resolver, allow=allow, plain_http=plain_http),
            max_connections=100,
            max_keepalive_connections=20,
            keepalive_expiry=5.0,
            http1=True,
            http2=False,
            retries=0,
        )


class _PublicOnlyTransport(httpx.AsyncBaseTransport):
    """https on one pool; plain http (allowlist only) on its own pool, whose backend checks the scheme's rule again
    at every connection."""

    def __init__(self, resolver: Resolver, allow: Allowlist = NONE) -> None:
        self._resolver = resolver
        self._allow = allow
        self._https = _CheckedTransport(resolver, allow, plain_http=False)
        self._http = _CheckedTransport(resolver, allow, plain_http=True)

    @property
    def _pool(self) -> httpcore.AsyncConnectionPool:
        return self._https._pool

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.scheme == "https":
            return await self._https.handle_async_request(request)
        # Plain http only to the allowlist: every address of the host must be in it. Without an allowlist this fails
        # before any name is resolved; the http pool's backend checks the addresses again when it connects.
        try:
            await check_url(f"http://{request.url.netloc.decode('ascii')}/", self._resolver, self._allow)
        except NotPublic as e:
            raise UrlNotPublic(str(e)) from None
        return await self._http.handle_async_request(request)

    async def aclose(self) -> None:
        await self._https.aclose()
        await self._http.aclose()


def public_http_client(resolver: Resolver, *, timeout: httpx.Timeout, allow: Allowlist = NONE) -> httpx.AsyncClient:
    """The client for users' own endpoints. An explicit transport keeps proxies from the environment out (httpx mounts
    them only without one), trust_env=False keeps .netrc out, and redirects are not followed."""
    return httpx.AsyncClient(
        transport=_PublicOnlyTransport(resolver, allow), timeout=timeout, trust_env=False, follow_redirects=False
    )
