"""YouTube fallback tier.

Only reached when the local library and Qobuz both miss.  Downloads the best
audio stream and keeps it in its native container -- transcoding lossy audio to
lossy FLAC would be a lie told to the cache.
"""
from __future__ import annotations

import logging
import shutil
import subprocess
import tempfile
from pathlib import Path

from .cache import probe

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
            "yt-dlp", "--simulate", "--no-warnings", "--no-playlist",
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

    def fetch(self, query: str) -> Path:
        staging = Path(tempfile.mkdtemp(dir=self.work_dir, prefix="dl-"))
        template = str(staging / "%(id)s.%(ext)s")
        command = [
            "yt-dlp",
            "--no-playlist",
            "--no-warnings",
            "-f", "bestaudio/best",
            "-x", "--audio-format", "opus", "--audio-quality", "0",
            "-o", template,
            f"ytsearch1:{query}",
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
