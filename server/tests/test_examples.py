from pathlib import Path

import yaml

from wristcall.config import parse_config

ROOT = Path(__file__).resolve().parents[2]


def test_root_example_config_is_valid():
    data = yaml.safe_load((ROOT / "wristcall.example.yaml").read_text(encoding="utf-8"))
    cfg = parse_config(data, {"OPENAI_API_KEY": "sk-x", "CHAT_MODEL": "model-x", "NOTES_TOKEN": "t"})
    assert cfg.server.host == "127.0.0.1"
    assert set(cfg.shared_agents) == {"demo"}
