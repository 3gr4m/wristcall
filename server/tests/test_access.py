import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from conftest import ADMIN_TOKEN, TOKEN, fake_config
from wristcall import app as app_module
from wristcall.app import create_app
from wristcall.clientip import ClientIp, MissingClientIp
from wristcall.config import parse_config

DEMO = {"type": "session.start", "protocol": 2, "agent": {"shared": "demo"},
        "audio_in": {"codec": "pcm16", "sample_rate": 16000, "channels": 1}}


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def make(**overrides):
    with TestClient(create_app(fake_config(**overrides))) as c:
        yield c


@pytest.fixture
def client():
    yield from make()


def issue(client, name="Watch") -> str:
    return client.app.state.codes.issue(name, 600).code


def test_pair_exchanges_a_code_once(client):
    code = issue(client)
    r = client.post("/v1/pair", json={"code": f"{code[:5].lower()}-{code[5:]}"})
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    body = r.json()
    assert body["token"].startswith("wct_") and body["token_id"].startswith("tk_")
    assert body["server"] == {"protocol": 2}
    assert client.get("/v1/agents", headers=auth(body["token"])).status_code == 200
    again = client.post("/v1/pair", json={"code": code})
    assert again.status_code == 401 and again.json() == {"error": "invalid_code"}


@pytest.mark.parametrize("body", [{"code": "AAAAA-AAAAA"}, {"code": "short"}, {"code": 1}, {}, [], "x",
                                  {"code": "AAAAAAAAAA", "name": "x"}])
def test_pair_bad_codes_are_one_answer(client, body):
    r = client.post("/v1/pair", json=body)
    assert r.status_code == 401 and r.json() == {"error": "invalid_code"}


def test_pair_needs_json(client):
    assert client.post("/v1/pair", content=b'{"code":"x"}', headers={"Content-Type": "text/plain"}).status_code == 415


def test_pair_body_is_at_most_1_kib(client):
    r = client.post("/v1/pair", content=b'{"code":"' + b"A" * 2000 + b'"}', headers={"Content-Type": "application/json"})
    assert r.status_code == 413 and r.json() == {"error": "too_large"}


def test_pair_is_limited_per_address(client):
    statuses = [client.post("/v1/pair", json={"code": "AAAAAAAAAA"}).status_code for _ in range(6)]
    assert statuses == [401] * 5 + [429]
    r = client.post("/v1/pair", json={"code": "AAAAAAAAAA"})
    assert r.json() == {"error": "rate_limited", "retry_after": 60} and r.headers["retry-after"] == "60"


def test_many_failures_answer_429_but_never_drop_pending_codes(client, monkeypatch):
    code = issue(client)
    # Failures from many addresses: the per-address limit never trips, the server-wide ceiling does.
    addresses = iter(f"198.51.100.{i}" for i in range(1, 250))
    from wristcall import clientip
    monkeypatch.setattr(clientip.ClientIp, "of", lambda self, peer, headers: next(addresses))
    statuses = [client.post("/v1/pair", json={"code": "AAAAAAAAAA"}).status_code for _ in range(61)]
    assert statuses[:60] == [401] * 60 and statuses[60] == 429
    assert client.post("/v1/pair", json={"code": code}).status_code == 429
    pending = client.app.state.codes._file.read()["pending"]
    assert len(pending) == 1  # still there for when the ceiling passes


def test_pairing_can_be_turned_off():
    for c in make(access={"pairing": False}):
        assert c.post("/v1/pair", json={"code": "AAAAAAAAAA"}).json() == {"error": "pairing_disabled"}


def test_token_limit():
    for c in make(access={"max_paired_tokens": 1}):
        assert c.post("/v1/pair", json={"code": issue(c)}).status_code == 200
        r = c.post("/v1/pair", json={"code": issue(c)})
        assert r.status_code == 403 and r.json() == {"error": "token_limit"}


def test_rest_body_limit(client):
    r = client.post("/v1/nothing", content=b"x" * 20_000, headers={"Content-Type": "application/json"})
    assert r.status_code == 413


def test_revoked_paired_token_is_refused_at_once(client):
    body = client.post("/v1/pair", json={"code": issue(client)}).json()
    client.app.state.paired.revoke(body["token_id"])
    assert client.get("/v1/agents", headers=auth(body["token"])).status_code == 401
    with client.websocket_connect("/v1/call", headers=auth(body["token"])) as ws:
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_text()
        assert e.value.code == 4401


def test_open_call_of_a_revoked_token_is_closed(client, monkeypatch):
    monkeypatch.setattr(app_module, "REVOCATION_CHECK_S", 0.05)
    body = client.post("/v1/pair", json={"code": issue(client)}).json()
    with client.websocket_connect("/v1/call", headers=auth(body["token"])) as ws:
        ws.send_json(DEMO)
        assert ws.receive_json()["type"] == "session.ready"
        client.app.state.paired.revoke(body["token_id"])
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_text()  # the server sends nothing until it closes
        assert e.value.code == 4401


def test_fixed_token_admin_flag(client):
    assert client.get("/v1/agents", headers=auth(TOKEN)).json()["admin"] is False
    assert client.get("/v1/agents", headers=auth(ADMIN_TOKEN)).json()["admin"] is True
    paired = client.post("/v1/pair", json={"code": issue(client)}).json()["token"]
    assert client.get("/v1/agents", headers=auth(paired)).json()["admin"] is False


def test_handshakes_are_limited_per_address(client):
    for _ in range(30):
        with client.websocket_connect("/v1/call", headers=auth("wct_" + "Z" * 43)) as ws:
            with pytest.raises(WebSocketDisconnect):
                ws.receive_text()
    with client.websocket_connect("/v1/call", headers=auth(TOKEN)) as ws:
        err = ws.receive_json()
        assert err["code"] == "rate_limited" and err["fatal"] is True


def test_results_are_limited_per_address(client):
    statuses = {client.get("/v1/calls/c_x", headers=auth("x" * 43)).status_code for _ in range(121)}
    assert statuses == {404, 429}


# ---------- client addresses ----------

def server(**s):
    return parse_config({"server": s}, {}).server


def test_header_from_an_untrusted_peer_is_ignored():
    ip = ClientIp(server(client_ip_header="X-Forwarded-For", trusted_proxies=["10.0.0.0/8"]))
    assert ip.of("203.0.113.9", {"x-forwarded-for": "1.2.3.4"}) == "203.0.113.9"


def test_header_from_a_trusted_proxy_gives_the_last_untrusted_hop():
    ip = ClientIp(server(client_ip_header="X-Forwarded-For", trusted_proxies=["10.0.0.0/8"]))
    assert ip.of("10.0.0.2", {"x-forwarded-for": "6.6.6.6, 1.2.3.4, 10.0.0.7"}) == "1.2.3.4"
    with pytest.raises(MissingClientIp):
        ip.of("10.0.0.2", {})


def test_without_a_header_the_peer_is_the_client():
    assert ClientIp(server()).of("203.0.113.9", {"x-forwarded-for": "1.2.3.4"}) == "203.0.113.9"


def test_rate_limit_key_cannot_be_chosen_by_an_untrusted_peer():
    for c in make(server={"client_ip_header": "X-Forwarded-For", "trusted_proxies": ["10.0.0.0/8"]}):
        statuses = [
            c.post("/v1/pair", json={"code": "AAAAAAAAAA"}, headers={"X-Forwarded-For": f"1.2.3.{i}"}).status_code
            for i in range(6)
        ]
        assert statuses[-1] == 429


def test_trusted_proxy_without_the_header_is_400():
    cfg = fake_config(server={"client_ip_header": "X-Forwarded-For", "trusted_proxies": ["0.0.0.0/0"]})
    with TestClient(create_app(cfg), client=("10.0.0.2", 5000)) as c:
        assert c.post("/v1/pair", json={"code": "AAAAAAAAAA"}).status_code == 400
        r = c.post("/v1/pair", json={"code": "AAAAAAAAAA"}, headers={"X-Forwarded-For": "1.2.3.4"})
        assert r.status_code == 401


def test_trusted_proxy_without_the_header_gets_no_call():
    cfg = fake_config(server={"client_ip_header": "X-Forwarded-For", "trusted_proxies": ["0.0.0.0/0"]})
    with TestClient(create_app(cfg), client=("10.0.0.2", 5000)) as c:
        for _ in range(40):  # more than the handshake limit: every one is refused before any credential is read
            with c.websocket_connect("/v1/call", headers={"Authorization": f"Bearer {TOKEN}"}) as ws:
                err = ws.receive_json()
                assert err["code"] == "bad_message" and err["fatal"]
        with c.websocket_connect("/v1/call", headers={"Authorization": f"Bearer {TOKEN}",
                                                      "X-Forwarded-For": "1.2.3.4"}) as ws:
            ws.send_json({"type": "session.start", "protocol": 2, "agent": {"shared": "demo"},
                          "audio_in": {"codec": "pcm16", "sample_rate": 16000, "channels": 1}})
            assert ws.receive_json()["type"] == "session.ready"
