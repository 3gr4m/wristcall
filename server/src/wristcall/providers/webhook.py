"""Webhook: the action of one-shot and monologue agents. One POST of the call's transcript per attempt."""

import asyncio
from typing import Any, Literal

import httpx

from wristcall_common.agent_spec import check_headers, check_http_url

from .. import __version__
from ..netguard import UrlNotPublic
from . import ProviderError, register

class WebhookError(ProviderError):
    """An attempt that got no HTTP answer: "timeout", "connection" (refused, DNS, TLS...) or "not_public" (with
    limits.public_only, the host resolved to an address the server does not call)."""

    def __init__(self, reason: Literal["timeout", "connection", "not_public"]) -> None:
        super().__init__(f"webhook {reason}")
        self.reason = reason


@register("webhook", "webhook")
class Webhook:
    def __init__(self, options: dict[str, Any], http: httpx.AsyncClient) -> None:
        self._http = http
        self._url = check_http_url(str(options["url"]))
        self._headers = check_headers(options.get("headers"))

    async def send(self, body: dict[str, Any], *, idempotency_key: str, timeout_s: float) -> int:
        """One attempt; returns the HTTP status. Redirects are not followed (a 3xx is an answer, not a 2xx)."""
        headers = {
            **self._headers,
            "User-Agent": f"wristcall/{__version__}",
            "Idempotency-Key": idempotency_key,
        }
        try:
            # httpx timeouts are per phase; the deadline bounds the whole attempt. The body is never read.
            async with asyncio.timeout(timeout_s):
                async with self._http.stream(
                    "POST", self._url, json=body, headers=headers, timeout=timeout_s, follow_redirects=False
                ) as r:
                    return r.status_code
        except (TimeoutError, httpx.TimeoutException):
            raise WebhookError("timeout") from None
        except UrlNotPublic:  # an httpx.ConnectError too: must come first
            raise WebhookError("not_public") from None
        except httpx.HTTPError:
            raise WebhookError("connection") from None
