import json
import time

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from conftest import send_audio, ADMIN_TOKEN, TOKEN, fake_config, fake_resolver, silence, tone
from wristcall.app import create_app
from wristcall.delivery import DeliveryPolicy
from wristcall.providers import ProviderError

AUDIO_IN = {"codec": "pcm16", "sample_rate": 16000, "channels": 1}
DEMO = {"type": "session.start", "protocol": 2, "agent": {"shared": "demo"}, "audio_in": AUDIO_IN}
END = {"type": "session.end"}
HOOK_URL = "https://hooks.example/in"
PUBLIC_IP = "93.184.216.34"
PRIVATE_IP = "10.0.0.5"


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def inline(call_type: str = "one-shot", **spec) -> dict:
    """session.start with the caller's own agent: a fake STT and a webhook (one-way) or the fake voice."""
    if call_type == "conversation":
        body = {"stt": {"provider": "stt"}, "action": {"provider": "llm"}, "tts": {"provider": "tts"}}
    else:
        body = {
            "stt": {"type": "fake_stt", "text": "buy milk"},
            "action": {"type": "webhook", "url": HOOK_URL, "headers": {"Authorization": "Bearer s3cret"}},
        }
    agent = {"call_type": call_type, "display_name": "Mine", "spec": {**body, "vad": {"type": "energy"}, **spec}}
    return {"type": "session.start", "protocol": 2, "agent": agent, "audio_in": AUDIO_IN}


def make_client(resolver=None, **overrides):
    cfg = fake_config(**overrides)
    cfg.limits.custom_endpoint_types.append("fake_stt")
    cfg.limits.max_one_way_call_s = 60  # the lowest allowed
    app = create_app(
        cfg, delivery_policy=DeliveryPolicy(1.0, (0.0, 0.0)), background_grace_s=5.0,
        resolver=resolver or fake_resolver({"hooks.example": [PUBLIC_IP]}),
    )
    with respx.mock(assert_all_called=False) as mock:
        mock.route(host="testserver").pass_through()
        hook = mock.post(HOOK_URL).mock(return_value=httpx.Response(204))
        with TestClient(app) as c:
            c.hook = hook
            yield c


@pytest.fixture
def client():
    yield from make_client()


def expect_close(ws, code: int) -> None:
    with pytest.raises(WebSocketDisconnect) as e:
        ws.receive_text()
    assert e.value.code == code


def expect_fatal(client, first: dict, code: str, token: str = TOKEN) -> dict:
    with client.websocket_connect("/v1/call", headers=auth(token)) as ws:
        ws.send_json(first)
        err = ws.receive_json()
        assert err["type"] == "error" and err["code"] == code and err["fatal"] is True, err
        expect_close(ws, 4400)
    return err


def read_until_agent_end(ws) -> list[str]:
    events = []
    while True:
        m = ws.receive()
        if m.get("bytes"):
            events.append("audio")
            continue
        msg = json.loads(m["text"])
        events.append(msg["type"])
        if msg["type"] == "turn.agent_end":
            return events


def wait_done(client, call_id: str, result_token: str) -> dict:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        r = client.get(f"/v1/calls/{call_id}", headers=auth(result_token))
        assert r.status_code == 200, r.text
        view = r.json()
        if view["status"] not in ("recording", "processing"):
            return view
        time.sleep(0.02)
    raise AssertionError(f"call {call_id} still {view['status']}")


# ---------- REST ----------

def test_health_says_the_protocol_version_and_source(client):
    from wristcall import __version__

    r = client.get("/v1/health")
    assert r.json() == {
        "status": "ok", "protocol": 2, "version": __version__, "source": "https://github.com/3gr4m/wristcall",
    }
    assert r.headers["cache-control"] == "no-store"


def test_health_points_at_the_operators_source_url():
    """A modified server offers its own source (AGPL-3.0, section 13): the operator sets `server.source_url`."""
    for c in make_client(server={"source_url": "https://git.example.com/me/wristcall-fork"}):
        assert c.get("/v1/health").json()["source"] == "https://git.example.com/me/wristcall-fork"


def test_every_response_carries_the_security_headers(client):
    for r in (client.get("/v1/health"), client.get("/v1/agents"), client.get("/nothing-here")):
        csp = r.headers["content-security-policy"]
        assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp and "object-src 'none'" in csp
        assert r.headers["cross-origin-opener-policy"] == "same-origin"
        assert r.headers["cross-origin-resource-policy"] == "same-origin"
        assert r.headers["referrer-policy"] == "no-referrer"
        assert r.headers["x-content-type-options"] == "nosniff"
        assert "set-cookie" not in r.headers


def test_agents_need_a_caller(client):
    assert client.get("/v1/agents").status_code == 401
    assert client.get("/v1/agents", headers=auth("wct_" + "C" * 43)).status_code == 401
    r = client.get("/v1/agents", headers=auth(TOKEN))
    assert r.json() == {
        "agents": [{"slug": "demo", "display_name": "Demo", "icon": "waveform", "color": None,
                    "call_type": "conversation", "turn_end": "auto"}],
        "admin": False,
    }
    assert client.get("/v1/agents", headers=auth(ADMIN_TOKEN)).json()["admin"] is True


def test_providers_are_listed_by_name_and_kind(client):
    assert client.get("/v1/providers").status_code == 401
    assert client.get("/v1/providers", headers=auth(TOKEN)).json() == {"providers": [
        {"name": "stt", "kind": "stt"}, {"name": "llm", "kind": "responder"}, {"name": "tts", "kind": "tts"},
    ]}


def test_removed_endpoints_are_gone(client):
    for path in ("/v1/me", "/v1/agents/demo/history", "/v1/calls", "/v1/push/register", "/docs", "/openapi.json"):
        assert client.get(path, headers=auth(TOKEN)).status_code == 404


def test_broken_provider_fails_at_startup():
    cfg = fake_config(providers={"bad": {"type": "nope"}})
    with pytest.raises(ProviderError):
        create_app(cfg)


# ---------- the call: opening ----------

def test_call_round_trip_with_a_server_agent(client):
    with client.websocket_connect("/v1/call", headers=auth(TOKEN)) as ws:
        ws.send_json(DEMO)
        ready = ws.receive_json()
        assert ready["type"] == "session.ready"
        assert ready["agent"] == {"slug": "demo", "display_name": "Demo", "icon": "waveform", "color": None,
                                  "call_type": "conversation", "turn_end": "auto"}
        assert ready["call_id"].startswith("c_") and len(ready["call_id"]) == 28
        assert "result_token" not in ready
        assert ready["turn_end"] == "auto"
        assert ready["audio_out"] == {"codec": "pcm16", "sample_rate": 16000, "channels": 1}
        send_audio(ws, tone(500) + silence(900))
        events = read_until_agent_end(ws)
        assert events[:2] == ["turn.user_end", "transcript"] and "audio" in events
        ws.send_json(END)
        expect_close(ws, 1000)


def test_call_with_an_inline_conversation_agent(client):
    with client.websocket_connect("/v1/call", headers=auth(TOKEN)) as ws:
        ws.send_json(inline("conversation"))
        ready = ws.receive_json()
        assert ready["agent"]["display_name"] == "Mine" and "slug" not in ready["agent"]
        send_audio(ws, tone(500) + silence(900))
        assert "audio" in read_until_agent_end(ws)
        ws.send_json(END)


def test_client_turn_end_wins_over_the_agent(client):
    with client.websocket_connect("/v1/call", headers=auth(TOKEN)) as ws:
        ws.send_json({**DEMO, "turn_end": "manual"})
        assert ws.receive_json()["turn_end"] == "manual"
        ws.send_json(END)


def test_ws_refuses_a_missing_or_wrong_token_before_reading_anything(client):
    for headers in ({}, auth("wct_" + "C" * 43), auth("not-a-token")):
        with client.websocket_connect("/v1/call", headers=headers) as ws:
            expect_close(ws, 4401)


def test_ws_takes_the_token_from_the_subprotocol(client):
    with client.websocket_connect("/v1/call", subprotocols=["wristcall.v2", f"wristcall.bearer.{TOKEN}"]) as ws:
        assert ws.accepted_subprotocol == "wristcall.v2"
        ws.send_json(DEMO)
        assert ws.receive_json()["type"] == "session.ready"
        ws.send_json(END)


def test_ws_header_path_selects_no_subprotocol(client):
    with client.websocket_connect("/v1/call", headers=auth(TOKEN)) as ws:
        assert ws.accepted_subprotocol is None
        ws.send_json(END)


@pytest.mark.parametrize("origin", ["https://evil.example", "null", "http://localhost:9999", "https://wc.test.evil"])
def test_ws_refuses_another_origin(client, origin):
    with client.websocket_connect("/v1/call", headers={**auth(TOKEN), "Origin": origin}) as ws:
        expect_close(ws, 4403)


def test_ws_accepts_a_listed_origin_and_no_origin(client):
    for headers in (auth(TOKEN), {**auth(TOKEN), "Origin": "https://wc.test"}):
        with client.websocket_connect("/v1/call", headers=headers) as ws:
            ws.send_json(DEMO)
            assert ws.receive_json()["type"] == "session.ready"
            ws.send_json(END)


@pytest.mark.parametrize("first,code", [
    ({**DEMO, "protocol": 1}, "unsupported_protocol"),
    ({**DEMO, "audio_in": {**AUDIO_IN, "sample_rate": 8000}}, "unsupported_audio"),
    ({**DEMO, "agent": {"shared": "nope"}}, "unknown_agent"),
    ({**DEMO, "agent": {"shared": "Bad Slug"}}, "invalid_agent"),
    ({**DEMO, "agent": "demo"}, "bad_message"),
    ({"type": "mute", "muted": True}, "not_started"),
    (inline("conversation", tts=None), "invalid_agent"),
    (inline("one-shot", unknown=1), "invalid_agent"),
])
def test_ws_fatal_opening_errors(client, first, code):
    expect_fatal(client, first, code)


def test_invalid_agent_message_never_quotes_a_value(client):
    start = inline("one-shot")
    start["agent"]["spec"]["action"] = {"type": "webhook", "url": "https://hooks.example/in?key=s3cret"}
    err = expect_fatal(client, start, "invalid_agent")
    assert "s3cret" not in json.dumps(err)


def test_inline_agents_can_be_turned_off():
    for c in make_client(limits={"inline_agents": False}):
        expect_fatal(c, inline("conversation"), "inline_agents_disabled")


def test_custom_endpoint_types_are_enforced(client):
    start = inline("conversation", action={"type": "echo_chat"})
    err = expect_fatal(client, start, "agent_unavailable")
    assert "not allowed" in err["message"]


def test_ws_binary_before_start_is_not_started(client):
    with client.websocket_connect("/v1/call", headers=auth(TOKEN)) as ws:
        ws.send_bytes(b"\x00\x00")
        assert ws.receive_json()["code"] == "not_started"
        expect_close(ws, 4400)


# ---------- addresses ----------

def test_inline_agent_with_an_internal_address_is_refused():
    for c in make_client(resolver=fake_resolver({"hooks.example": [PRIVATE_IP]})):
        err = expect_fatal(c, inline(), "agent_unavailable")
        assert err["reason"] == "url_not_public" and "action" in err["message"]
        assert not c.hook.called


def test_inline_agent_with_http_is_refused(client):
    start = inline()
    start["agent"]["spec"]["action"]["url"] = "http://hooks.example/in"
    assert expect_fatal(client, start, "agent_unavailable")["reason"] == "url_not_public"


def test_inline_callback_address_is_checked_too(client):
    start = inline(callback={"url": "https://10.0.0.9/cb"})
    assert expect_fatal(client, start, "agent_unavailable")["reason"] == "url_not_public"


def test_dns_failure_says_unresolved():
    for c in make_client(resolver=fake_resolver({})):
        assert expect_fatal(c, inline(), "agent_unavailable")["reason"] == "url_unresolved"


def test_server_agents_skip_the_address_rules():
    async def resolver(host: str, port: int) -> list[str]:
        raise AssertionError(f"resolver used for {host}")

    for c in make_client(resolver=resolver):
        with c.websocket_connect("/v1/call", headers=auth(TOKEN)) as ws:
            ws.send_json(DEMO)
            assert ws.receive_json()["type"] == "session.ready"
            ws.send_json(END)


# ---------- one-way calls and their result ----------

def one_way(client, start: dict | None = None, audio: bytes | None = None) -> dict:
    with client.websocket_connect("/v1/call", headers=auth(TOKEN)) as ws:
        ws.send_json(start or inline())
        ready = ws.receive_json()
        assert ready["type"] == "session.ready", ready
        send_audio(ws, tone(500) if audio is None else audio)
        ws.send_json(END)
        expect_close(ws, 1000)
    return ready


def test_one_shot_records_until_hang_up_and_delivers(client):
    ready = one_way(client)
    assert ready["turn_end"] == "manual" and len(ready["result_token"]) == 43
    view = wait_done(client, ready["call_id"], ready["result_token"])
    assert {k: view[k] for k in ("id", "status", "text", "attempts", "last_http_status", "error", "call_type")} == {
        "id": ready["call_id"], "status": "delivered", "text": "buy milk", "attempts": 1, "last_http_status": 204,
        "error": None, "call_type": "one-shot",
    }
    sent = client.hook.calls.last.request
    assert sent.headers["authorization"] == "Bearer s3cret" and sent.headers["idempotency-key"] == ready["call_id"]
    body = json.loads(sent.content)
    assert (body["event"], body["call_id"], body["text"]) == ("call.completed", ready["call_id"], "buy milk")
    assert body["agent"] == {"slug": None, "display_name": "Mine"}


def test_result_needs_its_own_token(client):
    ready = one_way(client)
    wait_done(client, ready["call_id"], ready["result_token"])
    for headers in ({}, auth(TOKEN), auth("x" * 43)):
        r = client.get(f"/v1/calls/{ready['call_id']}", headers=headers)
        assert r.status_code == 404 and r.json() == {"error": "not_found"}
    assert client.get("/v1/calls/c_nope", headers=auth(ready["result_token"])).status_code == 404


def test_silent_one_way_call_is_empty(client):
    ready = one_way(client, audio=silence(500))
    assert wait_done(client, ready["call_id"], ready["result_token"])["status"] == "empty"
    assert not client.hook.called


def test_failed_delivery_keeps_the_text(client):
    client.hook.mock(return_value=httpx.Response(500))
    ready = one_way(client)
    view = wait_done(client, ready["call_id"], ready["result_token"])
    assert (view["status"], view["error"], view["text"], view["attempts"]) == ("failed", "delivery_failed", "buy milk", 3)


def test_one_way_call_is_delivered_after_a_dropped_connection(client):
    with client.websocket_connect("/v1/call", headers=auth(TOKEN)) as ws:
        ws.send_json(inline("monologue"))
        ready = ws.receive_json()
        send_audio(ws, tone(500))
    assert wait_done(client, ready["call_id"], ready["result_token"])["status"] == "delivered"


# ---------- limits ----------

def wait_until(check, timeout_s: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_s
    while not check():
        if time.monotonic() > deadline:
            raise AssertionError("timed out")
        time.sleep(0.01)


def test_busy_when_conversations_are_at_the_limit():
    for c in make_client(limits={"max_concurrent_calls": {"conversation": 1}}):
        with c.websocket_connect("/v1/call", headers=auth(TOKEN)) as first:
            first.send_json(DEMO)
            assert first.receive_json()["type"] == "session.ready"
            assert expect_fatal(c, DEMO, "busy")["message"].startswith("This server is busy")
            first.send_json(END)
        wait_until(lambda: c.app.state.call_slots.active()["conversation"] == 0)
        with c.websocket_connect("/v1/call", headers=auth(TOKEN)) as again:
            again.send_json(DEMO)
            assert again.receive_json()["type"] == "session.ready"
            again.send_json(END)


def test_slot_is_released_when_the_client_drops(client):
    with client.websocket_connect("/v1/call", headers=auth(TOKEN)) as ws:
        ws.send_json(DEMO)
        ws.receive_json()
    wait_until(lambda: client.app.state.call_slots.active() == {"conversation": 0, "one_way": 0})
