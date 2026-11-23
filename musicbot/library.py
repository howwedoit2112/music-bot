"""Local NAS library index (tier 1).

The share can be slow or absent; ``build()`` tolerates both and reports
``available = False`` rather than raising.  Matching happens on tags, never on
directory names, because the tree is hand-organised and inconsistent.
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass
from difflib import SequenceMatcher
from pathlib import Path

from .matching import normalize, parse_artist_title

log = logging.getLogger(__name__)

AUDIO_SUFFIXES = {".flac", ".m4a", ".mp3", ".opus", ".ogg", ".wav"}
SKIP_DIRS = {"$RECYCLE.BIN", "System Volume Information", "@eaDir"}
MAX_FILES = 20000


@dataclass
class LibraryTrack:
    path: Path
    title: str
    artist: str
    album: str
    duration: float


class Library:
    def __init__(self, music_dir: Path, index_path: Path) -> None:
        self.music_dir = Path(music_dir)
        self.index_path = Path(index_path)
        self.available = False
        self.tracks: list[LibraryTrack] = []

    # ---- building --------------------------------------------------------
    def build(self) -> int:
        if not self.music_dir.exists():
            log.warning("music share unreachable: %s", self.music_dir)
            self.available = False
            return 0

        found: list[LibraryTrack] = []
        skipped = 0
        try:
            for root, dirs, files in os.walk(self.music_dir):
                dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".trash")]
                for name in files:
                    if len(found) >= MAX_FILES:
                        break
                    suffix = Path(name).suffix.lower()
                    if suffix not in AUDIO_SUFFIXES:
                        continue
                    track = self._read_tags(Path(root) / name, suffix)
                    if track is None:
                        skipped += 1
                    else:
                        found.append(track)
        except OSError as exc:
            log.warning("library walk failed: %s", exc)
            self.available = False
            return 0

        self.tracks = found
        self.available = bool(found)
        self._write()
        log.info("library indexed: %d tracks (%d unreadable)", len(found), skipped)
        return len(found)

    @staticmethod
    def _read_tags(path: Path, suffix: str) -> LibraryTrack | None:
        try:
            if suffix == ".flac":
                from mutagen.flac import FLAC

                audio = FLAC(str(path))
                title = (audio.get("title") or [path.stem])[0]
                artist = (audio.get("artist") or [""])[0]
                album = (audio.get("album") or [""])[0]
                duration = float(audio.info.length)
            else:
                from mutagen import File as MutagenFile

                audio = MutagenFile(str(path))
                if audio is None or audio.info is None:
                    return None
                title = str((audio.tags or {}).get("title", [path.stem])[0]) if audio.tags else path.stem
                artist = str((audio.tags or {}).get("artist", [""])[0]) if audio.tags else ""
                album = str((audio.tags or {}).get("album", [""])[0]) if audio.tags else ""
                duration = float(audio.info.length)
        except Exception:
            return None

        return LibraryTrack(
            path=path,
            title=str(title or path.stem),
            artist=str(artist or ""),
            album=str(album or ""),
            duration=duration,
        )

    # ---- persistence -----------------------------------------------------
    def _write(self) -> None:
        payload = [
            {**asdict(track), "path": str(track.path)} for track in self.tracks
        ]
        tmp = self.index_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.index_path)

    def load(self) -> bool:
        if not self.index_path.exists():
            return False
        try:
            rows = json.loads(self.index_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return False
        self.tracks = [
            LibraryTrack(path=Path(r["path"]), title=r["title"], artist=r["artist"],
                         album=r.get("album", ""), duration=float(r.get("duration") or 0))
            for r in rows
        ]
        self.available = bool(self.tracks)
        return self.available

    # ---- search ----------------------------------------------------------
    def search(self, query: str, limit: int = 5) -> list[LibraryTrack]:
        if not self.tracks:
            return []
        wanted = normalize(query)
        artist_hint, title_hint = parse_artist_title(query)
        wanted_text = normalize(f"{artist_hint or ''} {title_hint}")

        scored: list[tuple[float, LibraryTrack]] = []
        for track in self.tracks:
            haystack = normalize(f"{track.artist} {track.title}")
            ratio = SequenceMatcher(None, wanted_text, haystack).ratio()
            if wanted and (wanted in haystack or normalize(track.title) in wanted):
                ratio = max(ratio, 0.85)
            if ratio >= 0.55:
                scored.append((ratio, track))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [track for _, track in scored[:limit]]
