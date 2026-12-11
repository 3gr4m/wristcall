import pytest
from fastapi.testclient import TestClient

from conftest import TOKEN, fake_config
from wristcall.app import create_app
from wristcall.headers import CONTENT_SECURITY_POLICY


@pytest.fixture
def client(tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><title>wristcall</title>")
    (tmp_path / "sw.js").write_text("self.addEventListener('fetch', () => {})")
    (tmp_path / "manifest.webmanifest").write_text("{}")
    (tmp_path / "assets" / "index-abc.js").write_text("console.log(1)")
    (tmp_path.parent / "secret.txt").write_text("nope")
    with TestClient(create_app(fake_config(server={"web_dir": str(tmp_path)}))) as c:
        yield c


def test_index_and_spa_fallback(client):
    for path in ("/", "/index.html", "/some/route"):
        r = client.get(path)
        assert r.status_code == 200 and "<title>wristcall</title>" in r.text
        assert r.headers["cache-control"] == "no-cache"
        assert r.headers["content-type"].startswith("text/html")
        assert r.headers["content-security-policy"] == CONTENT_SECURITY_POLICY
        assert r.headers["cross-origin-opener-policy"] == "same-origin"
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["referrer-policy"] == "no-referrer"


def test_files_and_their_caching(client):
    sw = client.get("/sw.js")
    assert sw.headers["content-type"].startswith("text/javascript") and sw.headers["cache-control"] == "no-cache"
    assert client.get("/manifest.webmanifest").headers["content-type"] == "application/manifest+json"
    asset = client.get("/assets/index-abc.js")
    assert "immutable" in asset.headers["cache-control"]


def test_no_path_traversal(client):
    for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/assets/../../secret.txt"):
        assert "nope" not in client.get(path).text


def test_paths_that_cannot_name_a_file_are_404(client):
    for path in ("/%00", "/a%00b", "/assets/%00.js", "/" + "a" * 5000):
        r = client.get(path)
        assert r.status_code == 404 and r.json() == {"error": "not_found"}


def test_a_missing_asset_is_404_not_the_app(client):
    r = client.get("/assets/capture.worklet-old.js")
    assert r.status_code == 404 and "<title>" not in r.text
    assert r.headers["cache-control"] == "no-store"


def test_the_api_wins_and_unknown_api_paths_are_404(client):
    assert client.get("/v1/health").json()["status"] == "ok"
    assert client.get("/v1/agents", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200
    r = client.get("/v1/nothing")
    assert r.status_code == 404 and r.json() == {"error": "not_found"}


def test_without_web_dir_only_the_api(tmp_path):
    with TestClient(create_app(fake_config())) as c:
        assert c.get("/").status_code == 404


def test_web_dir_without_index_fails_at_start(tmp_path):
    with pytest.raises(FileNotFoundError):
        create_app(fake_config(server={"web_dir": str(tmp_path)}))
