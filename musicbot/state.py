"""Durable per-guild queue state.

Written atomically on every mutation, because the interesting failure is the
process dying mid-queue and Derek wanting his list back.

Queue entries are `QueueItem` — a `str` subclass carrying optional source
hints (Qobuz id, YouTube URL, Spotify URI, duration, playlist origin).  Plain
strings compare equal to QueueItems, so legacy state (``["a song"]``) loads
unchanged and existing code that treats queue entries as text keeps working.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path


class QueueItem(str):
    """One queued request: display query plus optional source hints."""

    _FIELDS = ("title", "artist", "duration", "qobuz_id", "youtube_url",
               "spotify_uri", "origin")

    def __new__(
        cls,
        query: str = "",
        *,
        title: str = "",
        artist: str = "",
        duration: float = 0.0,
        qobuz_id: int | None = None,
        youtube_url: str | None = None,
        spotify_uri: str | None = None,
        origin: str | None = None,
    ) -> "QueueItem":
        obj = super().__new__(cls, query or "")
        obj._title = title or ""
        obj._artist = artist or ""
        obj._duration = float(duration or 0.0)
        obj._qobuz_id = int(qobuz_id) if qobuz_id is not None else None
        obj._youtube_url = youtube_url
        obj._spotify_uri = spotify_uri
        obj._origin = origin
        return obj

    @property
    def query(self) -> str:
        return str(self)

    @property
    def title(self) -> str:
        return self._title

    @property
    def artist(self) -> str:
        return self._artist

    @property
    def duration(self) -> float:
        return self._duration

    @property
    def qobuz_id(self) -> int | None:
        return self._qobuz_id

    @property
    def youtube_url(self) -> str | None:
        return self._youtube_url

    @property
    def spotify_uri(self) -> str | None:
        return self._spotify_uri

    @property
    def origin(self) -> str | None:
        return self._origin

    def to_dict(self) -> dict:
        return {
            "_type": "queue_item",
            "query": str(self),
            "title": self._title,
            "artist": self._artist,
            "duration": self._duration,
            "qobuz_id": self._qobuz_id,
            "youtube_url": self._youtube_url,
            "spotify_uri": self._spotify_uri,
            "origin": self._origin,
        }

    @classmethod
    def from_dict(cls, row: dict) -> "QueueItem":
        return cls(
            str(row.get("query") or ""),
            title=str(row.get("title") or ""),
            artist=str(row.get("artist") or ""),
            duration=float(row.get("duration") or 0.0),
            qobuz_id=row.get("qobuz_id"),
            youtube_url=row.get("youtube_url"),
            spotify_uri=row.get("spotify_uri"),
            origin=row.get("origin"),
        )


@dataclass
class GuildState:
    guild_id: int
    text_channel_id: int | None = None
    voice_channel_id: int | None = None
    queue: list[str] = field(default_factory=list)
    current: str | None = None
    volume: int = 100


class StateStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def load(self) -> dict[int, GuildState]:
        if not self.path.exists():
            return {}
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}
        states: dict[int, GuildState] = {}
        for row in rows:
            try:
                queue = [
                    QueueItem.from_dict(entry) if isinstance(entry, dict) else QueueItem(str(entry))
                    for entry in (row.get("queue") or [])
                ]
                state = GuildState(
                    guild_id=int(row["guild_id"]),
                    text_channel_id=row.get("text_channel_id"),
                    voice_channel_id=row.get("voice_channel_id"),
                    queue=queue,
                    current=row.get("current"),
                    volume=int(row.get("volume") or 100),
                )
            except (KeyError, TypeError, ValueError):
                continue  # a legacy/corrupt row must not stop the bot booting
            states[state.guild_id] = state
        return states

    def save(self, states: dict[int, GuildState]) -> None:
        payload = []
        for state in states.values():
            row = asdict(state)
            row["queue"] = [
                entry.to_dict() if isinstance(entry, QueueItem) else QueueItem(str(entry)).to_dict()
                for entry in state.queue
            ]
            payload.append(row)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)
