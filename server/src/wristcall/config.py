"""Operator configuration (`wristcall.yaml`): server, access, providers on offer, server agents and limits.

`${VAR}` reads an environment variable, so secrets stay out of the file. It is expanded in this file only, never
in anything a client sends or edits.
"""

import ipaddress
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Mapping
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from wristcall_common.agent_spec import SLUG, AgentInfo, AgentSpec, pydantic_message
from wristcall_common.agent_spec import FillerConfig, SpeechConfig, Timeouts, VadConfig  # noqa: F401 (re-exported)
from wristcall_common.audience import AudienceError, is_loopback, normalize_audience


if TYPE_CHECKING:
    from .netguard import Allowlist


class ConfigError(Exception):
    pass


_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_NAME = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,31}$")
DEFAULT_SOURCE_URL = "https://github.com/3gr4m/wristcall"


def _interpolate(value: Any, env: Mapping[str, str]) -> Any:
    if isinstance(value, str):
        def repl(m: re.Match[str]) -> str:
            name = m.group(1)
            if name not in env:
                raise ConfigError(f"missing environment variable: {name}")
            return env[name]

        return _ENV_REF.sub(repl, value)
    if isinstance(value, dict):
        return {k: _interpolate(v, env) for k, v in value.items()}
    if isinstance(value, list):
        return [_interpolate(v, env) for v in value]
    return value


def has_env_reference(value: Any) -> bool:
    """Some string holds `${VAR}`."""
    if isinstance(value, str):
        return _ENV_REF.search(value) is not None
    if isinstance(value, dict):
        return any(has_env_reference(v) for v in value.values())
    if isinstance(value, list):
        return any(has_env_reference(v) for v in value)
    return False


class WarmupConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    on_start: bool = False
    on_call: bool = False
    every_s: float = 0.0
    text: str = "Hello."
    language: str = "en"


class ProviderConfig(BaseModel):
    model_config = ConfigDict(extra="allow")
    type: str
    warmup: WarmupConfig | None = None

    def options(self) -> dict[str, Any]:
        return dict(self.model_extra or {})

    def __repr_args__(self) -> Any:
        from wristcall_common.agent_spec import redact

        return list(redact(self.model_dump()).items())


_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _origin(raw: str, what: str) -> str:
    """An exact origin (`scheme://host[:port]`) in lowercase: https, or http only on loopback. Never `*`.

    The error does not repeat the value.
    """
    msg = f"{what}: each entry must be scheme://host[:port] with no path (https; http only for localhost)"
    try:
        parts = urlsplit(raw)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise ValueError(msg) from None
    valid = (
        parts.scheme in ("http", "https")
        and host
        and parts.path in ("", "/")
        and not parts.username
        and not parts.password
        and not any(c in raw for c in "*?#@\\ ")
        and (parts.scheme == "https" or host in _LOOPBACK_HOSTS)
    )
    if not valid:
        raise ValueError(msg)
    shown = f"[{host}]" if ":" in host else host
    default_port = 443 if parts.scheme == "https" else 80
    return f"{parts.scheme}://{shown}" + (f":{port}" if port not in (None, default_port) else "")


def _network(raw: str) -> ipaddress.IPv4Network | ipaddress.IPv6Network:
    try:
        return ipaddress.ip_network(raw.strip(), strict=False)
    except ValueError:
        raise ValueError("each entry must be an IP address or CIDR") from None


class ServerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: str = "127.0.0.1"
    port: int = Field(default=8080, ge=1, le=65_535)
    # The exact URLs clients reach this server at (canonical audience form). The first goes in the pairing QR code.
    # Required with `cloud` (a Cloud call token's audience must be one of them). https, or http only on loopback.
    public_urls: list[str] = Field(default_factory=list)
    # Web apps of another origin allowed to call the REST API from a browser (e.g. the Cloud's web app).
    cors_origins: list[str] = Field(default_factory=list)
    # The header a trusted reverse proxy puts the client's IP in (e.g. X-Forwarded-For); read only when the
    # connection comes from one of `trusted_proxies`.
    client_ip_header: str | None = Field(default=None, pattern=r"^[A-Za-z0-9-]{1,64}$")
    trusted_proxies: list[str] = Field(default_factory=list)
    data_dir: Path = Path("/data")
    # The built call client (PWA). None: the server answers only the API.
    web_dir: Path | None = None
    # Where this server's source code is (AGPL-3.0, section 13): `/v1/health` returns it and the web app links to
    # it. Running a modified server for others? Point it at your modified source.
    source_url: str = DEFAULT_SOURCE_URL

    @field_validator("public_urls")
    @classmethod
    def _check_public_urls(cls, value: list[str]) -> list[str]:
        urls: list[str] = []
        for raw in value:
            try:
                url = normalize_audience(raw.strip())
            except AudienceError as e:
                raise ValueError(f"public_urls: {e}") from None
            if not url.startswith("https://") and not is_loopback(url):
                raise ValueError("public_urls: each URL must use https (http only for localhost)")
            if url not in urls:
                urls.append(url)
        return urls

    @field_validator("source_url")
    @classmethod
    def _check_source_url(cls, value: str) -> str:
        url = value.strip()
        parts = urlsplit(url)
        if parts.scheme not in ("https", "http") or not parts.netloc or any(c.isspace() for c in url):
            raise ValueError("source_url: an http(s) URL")
        return url

    @field_validator("cors_origins")
    @classmethod
    def _check_cors_origins(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(_origin(raw.strip(), "cors_origins") for raw in value))

    @field_validator("trusted_proxies")
    @classmethod
    def _check_trusted_proxies(cls, value: list[str]) -> list[str]:
        return [str(_network(raw)) for raw in value]

    @model_validator(mode="after")
    def _proxy_pair(self) -> "ServerConfig":
        if self.client_ip_header and not self.trusted_proxies:
            raise ValueError("client_ip_header needs trusted_proxies (the proxies whose header is believed)")
        return self

    def origins(self) -> list[str]:
        """Browser origins allowed to open a call: those of `public_urls`, then `cors_origins`."""
        own = [f"{urlsplit(url).scheme}://{urlsplit(url).netloc}" for url in self.public_urls]
        return list(dict.fromkeys([*own, *self.cors_origins]))


class FixedToken(BaseModel):
    """A token written in the config by its SHA-256 (`wristcall token new`). `admin` edits the server agents."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=_NAME.pattern)
    sha256: str
    admin: bool = False

    @field_validator("sha256")
    @classmethod
    def _check_hash(cls, value: str) -> str:
        value = value.strip().lower()
        if not _SHA256.fullmatch(value):
            raise ValueError("sha256 must be 64 hex characters (from `wristcall token new`)")
        return value


class AccessConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tokens: list[FixedToken] = Field(default_factory=list)
    # false turns off POST /v1/pair and `wristcall pair`.
    pairing: bool = True
    max_paired_tokens: int = Field(default=50, ge=1, le=10_000)

    def is_admin(self, identity: str) -> bool:
        """Whether `identity` is an admin token in this config now (a token removed or demoted is not)."""
        return any(identity == f"fixed:{t.name}" and t.admin for t in self.tokens)

    @model_validator(mode="after")
    def _unique(self) -> "AccessConfig":
        names = [t.name for t in self.tokens]
        if len(set(names)) != len(names):
            raise ValueError("tokens: names must be unique")
        if len({t.sha256 for t in self.tokens}) != len(self.tokens):
            raise ValueError("tokens: the same token is listed twice")
        return self


_FORBIDDEN_NETWORKS = tuple(
    ipaddress.ip_network(n) for n in ("127.0.0.0/8", "::1/128", "169.254.0.0/16", "fe80::/10", "0.0.0.0/32", "::/128")
)
_CALLER = re.compile(r"^(fixed|paired|cloud):[^\s,]{1,255}$")


def parse_target(raw: str) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, int | None]:
    """`IP[/prefix][:port]`; IPv6 with a port goes in brackets (`[fd00::1]:8080`)."""
    value = raw.strip()
    port: int | None = None
    if value.startswith("["):
        end = value.find("]")
        if end < 0:
            raise ValueError("bad target")
        rest = value[end + 1:]
        value = value[1:end]
        if rest:
            if not rest.startswith(":"):
                raise ValueError("bad target")
            port = int(rest[1:])
    elif value.count(":") == 1:
        value, port_text = value.split(":")
        port = int(port_text)
    network = ipaddress.ip_network(value, strict=False)
    if port is not None and not 1 <= port <= 65_535:
        raise ValueError("bad port")
    return network, port


class AllowPrivate(BaseModel):
    """A private address callers' own endpoints may reach. `callers`: identities allowed (`fixed:<name>`,
    `paired:<tk_id>`, `cloud:<sub>`); absent, only fixed tokens."""

    model_config = ConfigDict(extra="forbid")
    target: str
    callers: list[str] | None = None

    @field_validator("target")
    @classmethod
    def _check_target(cls, value: str) -> str:
        try:
            network, _ = parse_target(value)
        except ValueError:
            raise ValueError("target must be IP[/prefix][:port], IPv6 with a port in brackets") from None
        if network.prefixlen == 0:
            raise ValueError("target must not allow every address")
        if any(network.overlaps(bad) for bad in _FORBIDDEN_NETWORKS if bad.version == network.version):
            raise ValueError("target must not be loopback, link-local or unspecified")
        return value.strip()

    @field_validator("callers")
    @classmethod
    def _check_callers(cls, value: list[str] | None) -> list[str] | None:
        if value is not None:
            for caller in value:
                if not _CALLER.fullmatch(caller):
                    raise ValueError("callers: each must be fixed:<name>, paired:<tk_id> or cloud:<sub>")
        return value

    def admits(self, identity: str) -> bool:
        if self.callers is None:
            return identity.startswith("fixed:")
        return identity in self.callers

    def is_wide(self) -> bool:
        network, _ = parse_target(self.target)
        return network.prefixlen < (16 if network.version == 4 else 48)


class NetworkConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allow_private: list[AllowPrivate] = Field(default_factory=list)

    def allowlist_for(self, identity: str) -> "Allowlist":
        from .netguard import AllowRule, Allowlist

        rules = []
        for entry in self.allow_private:
            if entry.admits(identity):
                network, port = parse_target(entry.target)
                rules.append(AllowRule(network, port))
        return Allowlist(tuple(rules))


class CloudConfig(BaseModel):
    """This server's registration in a Wristcall Cloud: it accepts the Cloud's call tokens for `server_id`.
    No secret: the tokens are checked against the issuer's published keys. Remove it (null) to stop accepting them."""

    model_config = ConfigDict(extra="forbid")
    issuer: str
    server_id: str = Field(pattern=r"^srv_[a-z2-7]{16}$")

    @field_validator("issuer")
    @classmethod
    def _check_issuer(cls, value: str) -> str:
        try:
            issuer = normalize_audience(value.strip())
        except AudienceError:
            raise ValueError("cloud.issuer must be an https URL") from None
        if not issuer.startswith("https://") or is_loopback(issuer):
            raise ValueError("cloud.issuer must be an https URL of another machine")
        return issuer


class SharedAgent(AgentInfo):
    """An agent of the server (`shared_agents` in the config): any authorized caller may call it by slug; its
    endpoints and keys never leave the server."""

    spec: AgentSpec

    @model_validator(mode="after")
    def _check_spec(self) -> "SharedAgent":
        self.spec.check_for(self.call_type)
        return self


class ConcurrentCallsConfig(BaseModel):
    """Most calls open at once on the whole server, per kind. A call that finds its kind full gets `busy`.
    `reserved_for_fixed` of each kind are kept for fixed tokens (the owner is never locked out by others)."""

    model_config = ConfigDict(extra="forbid")
    conversation: int = Field(default=4, ge=1, le=1000)
    one_way: int = Field(default=4, ge=1, le=1000)
    reserved_for_fixed: int = Field(default=0, ge=0, le=1000)


class PerCallerConfig(BaseModel):
    """Limits per caller identity (`fixed:<name>`, `paired:<id>`, `cloud:<sub>`), in memory. Cloud accounts are as
    many as anyone creates: the real ceiling on the operator's cost is max_concurrent_calls."""

    model_config = ConfigDict(extra="forbid")
    concurrent_calls: int = Field(default=2, ge=1, le=1000)
    calls_per_hour: int = Field(default=60, ge=1, le=100_000)


class LimitsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # false: callers may only call server agents (no agent of their own in session.start).
    inline_agents: bool = True
    # Types a caller's own endpoint may use; the operator's providers are always available by name.
    custom_endpoint_types: list[str] = Field(
        default_factory=lambda: ["openai_stt", "openai_chat", "openai_tts", "webhook"]
    )
    max_concurrent_calls: ConcurrentCallsConfig = Field(default_factory=ConcurrentCallsConfig)
    per_caller: PerCallerConfig = Field(default_factory=PerCallerConfig)
    # A call with no frame at all (audio or control) for this long is closed.
    idle_s: int = Field(default=300, ge=10, le=3600)
    max_conversation_s: int = Field(default=3600, ge=60, le=14_400)
    max_one_way_call_s: int = Field(default=1800, ge=60, le=14_400)
    # One-way results stay in memory this long after they are final.
    result_ttl_s: int = Field(default=900, ge=60, le=86_400)


class AppConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    server: ServerConfig = Field(default_factory=ServerConfig)
    access: AccessConfig = Field(default_factory=AccessConfig)
    cloud: CloudConfig | None = None
    network: NetworkConfig = Field(default_factory=NetworkConfig)
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)
    shared_agents: dict[str, SharedAgent] = Field(default_factory=dict)
    limits: LimitsConfig = Field(default_factory=LimitsConfig)

    @model_validator(mode="after")
    def _cloud_needs_urls(self) -> "AppConfig":
        if self.cloud is not None and not any(u.startswith("https://") for u in self.server.public_urls):
            raise ValueError("cloud needs server.public_urls with the https URL the Cloud has for this server")
        return self

    @field_validator("shared_agents")
    @classmethod
    def _check_slugs(cls, value: dict[str, SharedAgent]) -> dict[str, SharedAgent]:
        for slug in value:
            if not SLUG.fullmatch(slug):
                raise ValueError("shared_agents: each name must be 1 to 32 lowercase letters, digits or hyphens")
        return value


def parse_config(data: dict[str, Any], env: Mapping[str, str] | None = None) -> AppConfig:
    env = os.environ if env is None else env
    data = _interpolate(data, env)
    try:
        return AppConfig.model_validate(data)
    except ValidationError as e:
        raise ConfigError(pydantic_message(e)) from None


def load_config(path: Path, env: Mapping[str, str] | None = None) -> AppConfig:
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"config file not found: {path}") from None
    except yaml.YAMLError as e:
        raise ConfigError(f"invalid YAML in {path}: {e}") from None
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ConfigError("config must be a YAML mapping")
    return parse_config(data, env)
