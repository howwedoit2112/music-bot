import shutil
from pathlib import Path
import pytest
from musicbot.cache import Cache, sanitize
from musicbot.qobuz import Track

ROOT = Path(__file__).resolve().parent.parent
FLAC = ROOT / "tests/fixtures/tiny.flac"


def track(**kw):
    base = dict(id=1, title="Halo", artist="Beyoncé", album="I Am...", duration=3.0,
                track_number=4, bit_depth=24, sampling_rate=44100)
    base.update(kw)
    return Track(**base)


def test_sanitize_illegal_windows_chars():
    assert sanitize('AC/DC: What?') == "AC DC What"
    assert sanitize("..") == "Unknown"
    assert sanitize("I Am...") == "I Am"
    assert len(sanitize("x" * 300)) == 80


def test_store_writes_under_artist_album_and_indexes(tmp_path):
    cache = Cache(tmp_path / "cache")
    src = tmp_path / "in.flac"
    shutil.copy(FLAC, src)
    entry = cache.store(src, track(), "qobuz")
    assert entry.path.parent.parent.name == "Beyoncé"
    # Windows forbids trailing dots in a path component, so "I Am..." -> "I Am"
    assert entry.path.parent.name == "I Am"
    assert entry.path.exists() and entry.path.stat().st_size > 4096
    assert cache.lookup("beyonce halo").path == entry.path
    assert cache.lookup("Beyoncé - Halo").path == entry.path


def test_store_rejects_invalid_audio(tmp_path):
    cache = Cache(tmp_path / "cache")
    bad = tmp_path / "bad.flac"
    bad.write_bytes(b"not audio")
    with pytest.raises(ValueError, match="ffprobe"):
        cache.store(bad, track(), "qobuz")


def test_free_space_refuses_below_floor(tmp_path, monkeypatch):
    cache = Cache(tmp_path / "cache")
    monkeypatch.setattr(cache, "_free_bytes", lambda: 1024 ** 3)
    assert cache.free_space_ok() is False


def test_lookup_drops_missing_file(tmp_path):
    cache = Cache(tmp_path / "cache")
    src = tmp_path / "in.flac"
    shutil.copy(FLAC, src)
    entry = cache.store(src, track(), "qobuz")
    entry.path.unlink()
    assert cache.lookup("beyonce halo") is None
