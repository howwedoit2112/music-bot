import json
from pathlib import Path
from musicbot.qobuz import QobuzClient
from musicbot.config import QobuzCreds

ROOT = Path(__file__).resolve().parent.parent


def creds() -> QobuzCreds:
    raw = json.loads((ROOT / "qobuz.json").read_text())
    return QobuzCreds(
        app_id=str(raw["app_id"]),
        user_auth_token=raw["user_auth_token"],
        signing_secret=raw["signing_secret"],
        user_agent=raw.get("user_agent", "UA"),
        format_id=int(raw.get("format_id", 7)),
    )


def client():
    return QobuzClient(creds())


def test_signature_matches_captured_request():
    fx = json.loads((ROOT / "tests/fixtures/sig_fixture.json").read_text())
    ts, sig = client().sign(fx["endpoint"], fx["params"], ts=int(fx["ts"]))
    assert ts == fx["ts"] and sig == fx["expected_sig"]


def test_prefix_is_object_plus_method():
    assert client()._prefix("track/getFileUrl") == "trackgetFileUrl"
    assert client()._prefix("catalog/search") == "catalogsearch"


def test_signature_changes_with_timestamp():
    a = client().sign("track/getFileUrl", {"track_id": "1", "format_id": "7"}, ts=100)
    b = client().sign("track/getFileUrl", {"track_id": "1", "format_id": "7"}, ts=101)
    assert a != b
