import asyncio
import json
import socket
import threading
import time
import wave
import socketserver
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import uvicorn

from refclient.client import CallError, PairError, call_url, pair, run_call, wait_for_call, wav_source
from wristcall.app import create_app
from wristcall.store import PairingCodes, format_code
from wristcall.config import parse_config
from wristcall.providers import ProviderError, register

FIXTURE = Path(__file__).resolve().parents[3] / "server" / "tests" / "fixtures" / "speech_en_16k.wav"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@register("failing_stt", "stt")
class FailingStt:
    """STT that always fails: the server answers error{stt_failed} and never reaches turn.agent_end."""

    def __init__(self, options, http) -> None:
        pass

    async def transcribe(self, wav: bytes, language: str) -> str:
        raise ProviderError("STT is down (test)")


def start_server(tmp_path, stt=None, hook_url="http://127.0.0.1:9/hook"):
    """A server with a conversation agent `demo` and a one-shot agent `note` delivering to `hook_url`."""
    voice = {"stt": {"provider": "stt"}, "vad": {"type": "energy"}}
    cfg = parse_config(
        {
            "server": {"data_dir": str(tmp_path)},
            "providers": {
                "stt": stt or {"type": "fake_stt", "text": "hi"},
                "llm": {"type": "echo_chat"},
                "tts": {"type": "tone_tts", "sample_rate": 16000},
            },
            "shared_agents": {
                "demo": {"spec": {**voice, "action": {"provider": "llm"}, "tts": {"provider": "tts"}}},
                # An agent of the config file: the operator's own address, so a local webhook is allowed.
                "note": {"call_type": "one-shot", "spec": {**voice, "action": {"type": "webhook", "url": hook_url}}},
            },
        },
        {},
    )
    app = create_app(cfg)
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline:
            pytest.fail("server did not start")
        time.sleep(0.05)
    return f"http://127.0.0.1:{port}", PairingCodes(tmp_path), server, thread


@pytest.fixture
def running(tmp_path):
    base, codes, server, thread = start_server(tmp_path)
    yield base, codes
    server.should_exit = True
    thread.join(5)


def test_call_url():
    assert call_url("https://wc.example.test/") == "wss://wc.example.test/v1/call"
    assert call_url("http://127.0.0.1:8080") == "ws://127.0.0.1:8080/v1/call"
    with pytest.raises(ValueError):
        call_url("wc.example.test")


async def test_pair_and_call_with_recorded_speech(running):
    base, codes = running
    creds = pair(base, format_code(codes.issue("refclient-test", 600).code))
    assert creds["token_id"].startswith("tk_") and creds["server"] == {"protocol": 2}
    with wave.open(str(FIXTURE)) as w:
        pcm = w.readframes(w.getnframes())
    result = await run_call(
        base, creds["token"], wav_source(pcm, realtime=False), agent={"shared": "demo"}, stop_after_agent_turns=1
    )
    transcripts = [(e["role"], e["text"]) for e in result.events if e["type"] == "transcript"]
    assert transcripts == [("user", "hi"), ("assistant", "You said: hi")]
    assert result.sample_rate == 16000
    assert len(result.audio) > 0 and len(result.audio) % 640 == 0


async def test_sender_failure_becomes_call_error(running):
    base, codes = running
    creds = pair(base, codes.issue("refclient-failure", 600).code)

    async def broken_source():
        for _ in range(3):
            yield b"\x00" * 640
            await asyncio.sleep(0.02)
        raise RuntimeError("microphone broke")

    with pytest.raises(CallError, match="failed to send audio"):
        await asyncio.wait_for(run_call(base, creds["token"], broken_source(), agent={"shared": "demo"}), timeout=10)


def test_a_wrong_code_is_a_pair_error(running):
    base, _ = running
    with pytest.raises(PairError, match="invalid_code"):
        pair(base, "AAAAA-AAAAA")


async def test_revoked_token_becomes_call_error(running):
    base, _ = running
    with pytest.raises(CallError, match="token"):
        await asyncio.wait_for(run_call(base, "x", wav_source(b"", realtime=False), agent={"shared": "demo"}), timeout=10)


async def test_stop_on_error_ends_call_when_stt_fails(tmp_path):
    base, codes, server, thread = start_server(tmp_path, stt={"type": "failing_stt"})
    try:
        creds = pair(base, codes.issue("refclient-stt", 600).code)
        with wave.open(str(FIXTURE)) as w:
            pcm = w.readframes(w.getnframes())
        result = await asyncio.wait_for(
            run_call(base, creds["token"], wav_source(pcm, realtime=False), agent={"shared": "demo"},
                     stop_after_agent_turns=1, stop_on_error=True),
            timeout=10,
        )
        errors = [e for e in result.events if e["type"] == "error"]
        assert errors == [{"type": "error", "code": "stt_failed", "message": "I could not understand the audio.", "fatal": False}]
        assert not any(e["type"] == "turn.agent_end" for e in result.events)
    finally:
        server.should_exit = True
        thread.join(5)


class Inbox(BaseHTTPRequestHandler):
    """A webhook receiver: keeps every POSTed body and answers 204."""

    received: list[dict] = []

    def do_POST(self):  # noqa: N802
        length = int(self.headers["Content-Length"])
        Inbox.received.append(json.loads(self.rfile.read(length)))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args):
        pass


class InboxServer(ThreadingHTTPServer):
    def server_bind(self):
        # HTTPServer.server_bind resolves the host's FQDN, which can take seconds on some machines.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


async def test_one_shot_call_hangs_up_and_waits_for_the_delivery(tmp_path):
    inbox = InboxServer(("127.0.0.1", 0), Inbox)
    threading.Thread(target=inbox.serve_forever, daemon=True).start()
    Inbox.received = []
    base, codes, server, thread = start_server(tmp_path, hook_url=f"http://127.0.0.1:{inbox.server_port}/hook")
    try:
        creds = pair(base, codes.issue("refclient-test", 600).code)
        with wave.open(str(FIXTURE)) as w:
            pcm = w.readframes(w.getnframes())
        result = await asyncio.wait_for(
            run_call(base, creds["token"], wav_source(pcm, realtime=False), agent={"shared": "note"}), timeout=20
        )
        assert result.call_id and result.call_id.startswith("c_") and result.result_token
        view = await asyncio.to_thread(
            wait_for_call, base, result.result_token, result.call_id, poll_interval_s=0.05, timeout_s=10
        )
        assert (view["status"], view["text"]) == ("delivered", "hi")
        assert [(b["call_id"], b["text"]) for b in Inbox.received] == [(result.call_id, "hi")]
    finally:
        server.should_exit = True
        thread.join(5)
        inbox.shutdown()


async def test_one_way_sender_failure_becomes_call_error(tmp_path):
    inbox = InboxServer(("127.0.0.1", 0), Inbox)
    threading.Thread(target=inbox.serve_forever, daemon=True).start()
    Inbox.received = []
    base, codes, server, thread = start_server(tmp_path, hook_url=f"http://127.0.0.1:{inbox.server_port}/hook")
    try:
        creds = pair(base, codes.issue("refclient-test", 600).code)

        async def broken_source():
            for _ in range(3):
                yield b"\x00" * 640
                await asyncio.sleep(0.02)
            raise RuntimeError("microphone broke")

        with pytest.raises(CallError, match="failed to send audio"):
            await asyncio.wait_for(run_call(base, creds["token"], broken_source(), agent={"shared": "note"}), timeout=10)
    finally:
        server.should_exit = True
        thread.join(5)
        inbox.shutdown()
