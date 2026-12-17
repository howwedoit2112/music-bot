"""Named local clips: exact-name overrides that beat every other tier."""
from pathlib import Path
from types import SimpleNamespace

from musicbot.cache import Cache
from musicbot.library import Library, LibraryTrack
from musicbot.local import LocalClips
from musicbot.matching import normalize
from musicbot.resolver import Resolver

ROOT = Path(__file__).resolve().parent.parent
FLAC = ROOT / "tests/fixtures/tiny.flac"


def make_clips(tmp_path, names=("grim",)):
    directory = tmp_path / "local"
    directory.mkdir()
    for name in names:
        (directory / f"{name}.mp3").write_bytes(b"\x00" * 16)
    clips = LocalClips(directory)
    clips.scan()
    return clips


def test_exact_stem_matches(tmp_path):
    clips = make_clips(tmp_path)
    clip = clips.lookup("grim")
    assert clip is not None and clip.name == "grim"


def test_matches_case_and_suffix_and_padding(tmp_path):
    clips = make_clips(tmp_path)
    for query in ("GRIM", "grim.mp3", "  Grim  "):
        assert clips.lookup(query) is not None, query


def test_no_fuzzy_match(tmp_path):
    """Near-misses must not hijack a real song request."""
    clips = make_clips(tmp_path)
    assert clips.lookup("grimm") is None
    assert clips.lookup("grim reaper beat") is None


def test_dropped_file_is_picked_up_without_restart(tmp_path):
    clips = make_clips(tmp_path)
    assert clips.lookup("newdrop") is None
    (tmp_path / "local" / "newdrop.opus").write_bytes(b"\x00" * 16)
    # Directory mtime granularity on Windows can land in the same tick.
    import os

    stamp = clips.directory.stat().st_mtime + 5
    os.utime(clips.directory, (stamp, stamp))
    assert clips.lookup("newdrop") is not None


def test_duplicate_keys_keep_one(tmp_path):
    directory = tmp_path / "local"
    directory.mkdir()
    (directory / "grim.mp3").write_bytes(b"\x00")
    (directory / "Grim.wav").write_bytes(b"\x00")
    clips = LocalClips(directory)
    assert clips.scan() == 1


def make_resolver(tmp_path, clips):
    library = Library(tmp_path / "music", tmp_path / "index.json")
    library.tracks = [LibraryTrack(FLAC, "Grim", "Some Band", "", 3.0)]
    library.available = True
    cache = Cache(tmp_path / "cache", 1)
    return Resolver(
        cache,
        library,
        SimpleNamespace(),
        SimpleNamespace(),
        clips=clips,
    )


def test_local_tier_beats_library_and_cache(tmp_path):
    clips = make_clips(tmp_path)
    resolver = make_resolver(tmp_path, clips)
    # Seed the cache with a matching entry so precedence is actually exercised.
    track = SimpleNamespace(title="Grim", artist="Some Band", album="", track_number=0)
    resolver.cache.store(FLAC, track, "cache", aliases=("grim",), move=False)

    resolution = resolver.resolve("grim")

    assert resolution.source == "local"
    assert resolution.path == tmp_path / "local" / "grim.mp3"
    assert normalize(resolution.title) == "grim"


def test_same_tick_drop_is_found_by_periodic_rescan(tmp_path, monkeypatch):
    import musicbot.local as local_mod

    clips = make_clips(tmp_path)
    (tmp_path / "local" / "fresh.mp3").write_bytes(b"\x00" * 16)
    # Simulate a filesystem that reports the same directory mtime after the drop.
    monkeypatch.setattr(clips, "_current_mtime", lambda: clips._mtime)
    clips._scanned_at = local_mod.time.monotonic()
    assert clips.lookup("fresh") is None  # within the refresh interval
    clips._scanned_at -= local_mod.REFRESH_INTERVAL_SECONDS + 1
    assert clips.lookup("fresh") is not None


def test_vanished_clip_falls_through_to_next_tier(tmp_path):
    clips = make_clips(tmp_path)
    resolver = make_resolver(tmp_path, clips)
    (tmp_path / "local" / "grim.mp3").unlink()

    resolution = resolver.resolve("grim")

    assert resolution.source == "library"


def test_unknown_query_skips_local_tier(tmp_path):
    clips = make_clips(tmp_path)
    resolver = make_resolver(tmp_path, clips)
    assert resolver._from_local("something else") is None
