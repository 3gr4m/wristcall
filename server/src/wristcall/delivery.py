"""Delivery of `call.completed` to a one-way agent's webhook, or to any agent's callback.

Any 2xx is delivered. Three attempts (one now, two quick retries) within about a minute: with the defaults,
the worst case is 15 + 3 + 15 + 6 + 15 = 54 s. Every attempt carries the call id as Idempotency-Key, so a
receiver that answered too late to count can drop the repeat.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from .providers import ProviderError, Webhook
from .providers.webhook import WebhookError

log = logging.getLogger("wristcall.delivery")

@dataclass(frozen=True)
class DeliveryPolicy:
    attempt_timeout_s: float = 15.0
    retry_delays_s: tuple[float, ...] = (3.0, 6.0)


@dataclass(frozen=True)
class DeliveryResult:
    delivered: bool
    attempts: int
    last_http_status: int | None
    # None when delivered; else why the last attempt failed: "http_status" (not 2xx), "timeout", "connection" or
    # "not_public" (refused by limits.public_only; no retry).
    error: str | None


async def deliver(
    webhook: Webhook,
    body: dict[str, Any],
    *,
    idempotency_key: str,
    policy: DeliveryPolicy = DeliveryPolicy(),
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> DeliveryResult:
    status: int | None = None
    error: str | None = None
    attempts = 0
    for delay in (None, *policy.retry_delays_s):
        if delay is not None:
            await sleep(delay)
        attempts += 1
        try:
            status = await webhook.send(body, idempotency_key=idempotency_key, timeout_s=policy.attempt_timeout_s)
        except WebhookError as e:
            status, error = None, e.reason
        except ProviderError:
            status, error = None, "connection"
        else:
            if 200 <= status < 300:
                log.info("call %s delivered (attempt %d, HTTP %d)", idempotency_key, attempts, status)
                return DeliveryResult(True, attempts, status, None)
            error = "http_status"
        # Never the URL or the text: both belong to the user.
        log.warning("call %s: delivery attempt %d failed (%s)", idempotency_key, attempts, status or error)
        if error == "not_public":
            break  # refused by rule, not by chance: a retry seconds later would be refused too
    return DeliveryResult(False, attempts, status, error)
