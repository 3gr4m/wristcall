import math
import tempfile
from pathlib import Path

import numpy as np
import pytest


@pytest.fixture
def fixtures_dir() -> Path:
    return Path(__file__).parent / "fixtures"


def tone(ms: int, sample_rate: int = 16000, amplitude: float = 0.3, freq: float = 440.0) -> bytes:
    n = sample_rate * ms // 1000
    t = np.arange(n) / sample_rate
    wave = amplitude * np.sin(2 * math.pi * freq * t)
    return (wave * 32767).astype("<i2").tobytes()


def send_audio(ws, pcm: bytes, frame: int = 640) -> None:
    """Sends audio as a client does: 20 ms frames (one frame may be at most 16 KiB)."""
    for i in range(0, len(pcm), frame):
        ws.send_bytes(pcm[i:i + frame])


def silence(ms: int, sample_rate: int = 16000) -> bytes:
    return b"\x00\x00" * (sample_rate * ms // 1000)


from wristcall_common.agent_spec import AgentSpec

from wristcall.config import AppConfig, parse_config
from wristcall.netguard import Resolver

# A fixed token for tests (not a secret) and its config entry.
TOKEN = "wct_" + "A" * 43
ADMIN_TOKEN = "wct_" + "B" * 43


def _sha(token: str) -> str:
    import hashlib

    return hashlib.sha256(token.encode()).hexdigest()


def fake_spec(**overrides) -> AgentSpec:
    """A conversation agent on the fake providers of fake_config."""
    return AgentSpec.model_validate({
        "stt": {"provider": "stt"},
        "action": {"provider": "llm"},
        "tts": {"provider": "tts"},
        "system_prompt": "Be brief.",
        "vad": {"type": "energy"},
        **overrides,
    })


def fake_config(**overrides) -> AppConfig:
    """Fake providers, one fixed token (`TOKEN`) and one admin token (`ADMIN_TOKEN`), and a server agent `demo`."""
    data = {
        "server": {"public_urls": ["https://wc.test"], "data_dir": tempfile.mkdtemp(prefix="wristcall-test-")},
        "access": {"tokens": [
            {"name": "alice", "sha256": _sha(TOKEN)},
            {"name": "admin", "sha256": _sha(ADMIN_TOKEN), "admin": True},
        ]},
        "providers": {
            "stt": {"type": "fake_stt", "text": "hi"},
            "llm": {"type": "echo_chat"},
            "tts": {"type": "tone_tts", "sample_rate": 16000},
        },
        "shared_agents": {
            "demo": {"display_name": "Demo", "spec": fake_spec().model_dump(mode="json", exclude_defaults=True)},
        },
    }
    for key, value in overrides.items():
        data[key] = {**data.get(key, {}), **value} if isinstance(value, dict) else value
    return parse_config(data, {})


def fake_resolver(table: dict[str, list[str]]) -> Resolver:
    """A netguard Resolver backed by a fixed table; a host outside it does not resolve."""

    async def resolve(host: str, port: int) -> list[str]:
        if host not in table:
            raise OSError(f"no such host: {host}")
        return list(table[host])

    return resolve
