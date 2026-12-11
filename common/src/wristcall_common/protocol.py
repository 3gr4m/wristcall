"""Call protocol, version 2: the messages between a client (watch, phone, web app, reference client) and a server.

See docs/protocol.md. Version 2 is a clean cut from version 1: the agent travels in `session.start` (whole, or as
the name of a server agent), there is no account, device or management API, and one-way results are fetched with a
per-call `result_token`.
"""

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, field_validator

from .agent_spec import SLUG, AgentInfo, AgentSpec, TurnEnd

PROTOCOL_VERSION = 2
INPUT_SAMPLE_RATE = 16_000
# The WebSocket subprotocol the server selects, and the prefix of the one that carries the credential (a browser
# cannot set `Authorization` on a WebSocket).
SUBPROTOCOL = "wristcall.v2"
BEARER_SUBPROTOCOL = "wristcall.bearer."
MAX_TEXT_FRAME = 64 * 1024
MAX_AUDIO_FRAME = 16 * 1024

CLOSE_NORMAL = 1000
CLOSE_PROTOCOL_ERROR = 4400
CLOSE_UNAUTHORIZED = 4401
CLOSE_FORBIDDEN_ORIGIN = 4403

# One-way calls: version of the `call.completed` body a webhook (or a callback) receives.
EVENT_VERSION = 1


class ErrorCode:
    BAD_MESSAGE = "bad_message"
    UNSUPPORTED_PROTOCOL = "unsupported_protocol"
    UNSUPPORTED_AUDIO = "unsupported_audio"
    UNKNOWN_AGENT = "unknown_agent"
    INVALID_AGENT = "invalid_agent"
    INLINE_AGENTS_DISABLED = "inline_agents_disabled"
    AGENT_UNAVAILABLE = "agent_unavailable"
    NOT_STARTED = "not_started"
    BUSY = "busy"
    RATE_LIMITED = "rate_limited"
    AUDIO_FLOOD = "audio_flood"
    IDLE = "idle"
    STT_FAILED = "stt_failed"
    RESPONDER_FAILED = "responder_failed"
    TTS_FAILED = "tts_failed"
    INTERNAL = "internal"


class ProtocolError(Exception):
    # `reason`: an optional stable word that says more about the code (e.g. "url_not_public").
    def __init__(self, code: str, message: str, reason: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.reason = reason


class AudioFormat(BaseModel):
    codec: str = "pcm16"
    sample_rate: int
    channels: int = 1


class SharedAgentRef(BaseModel):
    """A server agent, by slug: its endpoints and keys never leave the server."""

    model_config = ConfigDict(extra="forbid")
    shared: str = Field(pattern=SLUG.pattern)


class InlineAgent(AgentInfo):
    """The caller's own agent, whole: the server keeps it in memory for the call only."""

    spec: AgentSpec


class SessionStart(BaseModel):
    type: Literal["session.start"]
    protocol: int
    # Kept raw here so that a bad agent is told apart from a bad message (see parse_agent).
    agent: dict[str, Any]
    audio_in: AudioFormat
    # Absent: the agent's own turn_end.
    turn_end: TurnEnd | None = None

    @field_validator("turn_end", mode="before")
    @classmethod
    def _no_explicit_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("turn_end must be 'auto' or 'manual'")
        return value


class Mute(BaseModel):
    type: Literal["mute"]
    muted: bool


class SessionEnd(BaseModel):
    type: Literal["session.end"]


ClientMessage = Annotated[SessionStart | Mute | SessionEnd, Field(discriminator="type")]
_client_adapter: TypeAdapter[SessionStart | Mute | SessionEnd] = TypeAdapter(ClientMessage)


def parse_client_message(text: str) -> SessionStart | Mute | SessionEnd:
    try:
        return _client_adapter.validate_json(text)
    except ValidationError as e:
        first = e.errors(include_input=False)[0]
        raise ProtocolError(ErrorCode.BAD_MESSAGE, f"invalid message: {first['msg']}") from None


def check_session_start(msg: SessionStart) -> None:
    if msg.protocol != PROTOCOL_VERSION:
        raise ProtocolError(
            ErrorCode.UNSUPPORTED_PROTOCOL, f"protocol {msg.protocol} not supported; use {PROTOCOL_VERSION}"
        )
    audio = msg.audio_in
    if audio.codec != "pcm16" or audio.sample_rate != INPUT_SAMPLE_RATE or audio.channels != 1:
        raise ProtocolError(ErrorCode.UNSUPPORTED_AUDIO, f"input audio must be pcm16 {INPUT_SAMPLE_RATE} Hz mono")


def parse_agent(raw: dict[str, Any]) -> SharedAgentRef | InlineAgent:
    """The agent of a `session.start`. Raises ProtocolError (invalid_agent) without quoting any value."""
    from .agent_spec import pydantic_message

    try:
        if "shared" in raw:
            return SharedAgentRef.model_validate(raw)
        agent = InlineAgent.model_validate(raw)
        agent.spec.check_for(agent.call_type)
        return agent
    except ValidationError as e:
        raise ProtocolError(ErrorCode.INVALID_AGENT, f"invalid agent: {pydantic_message(e)}") from None
    except ValueError as e:
        raise ProtocolError(ErrorCode.INVALID_AGENT, f"invalid agent: {e}") from None


def session_start(agent: dict[str, Any], *, turn_end: TurnEnd | None = None) -> dict[str, Any]:
    """A client's first message (the reference client and tests build it here)."""
    msg: dict[str, Any] = {
        "type": "session.start",
        "protocol": PROTOCOL_VERSION,
        "agent": agent,
        "audio_in": {"codec": "pcm16", "sample_rate": INPUT_SAMPLE_RATE, "channels": 1},
    }
    if turn_end is not None:
        msg["turn_end"] = turn_end
    return msg


def session_ready(
    session_id: str, call_id: str, agent: dict[str, Any], turn_end: TurnEnd, audio_out: AudioFormat,
    *, result_token: str | None = None,
) -> dict[str, Any]:
    """`agent` is the agent summary (slug for a server agent, display_name, icon, color, call_type, turn_end).
    `result_token` (one-way calls only) reads `GET /v1/calls/{call_id}` after hanging up."""
    msg: dict[str, Any] = {
        "type": "session.ready",
        "session_id": session_id,
        "call_id": call_id,
        "agent": agent,
        "turn_end": turn_end,
        "audio_out": audio_out.model_dump(),
    }
    if result_token is not None:
        msg["result_token"] = result_token
    return msg


def call_captured(call_id: str, reason: Literal["limit"]) -> dict[str, Any]:
    """The server stopped the call by itself (time limit) and closes it (1000)."""
    return {"type": "call.captured", "call_id": call_id, "reason": reason}


def turn_user_end(reason: Literal["vad", "mute", "limit"]) -> dict[str, Any]:
    return {"type": "turn.user_end", "reason": reason}


def transcript(role: Literal["user", "assistant"], text: str) -> dict[str, Any]:
    return {"type": "transcript", "role": role, "text": text}


def agent_start() -> dict[str, Any]:
    return {"type": "turn.agent_start"}


def agent_end() -> dict[str, Any]:
    return {"type": "turn.agent_end"}


def error(code: str, message: str, fatal: bool, reason: str | None = None) -> dict[str, Any]:
    msg: dict[str, Any] = {"type": "error", "code": code, "message": message, "fatal": fatal}
    if reason is not None:
        msg["reason"] = reason
    return msg


# ---------- after the call ----------

ResultStatus = Literal["recording", "processing", "delivered", "failed", "empty"]
FINAL_STATUSES = frozenset({"delivered", "failed", "empty"})


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def call_completed(
    *, call_id: str, call_type: str, agent: dict[str, Any], language: str, text: str | None, started_at: float,
    ended_at: float, entries: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The body a one-way agent's webhook (or any agent's callback) receives. Fields may be added within version 1;
    receivers ignore unknown ones. `entries` (conversations): the utterances in order, `{role, text, at}`."""
    body: dict[str, Any] = {
        "event": "call.completed",
        "version": EVENT_VERSION,
        "call_id": call_id,
        "call_type": call_type,
        "agent": agent,
        "language": language,
        "text": text,
        "started_at": iso(started_at),
        "ended_at": iso(ended_at),
    }
    if entries is not None:
        body["entries"] = entries
    return body
