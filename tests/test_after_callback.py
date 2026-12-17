import asyncio
from types import SimpleNamespace
from pathlib import Path
import pytest
from musicbot.player import GuildPlayer
from musicbot.resolver import Resolution
from musicbot.state import StateStore

ROOT = Path(__file__).resolve().parent.parent
FLAC = ROOT / "tests/fixtures/tiny.flac"


class FakeGuild:
    id = 7
    voice_channels = []
    voice_client = None


class FakeResolver:
    def resolve(self, query):
        return Resolution(FLAC, "cache", query, "artist", 3.0)

    def resolve_item(self, item):
        return self.resolve(str(item))


@pytest.mark.asyncio
async def test_error_pops_and_notifies(tmp_path):
    p = GuildPlayer(SimpleNamespace(loop=None), FakeGuild(), StateStore(tmp_path / "s.json"), FakeResolver())
    p.enqueue_query("first")
    p.enqueue_query("second")
    await p._on_track_done(RuntimeError("ffmpeg died"))
    assert list(p.queue) == ["second"]
    assert "skipping" in p.notices[0].lower()


@pytest.mark.asyncio
async def test_clean_end_advances_silently(tmp_path):
    p = GuildPlayer(SimpleNamespace(loop=None), FakeGuild(), StateStore(tmp_path / "s.json"), FakeResolver())
    p.enqueue_query("first")
    p.enqueue_query("second")
    await p._on_track_done(None)
    assert list(p.queue) == ["second"]
    assert not any("skipping" in n.lower() for n in p.notices)
