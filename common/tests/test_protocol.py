import json

import pytest

from wristcall_common import protocol
from wristcall_common.protocol import (
    ErrorCode, InlineAgent, ProtocolError, SharedAgentRef, check_session_start, parse_agent, parse_client_message,
)

AUDIO = {"codec": "pcm16", "sample_rate": 16000, "channels": 1}
SPEC = {"stt": {"provider": "s"}, "action": {"provider": "c"}, "tts": {"provider": "t"}}


def start(**over) -> str:
    return json.dumps({"type": "session.start", "protocol": 2, "agent": {"shared": "demo"}, "audio_in": AUDIO, **over})


def test_session_start_round_trip():
    msg = parse_client_message(json.dumps(protocol.session_start({"shared": "demo"}, turn_end="manual")))
    assert isinstance(msg, protocol.SessionStart) and msg.turn_end == "manual"
    check_session_start(msg)


@pytest.mark.parametrize("over,code", [
    ({"protocol": 1}, ErrorCode.UNSUPPORTED_PROTOCOL),
    ({"audio_in": {**AUDIO, "sample_rate": 8000}}, ErrorCode.UNSUPPORTED_AUDIO),
    ({"audio_in": {**AUDIO, "channels": 2}}, ErrorCode.UNSUPPORTED_AUDIO),
])
def test_session_start_checks(over, code):
    with pytest.raises(ProtocolError) as e:
        check_session_start(parse_client_message(start(**over)))
    assert e.value.code == code


@pytest.mark.parametrize("text", ["not json", "{}", '{"type":"x"}', start(turn_end=None), start(agent="demo")])
def test_bad_messages(text):
    with pytest.raises(ProtocolError) as e:
        parse_client_message(text)
    assert e.value.code == ErrorCode.BAD_MESSAGE


def test_mute_and_end():
    assert parse_client_message('{"type":"mute","muted":true}').muted is True
    assert isinstance(parse_client_message('{"type":"session.end"}'), protocol.SessionEnd)


def test_parse_agent():
    assert parse_agent({"shared": "notes"}) == SharedAgentRef(shared="notes")
    agent = parse_agent({"call_type": "conversation", "display_name": "Mine", "spec": SPEC})
    assert isinstance(agent, InlineAgent) and agent.display_name == "Mine" and agent.icon == "waveform"


@pytest.mark.parametrize("raw", [
    {"shared": "Bad Slug"}, {"shared": "x", "spec": SPEC}, {"spec": {"stt": {"provider": "s"}}},
    {"call_type": "conversation", "spec": {**SPEC, "tts": None}}, {"spec": SPEC, "extra": 1}, {},
])
def test_parse_agent_refuses(raw):
    with pytest.raises(ProtocolError) as e:
        parse_agent(raw)
    assert e.value.code == ErrorCode.INVALID_AGENT


def test_invalid_agent_never_quotes_values():
    raw = {"call_type": "one-shot", "spec": {"stt": {"provider": "s"},
                                             "action": {"type": "webhook", "url": "https://h.example/?k=SECRET"}}}
    with pytest.raises(ProtocolError) as e:
        parse_agent(raw)
    assert "SECRET" not in e.value.message


def test_server_messages():
    ready = protocol.session_ready("s", "c_x", {"display_name": "A"}, "auto", protocol.AudioFormat(sample_rate=24000))
    assert ready == {"type": "session.ready", "session_id": "s", "call_id": "c_x", "agent": {"display_name": "A"},
                     "turn_end": "auto", "audio_out": {"codec": "pcm16", "sample_rate": 24000, "channels": 1}}
    assert protocol.session_ready("s", "c", {}, "manual", protocol.AudioFormat(sample_rate=16000),
                                  result_token="r")["result_token"] == "r"
    assert protocol.error("busy", "m", True) == {"type": "error", "code": "busy", "message": "m", "fatal": True}
    assert protocol.error("x", "m", False, "why")["reason"] == "why"
    assert protocol.call_captured("c", "limit") == {"type": "call.captured", "call_id": "c", "reason": "limit"}


def test_call_completed():
    body = protocol.call_completed(call_id="c", call_type="conversation", agent={"slug": None}, language="en",
                                   text=None, started_at=0, ended_at=61.5, entries=[{"role": "user", "text": "hi"}])
    assert body["event"] == "call.completed" and body["version"] == 1 and body["ended_at"] == "1970-01-01T00:01:01Z"
    assert body["entries"] == [{"role": "user", "text": "hi"}]
    assert "entries" not in protocol.call_completed(call_id="c", call_type="one-shot", agent={}, language="en",
                                                    text="t", started_at=0, ended_at=0)
