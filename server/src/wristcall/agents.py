"""The agent of a call: built from `session.start` (inline) or from the server's agents, and its providers.

An agent's own endpoints (`stt`, `action`, `tts`, `callback`) are reached through the netguard client: https and
public addresses only, plus the private allowlist entries open to the caller (inline agents) or to the admin who
saved it (agents edited from the web app). The operator's providers and the agents in the config file are the
operator's own settings and are not filtered.
"""

import asyncio
from dataclasses import dataclass
from typing import Any

import httpx
from wristcall_common.agent_spec import ONE_WAY, AgentSpec, CustomEndpoint, Endpoint, ProviderRef
from wristcall_common.protocol import InlineAgent

from .config import AppConfig, ProviderConfig, SharedAgent
from .netguard import NO_ADDRESS, NONE, Allowlist, NotPublic, Resolver, check_url
from .providers import Kind, ProviderError, ProviderSet, SpeechToText, Webhook, build_provider, provider_kind

# Agent field → provider kind ("action" is the responder of a conversation, the webhook of a one-way call).
STAGES: dict[str, Kind] = {"stt": "stt", "action": "responder", "tts": "tts"}
ONE_WAY_STAGES: dict[str, Kind] = {"stt": "stt", "action": "webhook"}
# Total time the DNS lookups of one agent may take together (they run at once).
DNS_DEADLINE_S = 5.0


def stage_kinds(call_type: str) -> dict[str, Kind]:
    return ONE_WAY_STAGES if call_type in ONE_WAY else STAGES


@dataclass(frozen=True)
class CallAgent:
    """The agent a call runs. `slug` only for a server agent. `trusted`: its endpoints are the operator's settings
    (an agent of the config file) and skip the address rules. `editor`: who saved an agent from the web app (its
    addresses follow that token's allowlist)."""

    display_name: str
    icon: str
    color: str | None
    call_type: str
    spec: AgentSpec
    slug: str | None = None
    trusted: bool = False
    editor: str | None = None

    @property
    def one_way(self) -> bool:
        return self.call_type in ONE_WAY

    def summary(self) -> dict[str, Any]:
        """What a client sees: enough to list and call it."""
        out: dict[str, Any] = {
            "display_name": self.display_name,
            "icon": self.icon,
            "color": self.color,
            "call_type": self.call_type,
            "turn_end": self.spec.turn_end,
        }
        if self.slug is not None:
            out = {"slug": self.slug, **out}
        return out

    def event_agent(self) -> dict[str, Any]:
        """The agent as the webhook and the callback see it."""
        return {"slug": self.slug, "display_name": self.display_name}

    @classmethod
    def inline(cls, agent: InlineAgent) -> "CallAgent":
        return cls(agent.display_name, agent.icon, agent.color, agent.call_type, agent.spec)

    @classmethod
    def shared(cls, slug: str, agent: SharedAgent, *, trusted: bool, editor: str | None = None) -> "CallAgent":
        return cls(
            agent.display_name, agent.icon, agent.color, agent.call_type, agent.spec, slug=slug, trusted=trusted,
            editor=editor,
        )


def resolve_endpoint(config: AppConfig, endpoint: Endpoint, kind: Kind) -> tuple[str, ProviderConfig]:
    """Name (for messages) and provider config of an endpoint. Raises ProviderError when unusable."""
    if isinstance(endpoint, ProviderRef):
        pcfg = config.providers.get(endpoint.provider)
        if pcfg is None:
            raise ProviderError(f"provider '{endpoint.provider}' does not exist on this server")
        name = endpoint.provider
    else:
        if endpoint.type not in config.limits.custom_endpoint_types:
            raise ProviderError(f"type '{endpoint.type}' is not allowed for custom endpoints on this server")
        try:
            pcfg = ProviderConfig(type=endpoint.type, **endpoint.options())
        except Exception:
            raise ProviderError(f"invalid options for type '{endpoint.type}'") from None
        name = f"custom {endpoint.type}"
    actual = provider_kind(pcfg.type)
    if actual is None:
        raise ProviderError(f"provider '{name}': unknown type '{pcfg.type}'")
    if actual != kind:
        raise ProviderError(f"provider '{name}' is {actual}, not {kind}")
    return name, pcfg


def build_endpoint(
    config: AppConfig, endpoint: Endpoint, kind: Kind, http: httpx.AsyncClient, user_http: httpx.AsyncClient,
) -> Any:
    """Provider instance of an endpoint; the operator's providers use `http`, the caller's own endpoints `user_http`.
    Raises ProviderError, never with option values."""
    name, pcfg = resolve_endpoint(config, endpoint, kind)
    if isinstance(endpoint, ProviderRef):
        return build_provider(name, pcfg, kind, http)
    try:
        return build_provider(name, pcfg, kind, user_http)
    except ProviderError:
        raise ProviderError(f"invalid or missing options for type '{endpoint.type}'") from None


@dataclass
class OneWayProviders:
    stt: SpeechToText
    webhook: Webhook


def build_providers(
    config: AppConfig, agent: CallAgent, http: httpx.AsyncClient, user_http: httpx.AsyncClient,
) -> ProviderSet | OneWayProviders:
    """The providers of a call. A trusted agent's own endpoints use the operator's client too."""
    own = http if agent.trusted else user_http
    built = {
        field: build_endpoint(config, getattr(agent.spec, field), kind, http, own)
        for field, kind in stage_kinds(agent.call_type).items()
        if getattr(agent.spec, field) is not None
    }
    if agent.one_way:
        return OneWayProviders(stt=built["stt"], webhook=built["action"])
    if "tts" not in built:
        raise ProviderError("a conversation needs a tts")
    return ProviderSet(stt=built["stt"], responder=built["action"], tts=built["tts"])


def own_urls(agent: CallAgent) -> list[tuple[str, str]]:
    """(field, url) of each of the agent's own endpoints a call reaches, its callback included."""
    urls: list[tuple[str, str]] = []
    for field, endpoint in agent.spec.endpoints(agent.call_type).items():
        if isinstance(endpoint, CustomEndpoint):
            options = endpoint.options()
            for key in ("url", "base_url"):
                if options.get(key):
                    urls.append((field, str(options[key])))
    if agent.spec.callback is not None:
        urls.append(("callback", agent.spec.callback.url))
    return urls


class AddressRefused(Exception):
    """An agent's own address the server will not call. `unresolved`: the DNS lookup failed (may pass later)."""

    def __init__(self, field: str, message: str, *, unresolved: bool = False) -> None:
        super().__init__(f"{field}: {message}")
        self.field = field
        self.unresolved = unresolved


async def check_addresses(agent: CallAgent, resolver: Resolver, allow: Allowlist = NONE) -> None:
    """Refuses an agent whose own endpoints are not public nor in `allow` (syntax, name, then DNS for all URLs at once
    under one deadline). The message names the field and the rule, never the URL. Raises AddressRefused."""
    if agent.trusted:
        return
    targets = own_urls(agent)

    async def check(url: str) -> str | None:
        try:
            await check_url(url, resolver, allow, timeout_s=DNS_DEADLINE_S)
        except NotPublic as e:
            return str(e)
        return None

    try:
        async with asyncio.timeout(DNS_DEADLINE_S):
            failures = await asyncio.gather(*(check(url) for _, url in targets))
    except TimeoutError:
        failures = [NO_ADDRESS] * len(targets)
    for (field, _), failure in zip(targets, failures, strict=True):
        if failure is not None:
            raise AddressRefused(field, failure, unresolved=failure == NO_ADDRESS)
