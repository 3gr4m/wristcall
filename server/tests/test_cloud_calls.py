"""Calls authorized by the Cloud: a single-use, signed call token checked against the Cloud's keys."""

import time

import httpx
import jwt
import pytest
import respx
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from wristcall_common.call_token import TYP, call_claims
from wristcall_common.ids import new_call_id

from conftest import send_audio, fake_config, silence, tone
from wristcall.app import create_app
from wristcall.config import ConfigError, parse_config

CLOUD = "https://cloud.test"
SRV = "srv_abcdefghijklmnop"
SERVER = "https://wc.test"
AUDIO = {"codec": "pcm16", "sample_rate": 16000, "channels": 1}
DEMO = {"type": "session.start", "protocol": 2, "agent": {"shared": "demo"}, "audio_in": AUDIO}


class Cloud:
    def __init__(self, router: respx.Router) -> None:
        from cryptography.hazmat.primitives.asymmetric import ec

        self.key = ec.generate_private_key(ec.SECP256R1())
        jwk = jwt.algorithms.ECAlgorithm.to_jwk(self.key.public_key(), as_dict=True)
        jwk.update(kid="e1", alg="ES256", use="sig")
        self.discovery = router.get(f"{CLOUD}/.well-known/openid-configuration").mock(
            return_value=httpx.Response(200, json={"issuer": CLOUD, "jwks_uri": f"{CLOUD}/keys"})
        )
        self.jwks = router.get(f"{CLOUD}/keys").mock(return_value=httpx.Response(200, json={"keys": [jwk]}))

    def token(self, **over) -> str:
        body = call_claims(issuer=CLOUD, audience=SERVER, server_id=SRV, subject="acct_1", call_id=new_call_id(),
                           agent=over.pop("agent", "shared:demo"), max_s=over.pop("max_s", 600))
        body.update(over)
        return jwt.encode(body, self.key, algorithm="ES256", headers={"kid": "e1", "typ": TYP})


@pytest.fixture
def setup():
    cfg = fake_config(cloud={"issuer": CLOUD, "server_id": SRV})
    with respx.mock(assert_all_called=False) as router:
        router.route(host="testserver").pass_through()
        cloud = Cloud(router)
        with TestClient(create_app(cfg)) as c:
            yield c, cloud


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def expect_close(ws, code: int) -> None:
    with pytest.raises(WebSocketDisconnect) as e:
        ws.receive_text()
    assert e.value.code == code


def test_a_call_token_reads_agents_without_being_spent(setup):
    c, cloud = setup
    token = cloud.token()
    for _ in range(2):
        assert c.get("/v1/agents", headers=auth(token)).json()["admin"] is False
        assert c.get("/v1/providers", headers=auth(token)).status_code == 200
    with c.websocket_connect("/v1/call", headers=auth(token)) as ws:
        ws.send_json(DEMO)
        assert ws.receive_json()["type"] == "session.ready"
        ws.send_json({"type": "session.end"})


def test_a_call_token_opens_one_call_with_the_clouds_call_id(setup):
    c, cloud = setup
    token = cloud.token()
    call_id = jwt.decode(token, options={"verify_signature": False})["call"]
    with c.websocket_connect("/v1/call", subprotocols=["wristcall.v2", f"wristcall.bearer.{token}"]) as ws:
        ws.send_json(DEMO)
        ready = ws.receive_json()
        assert ready["call_id"] == call_id
        send_audio(ws, tone(500) + silence(900))
        ws.send_json({"type": "session.end"})
    with c.websocket_connect("/v1/call", headers=auth(token)) as again:
        expect_close(again, 4401)
    assert c.get("/v1/agents", headers=auth(token)).status_code == 401


def test_a_token_for_a_shared_agent_must_call_that_agent(setup):
    c, cloud = setup
    with c.websocket_connect("/v1/call", headers=auth(cloud.token(agent="shared:other"))) as ws:
        ws.send_json(DEMO)
        err = ws.receive_json()
        assert err["code"] == "invalid_agent" and err["fatal"] is True
        expect_close(ws, 4400)


def test_a_token_for_an_account_agent_cannot_call_a_server_agent(setup):
    c, cloud = setup
    with c.websocket_connect("/v1/call", headers=auth(cloud.token(agent="ag_1"))) as ws:
        ws.send_json(DEMO)
        err = ws.receive_json()
        assert err["code"] == "invalid_agent" and err["fatal"] is True
        expect_close(ws, 4400)


def test_a_token_for_an_account_agent_calls_inline(setup):
    c, cloud = setup
    start = {**DEMO, "agent": {"call_type": "conversation", "spec": {
        "stt": {"provider": "stt"}, "action": {"provider": "llm"}, "tts": {"provider": "tts"}, "vad": {"type": "energy"},
    }}}
    with c.websocket_connect("/v1/call", headers=auth(cloud.token(agent="ag_1"))) as ws:
        ws.send_json(start)
        assert ws.receive_json()["type"] == "session.ready"
        ws.send_json({"type": "session.end"})


@pytest.mark.parametrize("over", [
    {"aud": "https://other.test"}, {"aud": [SERVER]}, {"srv": "srv_bbbbbbbbbbbbbbbb"}, {"iss": "https://evil.test"},
    {"exp": int(time.time()) - 600, "iat": int(time.time()) - 700},
])
def test_bad_tokens_close_4401_before_any_frame(setup, over):
    c, cloud = setup
    with c.websocket_connect("/v1/call", headers=auth(cloud.token(**over))) as ws:
        expect_close(ws, 4401)


def test_unverifiable_token_closes_4401_without_reading(setup):
    c, cloud = setup
    cloud.discovery.mock(return_value=httpx.Response(503))
    with c.websocket_connect("/v1/call", headers=auth(cloud.token())) as ws:
        ws.send_json(DEMO)   # sent, but never read: the socket is closed first
        expect_close(ws, 4401)


def test_max_s_cuts_the_call():
    cfg = fake_config(cloud={"issuer": CLOUD, "server_id": SRV})
    with respx.mock(assert_all_called=False) as router:
        router.route(host="testserver").pass_through()
        cloud = Cloud(router)
        with TestClient(create_app(cfg)) as c:
            with c.websocket_connect("/v1/call", headers=auth(cloud.token(max_s=1))) as ws:
                ws.send_json(DEMO)
                assert ws.receive_json()["type"] == "session.ready"
                deadline = time.monotonic() + 5
                seen = []
                with pytest.raises(WebSocketDisconnect) as e:
                    while time.monotonic() < deadline:
                        seen.append(ws.receive_json()["type"])
                assert e.value.code == 1000 and "call.captured" in seen


def test_without_cloud_config_call_tokens_are_refused():
    with TestClient(create_app(fake_config())) as c:
        assert c.get("/v1/agents", headers=auth("eyJ.x.y")).status_code == 401


@pytest.mark.parametrize("cloud,error", [
    ({"issuer": "http://cloud.test", "server_id": SRV}, "https"),
    ({"issuer": "https://localhost", "server_id": SRV}, "another machine"),
    ({"issuer": "https://127.0.0.1", "server_id": SRV}, "another machine"),
    ({"issuer": CLOUD, "server_id": "srv_x"}, "server_id"),
])
def test_bad_cloud_config(cloud, error):
    with pytest.raises(ConfigError, match=error):
        parse_config({"server": {"public_urls": [SERVER]}, "cloud": cloud}, {})


def test_cloud_needs_an_https_public_url():
    with pytest.raises(ConfigError, match="public_urls"):
        parse_config({"cloud": {"issuer": CLOUD, "server_id": SRV}}, {})
