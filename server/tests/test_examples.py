from pathlib import Path

import yaml

from wristcall.config import parse_config

ROOT = Path(__file__).resolve().parents[2]


def test_root_example_config_is_valid():
    data = yaml.safe_load((ROOT / "wristcall.example.yaml").read_text(encoding="utf-8"))
    cfg = parse_config(data, {"OPENAI_API_KEY": "sk-x", "CHAT_MODEL": "model-x", "NOTES_TOKEN": "t"})
    assert cfg.server.host == "127.0.0.1"
    assert set(cfg.shared_agents) == {"demo"}


def test_images_are_pinned_by_digest_and_ci_runs_the_compose_ones():
    """Dependabot updates the compose file's `image:` lines but not CI's `container:`: they must match."""
    compose = yaml.safe_load((ROOT / "docker-compose.example.yml").read_text(encoding="utf-8"))
    images = {name: service["image"] for name, service in compose["services"].items() if "image" in service}
    assert all("@sha256:" in image for image in images.values()), images
    python = {images[name] for name in ("init-volumes", "install-py", "server")}
    assert len(python) == 1, python
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    containers = {job["container"] for job in ci["jobs"].values() if "container" in job}
    assert containers == {*python, images["install-web"]}, containers
