"""Three-tier resolver: cache -> local library -> Qobuz -> YouTube.

``resolve()`` / ``resolve_item()`` are synchronous and network-bound; callers
run them in a thread.  They never raise anything except ``ResolutionFailed``,
which carries one reason per tier that failed so the user can be told
something true.

A `QueueItem` may carry hints from a playlist link: an exact Qobuz track id, a
YouTube video URL, and the track's duration (used as the duration gate).
"""
from __future__ import annotations

import logging
import tempfile
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Callable

from .cache import Cache
from .library import Library
from .local import LocalClips
from .matching import best_match, parse_artist_title
from .qobuz import QobuzClient, QobuzError
from .state import QueueItem
from .youtube import YouTubeSource, YouTubeUnavailable


def _coerce(value: "QueueItem | str") -> QueueItem:
    return value if isinstance(value, QueueItem) else QueueItem(str(value or ""))


class ResolutionFailed(RuntimeError):
    """Every tier failed. ``reasons`` explains each one."""

    def __init__(self, query: str, reasons: list[str]) -> None:
        self.query = query
        self.reasons = reasons
        super().__init__(f"could not resolve {query!r}: " + "; ".join(reasons))


@dataclass
class Resolution:
    path: Path
    source: str
    title: str
    artist: str
    duration: float


class Resolver:
    def __init__(
        self,
        cache: Cache,
        library: Library,
        qobuz: QobuzClient,
        youtube: YouTubeSource,
        log: logging.Logger | None = None,
        clips: LocalClips | None = None,
        nas=None,
    ) -> None:
        self.cache = cache
        self.library = library
        self.qobuz = qobuz
        self.youtube = youtube
        self.clips = clips
        self.nas = nas
        self.log = log or logging.getLogger(__name__)
        self.on_token_expired: Callable[[str], None] | None = None
        self._expiry_notified = False

    # ---- helpers ---------------------------------------------------------
    def _label(self, query: str) -> SimpleNamespace:
        artist, title = parse_artist_title(query)
        return SimpleNamespace(
            title=title, artist=artist or "", album="", track_number=0, duration=0.0
        )

    @staticmethod
    def _aliases(item: QueueItem) -> tuple[str, ...]:
        options = [item.query]
        if item.artist and item.title:
            options.append(f"{item.artist} {item.title}")
        return tuple(dict.fromkeys(value.strip() for value in options if value.strip()))

    def _submit_to_nas(self, path: Path) -> None:
        if self.nas is None:
            return
        try:
            self.nas.submit(path)
        except Exception:  # noqa: BLE001 - NAS sync must never break playback
            self.log.exception("nas sync submit failed for %s", path)

    def _note_expiry(self, message: str) -> None:
        if self._expiry_notified:
            return
        self._expiry_notified = True
        self.log.error("qobuz disabled: %s", message)
        if self.on_token_expired:
            try:
                self.on_token_expired(message)
            except Exception:  # a bad callback must not kill resolution
                self.log.exception("token-expired callback raised")

    # ---- tiers -----------------------------------------------------------
    def _from_local(self, item: QueueItem) -> Resolution | None:
        """A named clip beats cache, library, Qobuz and YouTube alike."""
        item = _coerce(item)
        if self.clips is None:
            return None
        for key in (item.query, item.title):
            if not key:
                continue
            clip = self.clips.lookup(key)
            if clip is None:
                continue
            if not clip.path.exists():
                self.log.warning("local clip vanished since the scan: %s", clip.path)
                continue
            return Resolution(clip.path, "local", clip.title, "", clip.duration())
        return None

    def _from_cache(self, item: QueueItem) -> Resolution | None:
        item = _coerce(item)
        for key in self._aliases(item):
            hit = self.cache.lookup(key)
            if hit is None:
                continue
            if (item.duration > 0 and hit.duration > 0
                    and abs(hit.duration - item.duration) > item.duration * 0.15):
                continue
            return Resolution(hit.path, "cache", hit.title, hit.artist, hit.duration)
        return None

    def _from_library(self, item: QueueItem) -> Resolution | None:
        item = _coerce(item)
        if not self.library.available:
            return None
        hits = self.library.search(item.query)
        if not hits:
            return None
        track = best_match(item.query, hits, ref_duration=item.duration or None, floor=0.30)
        if track is None:
            return None
        entry = self.cache.store(track.path, track, "library",
                                 aliases=self._aliases(item), move=False)
        return Resolution(entry.path, "library", entry.title, entry.artist, entry.duration)

    def _from_qobuz(self, item: QueueItem) -> Resolution | None:
        item = _coerce(item)
        if item.qobuz_id is not None:
            chosen = self.qobuz.get_track(item.qobuz_id)
        else:
            candidates = self.qobuz.search_tracks(item.query, limit=10)
            if not candidates:
                return None
            chosen = best_match(item.query, candidates, ref_duration=item.duration or None,
                                floor=0.30)
            if chosen is None:
                return None
        with tempfile.TemporaryDirectory(dir=self.cache.root) as tmp:
            staged = Path(tmp) / "track.flac"
            self.qobuz.download(chosen.id, staged)
            entry = self.cache.store(staged, chosen, "qobuz", aliases=self._aliases(item))
        self._submit_to_nas(entry.path)
        return Resolution(entry.path, "qobuz", entry.title, entry.artist, entry.duration)

    def _from_youtube(self, item: QueueItem) -> Resolution | None:
        item = _coerce(item)
        if not self.youtube.probe():
            raise YouTubeUnavailable("yt-dlp probe failed")
        if item.youtube_url:
            path = self.youtube.fetch_url(item.youtube_url)
        else:
            path = self.youtube.fetch(item.query)
        if not self.youtube.validate(path):
            raise YouTubeUnavailable("downloaded audio did not validate")
        label = self._label(item.query)
        if item.title:
            label = SimpleNamespace(
                title=item.title, artist=item.artist or label.artist, album="",
                track_number=0, duration=item.duration or 0.0,
            )
        entry = self.cache.store(path, label, "youtube", aliases=self._aliases(item))
        self._submit_to_nas(entry.path)
        return Resolution(entry.path, "youtube", entry.title, entry.artist, entry.duration)

    # ---- public ----------------------------------------------------------
    def resolve(self, query: str) -> Resolution:
        return self.resolve_item(QueueItem(query or ""))

    def resolve_item(self, item: QueueItem) -> Resolution:
        query = str(item).strip()
        if not query:
            raise ResolutionFailed(query, ["empty query"])

        reasons: list[str] = []
        for name, tier in (
            ("local", self._from_local),
            ("cache", self._from_cache),
            ("library", self._from_library),
            ("qobuz", self._from_qobuz),
            ("youtube", self._from_youtube),
        ):
            try:
                result = tier(item)
            except QobuzError as exc:
                if "token" in str(exc).lower() or "signature" in str(exc).lower():
                    self._note_expiry(str(exc))
                reasons.append(f"{name}: {exc}")
                continue
            except (YouTubeUnavailable, OSError, ValueError) as exc:
                reasons.append(f"{name}: {exc}")
                continue
            except Exception as exc:  # noqa: BLE001 - one tier must not kill the rest
                self.log.exception("%s tier crashed", name)
                reasons.append(f"{name}: unexpected {type(exc).__name__}: {exc}")
                continue
            if result:
                self.log.info("resolved %r via %s -> %s", query, result.source, result.path)
                return result

        raise ResolutionFailed(query, reasons)
