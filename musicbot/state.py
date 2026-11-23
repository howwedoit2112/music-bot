"""Durable per-guild queue state.

Written atomically on every mutation, because the interesting failure is the
process dying mid-queue and Derek wanting his list back.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path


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
                state = GuildState(
                    guild_id=int(row["guild_id"]),
                    text_channel_id=row.get("text_channel_id"),
                    voice_channel_id=row.get("voice_channel_id"),
                    queue=list(row.get("queue") or []),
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
            payload.append(row)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)
