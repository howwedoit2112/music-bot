import json

import pytest

from musicbot.nas_sync import NasLibrary


def make_nas(tmp_path, enabled=True):
    cache = tmp_path / "cache"
    (cache / "Artist" / "Album").mkdir(parents=True)
    src = cache / "Artist" / "Album" / "01 - Song.flac"
    src.write_bytes(b"flac-bytes" * 100)
    music = tmp_path / "nas_music"
    music.mkdir()
    pending = tmp_path / "data" / "nas_sync.json"
    return NasLibrary(cache, music, pending, enabled=enabled), src, music, pending


def test_submit_copies_file_to_nas_and_clears_pending(tmp_path):
    nas, src, music, pending = make_nas(tmp_path)
    assert nas.submit(src) is True
    dest = music / "Artist" / "Album" / "01 - Song.flac"
    assert dest.read_bytes() == src.read_bytes()
    assert not list(dest.parent.glob("*.part"))
    data = json.loads(pending.read_text(encoding="utf-8"))
    assert data == []


def test_existing_destination_is_not_overwritten(tmp_path):
    nas, src, music, pending = make_nas(tmp_path)
    dest = music / "Artist" / "Album" / "01 - Song.flac"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"library-owner-bytes")

    assert nas.submit(src) is True
    assert dest.read_bytes() == b"library-owner-bytes"
    assert json.loads(pending.read_text(encoding="utf-8")) == []


def test_failed_upload_stays_pending_and_flush_retries(tmp_path, monkeypatch):
    nas, src, music, pending = make_nas(tmp_path)
    real_copy = __import__("shutil").copy2
    calls = {"n": 0}

    def flaky_copy(a, b, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("NAS offline")
        return real_copy(a, b, *args, **kwargs)

    monkeypatch.setattr("musicbot.nas_sync.shutil.copy2", flaky_copy)

    assert nas.submit(src) is False
    assert json.loads(pending.read_text(encoding="utf-8")) == [
        str(src.relative_to(tmp_path / "cache"))
    ]
    assert nas.flush() == 1
    assert (music / "Artist" / "Album" / "01 - Song.flac").exists()
    assert json.loads(pending.read_text(encoding="utf-8")) == []


def test_pending_survives_restart(tmp_path, monkeypatch):
    nas, src, music, pending = make_nas(tmp_path)
    real_copy = __import__("shutil").copy2
    monkeypatch.setattr("musicbot.nas_sync.shutil.copy2",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("offline")))
    assert nas.submit(src) is False

    monkeypatch.setattr("musicbot.nas_sync.shutil.copy2", real_copy)
    restarted = NasLibrary(tmp_path / "cache", music, pending)
    assert restarted.flush() == 1
    assert (music / "Artist" / "Album" / "01 - Song.flac").exists()


def test_missing_cache_file_is_dropped(tmp_path):
    nas, src, music, pending = make_nas(tmp_path)
    src.unlink()
    assert nas.submit(src) is False
    assert json.loads(pending.read_text(encoding="utf-8")) == []


def test_path_outside_cache_is_refused(tmp_path):
    nas, _, music, pending = make_nas(tmp_path)
    outsider = tmp_path / "elsewhere.flac"
    outsider.write_bytes(b"x")
    assert nas.submit(outsider) is False
    assert not (music / "elsewhere.flac").exists()


def test_disabled_does_nothing(tmp_path):
    nas, src, music, pending = make_nas(tmp_path, enabled=False)
    assert nas.submit(src) is False
    assert not (music / "Artist").exists()
    assert not pending.exists()
