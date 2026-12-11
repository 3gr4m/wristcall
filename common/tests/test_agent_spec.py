import pytest
from pydantic import ValidationError

from wristcall_common.agent_spec import (
    REDACTED, AgentInfo, AgentSpec, Callback, CustomEndpoint, check_headers, has_placeholder, is_secret_key, redact,
    redacted_spec, restore_redacted,
)

KEY = "sk-VERYSECRET"


def spec(**over) -> AgentSpec:
    return AgentSpec.model_validate({
        "stt": {"type": "openai_stt", "base_url": "https://stt.example/v1", "model": "w", "api_key": KEY},
        "action": {"type": "openai_chat", "base_url": "https://llm.example/v1", "model": "m", "api_key": KEY,
                   "extra_body": {"max_tokens": 50, "client_secret": KEY}},
        "tts": {"provider": "voice"},
        "callback": {"url": "https://cb.example/in", "headers": {"X-Any": KEY}},
        **over,
    })


def test_repr_and_str_never_show_a_secret():
    s = spec()
    for text in (repr(s), str(s), repr(s.stt), repr(s.callback), f"{s!r}"):
        assert KEY not in text
    assert REDACTED in repr(s.stt)


def test_redacted_spec_keeps_counts_and_hides_keys_and_header_values():
    out = redacted_spec(spec())
    assert out["stt"]["api_key"] == REDACTED and out["action"]["extra_body"] == {"max_tokens": 50, "client_secret": REDACTED}
    assert out["callback"]["headers"] == {"X-Any": REDACTED}
    assert out["action"]["base_url"] == "https://llm.example/v1"


def test_restore_puts_stored_secrets_back():
    stored = spec().model_dump(mode="json")
    edited = redacted_spec(spec())
    edited["action"]["model"] = "m2"
    restored = restore_redacted(edited, stored)
    assert restored["action"]["api_key"] == KEY and restored["action"]["model"] == "m2"
    assert restored["callback"]["headers"]["X-Any"] == KEY
    assert not has_placeholder(restored) and has_placeholder(edited)


@pytest.mark.parametrize("name,secret", [
    ("api_key", True), ("x-api-key", True), ("accessToken", True), ("Set-Cookie", True), ("password", True),
    ("max_tokens", False), ("max_completion_tokens", False), ("tokenizer", False), ("model", False),
])
def test_is_secret_key(name, secret):
    assert is_secret_key(name) is secret


def test_redact_handles_lists():
    assert redact({"a": [{"token": "x"}, 1]}) == {"a": [{"token": REDACTED}, 1]}


@pytest.mark.parametrize("endpoint", [
    {"type": "webhook", "url": "ftp://x"},
    {"type": "webhook", "url": "https://u:p@h.example"},
    {"type": "webhook", "url": "https://h.example/?key=1"},
    {"type": "openai_chat", "base_url": "https://h.example#frag"},
    {"type": "webhook", "provider": "x"},
    {"type": "openai_stt", "warmup": {}},
    {"type": "webhook", "url": "https://h.example", "headers": {"Content-Type": "x"}},
    {"type": "webhook", "url": "https://h.example", "headers": {"X": "a\nb"}},
])
def test_bad_custom_endpoints(endpoint):
    with pytest.raises(ValidationError):
        CustomEndpoint.model_validate(endpoint)


def test_errors_never_quote_values():
    with pytest.raises(ValidationError) as e:
        CustomEndpoint.model_validate({"type": "webhook", "url": f"https://h.example/?k={KEY}"})
    assert KEY not in str(e.value.errors(include_input=False))


def test_headers_limits():
    assert check_headers(None) == {}
    with pytest.raises(ValueError):
        check_headers({f"X-{i}": "v" for i in range(17)})


def test_callback_rules():
    assert Callback(url="https://cb.example/in").headers == {}
    with pytest.raises(ValidationError):
        Callback(url="https://cb.example/in?x=1")
    with pytest.raises(ValidationError):
        Callback(url="https://cb.example/in", headers={"Host": "x"})


def test_conversation_needs_a_voice():
    s = spec(tts=None)
    s.check_for("one-shot")
    with pytest.raises(ValueError, match="tts"):
        s.check_for("conversation")
    assert set(s.endpoints("monologue")) == {"stt", "action"}


def test_spec_refuses_unknown_fields_and_bounds():
    with pytest.raises(ValidationError):
        spec(unknown=1)
    with pytest.raises(ValidationError):
        spec(system_prompt="x" * 20_001)
    with pytest.raises(ValidationError):
        spec(vad={"silence_ms": 0})


def test_agent_info_allowlists():
    assert AgentInfo().model_dump() == {"display_name": "Agent", "icon": "waveform", "color": None,
                                        "call_type": "conversation"}
    for bad in ({"color": "magenta"}, {"icon": "<b>"}, {"call_type": "x"}, {"display_name": ""}):
        with pytest.raises(ValidationError):
            AgentInfo.model_validate(bad)
