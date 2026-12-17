"""Qobuz client.

Auth is a browser token in a header; every request is signed with
``md5(prefix + sorted_param_string + ts + secret)``.  The secret is the
base64-derived per-timezone value scraped from Qobuz's player bundle — the
literal ``appSecret`` in that bundle does not validate.

Only the legacy ``track/getFileUrl`` endpoint is used: it returns a plain
unencrypted FLAC.  The newer ``file/url`` endpoint hands back encrypted
fMP4 segments and is deliberately avoided.
"""
from __future__ import annotations

import hashlib
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import requests

from .config import QobuzCreds

BASE_URL = "https://www.qobuz.com/api.json/0.2/"
HEALTH_TRACK_ID = 1068442  # Daft Punk - One More Time; any stable id works
DEFAULT_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/157.0.0.0"

log = logging.getLogger(__name__)


class QobuzError(RuntimeError):
    """Any Qobuz failure."""


class QobuzUnavailable(QobuzError):
    """The service refused to serve the request (non-auth)."""


class QobuzAuthError(QobuzError):
    """Token rejected -- needs a re-grab from the browser."""


@dataclass(frozen=True)
class Track:
    id: int
    title: str
    artist: str
    album: str
    duration: float
    track_number: int = 0
    bit_depth: int | None = None
    sampling_rate: int | None = None


def _as_track(raw: Mapping[str, Any]) -> Track:
    performer = raw.get("performer") or {}
    album = raw.get("album") or {}
    return Track(
        id=int(raw.get("id") or 0),
        title=str(raw.get("title") or ""),
        artist=str(performer.get("name") or raw.get("artist") or ""),
        album=str(album.get("title") or ""),
        duration=float(raw.get("duration") or 0.0),
        track_number=int(raw.get("track_number") or 0),
        bit_depth=raw.get("maximum_bit_depth"),
        sampling_rate=raw.get("maximum_sampling_rate"),
    )


class QobuzClient:
    def __init__(self, creds: QobuzCreds, session: requests.Session | None = None) -> None:
        self.creds = creds
        self.session = session or requests.Session()
        self.last_error: str | None = None
        self._disabled_until: float = 0.0

    # ---- signing ---------------------------------------------------------
    @staticmethod
    def _prefix(endpoint: str) -> str:
        return endpoint.replace("/", "")

    def sign(self, endpoint: str, params: Mapping[str, Any], ts: int | None = None) -> tuple[str, str]:
        """Return ``(request_ts, request_sig)`` for one call."""
        stamp = str(int(time.time()) if ts is None else int(ts))
        body = "".join(f"{name}{params[name]}" for name in sorted(params))
        raw = f"{self._prefix(endpoint)}{body}{stamp}{self.creds.signing_secret}"
        return stamp, hashlib.md5(raw.encode("utf-8")).hexdigest()

    # ---- transport -------------------------------------------------------
    def _headers(self) -> dict[str, str]:
        return {
            "x-app-id": self.creds.app_id,
            "x-user-auth-token": self.creds.user_auth_token,
            "user-agent": self.creds.user_agent or DEFAULT_UA,
            "origin": "https://play.qobuz.com",
            "referer": "https://play.qobuz.com/",
        }

    def _get(self, endpoint: str, **params: Any) -> dict[str, Any]:
        if time.time() < self._disabled_until:
            raise QobuzAuthError(self.last_error or "Qobuz temporarily disabled")

        clean = {k: v for k, v in params.items() if v is not None}
        stamp, sig = self.sign(endpoint, clean)
        url = BASE_URL + endpoint
        query = dict(clean, request_ts=stamp, request_sig=sig)

        try:
            response = self.session.get(
                url, params=query, headers=self._headers(), timeout=25
            )
        except requests.RequestException as exc:
            raise QobuzUnavailable(f"network error: {exc}") from exc

        if response.status_code == 401:
            self.last_error = "Qobuz token expired (HTTP 401)"
            self._disabled_until = time.time() + 600
            raise QobuzAuthError(self.last_error)
        if response.status_code == 400 and "request_sig" in response.text:
            raise QobuzAuthError(
                "Qobuz rejected the request signature (secret rotated?)"
            )
        if response.status_code != 200:
            raise QobuzUnavailable(
                f"HTTP {response.status_code}: {response.text[:160]}"
            )
        try:
            return response.json()
        except ValueError as exc:
            raise QobuzUnavailable(f"non-JSON response: {exc}") from exc

    # ---- public API ------------------------------------------------------
    def health(self) -> bool:
        try:
            self._get("track/get", track_id=HEALTH_TRACK_ID)
        except QobuzAuthError:
            return False
        except QobuzError:
            # Reachable but unhappy about something else; auth is fine.
            return True
        return True

    def search_tracks(self, query: str, limit: int = 10) -> list[Track]:
        payload = self._get("catalog/search", query=query, limit=limit, type="tracks")
        items = ((payload.get("tracks") or {}).get("items")) or []
        return [_as_track(item) for item in items if item.get("id")]

    def get_track(self, track_id: int) -> Track:
        return _as_track(self._get("track/get", track_id=track_id))

    def get_file_url(self, track_id: int, format_id: int | None = None) -> str:
        payload = self._get(
            "track/getFileUrl",
            track_id=track_id,
            format_id=format_id or self.creds.format_id,
            intent="stream",
        )
        url = payload.get("url")
        if not url:
            raise QobuzUnavailable(f"no url in response: {str(payload)[:160]}")
        return str(url)

    def playlist(self, playlist_id: str, limit: int) -> tuple[str, list[Track], int | None]:
        """Fetch a Qobuz playlist's tracks (paginated, capped at ``limit``)."""
        name = ""
        tracks: list[Track] = []
        total: int | None = None
        offset = 0
        while len(tracks) < limit:
            page_size = min(100, limit - len(tracks))
            payload = self._get(
                "playlist/get", playlist_id=playlist_id, extra="tracks",
                limit=page_size, offset=offset,
            )
            if not name:
                name = str(payload.get("name") or "")
            block = payload.get("tracks") or {}
            items = block.get("items") or []
            tracks.extend(_as_track(item) for item in items if item.get("id"))
            if total is None:
                raw_total = block.get("total")
                total = int(raw_total) if raw_total is not None else None
            offset += len(items)
            if not items or (total is not None and offset >= total):
                break
        return name or "Qobuz playlist", tracks[:limit], total

    def download(self, track_id: int, dest: Path, format_id: int | None = None) -> Path:
        """Fetch one track to ``dest``; tries the configured format then CD quality."""
        attempts = [format_id or self.creds.format_id]
        if 6 not in attempts:
            attempts.append(6)

        last: Exception | None = None
        for fmt in attempts:
            try:
                url = self.get_file_url(track_id, fmt)
                response = self.session.get(
                    url, headers={"user-agent": self.creds.user_agent or DEFAULT_UA},
                    timeout=120, stream=True,
                )
                response.raise_for_status()
                dest.parent.mkdir(parents=True, exist_ok=True)
                with dest.open("wb") as handle:
                    for chunk in response.iter_content(1 << 16):
                        handle.write(chunk)
                if dest.stat().st_size < 4096:
                    raise QobuzUnavailable("downloaded file is suspiciously small")
                return dest
            except (QobuzError, requests.RequestException) as exc:
                last = exc
                log.warning("qobuz download fmt=%s failed for %s: %s", fmt, track_id, exc)
        raise QobuzUnavailable(f"all formats failed: {last}")
