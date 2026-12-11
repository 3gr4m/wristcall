import hashlib
import re

import yaml
from typer.testing import CliRunner

from wristcall import cli
from wristcall.config import parse_config

runner = CliRunner()


def write_config(tmp_path, **server):
    data = {
        "server": {"data_dir": str(tmp_path / "data"), **server},
        "providers": {"stt": {"type": "fake_stt"}, "llm": {"type": "echo_chat"}, "tts": {"type": "tone_tts"}},
    }
    path = tmp_path / "wristcall.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_serve_options(tmp_path, monkeypatch):
    captured = {}
    monkeypatch.setattr(cli.uvicorn, "run", lambda app, **kw: captured.update(kw))
    r = runner.invoke(cli.app, ["serve", "-c", str(write_config(tmp_path))])
    assert r.exit_code == 0, r.output
    assert (captured["host"], captured["port"]) == ("127.0.0.1", 8080)
    assert captured["ws_ping_interval"] == 20.0 and captured["ws_ping_timeout"] == 20.0
    # Client addresses come only from server.trusted_proxies; no access log (paths and addresses).
    assert captured["proxy_headers"] is False and captured["access_log"] is False
    assert captured["ws_max_size"] == 64 * 1024 and captured["server_header"] is False


def test_serve_warns_when_listening_outside_loopback_without_https(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(cli.uvicorn, "run", lambda app, **kw: None)
    with caplog.at_level("WARNING"):
        runner.invoke(cli.app, ["serve", "-c", str(write_config(tmp_path)), "--host", "0.0.0.0"])
    assert "put TLS in front" in caplog.text
    cfg = parse_config({"server": {"public_urls": ["https://wc.example.com"]}}, {})
    assert cli.warnings_for(cfg, "0.0.0.0") == [] and cli.warnings_for(parse_config({}, {}), "127.0.0.1") == []


def test_bad_config_exits_2(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("server: {mode: cloud}\n", encoding="utf-8")
    assert runner.invoke(cli.app, ["check", "-c", str(bad)]).exit_code == 2


def test_check_reports_a_valid_config(tmp_path):
    r = runner.invoke(cli.app, ["check", "-c", str(write_config(tmp_path))])
    assert r.exit_code == 0 and "config ok: 0 fixed token(s), 3 provider(s), 0 server agent(s)" in r.output


def test_serve_with_unknown_provider_type_exits_2(tmp_path, monkeypatch):
    called = []
    monkeypatch.setattr(cli.uvicorn, "run", lambda app, **kw: called.append(app))
    cfg = write_config(tmp_path)
    data = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    data["providers"]["stt"]["type"] = "openai_sttt"
    cfg.write_text(yaml.safe_dump(data), encoding="utf-8")
    r = runner.invoke(cli.app, ["serve", "-c", str(cfg)])
    assert r.exit_code == 2, r.output
    assert "config error" in r.output and "openai_sttt" in r.output
    assert called == []


def test_token_new_prints_a_token_and_its_config_line():
    r = runner.invoke(cli.app, ["token", "new", "--name", "alice", "--admin"])
    assert r.exit_code == 0, r.output
    token = re.search(r"(wct_[A-Za-z0-9_-]{43})", r.output).group(1)
    digest = hashlib.sha256(token.encode()).hexdigest()
    line = re.search(r"- (\{name: alice.*\})", r.output).group(1)
    assert line == f'{{name: alice, sha256: "{digest}", admin: true}}'
    cfg = parse_config({"access": {"tokens": [yaml.safe_load(line)]}}, {})
    assert cfg.access.tokens[0].admin is True
    plain = runner.invoke(cli.app, ["token", "new", "--name", "watch"]).output
    assert "admin" not in re.search(r"- (\{name: watch.*\})", plain).group(1)


def test_token_new_refuses_a_bad_name():
    assert runner.invoke(cli.app, ["token", "new", "--name", "Bad Name"]).exit_code == 2


def config_with(tmp_path, **data):
    path = write_config(tmp_path)
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    for key, value in data.items():
        loaded[key] = {**loaded.get(key, {}), **value}
    path.write_text(yaml.safe_dump(loaded), encoding="utf-8")
    return path


def test_pair_prints_a_code_a_link_and_a_qr(tmp_path):
    cfg = config_with(tmp_path, server={"public_urls": ["https://wc.example.test"]})
    r = runner.invoke(cli.app, ["pair", "-c", str(cfg), "--name", "Watch", "--ttl", "5m"])
    assert r.exit_code == 0, r.output
    code = re.search(r"^Pairing code: ([0-9A-Z]{5})-([0-9A-Z]{5})$", r.output, re.M)
    assert code
    assert f"Link: https://wc.example.test/#pair={code.group(1)}{code.group(2)}" in r.output
    assert "For: Watch. Valid until" in r.output and "(5 min)" in r.output
    assert "█" in r.output or "▀" in r.output or "▄" in r.output  # the QR code
    otp = (tmp_path / "data" / "otp.json").read_text()
    assert code.group(1) + code.group(2) not in otp


def test_pair_without_public_urls_prints_only_the_code(tmp_path):
    r = runner.invoke(cli.app, ["pair", "-c", str(write_config(tmp_path))])
    assert r.exit_code == 0 and "Link:" not in r.output and "No server.public_urls" in r.output


def test_pair_refuses_a_bad_ttl_and_pairing_off(tmp_path):
    assert runner.invoke(cli.app, ["pair", "-c", str(write_config(tmp_path)), "--ttl", "20m"]).exit_code == 2
    off = config_with(tmp_path, access={"pairing": False})
    r = runner.invoke(cli.app, ["pair", "-c", str(off)])
    assert r.exit_code == 1 and "pairing is off" in r.output


def test_pair_stops_at_five_pending_codes(tmp_path):
    cfg = write_config(tmp_path)
    for _ in range(5):
        assert runner.invoke(cli.app, ["pair", "-c", str(cfg)]).exit_code == 0
    r = runner.invoke(cli.app, ["pair", "-c", str(cfg)])
    assert r.exit_code == 1 and "already pending" in r.output


def test_tokens_list_and_revoke(tmp_path):
    from wristcall.store import PairedTokens

    cfg = config_with(tmp_path, access={"tokens": [{"name": "me", "sha256": "a" * 64, "admin": True}]})
    _, record = PairedTokens(tmp_path / "data").add("Watch", max_tokens=50)
    out = runner.invoke(cli.app, ["tokens", "-c", str(cfg)]).output
    assert "fixed   me  (admin)" in out and f"paired  {record.id}  Watch" in out and "a" * 64 not in out
    r = runner.invoke(cli.app, ["tokens", "revoke", record.id, "-c", str(cfg)])
    assert r.exit_code == 0 and f"revoked {record.id}" in r.output
    assert record.id not in runner.invoke(cli.app, ["tokens", "-c", str(cfg)]).output
    assert runner.invoke(cli.app, ["tokens", "revoke", record.id, "-c", str(cfg)]).exit_code == 1


def test_check_lists_the_clouds_key_ids(tmp_path):
    import httpx
    import respx

    cfg = config_with(tmp_path, server={"public_urls": ["https://wc.example.test"]},
                      cloud={"issuer": "https://cloud.test", "server_id": "srv_abcdefghijklmnop"})
    with respx.mock() as router:
        router.get("https://cloud.test/.well-known/openid-configuration").mock(return_value=httpx.Response(
            200, json={"issuer": "https://cloud.test", "jwks_uri": "https://cloud.test/keys"}))
        router.get("https://cloud.test/keys").mock(return_value=httpx.Response(200, json={"keys": [
            {"kty": "EC", "crv": "P-256", "x": "f83OJ3D2xF1Bg8vub9tLe1gHMzV76e8Tus9uPHvRVEU",
             "y": "x_FEzRu9m36HLN_tue659LNpXW6pCyStikYjKIWI5a0", "kid": "e1", "alg": "ES256", "use": "sig"},
        ]}))
        r = runner.invoke(cli.app, ["check", "-c", str(cfg)])
    assert r.exit_code == 0, r.output
    assert "key ids e1" in r.output
