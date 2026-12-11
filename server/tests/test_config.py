import pytest
from pydantic import ValidationError

from wristcall.config import ConfigError, Timeouts, VadConfig, load_config, parse_config

SHA = "a" * 64


def base(**extra):
    return {
        "providers": {
            "stt1": {"type": "openai_stt", "base_url": "http://stt/v1", "model": "w"},
            "llm1": {"type": "openai_chat", "base_url": "http://llm/v1", "api_key": "${KEY}", "model": "m"},
            "tts1": {"type": "openai_tts", "base_url": "http://tts/v1", "model": "t", "voice": "alloy"},
        },
        **extra,
    }


ENV = {"KEY": "secret"}


def test_empty_config_is_valid_and_safe_by_default():
    cfg = parse_config({}, {})
    assert (cfg.server.host, cfg.server.port, cfg.server.public_urls, cfg.access.tokens) == ("127.0.0.1", 8080, [], [])
    assert cfg.limits.inline_agents is True
    assert (cfg.limits.max_concurrent_calls.conversation, cfg.limits.max_concurrent_calls.one_way) == (4, 4)
    assert (cfg.limits.max_conversation_s, cfg.limits.max_one_way_call_s, cfg.limits.result_ttl_s) == (3600, 1800, 900)


def test_env_references_are_expanded():
    cfg = parse_config(base(), ENV)
    assert cfg.providers["llm1"].options()["api_key"] == "secret"


def test_missing_env_var_is_error():
    with pytest.raises(ConfigError, match="KEY"):
        parse_config(base(), {})


def test_provider_repr_hides_secrets():
    cfg = parse_config(base(), {"KEY": "SUPERSECRET"})
    assert "SUPERSECRET" not in repr(cfg) and "SUPERSECRET" not in str(cfg.providers)


def test_validation_error_does_not_leak_interpolated_secrets():
    data = base()
    data["providers"]["llm1"] = {"api_key": "${KEY}", "base_url": "http://llm/v1", "model": "m"}
    with pytest.raises(ConfigError) as exc:
        parse_config(data, {"KEY": "SUPERSECRET"})
    assert "SUPERSECRET" not in str(exc.value)
    assert "providers.llm1.type" in str(exc.value)


def test_unknown_keys_are_refused():
    for data in ({"server": {"mode": "cloud"}}, {"history": {}}, {"profiles": {}}, {"limits": {"public_only": False}}):
        with pytest.raises(ConfigError):
            parse_config(data, {})


@pytest.mark.parametrize("urls,expected", [
    (["https://WC.example.com/"], ["https://wc.example.com"]),
    (["https://wc.example.com:443", "https://wc.example.com"], ["https://wc.example.com"]),
    (["http://localhost:8080"], ["http://localhost:8080"]),
])
def test_public_urls_are_canonical(urls, expected):
    assert parse_config({"server": {"public_urls": urls}}, {}).server.public_urls == expected


@pytest.mark.parametrize("url", ["http://wc.example.com", "ftp://x", "https://x?q=1", "https://u:p@x"])
def test_bad_public_urls_are_refused(url):
    with pytest.raises(ConfigError, match="public_urls"):
        parse_config({"server": {"public_urls": [url]}}, {})


@pytest.mark.parametrize("origin", ["*", "http://example.com", "https://x/path", "null", "https://*.x.com"])
def test_bad_cors_origins_are_refused(origin):
    with pytest.raises(ConfigError, match="cors_origins"):
        parse_config({"server": {"cors_origins": [origin]}}, {})


@pytest.mark.parametrize("url", ["javascript:alert(1)", "ftp://x", "https://", "github.com/3gr4m/wristcall", "https://x/a b"])
def test_bad_source_urls_are_refused(url):
    with pytest.raises(ConfigError, match="source_url"):
        parse_config({"server": {"source_url": url}}, {})


def test_source_url_defaults_to_the_project_repository():
    assert parse_config({}, {}).server.source_url == "https://github.com/3gr4m/wristcall"


def test_origins_are_public_urls_then_cors():
    cfg = parse_config({"server": {
        "public_urls": ["https://wc.example.com/sub", "http://localhost:8080"],
        "cors_origins": ["https://app.example.com", "https://wc.example.com"],
    }}, {})
    assert cfg.server.origins() == ["https://wc.example.com", "http://localhost:8080", "https://app.example.com"]


def test_client_ip_header_needs_trusted_proxies():
    with pytest.raises(ConfigError, match="trusted_proxies"):
        parse_config({"server": {"client_ip_header": "X-Forwarded-For"}}, {})
    cfg = parse_config({"server": {"client_ip_header": "X-Forwarded-For", "trusted_proxies": ["172.16.0.0/12"]}}, {})
    assert cfg.server.trusted_proxies == ["172.16.0.0/12"]


def test_fixed_tokens():
    cfg = parse_config({"access": {"tokens": [{"name": "alice", "sha256": SHA.upper(), "admin": True}]}}, {})
    assert (cfg.access.tokens[0].sha256, cfg.access.tokens[0].admin) == (SHA, True)
    for bad in ({"name": "x", "sha256": "abc"}, {"name": "Bad Name", "sha256": SHA}):
        with pytest.raises(ConfigError):
            parse_config({"access": {"tokens": [bad]}}, {})
    with pytest.raises(ConfigError, match="unique"):
        parse_config({"access": {"tokens": [{"name": "a", "sha256": SHA}, {"name": "a", "sha256": "b" * 64}]}}, {})
    with pytest.raises(ConfigError, match="twice"):
        parse_config({"access": {"tokens": [{"name": "a", "sha256": SHA}, {"name": "b", "sha256": SHA}]}}, {})


def test_shared_agents_are_validated():
    agent = {"display_name": "Notes", "call_type": "one-shot", "spec": {
        "stt": {"provider": "stt1"}, "action": {"type": "webhook", "url": "https://h.example/in",
                                                "headers": {"Authorization": "Bearer ${KEY}"}},
    }}
    cfg = parse_config(base(shared_agents={"notes": agent}), ENV)
    notes = cfg.shared_agents["notes"]
    assert notes.spec.action.options()["headers"] == {"Authorization": "Bearer secret"}
    assert "secret" not in repr(notes)
    with pytest.raises(ConfigError, match="tts"):
        parse_config(base(shared_agents={"talk": {"spec": {"stt": {"provider": "stt1"}, "action": {"provider": "llm1"}}}}), ENV)
    with pytest.raises(ConfigError, match="shared_agents"):
        parse_config(base(shared_agents={"Bad Slug": agent}), ENV)


def test_limits_are_validated():
    for limits in ({"max_conversation_s": 10}, {"max_concurrent_calls": {"conversation": 0}}, {"result_ttl_s": 1}):
        with pytest.raises(ConfigError):
            parse_config({"limits": limits}, {})


@pytest.mark.parametrize("section, values", [
    ("vad", {"silence_ms": 0}), ("vad", {"max_turn_ms": 10_000_000}), ("vad", {"threshold": 2}),
    ("timeouts", {"stt_s": 0}), ("timeouts", {"tts_s": 3600}),
])
def test_turn_and_timeout_values_are_bounded(section, values):
    model = {"vad": VadConfig, "timeouts": Timeouts}[section]
    with pytest.raises(ValidationError, match=list(values)[0]):
        model(**values)


def test_load_config_from_file(tmp_path):
    path = tmp_path / "wristcall.yaml"
    path.write_text("server:\n  port: 9000\n", encoding="utf-8")
    assert load_config(path, {}).server.port == 9000
    empty = tmp_path / "empty.yaml"
    empty.write_text("", encoding="utf-8")
    assert load_config(empty, {}).server.port == 8080


def test_load_config_errors(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.yaml")
    bad = tmp_path / "bad.yaml"
    bad.write_text("a: [", encoding="utf-8")
    with pytest.raises(ConfigError, match="invalid YAML"):
        load_config(bad)
    listed = tmp_path / "list.yaml"
    listed.write_text("- a\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="mapping"):
        load_config(listed)
