"""YouTube fallback tier.

Only reached when the local library and Qobuz both miss.  Downloads the best
audio stream and keeps it in its native container -- transcoding lossy audio to
lossy FLAC would be a lie told to the cache.
"""
from __future__ import annotations

import json
import logging
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from .cache import probe
from .matching import clean_title as _clean_title, normalize
from .state import QueueItem

log = logging.getLogger(__name__)


class YouTubeUnavailable(RuntimeError):
    """yt-dlp could not produce audio for the query."""


class YouTubeSource:
    def __init__(self, work_dir: Path, timeout: int = 180) -> None:
        self.work_dir = Path(work_dir)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.timeout = timeout
        self._probe_result: bool | None = None

    def probe(self) -> bool:
        """One cheap search; proves the binary works before we depend on it."""
        if self._probe_result is not None:
            return self._probe_result
        command = [
            sys.executable, "-m", "yt_dlp",
            "--simulate", "--no-warnings", "--no-playlist",
            "ytsearch1:daft punk one more time",
        ]
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=45)
            self._probe_result = result.returncode == 0
            if not self._probe_result:
                log.warning("yt-dlp probe failed: %s", result.stderr.strip()[:200])
        except (OSError, subprocess.TimeoutExpired) as exc:
            log.warning("yt-dlp probe could not run: %s", exc)
            self._probe_result = False
        return self._probe_result

    def list_entries(self, url: str, limit: int) -> tuple[str, list[QueueItem], int | None]:
        """Expand a playlist (or single video) URL to (name, items, total)."""
        command = [
            sys.executable, "-m", "yt_dlp",
            "--flat-playlist", "-J",
            "--playlist-end", str(limit),
            "--no-warnings",
            url,
        ]
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=self.timeout)
        except subprocess.TimeoutExpired as exc:
            raise YouTubeUnavailable(f"yt-dlp timed out after {self.timeout}s") from exc
        except OSError as exc:
            raise YouTubeUnavailable(f"yt-dlp could not run: {exc}") from exc
        if result.returncode != 0:
            raise YouTubeUnavailable(f"yt-dlp failed: {result.stderr.strip()[:200]}")
        try:
            payload = json.loads(result.stdout or "{}")
        except json.JSONDecodeError as exc:
            raise YouTubeUnavailable(f"yt-dlp returned unreadable JSON: {exc}") from exc

        if payload.get("_type") == "playlist":
            name = str(payload.get("title") or "YouTube playlist")
            entries = payload.get("entries") or []
            raw_total = payload.get("playlist_count")
            total = int(raw_total) if raw_total else None
        else:
            # Single video: yt-dlp returns the video object itself.
            name = str(payload.get("title") or "YouTube video")
            entries = [payload]
            total = 1

        items: list[QueueItem] = []
        for entry in entries[:limit]:
            video_id = entry.get("id")
            title = str(entry.get("title") or "").strip()
            if not video_id or not title:
                continue
            artist = str(entry.get("channel") or entry.get("uploader")
                         or entry.get("artist") or "").strip()
            duration = float(entry.get("duration") or 0.0)
            clean = _clean_title(title)
            artist_norm = normalize(artist)
            if artist and artist_norm and artist_norm not in normalize(clean):
                query = f"{artist} - {clean}"
            else:
                query = clean
            items.append(QueueItem(
                query, title=clean, artist=artist, duration=duration,
                youtube_url=str(entry.get("webpage_url")
                                or f"https://www.youtube.com/watch?v={video_id}"),
                origin=name,
            ))
        return name, items, total

    def fetch(self, query: str) -> Path:
        return self._download(f"ytsearch1:{query}")

    def fetch_url(self, url: str) -> Path:
        return self._download(url)

    def _download(self, target: str) -> Path:
        staging = Path(tempfile.mkdtemp(dir=self.work_dir, prefix="dl-"))
        template = str(staging / "%(id)s.%(ext)s")
        command = [
            sys.executable, "-m", "yt_dlp",
            "--no-playlist",
            "--no-warnings",
            "-f", "bestaudio/best",
            "-x", "--audio-format", "opus", "--audio-quality", "0",
            "-o", template,
            target,
        ]
        try:
            result = subprocess.run(
                command, capture_output=True, text=True, timeout=self.timeout
            )
        except subprocess.TimeoutExpired as exc:
            shutil.rmtree(staging, ignore_errors=True)
            raise YouTubeUnavailable(f"yt-dlp timed out after {self.timeout}s") from exc
        except OSError as exc:
            shutil.rmtree(staging, ignore_errors=True)
            raise YouTubeUnavailable(f"yt-dlp could not run: {exc}") from exc

        if result.returncode != 0:
            shutil.rmtree(staging, ignore_errors=True)
            raise YouTubeUnavailable(f"yt-dlp failed: {result.stderr.strip()[:200]}")

        produced = sorted(
            (p for p in staging.iterdir() if p.is_file()),
            key=lambda p: p.stat().st_size, reverse=True,
        )
        if not produced:
            shutil.rmtree(staging, ignore_errors=True)
            raise YouTubeUnavailable("yt-dlp produced no file")
        return produced[0]

    @staticmethod
    def validate(path: Path) -> bool:
        try:
            probe(path)
            return True
        except ValueError:
            return False
