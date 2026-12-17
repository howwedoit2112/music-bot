from pathlib import Path
from types import SimpleNamespace

import pytest

from musicbot.cache import CacheEntry
from musicbot.library import LibraryTrack
from musicbot.local import Clip
from musicbot.matching import clean_title
from musicbot.qobuz import Track
from musicbot.resolver import ResolutionFailed, Resolver
from musicbot.state import QueueItem


class FakeClips:
    def __init__(self, clips=None):
        self._clips = clips or {}

    def lookup(self, query):
        return self._clips.get(query)


class FakeCache:
    def __init__(self, root, lookup_result=None):
        self.root = root
        self._lookup = lookup_result
        self.store_calls = []

    def lookup(self, query):
        return self._lookup

    def store(self, src, track, source, aliases=(), move=True):
        self.store_calls.append((source, aliases, track))
        return CacheEntry(path=Path(src), key="k", title=getattr(track, "title", ""),
                          artist=getattr(track, "artist", ""), album="",
                          source=source, duration=float(getattr(track, "duration", 0) or 0))


class FakeLibrary:
    def __init__(self, hits=None):
        self.available = hits is not None
        self._hits = hits or []
        self.calls = []

    def search(self, query, limit=5):
        self.calls.append(query)
        return self._hits


class FakeYouTube:
    def __init__(self):
        self.fetch_url_calls = []
        self.fetch_calls = []
        self.probe_result = True

    def probe(self):
        return self.probe_result

    def fetch(self, query):
        self.fetch_calls.append(query)
        return Path("yt-download.opus")

    def fetch_url(self, url):
        self.fetch_url_calls.append(url)
        return Path("yt-url-download.opus")

    @staticmethod
    def validate(path):
        return True


class FakeQobuz:
    def __init__(self, track=None, search_results=None):
        self._track = track
        self._search = search_results or []
        self.get_calls = []
        self.search_calls = []
        self.download_calls = []

    def get_track(self, track_id):
        self.get_calls.append(track_id)
        return self._track

    def search_tracks(self, query, limit=10):
        self.search_calls.append(query)
        return self._search

    def download(self, track_id, dest, format_id=None):
        dest.write_bytes(b"fake flac data" * 400)
        self.download_calls.append(track_id)
        return dest


def make_resolver(tmp_path, *, clips=None, cache=None, library=None, qobuz=None,
                  youtube=None, nas=None):
    return Resolver(
        cache or FakeCache(tmp_path),
        library or FakeLibrary(),
        qobuz or FakeQobuz(),
        youtube or FakeYouTube(),
        clips=clips or FakeClips(),
        nas=nas,
    )


class FakeNas:
    def __init__(self):
        self.submitted = []

    def submit(self, path):
        self.submitted.append(Path(path))
        return True


def test_qobuz_id_path_skips_search_and_uses_exact_track(tmp_path):
    track = Track(id=1065482, title="Around the World", artist="Daft Punk",
                  album="Homework", duration=428.0, track_number=1)
    qobuz = FakeQobuz(track=track)
    resolver = make_resolver(tmp_path, qobuz=qobuz)
    item = QueueItem("Daft Punk - Around the World", title="Around the World",
                     artist="Daft Punk", duration=428.0, qobuz_id=1065482)

    result = resolver.resolve_item(item)

    assert result.source == "qobuz"
    assert result.title == "Around the World"
    assert qobuz.get_calls == [1065482]
    assert qobuz.search_calls == []
    assert qobuz.download_calls == [1065482]


def test_duration_gate_rejects_wrong_length_library_candidate(tmp_path):
    wrong = LibraryTrack(path=tmp_path / "wrong.flac", title="Song", artist="Artist",
                         album="", duration=500.0)
    library = FakeLibrary(hits=[wrong])
    right = Track(id=9, title="Song", artist="Artist", album="", duration=200.0)
    qobuz = FakeQobuz(search_results=[right])
    resolver = make_resolver(tmp_path, library=library, qobuz=qobuz)
    item = QueueItem("Artist - Song", title="Song", artist="Artist", duration=200.0)

    result = resolver.resolve_item(item)

    assert result.source == "qobuz"
    assert library.calls == ["Artist - Song"]
    assert qobuz.search_calls == ["Artist - Song"]


def test_youtube_url_used_directly_not_searched(tmp_path):
    youtube = FakeYouTube()
    resolver = make_resolver(tmp_path, youtube=youtube)
    item = QueueItem("Daft Punk - One More Time", title="One More Time",
                     artist="Daft Punk", duration=320.0,
                     youtube_url="https://www.youtube.com/watch?v=fOT0BUpITw8")

    result = resolver.resolve_item(item)

    assert result.source == "youtube"
    assert youtube.fetch_url_calls == ["https://www.youtube.com/watch?v=fOT0BUpITw8"]
    assert youtube.fetch_calls == []


def test_local_clip_wins_over_qobuz_hint(tmp_path):
    clip_path = tmp_path / "grim.mp3"
    clip_path.write_bytes(b"clip")
    clips = FakeClips({"grim": Clip(path=clip_path, name="grim", key="grim")})
    qobuz = FakeQobuz(track=Track(1, "T", "A", "", 100))
    resolver = make_resolver(tmp_path, clips=clips, qobuz=qobuz)
    item = QueueItem("grim", title="grim", qobuz_id=1)

    result = resolver.resolve_item(item)

    assert result.source == "local"
    assert qobuz.get_calls == [] and qobuz.search_calls == []


def test_wrong_duration_cache_hit_is_skipped_for_qobuz_id(tmp_path):
    wrong = CacheEntry(path=tmp_path / "wrong.flac", key="k", title="Song",
                       artist="Artist", album="", source="cache", duration=500.0)
    cache = FakeCache(tmp_path, lookup_result=wrong)
    track = Track(id=42, title="Song", artist="Artist", album="", duration=200.0)
    qobuz = FakeQobuz(track=track)
    resolver = make_resolver(tmp_path, cache=cache, qobuz=qobuz)
    item = QueueItem("Artist - Song", title="Song", artist="Artist",
                     duration=200.0, qobuz_id=42)

    result = resolver.resolve_item(item)

    assert result.source == "qobuz"
    assert qobuz.get_calls == [42]


def test_qobuz_download_is_submitted_to_nas(tmp_path):
    track = Track(id=7, title="Song", artist="Artist", album="Album", duration=200.0)
    nas = FakeNas()
    resolver = make_resolver(tmp_path, qobuz=FakeQobuz(track=track), nas=nas)

    resolver.resolve_item(QueueItem("Artist - Song", qobuz_id=7, duration=200.0))

    assert len(nas.submitted) == 1


def test_youtube_download_is_submitted_to_nas(tmp_path):
    nas = FakeNas()
    resolver = make_resolver(tmp_path, youtube=FakeYouTube(), nas=nas)

    result = resolver.resolve_item(QueueItem("Artist - Song", title="Song",
                                             artist="Artist", duration=200.0,
                                             youtube_url="https://youtu.be/x"))

    assert result.source == "youtube"
    assert nas.submitted == [result.path]


def test_library_hit_is_not_submitted_to_nas(tmp_path):
    nas = FakeNas()
    hit = LibraryTrack(path=tmp_path / "lib.flac", title="Song", artist="Artist",
                       album="", duration=200.0)
    resolver = make_resolver(tmp_path, library=FakeLibrary(hits=[hit]), nas=nas)

    result = resolver.resolve_item(QueueItem("Artist - Song", duration=200.0))

    assert result.source == "library"
    assert nas.submitted == []


def test_plain_resolve_still_works_and_empty_raises(tmp_path):
    hit = CacheEntry(path=tmp_path / "hit.flac", key="k", title="Halo",
                     artist="Beyonce", album="", source="cache", duration=4.0)
    resolver = make_resolver(tmp_path, cache=FakeCache(tmp_path, lookup_result=hit))
    result = resolver.resolve("beyonce halo")
    assert result.source == "cache" and result.title == "Halo"
    with pytest.raises(ResolutionFailed):
        resolver.resolve("   ")


def test_clean_title_strips_youtube_noise():
    assert clean_title("One More Time (Official Video)") == "One More Time"
    assert clean_title("Get Lucky [Official Audio]") == "Get Lucky"
    assert clean_title("Harder Better Faster (Lyric Video)") == "Harder Better Faster"
    assert clean_title("Song (Official Music Video)") == "Song"
    assert clean_title("Normal Song") == "Normal Song"
    assert clean_title("BELLAKEO (Video Oficial) - Peso Pluma, Anitta") == "BELLAKEO - Peso Pluma, Anitta"
    assert clean_title("FN8 ( Video Lyric )") == "FN8"
    assert clean_title("POR EL CONTRARIO (Performance Video) ft. X") == "POR EL CONTRARIO ft. X"
    assert clean_title("Song (Remastered 2011)") == "Song (Remastered 2011)"
