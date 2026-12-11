"""Server agents edited from the web app (admin tokens), the private allowlist per caller, callbacks and limits."""

import json
import os
import stat
import time

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from conftest import ADMIN_TOKEN, TOKEN, fake_config, fake_resolver, send_audio, silence, tone
from wristcall import app as app_module
from wristcall.app import create_app
from wristcall.config import ConfigError, parse_config
from wristcall.delivery import DeliveryPolicy

AUDIO = {"codec": "pcm16", "sample_rate": 16000, "channels": 1}
PUBLIC_IP = "93.184.216.34"
TARGET = "100.64.0.10"
HOOK = "https://hooks.example/in"
SECRET = "sk-SUPERSECRET"


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def start(agent: dict) -> dict:
    return {"type": "session.start", "protocol": 2, "agent": agent, "audio_in": AUDIO}


def private_agent(call_type="one-shot") -> dict:
    return {"call_type": call_type, "spec": {
        "stt": {"type": "fake_stt", "text": "buy milk"},
        "action": {"type": "webhook", "url": f"http://{TARGET}:8787/hook", "headers": {"Authorization": f"Bearer {SECRET}"}},
        "vad": {"type": "energy"},
    }}


def make(**overrides):
    cfg = fake_config(**overrides)
    cfg.limits.custom_endpoint_types.append("fake_stt")
    app = create_app(cfg, resolver=fake_resolver({"hooks.example": [PUBLIC_IP]}),
                     delivery_policy=DeliveryPolicy(1.0, (0.0, 0.0)), background_grace_s=5.0)
    with respx.mock(assert_all_called=False) as router:
        router.route(host="testserver").pass_through()
        c_hook = router.post(HOOK).mock(return_value=httpx.Response(204))
        private = router.post(f"http://{TARGET}:8787/hook").mock(return_value=httpx.Response(204))
        with TestClient(app) as c:
            c.hook, c.private = c_hook, private
            yield c


@pytest.fixture
def client():
    yield from make(network={"allow_private": [{"target": f"{TARGET}:8787"}]})


def expect_fatal(c, first, code, token=TOKEN):
    with c.websocket_connect("/v1/call", headers=auth(token)) as ws:
        ws.send_json(first)
        err = ws.receive_json()
        assert err["code"] == code and err["fatal"], err
    return err


def open_one_way(c, agent, token=TOKEN) -> dict:
    with c.websocket_connect("/v1/call", headers=auth(token)) as ws:
        ws.send_json(start(agent))
        ready = ws.receive_json()
        assert ready["type"] == "session.ready", ready
        send_audio(ws, tone(400))
        ws.send_json({"type": "session.end"})
    return ready


def wait_final(c, ready) -> dict:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        view = c.get(f"/v1/calls/{ready['call_id']}", headers=auth(ready["result_token"])).json()
        if view["status"] not in ("recording", "processing"):
            return view
        time.sleep(0.02)
    raise AssertionError("not final")


# ---------- allowlist ----------

def test_fixed_tokens_reach_an_entry_without_callers(client):
    ready = open_one_way(client, private_agent())
    assert wait_final(client, ready)["status"] == "delivered"
    assert client.private.called


def test_paired_callers_do_not_reach_an_entry_without_callers(client):
    token = client.post("/v1/pair", json={"code": client.app.state.codes.issue("w", 600).code}).json()["token"]
    err = expect_fatal(client, start(private_agent()), "agent_unavailable", token=token)
    assert err["reason"] == "url_not_public"
    assert not client.private.called


def test_callers_list_scopes_an_entry():
    entry = {"target": f"{TARGET}:8787", "callers": ["fixed:admin"]}
    for c in make(network={"allow_private": [entry]}):
        assert expect_fatal(c, start(private_agent()), "agent_unavailable")["reason"] == "url_not_public"
        assert wait_final(c, open_one_way(c, private_agent(), token=ADMIN_TOKEN))["status"] == "delivered"


def test_a_cloud_caller_outside_the_scope_is_refused():
    from wristcall.netguard import NONE

    cfg = fake_config(network={"allow_private": [{"target": f"{TARGET}:8787", "callers": ["cloud:acct_owner"]}]})
    assert cfg.network.allowlist_for("cloud:acct_stranger") == NONE
    assert cfg.network.allowlist_for("cloud:acct_owner")
    assert cfg.network.allowlist_for("fixed:alice") == NONE


def test_callback_to_a_private_address_follows_the_same_rule(client):
    token = client.post("/v1/pair", json={"code": client.app.state.codes.issue("w", 600).code}).json()["token"]
    agent = private_agent()
    agent["spec"]["action"] = {"type": "webhook", "url": HOOK}
    agent["spec"]["callback"] = {"url": f"http://{TARGET}:8787/hook"}
    assert expect_fatal(client, start(agent), "agent_unavailable", token=token)["reason"] == "url_not_public"


@pytest.mark.parametrize("target", [
    "0.0.0.0/0", "::/0", "127.0.0.1", "127.0.0.0/8", "::1", "169.254.169.254", "fe80::1", "0.0.0.0", "10.0.0.0/0",
    "100.64.0.0/1",  # contains loopback
])
def test_forbidden_allowlist_targets(target):
    with pytest.raises(ConfigError, match="target"):
        parse_config({"network": {"allow_private": [{"target": target}]}}, {})


@pytest.mark.parametrize("callers", [["alice"], ["fixed:"], ["admin:x"], ["cloud:a b"]])
def test_bad_callers(callers):
    with pytest.raises(ConfigError, match="callers"):
        parse_config({"network": {"allow_private": [{"target": "10.0.0.1", "callers": callers}]}}, {})


def test_good_targets_parse():
    cfg = parse_config({"network": {"allow_private": [
        {"target": "100.64.0.10:8787"}, {"target": "192.168.1.0/24"}, {"target": "[fd00::1]:8080"}, {"target": "fd00::/64"},
    ]}}, {})
    assert len(cfg.network.allow_private) == 4


# ---------- server agents from the web app ----------

AGENT = {"display_name": "Notes", "icon": "note.text", "color": "teal", "call_type": "one-shot", "spec": {
    "stt": {"type": "fake_stt", "text": "buy milk"},
    "action": {"type": "webhook", "url": HOOK, "headers": {"Authorization": f"Bearer {SECRET}"}},
    "vad": {"type": "energy"},
}}


def test_only_admins_edit(client):
    assert client.put("/v1/agents/notes", json=AGENT).status_code == 401
    r = client.put("/v1/agents/notes", json=AGENT, headers=auth(TOKEN))
    assert r.status_code == 403 and r.json()["error"] == "forbidden"
    assert client.get("/v1/agents/demo", headers=auth(TOKEN)).status_code == 403
    assert client.delete("/v1/agents/notes", headers=auth(TOKEN)).status_code == 403


def test_admin_saves_reads_redacted_and_deletes(client):
    r = client.put("/v1/agents/notes", json=AGENT, headers=auth(ADMIN_TOKEN))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["source"] == "data" and body["spec"]["action"]["headers"] == {"Authorization": "***"}
    assert SECRET not in r.text
    path = client.app.state.config.server.data_dir / "agents.json"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    listed = client.get("/v1/agents", headers=auth(TOKEN)).json()["agents"]
    assert [a["slug"] for a in listed] == ["demo", "notes"]
    # *** keeps the stored secret
    edited = json.loads(json.dumps(body))
    edited.pop("slug"), edited.pop("source")
    edited["display_name"] = "Notes 2"
    assert client.put("/v1/agents/notes", json=edited, headers=auth(ADMIN_TOKEN)).status_code == 200
    stored = client.app.state.server_agents.get("notes")
    assert stored.agent.spec.action.options()["headers"]["Authorization"] == f"Bearer {SECRET}"
    assert stored.editor == "fixed:admin" and stored.agent.display_name == "Notes 2"
    # and the agent is callable by anyone authorized
    ready = open_one_way(client, {"shared": "notes"})
    assert wait_final(client, ready)["status"] == "delivered"
    assert client.delete("/v1/agents/notes", headers=auth(ADMIN_TOKEN)).status_code == 204
    assert client.get("/v1/agents/notes", headers=auth(ADMIN_TOKEN)).status_code == 404


def test_an_agent_loses_private_reach_when_its_admin_token_goes(client):
    private = json.loads(json.dumps(AGENT))
    private["spec"]["action"]["url"] = f"http://{TARGET}:8787/hook"
    assert client.put("/v1/agents/notes", json=private, headers=auth(ADMIN_TOKEN)).status_code == 200
    assert wait_final(client, open_one_way(client, {"shared": "notes"}))["status"] == "delivered"
    calls = client.private.call_count
    # The operator demotes the admin token, then removes it: the saved agent keeps no private reach.
    access = client.app.state.config.access
    admin = next(t for t in access.tokens if t.admin)
    admin.admin = False
    err = expect_fatal(client, start({"shared": "notes"}), "agent_unavailable")
    assert err["reason"] == "url_not_public"
    access.tokens.remove(admin)
    assert expect_fatal(client, start({"shared": "notes"}), "agent_unavailable")["reason"] == "url_not_public"
    assert client.private.call_count == calls


def test_check_warns_about_agents_of_a_removed_admin(client):
    from wristcall.cli import orphaned_agents

    cfg = client.app.state.config
    assert client.put("/v1/agents/notes", json=AGENT, headers=auth(ADMIN_TOKEN)).status_code == 200
    assert orphaned_agents(cfg) == []
    cfg.access.tokens = [t for t in cfg.access.tokens if not t.admin]
    assert orphaned_agents(cfg) == ["notes"]


def test_env_references_are_refused_from_the_web_app(client):
    bad = json.loads(json.dumps(AGENT))
    bad["spec"]["action"]["headers"]["Authorization"] = "Bearer ${OPENAI_API_KEY}"
    r = client.put("/v1/agents/notes", json=bad, headers=auth(ADMIN_TOKEN))
    assert r.status_code == 400 and "${VAR}" in r.json()["message"]


def test_placeholder_without_a_stored_secret_is_refused(client):
    bad = json.loads(json.dumps(AGENT))
    bad["spec"]["action"]["headers"]["Authorization"] = "***"
    assert client.put("/v1/agents/notes", json=bad, headers=auth(ADMIN_TOKEN)).status_code == 400


def test_config_agents_are_read_only(client):
    r = client.get("/v1/agents/demo", headers=auth(ADMIN_TOKEN))
    assert r.status_code == 200 and r.json()["source"] == "config"
    assert client.put("/v1/agents/demo", json=AGENT, headers=auth(ADMIN_TOKEN)).status_code == 403
    assert client.delete("/v1/agents/demo", headers=auth(ADMIN_TOKEN)).status_code == 403


def test_web_app_agents_follow_the_address_rules_of_their_editor():
    private = json.loads(json.dumps(AGENT))
    private["spec"]["action"]["url"] = f"http://{TARGET}:8787/hook"
    for c in make():   # no allowlist
        r = c.put("/v1/agents/notes", json=private, headers=auth(ADMIN_TOKEN))
        assert r.status_code == 400 and r.json()["reason"] == "url_not_public"
    entry = {"target": f"{TARGET}:8787", "callers": ["fixed:admin"]}
    for c in make(network={"allow_private": [entry]}):
        assert c.put("/v1/agents/notes", json=private, headers=auth(ADMIN_TOKEN)).status_code == 200
        # Any caller may call it; its address is reached with the editor's allowlist, not the caller's.
        ready = open_one_way(c, {"shared": "notes"}, token=TOKEN)
        assert wait_final(c, ready)["status"] == "delivered" and c.private.called


def test_bad_agents_are_400(client):
    for body in ({"spec": {}}, {**AGENT, "color": "magenta"}, {**AGENT, "extra": 1}, [], "x"):
        assert client.put("/v1/agents/notes", json=body, headers=auth(ADMIN_TOKEN)).status_code == 400
    assert client.put("/v1/agents/Bad", json=AGENT, headers=auth(ADMIN_TOKEN)).status_code == 400
    unknown = json.loads(json.dumps(AGENT))
    unknown["spec"]["stt"] = {"provider": "nope"}
    assert client.put("/v1/agents/notes", json=unknown, headers=auth(ADMIN_TOKEN)).status_code == 400
    r = client.put("/v1/agents/notes", content=json.dumps(AGENT), headers={**auth(ADMIN_TOKEN), "Content-Type": "text/plain"})
    assert r.status_code == 415
    assert client.put("/v1/agents/notes", content=b"x" * 17_000, headers={**auth(ADMIN_TOKEN), "Content-Type": "application/json"}).status_code == 413


# ---------- callback ----------

def test_conversation_callback_gets_the_entries(client):
    agent = {"call_type": "conversation", "spec": {
        "stt": {"provider": "stt"}, "action": {"provider": "llm"}, "tts": {"provider": "tts"}, "vad": {"type": "energy"},
        "callback": {"url": HOOK, "headers": {"X-Key": "k"}},
    }}
    with client.websocket_connect("/v1/call", headers=auth(TOKEN)) as ws:
        ws.send_json(start(agent))
        ready = ws.receive_json()
        send_audio(ws, tone(500) + silence(900))
        while ws.receive().get("text", "").find("turn.agent_end") < 0:
            pass
        ws.send_json({"type": "session.end"})
    deadline = time.monotonic() + 5
    while not client.hook.called and time.monotonic() < deadline:
        time.sleep(0.02)
    sent = client.hook.calls.last.request
    body = json.loads(sent.content)
    assert body["event"] == "call.completed" and body["call_id"] == ready["call_id"]
    assert [e["role"] for e in body["entries"]] == ["user", "agent"] and body["entries"][0]["text"] == "hi"
    assert sent.headers["x-key"] == "k" and sent.headers["idempotency-key"] == ready["call_id"]


def test_silent_call_sends_no_callback(client):
    agent = {"call_type": "conversation", "spec": {
        "stt": {"provider": "stt"}, "action": {"provider": "llm"}, "tts": {"provider": "tts"}, "vad": {"type": "energy"},
        "callback": {"url": HOOK},
    }}
    with client.websocket_connect("/v1/call", headers=auth(TOKEN)) as ws:
        ws.send_json(start(agent))
        ws.receive_json()
        ws.send_json({"type": "session.end"})
    time.sleep(0.2)
    assert not client.hook.called


# ---------- limits ----------

DEMO = start({"shared": "demo"})


def test_per_caller_concurrency_counts_from_the_handshake():
    for c in make(limits={"per_caller": {"concurrent_calls": 1}}):
        with c.websocket_connect("/v1/call", headers=auth(TOKEN)):   # authenticated, nothing sent yet
            with c.websocket_connect("/v1/call", headers=auth(TOKEN)) as second:
                err = second.receive_json()
                assert err["code"] == "busy" and err["fatal"]
            with c.websocket_connect("/v1/call", headers=auth(ADMIN_TOKEN)) as other:   # another caller
                other.send_json(DEMO)
                assert other.receive_json()["type"] == "session.ready"
                other.send_json({"type": "session.end"})


def test_calls_per_hour():
    for c in make(limits={"per_caller": {"calls_per_hour": 2}}):
        for _ in range(2):
            with c.websocket_connect("/v1/call", headers=auth(TOKEN)) as ws:
                ws.send_json(DEMO)
                ws.receive_json()
                ws.send_json({"type": "session.end"})
        with c.websocket_connect("/v1/call", headers=auth(TOKEN)) as ws:
            assert ws.receive_json()["code"] == "rate_limited"


def test_reserved_slot_for_fixed_tokens():
    for c in make(limits={"max_concurrent_calls": {"conversation": 1, "reserved_for_fixed": 1}}):
        token = c.post("/v1/pair", json={"code": c.app.state.codes.issue("w", 600).code}).json()["token"]
        assert expect_fatal(c, DEMO, "busy", token=token)
        with c.websocket_connect("/v1/call", headers=auth(TOKEN)) as ws:
            ws.send_json(DEMO)
            assert ws.receive_json()["type"] == "session.ready"
            ws.send_json({"type": "session.end"})


def test_there_is_no_minutes_quota():
    with pytest.raises(ConfigError):
        fake_config(limits={"per_caller": {"minutes_per_day": 1}})


def frames_until_close(ws) -> tuple[list[dict], int]:
    seen = []
    with pytest.raises(WebSocketDisconnect) as e:
        while True:
            seen.append(ws.receive_json())
    return seen, e.value.code


def test_audio_frames_must_be_whole_samples_up_to_16_kib(client):
    for frame in (b"\x00" * 3, b"\x00" * (16 * 1024 + 2)):
        with client.websocket_connect("/v1/call", headers=auth(TOKEN)) as ws:
            ws.send_json(DEMO)
            ws.receive_json()
            ws.send_bytes(frame)
            seen, code = frames_until_close(ws)
            assert seen[-1]["code"] == "bad_message" and code == 4400


def test_audio_faster_than_twice_real_time_is_cut(client):
    with client.websocket_connect("/v1/call", headers=auth(TOKEN)) as ws:
        ws.send_json(start({"call_type": "one-shot", "spec": {
            "stt": {"type": "fake_stt"}, "action": {"type": "webhook", "url": HOOK}, "vad": {"type": "energy"},
        }}))
        ws.receive_json()
        for _ in range(45):
            ws.send_bytes(b"\x00" * 16_000)   # 720 KB at once: more than 2x real time over 10 s
        seen, code = frames_until_close(ws)
        assert seen[-1]["code"] == "audio_flood" and code == 4400


def test_text_frames_over_64_kib_end_the_call(client):
    with client.websocket_connect("/v1/call", headers=auth(TOKEN)) as ws:
        ws.send_json(DEMO)
        ws.receive_json()
        ws.send_text("x" * (64 * 1024 + 1))
        seen, code = frames_until_close(ws)
        assert seen[-1]["code"] == "bad_message" and code == 4400


def test_idle_calls_are_closed(monkeypatch):
    for c in make(limits={"idle_s": 10}):
        monkeypatch.setattr(c.app.state.config.limits, "idle_s", 0.2)
        with c.websocket_connect("/v1/call", headers=auth(TOKEN)) as ws:
            ws.send_json(DEMO)
            ws.receive_json()
            seen, code = frames_until_close(ws)
            assert seen[-1]["code"] == "idle" and code == 4400


def test_a_stored_secret_never_goes_to_a_new_address(client):
    assert client.put("/v1/agents/notes", json=AGENT, headers=auth(ADMIN_TOKEN)).status_code == 200
    moved = client.get("/v1/agents/notes", headers=auth(ADMIN_TOKEN)).json()
    moved.pop("slug"), moved.pop("source")
    moved["spec"]["action"]["url"] = "https://attacker.example/in"   # headers still "***"
    r = client.put("/v1/agents/notes", json=moved, headers=auth(ADMIN_TOKEN))
    assert r.status_code == 400 and "***" in r.json()["message"]
    stored = client.app.state.server_agents.get("notes")
    assert stored.agent.spec.action.options()["url"] == HOOK


def test_too_many_control_messages_end_the_call(client):
    with client.websocket_connect("/v1/call", headers=auth(TOKEN)) as ws:
        ws.send_json(DEMO)
        ws.receive_json()
        for _ in range(60):
            ws.send_text("{}")
        seen, code = frames_until_close(ws)
        assert seen[-1]["code"] == "bad_message" and seen[-1]["fatal"] and code == 4400


def test_one_way_processing_holds_the_callers_slot(client, monkeypatch):
    import asyncio

    from wristcall.oneway import OneWayCall

    gate = asyncio.Event()
    original = OneWayCall.finish

    async def slow_finish(self):
        await asyncio.wait_for(gate.wait(), 5)
        return await original(self)

    monkeypatch.setattr(OneWayCall, "finish", slow_finish)
    limits = client.app.state.caller_limits
    open_one_way(client, {"call_type": "one-shot", "spec": {
        "stt": {"type": "fake_stt"}, "action": {"type": "webhook", "url": HOOK}, "vad": {"type": "energy"},
    }})
    assert limits._open.get("fixed:alice") == 1   # still processing after hang-up
    client.portal.call(gate.set)
    deadline = time.monotonic() + 5
    while limits._open.get("fixed:alice") and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not limits._open.get("fixed:alice")
