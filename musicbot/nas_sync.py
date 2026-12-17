"""Push newly cached downloads to the NAS music library.

The bot's cache is local to PC1, but the NAS share (``config.music_dir``) is the
long-term library.  Every Qobuz / YouTube download is submitted here after it is
cached: the file is copied to the same ``Artist/Album/file`` path on the NAS
(atomic ``.part`` + replace) and remembered in a pending list until it lands.
If the share is offline the pending list survives restarts and a periodic flush
retries it.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import threading
from pathlib import Path

log = logging.getLogger("musicbot.nas_sync")


class NasLibrary:
    def __init__(
        self,
        cache_root: Path,
        music_dir: Path,
        pending_path: Path,
        enabled: bool = True,
        log_: logging.Logger | None = None,
    ) -> None:
        self.cache_root = Path(cache_root)
        self.music_dir = Path(music_dir)
        self.pending_path = Path(pending_path)
        self.enabled = enabled
        self.log = log_ or log
        self._lock = threading.Lock()
        self._pending: list[str] = self._load_pending()

    # ---- pending list ----------------------------------------------------
    def _load_pending(self) -> list[str]:
        try:
            rows = json.loads(self.pending_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (json.JSONDecodeError, OSError):
            self.log.warning("nas sync pending list unreadable, starting empty")
            return []
        return [str(row) for row in rows if isinstance(row, str)]

    def _save_pending(self, rows: list[str]) -> None:
        self.pending_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.pending_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.pending_path)

    def _relative(self, cache_path: Path) -> str | None:
        try:
            rel = Path(cache_path).resolve().relative_to(self.cache_root.resolve())
        except ValueError:
            return None
        if not rel.parts or any(part in ("", "..") for part in rel.parts):
            return None
        return str(rel)

    def _remove(self, rel: str) -> None:
        with self._lock:
            if rel in self._pending:
                self._pending.remove(rel)
                self._save_pending(self._pending)

    # ---- public ----------------------------------------------------------
    @property
    def pending(self) -> list[str]:
        with self._lock:
            return list(self._pending)

    def submit(self, cache_path: Path) -> bool:
        """Queue a cached file for upload and try it now; True when it is on the NAS."""
        if not self.enabled:
            return False
        rel = self._relative(Path(cache_path))
        if rel is None:
            self.log.warning("nas sync: refusing path outside cache: %s", cache_path)
            return False
        with self._lock:
            if rel not in self._pending:
                self._pending.append(rel)
                self._save_pending(self._pending)
        return self._attempt(rel)

    def flush(self) -> int:
        """Retry every pending upload; returns how many landed on the NAS this pass."""
        if not self.enabled:
            return 0
        with self._lock:
            pending = list(self._pending)
        synced = 0
        for rel in pending:
            if self._attempt(rel):
                synced += 1
        return synced

    # ---- upload ----------------------------------------------------------
    def _attempt(self, rel: str) -> bool:
        source = self.cache_root / rel
        dest = self.music_dir / rel
        try:
            if not source.exists():
                self.log.warning("nas sync: cached file is gone, dropping %s", rel)
                self._remove(rel)
                return False
            if dest.exists():
                self.log.info("nas sync: already on NAS — %s", rel.replace("\\", "/"))
                self._remove(rel)
                return True
            dest.parent.mkdir(parents=True, exist_ok=True)
            part = dest.with_name(dest.name + ".part")
            shutil.copy2(source, part)
            os.replace(part, dest)
            self.log.info("uploaded to NAS: %s", rel.replace("\\", "/"))
            self._remove(rel)
            return True
        except OSError as exc:
            self.log.warning("nas sync failed for %s: %s", rel, exc)
            return False
