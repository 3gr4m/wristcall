"""An agent: what a call reaches (speech to text, the action, the voice) and how it behaves.

The same model validates an agent wherever it comes from: inline in a call's `session.start`, a server agent in the
operator's config or edited through the web app, or an agent the Cloud keeps for an account. Secrets (API keys,
header values) never show in `repr()` or `str()`, so a traceback or a log line cannot carry them.
"""

import re
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

CallType = Literal["conversation", "one-shot", "monologue"]
CALL_TYPES: tuple[str, ...] = ("conversation", "one-shot", "monologue")
# One-way calls only record: the transcript goes to a webhook (the action); no answer, no voice.
ONE_WAY = frozenset({"one-shot", "monologue"})
# How the user's turn ends: "auto" by silence (VAD), mute or limit; "manual" only by mute or limit.
TurnEnd = Literal["auto", "manual"]
AgentColor = Literal["red", "orange", "yellow", "green", "mint", "teal", "blue", "indigo", "purple", "pink"]
AGENT_COLORS: tuple[str, ...] = ("red", "orange", "yellow", "green", "mint", "teal", "blue", "indigo", "purple", "pink")
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
ICON = re.compile(r"^[a-z0-9]+(\.[a-z0-9]+)*$")
DEFAULT_ICON = "waveform"
REDACTED = "***"

_HEADER_NAME = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]{1,64}$")
# Set by the server on every webhook request; an agent's headers cannot replace them.
RESERVED_HEADERS = frozenset({
    "content-type", "content-length", "host", "user-agent", "idempotency-key", "transfer-encoding", "connection", "expect",
})
MAX_HEADERS = 16

# A key is secret when its name contains one of these (api_key, x-api-key, accesstoken, client_secret, Set-Cookie...).
# Over-redaction is harmless: sending `***` back keeps the stored value.
_SECRET_MARKS = ("key", "token", "secret", "passw", "pwd", "auth", "credential", "cookie", "passphrase")
# Counts and tokenizers stay visible (max_tokens, max_completion_tokens, min_tokens, tokenizer), unless another mark
# is left in the name.
_TOKEN_COUNT = re.compile(r"(max|min)[\w-]*tokens?")


def is_secret_key(key: str) -> bool:
    name = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key).lower().replace("tokeniz", "")
    if _TOKEN_COUNT.fullmatch(name):
        name = re.sub(r"tokens?$", "", name)
    return any(mark in name for mark in _SECRET_MARKS)


def _secret(key: Any, value: Any, parent: Any = None) -> bool:
    """Secret-looking keys, and every value of `headers` (an auth header may have any name)."""
    return value not in (None, "") and (is_secret_key(str(key)) or parent == "headers")


def redact(value: Any, parent: Any = None) -> Any:
    """Secret-looking keys at any depth (extra_body, extra_form...) and header values become `***`."""
    if isinstance(value, dict):
        return {k: REDACTED if _secret(k, v, parent) else redact(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


def restore_redacted(new: Any, old: Any, parent: Any = None) -> Any:
    """Puts the stored value back wherever an update sent `***` for a secret key that holds one."""
    if isinstance(new, dict) and isinstance(old, dict):
        return {
            k: old[k] if v == REDACTED and _secret(k, old.get(k), parent) else restore_redacted(v, old.get(k), k)
            for k, v in new.items()
        }
    return new


def has_placeholder(value: Any) -> bool:
    """Some value is still `***`: a secret that was never restored."""
    if isinstance(value, dict):
        return any(has_placeholder(v) for v in value.values())
    if isinstance(value, list):
        return any(has_placeholder(v) for v in value)
    return value == REDACTED


def check_http_url(url: str, what: str = "url") -> str:
    """An http(s) URL with a host and no credentials, query or fragment (secrets go in headers or api_key)."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
        parts.port  # noqa: B018 - raises on a bad port
    except ValueError:
        raise ValueError(f"{what} must be an http(s) URL") from None
    if parts.scheme not in ("http", "https") or not host:
        raise ValueError(f"{what} must be an http(s) URL")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError(f"{what} must not hold credentials, a query or a fragment")
    return url


def check_headers(headers: Any) -> dict[str, str]:
    if headers is None:
        return {}
    if not isinstance(headers, dict) or len(headers) > MAX_HEADERS:
        raise ValueError(f"headers must be an object with up to {MAX_HEADERS} entries")
    for name, value in headers.items():
        if not isinstance(name, str) or not _HEADER_NAME.fullmatch(name) or name.lower() in RESERVED_HEADERS:
            raise ValueError("headers: invalid or reserved header name")
        if not isinstance(value, str) or len(value) > 4096 or not value.isascii() or not value.isprintable():
            raise ValueError("headers: values must be printable ASCII on one line")
    return dict(headers)


class _Redacted(BaseModel):
    """`repr()` and `str()` show secrets as `***`."""

    def __repr_args__(self) -> Any:
        return list(redact(self.model_dump()).items())


class VadConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["silero", "energy"] = "silero"
    threshold: float = Field(default=0.5, ge=0.0, le=1.0)
    energy_dbfs: float = Field(default=-45.0, ge=-120.0, le=0.0)
    silence_ms: int = Field(default=800, ge=100, le=10_000)
    min_speech_ms: int = Field(default=300, ge=0, le=5_000)
    max_turn_ms: int = Field(default=60_000, ge=1_000, le=300_000)
    pre_roll_ms: int = Field(default=300, ge=0, le=2_000)


class Timeouts(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stt_s: float = Field(default=10.0, gt=0, le=120)
    first_token_s: float = Field(default=15.0, gt=0, le=120)
    tts_s: float = Field(default=15.0, gt=0, le=120)


class SpeechConfig(BaseModel):
    """Preparing the responder's text for the voice. On for every agent by default."""

    model_config = ConfigDict(extra="forbid")
    prepare: bool = True
    # Sentences of up to this many words are joined to a neighbour (0: never join).
    short_words: int = Field(default=4, ge=0, le=20)
    # The responder paused this long: the complete sentence it was holding goes to the voice (0: off).
    idle_flush_ms: int = Field(default=300, ge=0, le=5_000)


class FillerConfig(BaseModel):
    """Said when the responder's first text takes longer than `after_s` (a slow backend). Off unless set."""

    model_config = ConfigDict(extra="forbid")
    after_s: float = Field(gt=0, le=60)
    text: str = Field(min_length=1, max_length=200)


class ProviderRef(BaseModel):
    """A provider the server's operator offers, by name."""

    model_config = ConfigDict(extra="forbid")
    provider: str = Field(min_length=1, max_length=64)


class CustomEndpoint(_Redacted):
    """The caller's own endpoint: a provider type plus its options (base_url, model, api_key, url, headers...)."""

    model_config = ConfigDict(extra="allow")
    type: str = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def _check(self) -> "CustomEndpoint":
        options = self.model_extra or {}
        if "provider" in options:
            raise ValueError("use either 'provider' or 'type', not both")
        if "warmup" in options:
            raise ValueError("warmup is an operator setting, not available on custom endpoints")
        for key in ("url", "base_url"):
            if options.get(key) is not None:
                check_http_url(str(options[key]), key)
        if "headers" in options:
            check_headers(options["headers"])
        return self

    def options(self) -> dict[str, Any]:
        return dict(self.model_extra or {})


Endpoint = ProviderRef | CustomEndpoint


class Callback(_Redacted):
    """Where the server posts `call.completed` when any call with speech ends (long work done by the agent later)."""

    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=1, max_length=2048)
    headers: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check(self) -> "Callback":
        check_http_url(self.url)
        check_headers(self.headers)
        return self


class AgentSpec(_Redacted):
    """Behaviour of an agent: its endpoints and the settings a call reads (language, prompts, vad, timeouts)."""

    model_config = ConfigDict(extra="forbid")
    language: str = Field(default="en", min_length=2, max_length=16)
    stt: Endpoint
    # A conversation's responder, or a one-way agent's webhook.
    action: Endpoint
    # Absent on one-way agents (they never speak).
    tts: Endpoint | None = None
    system_prompt: str = Field(default="", max_length=20_000)
    fallback_message: str = Field(default="Sorry, I couldn't answer right now.", min_length=1, max_length=500)
    turn_end: TurnEnd = "auto"
    vad: VadConfig = Field(default_factory=VadConfig)
    timeouts: Timeouts = Field(default_factory=Timeouts)
    speech: SpeechConfig = Field(default_factory=SpeechConfig)
    filler: FillerConfig | None = None
    callback: Callback | None = None

    def endpoints(self, call_type: str) -> dict[str, Endpoint]:
        """The endpoints a call of this type reaches, by field (one-way: stt and action)."""
        fields = ("stt", "action") if call_type in ONE_WAY else ("stt", "action", "tts")
        return {f: getattr(self, f) for f in fields if getattr(self, f) is not None}

    def check_for(self, call_type: str) -> None:
        """Raises ValueError when the spec lacks what this call type needs."""
        if call_type not in ONE_WAY and self.tts is None:
            raise ValueError("tts: required for conversation agents")


class AgentInfo(BaseModel):
    """How an agent shows in a list: enough to pick it and call it."""

    model_config = ConfigDict(extra="forbid")
    display_name: str = Field(default="Agent", min_length=1, max_length=64)
    icon: str = Field(default=DEFAULT_ICON, max_length=64, pattern=ICON.pattern)
    color: AgentColor | None = None
    call_type: CallType = "conversation"


def redacted_spec(spec: AgentSpec) -> dict[str, Any]:
    """The spec as JSON with every secret replaced by `***` (what an editor sees)."""
    return redact(spec.model_dump(mode="json"))


def pydantic_message(e: Any) -> str:
    """A validation error as text, without input values (they may hold API keys)."""
    return "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors(include_input=False))
