"""On-disk cache: correct FLACs with correct tags, plus a replay index.

Every file that enters the cache is ffprobe-validated first.  A file that does
not decode is deleted and the attempt is reported as a failure, because a
"cached" file that ffmpeg refuses is worse than no cache at all.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .matching import normalize, parse_artist_title

log = logging.getLogger(__name__)

ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
FREE_FLOOR_BYTES = 2 * 1024 ** 3
MAX_COMPONENT = 80
YOUNG_ENTRY_SECONDS = 30 * 24 * 3600


def sanitize(component: str) -> str:
    """Make one path component safe and legal on Windows."""
    cleaned = ILLEGAL.sub(" ", component or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip().rstrip(". ")
    if not cleaned or set(cleaned) <= {"."}:
        return "Unknown"
    return cleaned[:MAX_COMPONENT]


def probe(path: Path) -> dict[str, Any]:
    """ffprobe a media file; raises ValueError when it is not decodable audio."""
    command = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration,format_name",
        "-show_entries", "stream=codec_name,codec_type",
        "-of", "json", str(path),
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"ffprobe could not run: {exc}") from exc
    if result.returncode != 0:
        raise ValueError(f"ffprobe rejected the file: {result.stderr.strip()[:160]}")
    try:
        payload = json.loads(result.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError(f"ffprobe returned junk: {exc}") from exc

    streams = [s for s in payload.get("streams", []) if s.get("codec_type") == "audio"]
    if not streams:
        raise ValueError("ffprobe found no audio stream")
    fmt = payload.get("format", {})
    try:
        duration = float(fmt.get("duration") or 0.0)
    except (TypeError, ValueError):
        duration = 0.0
    if duration <= 0:
        raise ValueError("ffprobe reported zero duration")
    return {"codec": streams[0].get("codec_name"), "duration": duration}


@dataclass
class CacheEntry:
    path: Path
    key: str
    title: str
    artist: str
    album: str
    source: str
    duration: float


class Cache:
    def __init__(self, root: Path, cap_gb: int = 50) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.cap_gb = cap_gb
        self.index_path = self.root.parent / "data" / "index.json"
        self.index_path.parent.mkdir(parents=True, exist_ok=True)

    # ---- index -----------------------------------------------------------
    def _read_index(self) -> dict[str, dict[str, Any]]:
        if not self.index_path.exists():
            return {}
        try:
            return json.loads(self.index_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            log.warning("cache index unreadable, starting fresh")
            return {}

    def _write_index(self, index: dict[str, dict[str, Any]]) -> None:
        tmp = self.index_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(index, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.index_path)

    @staticmethod
    def key_for(artist: str, title: str) -> str:
        return f"{normalize(artist) or 'unknown'}|{normalize(title) or 'unknown'}"

    # ---- lookups ---------------------------------------------------------
    def _entry(self, key: str, row: dict[str, Any], index: dict[str, dict[str, Any]]) -> CacheEntry | None:
        path = Path(row["path"])
        if not path.exists():
            log.warning("cache index points at a missing file, dropping %s", path)
            index.pop(key, None)
            self._write_index(index)
            return None
        return CacheEntry(path=path, key=key, **{k: row.get(k, "") for k in
                          ("title", "artist", "album", "source")},
                          duration=float(row.get("duration") or 0.0))

    def lookup(self, query: str) -> CacheEntry | None:
        index = self._read_index()
        if not index:
            return None

        candidates = [normalize(query)]
        artist, title = parse_artist_title(query)
        if artist:
            candidates.append(self.key_for(artist, title))
            candidates.append(normalize(f"{artist} {title}"))
        else:
            candidates.append(normalize(title))

        for key in candidates:
            row = index.get(key)
            if row:
                entry = self._entry(key, row, index)
                if entry:
                    return entry

        # Loose pass: a free-text query ("beyonce halo") against stored tags.
        wanted = normalize(query)
        for key, row in list(index.items()):
            haystack = normalize(f"{row.get('artist', '')} {row.get('title', '')}")
            if haystack == wanted or normalize(row.get("title", "")) == wanted:
                entry = self._entry(key, row, index)
                if entry:
                    return entry
        return None

    # ---- writing ---------------------------------------------------------
    def store(self, src: Path, track: Any, source: str, aliases: tuple[str, ...] = (),
              move: bool = True) -> CacheEntry:
        src = Path(src)
        info = probe(src)  # raises ValueError on unusable audio

        artist = sanitize(getattr(track, "artist", "") or "Unknown Artist")
        album = sanitize(getattr(track, "album", "") or "Unknown Album")
        title = sanitize(getattr(track, "title", "") or src.stem)
        number = int(getattr(track, "track_number", 0) or 0)

        dest_dir = self.root / artist / album
        dest_dir.mkdir(parents=True, exist_ok=True)
        ext = src.suffix.lower() or ".flac"
        name = f"{number:02d} - {title}{ext}" if number else f"{title}{ext}"
        dest = dest_dir / name

        if dest.exists() and dest.stat().st_size > 4096:
            if move:
                src.unlink(missing_ok=True)
        elif move:
            shutil.move(str(src), str(dest))
        else:
            shutil.copy2(str(src), str(dest))

        self._tag(dest, track, info)

        key = self.key_for(getattr(track, "artist", ""), getattr(track, "title", ""))
        index = self._read_index()
        row = {
            "path": str(dest),
            "title": getattr(track, "title", "") or title,
            "artist": getattr(track, "artist", ""),
            "album": getattr(track, "album", ""),
            "source": source,
            "duration": info["duration"],
            "added": int(time.time()),
        }
        index[key] = row
        for alias in aliases:
            norm = normalize(alias)
            if norm:
                index.setdefault(norm, row)
        self._write_index(index)

        log.info("cached %s (%s, %.1fs, %s)", dest.name, source, info["duration"], key)
        return CacheEntry(path=dest, key=key, **{k: row[k] for k in
                          ("title", "artist", "album", "source", "duration")})

    @staticmethod
    def _tag(path: Path, track: Any, info: dict[str, Any]) -> None:
        if path.suffix.lower() != ".flac":
            return  # opus/webm from the YouTube tier keeps its own tags
        try:
            from mutagen.flac import FLAC

            audio = FLAC(str(path))
            audio["title"] = [getattr(track, "title", "") or path.stem]
            audio["artist"] = [getattr(track, "artist", "") or "Unknown Artist"]
            if getattr(track, "album", ""):
                audio["album"] = [track.album]
            if getattr(track, "track_number", 0):
                audio["tracknumber"] = [str(track.track_number)]
            audio.save()
        except Exception as exc:  # tagging must never lose the download
            log.warning("could not tag %s: %s", path.name, exc)

    # ---- housekeeping ----------------------------------------------------
    def _free_bytes(self) -> int:
        try:
            return shutil.disk_usage(self.root).free
        except OSError:
            return 0

    def free_space_ok(self, need_bytes: int = 0) -> bool:
        return self._free_bytes() - need_bytes >= FREE_FLOOR_BYTES

    def total_bytes(self) -> int:
        return sum(p.stat().st_size for p in self.root.rglob("*") if p.is_file())

    def evict(self) -> int:
        """Drop least-recently-used files until under the cap. Returns bytes freed."""
        cap = self.cap_gb * 1024 ** 3
        files = sorted(
            (p for p in self.root.rglob("*") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
        )
        protected = {
            Path(row["path"])
            for row in self._read_index().values()
            if time.time() - int(row.get("added", 0)) < YOUNG_ENTRY_SECONDS
        }
        freed = 0
        for path in files:
            if self.total_bytes() <= cap:
                break
            if path in protected:
                continue
            try:
                size = path.stat().st_size
                path.unlink()
                freed += size
                log.info("evicted %s (%d bytes)", path.name, size)
            except OSError:
                continue
        return freed
