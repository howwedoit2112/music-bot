import json
from pathlib import Path
import pytest
from musicbot.qobuz import QobuzClient
from musicbot.config import QobuzCreds

pytestmark = pytest.mark.network
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def client():
    raw = json.loads((ROOT / "qobuz.json").read_text())
    return QobuzClient(QobuzCreds(
        app_id=str(raw["app_id"]), user_auth_token=raw["user_auth_token"],
        signing_secret=raw["signing_secret"], user_agent=raw.get("user_agent", "UA"),
        format_id=int(raw.get("format_id", 7))))


def test_health(client):
    assert client.health() is True


def test_search_returns_tracks(client):
    hits = client.search_tracks("daft punk one more time", limit=3)
    assert hits and any("one more time" in t.title.lower() for t in hits)
    assert hits[0].id and hits[0].duration > 0


def test_get_file_url_is_flac_cdn(client):
    assert "streaming-qobuz-std.akamaized.net" in client.get_file_url(1068442, 7)


def test_download_produces_playable_flac(client, tmp_path):
    from musicbot.cache import probe

    dest = client.download(1068442, tmp_path / "t.flac")
    info = probe(dest)
    assert info["codec"] == "flac"
    assert info["duration"] > 100
    assert dest.stat().st_size > 1_000_000
