"""The client's address, for rate limits. A proxy's header is believed only from `server.trusted_proxies`."""

import ipaddress
from collections.abc import Mapping

from .config import ServerConfig


class MissingClientIp(Exception):
    """A trusted proxy sent the request without the configured header."""


class ClientIp:
    def __init__(self, server: ServerConfig) -> None:
        self._header = server.client_ip_header.lower() if server.client_ip_header else None
        self._trusted = [ipaddress.ip_network(n) for n in server.trusted_proxies]

    def _is_trusted(self, address: str) -> bool:
        try:
            ip = ipaddress.ip_address(address.split("%", 1)[0])
        except ValueError:
            return False
        return any(ip in net for net in self._trusted)

    def of(self, peer: str | None, headers: Mapping[str, str]) -> str:
        """The connection's address, or, when it is a trusted proxy, the last address in the header that is not one
        (a client may put anything before it). Raises MissingClientIp when a trusted proxy left the header out."""
        peer = peer or "unknown"
        if self._header is None or not self._is_trusted(peer):
            return peer
        value = headers.get(self._header)
        if not value:
            raise MissingClientIp()
        hops = [h.strip() for h in value.split(",") if h.strip()]
        for hop in reversed(hops):
            if not self._is_trusted(hop):
                return hop
        return hops[0] if hops else peer
