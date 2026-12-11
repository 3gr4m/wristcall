"""The hashed lock's input names every third-party dependency of the server and the shared library."""

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LOCAL = {"wristcall-common", "wristcall"}


def _name(requirement: str) -> str:
    return re.split(r"[\[<>=!~; ]", requirement, maxsplit=1)[0].strip().lower().replace("_", "-")


def test_requirements_in_covers_both_packages():
    wanted = set()
    for path in (ROOT / "server" / "pyproject.toml", ROOT / "common" / "pyproject.toml"):
        project = tomllib.loads(path.read_text(encoding="utf-8"))["project"]
        wanted |= {_name(r) for r in project["dependencies"]}
    listed = {
        _name(line) for line in (ROOT / "server" / "requirements.in").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    }
    assert wanted - LOCAL <= listed
    assert not listed & LOCAL   # the local packages never come from an index


def test_lock_pins_everything_with_hashes():
    lock = (ROOT / "server" / "requirements.lock").read_text(encoding="utf-8")
    pins = re.findall(r"^([A-Za-z0-9_.-]+)==\S+ \\$", lock, re.M)
    assert pins and "hatchling" in pins
    assert lock.count("--hash=sha256:") >= len(pins)
    assert not {p.lower() for p in pins} & LOCAL
    for name in ("fastapi", "uvicorn", "onnxruntime", "cryptography", "pyjwt"):
        assert name in {p.lower() for p in pins}


def _all_requirements(path: Path) -> list[str]:
    project = tomllib.loads(path.read_text(encoding="utf-8"))["project"]
    extras = project.get("optional-dependencies", {})
    return [*project.get("dependencies", []), *(r for group in extras.values() for r in group)]


def test_no_package_names_a_local_one():
    """A local package named as a dependency would let pip look it up in a package index (dependency confusion):
    they are only ever installed from the clone."""
    local = LOCAL | {"wristcall-refclient"}
    for path in (ROOT / "server" / "pyproject.toml", ROOT / "common" / "pyproject.toml",
                 ROOT / "tools" / "refclient" / "pyproject.toml"):
        assert not {_name(r) for r in _all_requirements(path)} & local, path


def test_dev_lock_matches_the_runtime_lock():
    def pins(name: str) -> dict[str, str]:
        text = (ROOT / "server" / name).read_text(encoding="utf-8")
        return dict(re.findall(r"^([A-Za-z0-9_.-]+)==(\S+) \\$", text, re.M))

    runtime, dev = pins("requirements.lock"), pins("requirements-dev.lock")
    assert runtime.items() <= dev.items()
    assert {"pytest", "pytest-asyncio", "respx"} <= dev.keys()


def test_pip_itself_is_pinned_with_hashes():
    lock = (ROOT / "server" / "requirements.lock").read_text(encoding="utf-8")
    assert re.search(r"^pip==\S+ \\\n\s+--hash=sha256:", lock, re.M)


def test_install_paths_never_resolve_local_packages_from_an_index():
    """Every documented or CI pip command that installs the local packages keeps them off the index, and the
    third-party packages come from the hashed lock, wheels only."""
    files = ["README.md", "CONTRIBUTING.md", "common/README.md", "docker-compose.example.yml", ".github/workflows/ci.yml"]
    for name in files:
        text = (ROOT / name).read_text(encoding="utf-8").replace("\\\n", " ")
        for line in text.splitlines():
            if "pip install" not in line:
                continue
            if re.search(r"requirements(-dev)?\.lock", line):
                assert "--require-hashes" in line and "--only-binary :all:" in line, (name, line)
            if re.search(r"\./(common|server|tools/refclient)\b", line):
                assert "--no-deps" in line and "--no-index" in line, (name, line)


def test_server_says_how_to_install_the_shared_library_when_it_is_missing():
    import subprocess
    import sys

    code = "import sys; sys.modules['wristcall_common'] = None; import wristcall"
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert r.returncode != 0
    assert "common/" in r.stderr and "--no-deps" in r.stderr


def test_locks_satisfy_their_inputs():
    """A requirement added or tightened in a .in file without regenerating its lock fails here."""
    from packaging.requirements import Requirement

    for source, lock in (("requirements.in", "requirements.lock"), ("requirements-dev.in", "requirements-dev.lock")):
        text = (ROOT / "server" / lock).read_text(encoding="utf-8")
        pins = {n.lower().replace("_", "-"): v for n, v in re.findall(r"^([A-Za-z0-9_.-]+)==(\S+) \\$", text, re.M)}
        for line in (ROOT / "server" / source).read_text(encoding="utf-8").splitlines():
            line = line.split("#", 1)[0].strip()
            if not line or line.startswith("-"):
                continue
            req = Requirement(line)
            name = req.name.lower().replace("_", "-")
            assert name in pins, (lock, name)
            assert req.specifier.contains(pins[name], prereleases=True), (lock, name, pins[name])
