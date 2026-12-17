"""Named local clips — the override tier that wins over everything else.

Drop an audio file into ``local/`` and its filename becomes a play word:
``local/grim.mp3`` is ``/play grim``.  Matching is **exact** on the normalised
filename stem, never fuzzy, so a clip can deliberately shadow a real song
(``local/one more time.mp3`` beats the Daft Punk track) without a similar-sounding
request ever getting hijacked by a meme clip.

The directory is re-scanned when its mtime changes, so a dropped file is playable
without restarting the bot.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path

from .matching import normalize

log = logging.getLogger(__name__)

AUDIO_SUFFIXES = {".flac", ".m4a", ".mp3", ".opus", ".ogg", ".wav"}
REFRESH_INTERVAL_SECONDS = 5.0


@dataclass
class Clip:
    path: Path
    name: str          # filename stem, as the user typed it
    key: str           # normalize(stem) — the lookup key

    @property
    def title(self) -> str:
        return self.name

    def duration(self) -> float:
        try:
            from mutagen import File as MutagenFile

            audio = MutagenFile(str(self.path))
            if audio is not None and audio.info is not None:
                return float(audio.info.length)
        except Exception:  # a broken tag must not break playback
            log.warning("could not read duration of clip %s", self.path)
        return 0.0


def _strip_suffix(text: str) -> str:
    """``grim.mp3`` -> ``grim`` so a pasted filename still matches."""
    candidate = text.strip()
    for suffix in AUDIO_SUFFIXES:
        if candidate.lower().endswith(suffix):
            return candidate[: -len(suffix)]
    return candidate


class LocalClips:
    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)
        self._by_key: dict[str, Clip] = {}
        self._mtime: float | None = None
        self._scanned_at: float = 0.0

    # ---- indexing --------------------------------------------------------
    def scan(self) -> int:
        """(Re)read the directory. Missing dir is fine — tier is just empty."""
        self._mtime = self._current_mtime()
        self._scanned_at = time.monotonic()
        clips: dict[str, Clip] = {}
        if not self.directory.is_dir():
            self._by_key = {}
            return 0
        for path in sorted(self.directory.iterdir()):
            if not path.is_file() or path.suffix.lower() not in AUDIO_SUFFIXES:
                continue
            key = normalize(path.stem)
            if not key:
                continue
            if key in clips:
                log.warning("duplicate clip name %r: keeping %s, ignoring %s",
                            key, clips[key].path.name, path.name)
                continue
            clips[key] = Clip(path=path, name=path.stem, key=key)
        self._by_key = clips
        log.info("local clips: %d in %s", len(clips), self.directory)
        return len(clips)

    def _current_mtime(self) -> float | None:
        try:
            return self.directory.stat().st_mtime
        except OSError:
            return None

    def _refresh_if_stale(self) -> None:
        # mtime can stay the same when a file lands in the same timestamp tick;
        # a bounded periodic rescan covers that without walking on every lookup.
        if (self._current_mtime() != self._mtime
                or time.monotonic() - self._scanned_at >= REFRESH_INTERVAL_SECONDS):
            self.scan()

    # ---- lookup ----------------------------------------------------------
    def lookup(self, query: str) -> Clip | None:
        self._refresh_if_stale()
        if not self._by_key:
            return None
        key = normalize(_strip_suffix(query or ""))
        return self._by_key.get(key) if key else None

    def all(self) -> list[Clip]:
        self._refresh_if_stale()
        return list(self._by_key.values())
