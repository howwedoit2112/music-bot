"""Spotify playlist/track metadata via the public embed page.

No API credentials are involved: the embed HTML carries a `__NEXT_DATA__`
JSON blob whose `state.data.entity` holds the playlist `trackList` (title,
artists, duration in ms, track URI).  Spotify's audio is never touched —
these are only search hints for the local library / Qobuz / YouTube tiers.
"""
from __future__ import annotations

import json
import re

import requests

from .state import QueueItem

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/157.0 Safari/537.36"
)
_NEXT_DATA = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)
EMBED_URL = "https://open.spotify.com/embed/{kind}/{source_id}"


class SpotifyMetadata:
    def __init__(self, session: requests.Session | None = None, timeout: float = 20.0) -> None:
        self.session = session or requests.Session()
        self.timeout = timeout

    def expand(self, kind: str, source_id: str, limit: int) -> tuple[str, list[QueueItem]]:
        url = EMBED_URL.format(kind=kind, source_id=source_id)
        try:
            response = self.session.get(
                url, headers={"user-agent": BROWSER_UA}, timeout=self.timeout
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            raise ValueError(f"Spotify embed request failed: {exc}") from exc

        match = _NEXT_DATA.search(response.text or "")
        if not match:
            raise ValueError("Spotify embed page had no track data")
        try:
            payload = json.loads(match.group(1))
            entity = payload["props"]["pageProps"]["state"]["data"]["entity"]
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise ValueError("Spotify embed page data was unreadable") from exc

        if not isinstance(entity, dict):
            raise ValueError("Spotify embed page had no entity")
        if "trackList" in entity or entity.get("type") == "playlist":
            name = str(entity.get("name") or entity.get("title") or "Spotify playlist")
            rows = entity.get("trackList") or []
            items = [self._item(row, name) for row in rows[:limit] if isinstance(row, dict)]
            return name, [item for item in items if item is not None]
        name = "Spotify track"
        item = self._item(entity, name)
        return name, [item] if item is not None else []

    @staticmethod
    def _item(row: dict, origin: str) -> QueueItem | None:
        title = str(row.get("title") or "").strip()
        if not title:
            return None
        artist = str(row.get("subtitle") or "").replace("\xa0", " ").strip()
        title = title.replace("\xa0", " ").strip()
        try:
            duration = float(row.get("duration") or 0) / 1000.0
        except (TypeError, ValueError):
            duration = 0.0
        query = f"{artist} - {title}" if artist else title
        return QueueItem(
            query,
            title=title,
            artist=artist,
            duration=duration,
            spotify_uri=str(row.get("uri") or "") or None,
            origin=origin,
        )
