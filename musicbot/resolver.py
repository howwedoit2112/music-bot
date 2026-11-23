"""Three-tier resolver: cache -> local library -> Qobuz -> YouTube.

``resolve()`` is synchronous and network-bound; callers run it in a thread.
It never raises anything except ``ResolutionFailed``, which carries one reason
per tier that failed so the user can be told something true.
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
from .matching import best_match, parse_artist_title
from .qobuz import QobuzClient, QobuzError
from .youtube import YouTubeSource, YouTubeUnavailable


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
    ) -> None:
        self.cache = cache
        self.library = library
        self.qobuz = qobuz
        self.youtube = youtube
        self.log = log or logging.getLogger(__name__)
        self.on_token_expired: Callable[[str], None] | None = None
        self._expiry_notified = False

    # ---- helpers ---------------------------------------------------------
    def _label(self, query: str) -> SimpleNamespace:
        artist, title = parse_artist_title(query)
        return SimpleNamespace(
            title=title, artist=artist or "", album="", track_number=0, duration=0.0
        )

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
    def _from_cache(self, query: str) -> Resolution | None:
        hit = self.cache.lookup(query)
        if hit is None:
            return None
        return Resolution(hit.path, "cache", hit.title, hit.artist, hit.duration)

    def _from_library(self, query: str) -> Resolution | None:
        if not self.library.available:
            return None
        hits = self.library.search(query)
        if not hits:
            return None
        track = best_match(query, hits, floor=0.30)
        if track is None:
            return None
        entry = self.cache.store(track.path, track, "library",
                                 aliases=(query,), move=False)
        return Resolution(entry.path, "library", entry.title, entry.artist, entry.duration)

    def _from_qobuz(self, query: str) -> Resolution | None:
        candidates = self.qobuz.search_tracks(query, limit=10)
        if not candidates:
            return None
        chosen = best_match(query, candidates, floor=0.30)
        if chosen is None:
            return None
        with tempfile.TemporaryDirectory(dir=self.cache.root) as tmp:
            staged = Path(tmp) / "track.flac"
            self.qobuz.download(chosen.id, staged)
            entry = self.cache.store(staged, chosen, "qobuz", aliases=(query,))
        return Resolution(entry.path, "qobuz", entry.title, entry.artist, entry.duration)

    def _from_youtube(self, query: str) -> Resolution | None:
        if not self.youtube.probe():
            raise YouTubeUnavailable("yt-dlp probe failed")
        path = self.youtube.fetch(query)
        if not self.youtube.validate(path):
            raise YouTubeUnavailable("downloaded audio did not validate")
        entry = self.cache.store(path, self._label(query), "youtube", aliases=(query,))
        return Resolution(entry.path, "youtube", entry.title, entry.artist, entry.duration)

    # ---- public ----------------------------------------------------------
    def resolve(self, query: str) -> Resolution:
        query = (query or "").strip()
        if not query:
            raise ResolutionFailed(query, ["empty query"])

        cached = self._from_cache(query)
        if cached:
            self.log.info("resolved %r from cache", query)
            return cached

        reasons: list[str] = []
        for name, tier in (
            ("library", self._from_library),
            ("qobuz", self._from_qobuz),
            ("youtube", self._from_youtube),
        ):
            try:
                result = tier(query)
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
