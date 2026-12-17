"""Turn a classified link (`links.LinkSpec`) into queued `QueueItem`s.

Blocking (network-bound): commands call `expand_link` via `asyncio.to_thread`.
"""
from __future__ import annotations

from dataclasses import dataclass

from .links import LinkSpec
from .qobuz import QobuzClient, QobuzError
from .spotify import SpotifyMetadata
from .state import QueueItem
from .youtube import YouTubeSource, YouTubeUnavailable

DEFAULT_LIMIT = 50
MAX_LIMIT = 100


class PlaylistError(RuntimeError):
    """A link could not be expanded into tracks."""


@dataclass
class Playlist:
    name: str
    items: list[QueueItem]
    total: int | None = None


def clamp_limit(limit: int | None) -> int:
    try:
        value = int(limit if limit is not None else DEFAULT_LIMIT)
    except (TypeError, ValueError):
        value = DEFAULT_LIMIT
    return max(1, min(MAX_LIMIT, value))


def expand_link(
    spec: LinkSpec,
    limit: int,
    qobuz: QobuzClient | None,
    youtube: YouTubeSource | None,
    spotify: SpotifyMetadata | None = None,
) -> Playlist:
    limit = clamp_limit(limit)
    service = spec.service if isinstance(spec, LinkSpec) else None
    if service == "youtube":
        if youtube is None:
            raise PlaylistError("YouTube access is unavailable")
        url = spec.url if spec.kind == "playlist" else (
            f"https://www.youtube.com/watch?v={spec.source_id}")
        try:
            name, items, total = youtube.list_entries(url, limit)
        except YouTubeUnavailable as exc:
            raise PlaylistError(f"YouTube: {exc}") from exc
        return Playlist(name, items[:limit], total=total)

    if service == "qobuz":
        if qobuz is None:
            raise PlaylistError("Qobuz access is unavailable")
        total: int | None = None
        try:
            if spec.kind == "playlist":
                name, tracks, total = qobuz.playlist(spec.source_id, limit)
            else:
                track = qobuz.get_track(int(spec.source_id))
                name, tracks, total = "Qobuz track", [track], 1
        except (QobuzError, ValueError) as exc:
            raise PlaylistError(f"Qobuz: {exc}") from exc
        items = [
            QueueItem(
                f"{track.artist} - {track.title}" if track.artist else track.title,
                title=track.title, artist=track.artist, duration=track.duration,
                qobuz_id=track.id, origin=name,
            )
            for track in tracks[:limit]
        ]
        return Playlist(name, items, total=total)

    if service == "spotify":
        try:
            name, items = (spotify or SpotifyMetadata()).expand(
                spec.kind, spec.source_id, limit)
        except Exception as exc:  # noqa: BLE001 - network/parse errors
            raise PlaylistError(f"Spotify: {exc}") from exc
        return Playlist(name, items[:limit])

    raise PlaylistError("That link isn't supported.")
