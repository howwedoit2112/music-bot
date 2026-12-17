"""Recognise playlist and track links for YouTube, Spotify and Qobuz.

Classification only — no network access.  `playlists.expand_link` takes a
`LinkSpec` and turns it into queue items.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse

SERVICES = {"youtube", "spotify", "qobuz"}
KINDS = {"playlist", "track"}


@dataclass(frozen=True)
class LinkSpec:
    service: str
    kind: str
    source_id: str
    url: str
    playlist_id: str | None = None


_YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com",
                  "music.youtube.com", "youtu.be"}
_SPOTIFY_HOSTS = {"open.spotify.com", "play.spotify.com"}
_SPOTIFY_URI = re.compile(r"^spotify:(playlist|track):([A-Za-z0-9]+)$")
_SPOTIFY_PATH = re.compile(r"^/(?:intl-[a-z]{2}(?:-[a-z]{2})?/)?(playlist|track)/([A-Za-z0-9]+)")
_QOBUZ_PLAYLIST_PATH = re.compile(r"^/(?:[a-z]{2}-[a-z]{2}/)?playlists?/(?:[^/]+/)?(\d+)$")
_QOBUZ_TRACK_PATH = re.compile(r"^/(?:[a-z]{2}-[a-z]{2}/)?tracks?/(\d+)$")
_QOBUZ_HOSTS = {"play.qobuz.com", "open.qobuz.com", "www.qobuz.com", "qobuz.com",
                "listen.qobuz.com"}


def _host(url: str) -> tuple[str, str]:
    """Return (normalised host, path) for a URL, or ("", "") if not one."""
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return "", ""
    if parsed.scheme not in ("http", "https"):
        return "", ""
    host = (parsed.hostname or "").lower().rstrip(".")
    if host.startswith("www.") and host not in _YOUTUBE_HOSTS and host not in _QOBUZ_HOSTS:
        host = host  # keep explicit; membership checks below list www forms
    return host, parsed.path or "/"


def classify_link(url: str) -> LinkSpec | None:
    raw = (url or "").strip()
    if not raw:
        return None

    uri = _SPOTIFY_URI.match(raw)
    if uri:
        kind, source_id = uri.group(1), uri.group(2)
        return LinkSpec("spotify", kind, source_id, raw,
                        playlist_id=source_id if kind == "playlist" else None)

    host, path = _host(raw)
    if not host:
        return None

    if host == "youtu.be":
        video = path.strip("/").split("/")[0]
        playlist = (parse_qs(urlparse(raw).query).get("list") or [""])[0]
        if playlist:
            return LinkSpec("youtube", "playlist", playlist, raw, playlist_id=playlist)
        return LinkSpec("youtube", "track", video, raw) if video else None
    if host in _YOUTUBE_HOSTS:
        return _classify_youtube(raw, host, path)
    if host in _SPOTIFY_HOSTS:
        match = _SPOTIFY_PATH.match(path)
        if not match:
            return None
        kind, source_id = match.group(1), match.group(2)
        return LinkSpec("spotify", kind, source_id, raw,
                        playlist_id=source_id if kind == "playlist" else None)
    if host in _QOBUZ_HOSTS:
        return _classify_qobuz(raw, host, path)
    return None


def _classify_youtube(raw: str, host: str, path: str) -> LinkSpec | None:
    query = parse_qs(urlparse(raw).query)

    if path.startswith("/playlist"):
        playlist = (query.get("list") or [""])[0]
        if not playlist:
            return None
        return LinkSpec("youtube", "playlist", playlist, raw, playlist_id=playlist)

    if path.startswith("/watch"):
        playlist = (query.get("list") or [""])[0]
        if playlist:
            return LinkSpec("youtube", "playlist", playlist, raw, playlist_id=playlist)
        video = (query.get("v") or [""])[0]
        if not video:
            return None
        return LinkSpec("youtube", "track", video, raw)

    if path.startswith("/shorts/"):
        parts = [p for p in path.split("/") if p]
        if len(parts) >= 2:
            return LinkSpec("youtube", "track", parts[1], raw)
    return None


def _classify_qobuz(raw: str, host: str, path: str) -> LinkSpec | None:
    playlist = _QOBUZ_PLAYLIST_PATH.match(path)
    if playlist:
        pid = playlist.group(1)
        return LinkSpec("qobuz", "playlist", pid, raw, playlist_id=pid)
    track = _QOBUZ_TRACK_PATH.match(path)
    if track:
        return LinkSpec("qobuz", "track", track.group(1), raw)
    return None
