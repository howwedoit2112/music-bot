import json
from types import SimpleNamespace

import pytest

from musicbot.config import QobuzCreds
from musicbot.links import LinkSpec, classify_link
from musicbot.playlists import Playlist, PlaylistError, expand_link
from musicbot.qobuz import QobuzClient, QobuzUnavailable
from musicbot.state import QueueItem
from musicbot.youtube import YouTubeSource, YouTubeUnavailable


class FakeRun:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


YT_PLAYLIST = {
    "_type": "playlist",
    "title": "Test Playlist",
    "playlist_count": 2,
    "entries": [
        {"id": "fOT0BUpITw8", "title": "One More Time (Official Video)",
         "channel": "Daft Punk", "duration": 320,
         "url": "https://www.youtube.com/watch?v=fOT0BUpITw8"},
        {"id": "abc123", "title": "Get Lucky [Official Audio]",
         "uploader": "Daft Punk", "duration": 369},
    ],
}
YT_VIDEO = {"id": "xyz789", "title": "Harder Better Faster (Lyric Video)",
            "channel": "Daft Punk", "duration": 200,
            "webpage_url": "https://www.youtube.com/watch?v=xyz789"}


def test_youtube_list_entries_builds_queue_items(tmp_path, monkeypatch):
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        return FakeRun(stdout=json.dumps(YT_PLAYLIST))

    monkeypatch.setattr("musicbot.youtube.subprocess.run", fake_run)
    source = YouTubeSource(tmp_path)
    name, items, total = source.list_entries("https://www.youtube.com/playlist?list=PL123", 5)

    assert name == "Test Playlist" and total == 2
    assert len(items) == 2
    first, second = items
    assert isinstance(first, QueueItem)
    assert first.query == "Daft Punk - One More Time"
    assert first.title == "One More Time"
    assert first.artist == "Daft Punk"
    assert first.duration == 320
    assert first.youtube_url == "https://www.youtube.com/watch?v=fOT0BUpITw8"
    assert first.origin == "Test Playlist"
    assert second.query == "Daft Punk - Get Lucky"
    assert any("--flat-playlist" in c for c in calls[0])
    assert "--playlist-end" in calls[0] and "5" in calls[0]


def test_youtube_playlist_does_not_duplicate_artist_in_query(tmp_path, monkeypatch):
    payload = {"_type": "playlist", "title": "Mix", "entries": [
        {"id": "v1", "title": "BELLAKEO (Video Oficial) - Peso Pluma, Anitta",
         "channel": "Peso Pluma", "duration": 235},
    ]}
    monkeypatch.setattr("musicbot.youtube.subprocess.run",
                        lambda *a, **k: FakeRun(stdout=json.dumps(payload)))
    _, items, _ = YouTubeSource(tmp_path).list_entries("https://www.youtube.com/playlist?list=PL1", 5)
    assert items[0].query == "BELLAKEO - Peso Pluma, Anitta"


def test_youtube_single_video_returns_one_item(tmp_path, monkeypatch):
    monkeypatch.setattr("musicbot.youtube.subprocess.run",
                        lambda *a, **k: FakeRun(stdout=json.dumps(YT_VIDEO)))
    source = YouTubeSource(tmp_path)
    name, items, total = source.list_entries("https://www.youtube.com/watch?v=xyz789", 5)
    assert total == 1
    assert len(items) == 1
    assert items[0].query == "Daft Punk - Harder Better Faster"
    assert items[0].youtube_url == "https://www.youtube.com/watch?v=xyz789"
    assert name  # playlist title or video title


def test_youtube_failure_raises_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr("musicbot.youtube.subprocess.run",
                        lambda *a, **k: FakeRun(returncode=1, stderr="Private video"))
    source = YouTubeSource(tmp_path)
    with pytest.raises(YouTubeUnavailable):
        source.list_entries("https://www.youtube.com/playlist?list=PLPRIVATE", 5)


def test_youtube_fetch_url_uses_direct_url(tmp_path, monkeypatch):
    seen = {}

    class Done:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(command, **kwargs):
        seen["command"] = command
        return Done()

    # Pre-create what yt-dlp would "produce" by intercepting after the call is
    # inspected: mimic the download by creating a file in the template dir.
    def fake_run_producing(command, **kwargs):
        seen["command"] = command
        template = command[command.index("-o") + 1]
        from pathlib import Path
        out = Path(template.replace("%(id)s", "xyz789").replace("%(ext)s", "opus"))
        out.write_bytes(b"fake-opus-file" * 10)
        return Done()

    monkeypatch.setattr("musicbot.youtube.subprocess.run", fake_run_producing)
    source = YouTubeSource(tmp_path)
    path = source.fetch_url("https://www.youtube.com/watch?v=xyz789")
    assert path.exists()
    assert "ytsearch1:" not in " ".join(seen["command"])
    assert "https://www.youtube.com/watch?v=xyz789" in seen["command"]


def make_qobuz():
    creds = QobuzCreds(app_id="1", user_auth_token="t", signing_secret="s",
                       user_agent="ua", format_id=7)
    return QobuzClient(creds)


def qobuz_track(idx, title=None):
    return {"id": 100 + idx, "title": title or f"Song {idx}",
            "performer": {"name": f"Artist {idx}"}, "duration": 200 + idx}


def test_qobuz_playlist_paginates_and_respects_limit():
    q = make_qobuz()
    pages = {
        0: {"name": "My List", "tracks": {"items": [qobuz_track(1), qobuz_track(2)],
                                           "total": 5, "limit": 2, "offset": 0}},
        2: {"name": "My List", "tracks": {"items": [qobuz_track(3), qobuz_track(4)],
                                           "total": 5, "limit": 2, "offset": 2}},
    }
    calls = []

    def fake_get(endpoint, **params):
        calls.append((endpoint, params))
        return pages[params["offset"]]

    q._get = fake_get
    name, tracks, total = q.playlist("555", 4)
    assert name == "My List" and total == 5
    assert [t.id for t in tracks] == [101, 102, 103, 104]
    assert len(calls) == 2 and calls[0][1]["limit"] == 4  # page size = min(100, limit)


def test_expand_youtube_link_clamps_limit_and_builds_items():
    calls = {}

    class FakeYouTube:
        def list_entries(self, url, limit):
            calls["limit"] = limit
            item = QueueItem("Daft Punk - One More Time", title="One More Time",
                             artist="Daft Punk", duration=320,
                             youtube_url="https://www.youtube.com/watch?v=x", origin="P")
            return "P", [item], 1

    spec = classify_link("https://www.youtube.com/playlist?list=PL123")
    result = expand_link(spec, 500, qobuz=None, youtube=FakeYouTube())
    assert isinstance(result, Playlist)
    assert calls["limit"] == 100
    assert result.name == "P" and result.items[0].youtube_url.endswith("x")


def test_expand_qobuz_playlist_items_have_ids():
    q = make_qobuz()
    q._get = lambda endpoint, **params: {
        "name": "Daft Punk", "tracks": {"items": [qobuz_track(1, "Around the World")],
                                         "total": 1}}
    spec = classify_link("https://play.qobuz.com/playlist/5774278")
    result = expand_link(spec, 10, qobuz=q, youtube=None)
    assert result.name == "Daft Punk"
    item = result.items[0]
    assert item.qobuz_id == 101
    assert item.query == "Artist 1 - Around the World"
    assert item.duration == 201


def test_expand_qobuz_failure_becomes_playlist_error():
    q = make_qobuz()

    def boom(endpoint, **params):
        raise QobuzUnavailable("qobuz down")

    q._get = boom
    spec = classify_link("https://play.qobuz.com/playlist/5774278")
    with pytest.raises(PlaylistError):
        expand_link(spec, 10, qobuz=q, youtube=None)


SPOTIFY_HTML = (
    '<html><script id="__NEXT_DATA__" type="application/json">' + json.dumps({
        "props": {"pageProps": {"state": {"data": {"entity": {
            "type": "playlist",
            "name": "Today\u2019s Top Hits",
            "trackList": [
                {"title": "Song A", "subtitle": "Artist A,\u00a0Artist B",
                 "duration": 187906, "uri": "spotify:track:aaa"},
                {"title": "Song B", "subtitle": "Artist C",
                 "duration": 120000, "uri": "spotify:track:bbb"},
            ],
        }}}}}}
    ) + "</script></html>"
)


class FakeResponse:
    def __init__(self, text):
        self.text = text

    def raise_for_status(self):
        if not self.text:
            raise RuntimeError("HTTP 404")


class FakeSession:
    def __init__(self, text):
        self.text = text
        self.urls = []

    def get(self, url, **kwargs):
        self.urls.append(url)
        return FakeResponse(self.text)


def test_spotify_playlist_embed_parses_tracks_and_limit():
    from musicbot.spotify import SpotifyMetadata

    session = FakeSession(SPOTIFY_HTML)
    meta = SpotifyMetadata(session=session)
    name, items = meta.expand("playlist", "37i9dQZF1DXcBWIGoYBM5M", 1)
    assert name == "Today\u2019s Top Hits"
    assert len(items) == 1
    assert session.urls[0].startswith("https://open.spotify.com/embed/playlist/")
    item = items[0]
    assert item.query == "Artist A, Artist B - Song A"
    assert item.title == "Song A"
    assert item.artist == "Artist A, Artist B"
    assert abs(item.duration - 187.906) < 0.01
    assert item.spotify_uri == "spotify:track:aaa"
    assert item.origin == "Today\u2019s Top Hits"


def test_spotify_embed_without_data_raises():
    from musicbot.spotify import SpotifyMetadata

    meta = SpotifyMetadata(session=FakeSession("<html>nope</html>"))
    with pytest.raises(ValueError):
        meta.expand("playlist", "37i9dQZF1DXcBWIGoYBM5M", 5)


def test_spotify_single_track_embed_parses_entity():
    from musicbot.spotify import SpotifyMetadata

    html = ('<script id="__NEXT_DATA__">' + json.dumps({
        "props": {"pageProps": {"state": {"data": {"entity": {
            "type": "track", "title": "Song A", "subtitle": "Artist A",
            "duration": 187906, "uri": "spotify:track:aaa",
        }}}}}} ) + "</script>")
    meta = SpotifyMetadata(session=FakeSession(html))
    name, items = meta.expand("track", "aaa", 5)
    assert len(items) == 1 and items[0].spotify_uri == "spotify:track:aaa"


def test_expand_spotify_link_wraps_and_returns_items():
    class FakeSpotify:
        def expand(self, kind, source_id, limit):
            return "List", [QueueItem("A - B", title="B", artist="A",
                                      spotify_uri="spotify:track:1", origin="List")]

    spec = classify_link("https://open.spotify.com/playlist/abc")
    result = expand_link(spec, 10, qobuz=None, youtube=None, spotify=FakeSpotify())
    assert result.name == "List" and result.items[0].spotify_uri == "spotify:track:1"


def test_expand_unknown_spec_raises_playlist_error():
    with pytest.raises(PlaylistError):
        expand_link(LinkSpec("unknown", "playlist", "1", "https://x"), 5, None, None)
