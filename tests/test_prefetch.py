import asyncio
from types import SimpleNamespace

import pytest

from musicbot.player import GuildPlayer
from musicbot.resolver import Resolution, ResolutionFailed
from musicbot.state import QueueItem, StateStore


class FakeGuild:
    def __init__(self, gid=1):
        self.id = gid
        self.voice_channels = []
        self.voice_client = None


class FakeConn:
    can_encrypt = True
    dave_protocol_version = 1


class FakeVoice:
    def __init__(self, channel=None, playing=False):
        self.channel = channel
        self._playing = playing
        self._paused = False
        self._connection = FakeConn()
        self.played = []
        self.source = None

    def is_connected(self):
        return True

    def is_playing(self):
        return self._playing

    def is_paused(self):
        return self._paused

    def play(self, source, after=None):
        self.source = source
        self._playing = True
        self.played.append((source, after))

    def stop(self):
        self._playing = False
        self.source = None

    async def disconnect(self, force=False):
        self.channel = None


class FakeResolver:
    def __init__(self, path, fail=None):
        self.path = path
        self.calls = []
        self.fail = fail or set()

    def resolve_item(self, item):
        self.calls.append(str(item))
        if str(item) in self.fail:
            raise ResolutionFailed(str(item), ["boom"])
        return Resolution(self.path, "cache", item.title or str(item),
                          item.artist or "artist", 3.0)


@pytest.fixture(autouse=True)
def fake_audio(monkeypatch):
    """Avoid spawning real ffmpeg processes in player tests."""
    class FakeFFmpeg:
        def __init__(self, *args, **kwargs):
            self.args = args

    class FakeVolume:
        def __init__(self, source, volume=1.0):
            self.source = source
            self.volume = volume

    monkeypatch.setattr("musicbot.player.discord.FFmpegPCMAudio", FakeFFmpeg)
    monkeypatch.setattr("musicbot.player.discord.PCMVolumeTransformer", FakeVolume)


def make_player(tmp_path, resolver=None, guild=None):
    guild = guild if guild is not None else FakeGuild()
    store = StateStore(tmp_path / "state.json")
    bot = SimpleNamespace(loop=asyncio.get_event_loop())
    player = GuildPlayer(bot, guild, store, resolver or FakeResolver(tmp_path / "a.flac"))
    return player, guild


@pytest.mark.asyncio
async def test_enqueue_items_dedupes_by_query_and_qobuz_id(tmp_path):
    resolver = FakeResolver(tmp_path / "a.flac")
    player, guild = make_player(tmp_path, resolver)
    guild.voice_client = FakeVoice(playing=True)

    a = QueueItem("A - One", qobuz_id=1)
    b = QueueItem("A - One (dupe)", qobuz_id=1)
    c = QueueItem("A - Two", qobuz_id=2)
    queued, skipped = await player.enqueue_items([a, b, c])
    assert (queued, skipped) == (2, 1)
    assert list(player.queue) == ["A - One", "A - Two"]

    queued2, skipped2 = await player.enqueue_items([QueueItem("A - One again", qobuz_id=1)])
    assert (queued2, skipped2) == (0, 1)
    assert len(player.queue) == 2
    assert resolver.calls == []  # voice was busy, nothing resolved


@pytest.mark.asyncio
async def test_prefetch_resolves_next_track_and_advance_reuses_it(tmp_path):
    resolver = FakeResolver(tmp_path / "a.flac")
    player, guild = make_player(tmp_path, resolver)
    guild.voice_client = FakeVoice()
    player.enqueue_query(QueueItem("A - One", title="One", artist="A"))
    player.enqueue_query(QueueItem("A - Two", title="Two", artist="A"))

    await player._advance()
    await player._prefetch_task  # let the prefetch task run

    assert resolver.calls == ["A - One", "A - Two"]
    assert player._prefetched is not None
    assert player._prefetched[0] is player.queue[1]

    await player._on_track_done(None)
    assert resolver.calls == ["A - One", "A - Two"]  # reused, not re-resolved
    assert player._current is not None and player._current.title == "Two"
    assert list(player.queue) == ["A - Two"]


@pytest.mark.asyncio
async def test_prefetch_failure_does_not_wedge_queue(tmp_path):
    resolver = FakeResolver(tmp_path / "a.flac", fail={"A - Bad"})
    player, guild = make_player(tmp_path, resolver)
    guild.voice_client = FakeVoice()
    player.enqueue_query(QueueItem("A - One", title="One", artist="A"))
    player.enqueue_query(QueueItem("A - Bad", title="Bad", artist="A"))

    await player._advance()
    await player._prefetch_task
    await player._on_track_done(None)

    assert list(player.queue) == []
    assert any("Couldn't play" in notice for notice in player.notices)
    assert player._current is None


@pytest.mark.asyncio
async def test_enqueue_while_playing_prefetches_next(tmp_path):
    resolver = FakeResolver(tmp_path / "a.flac")
    player, guild = make_player(tmp_path, resolver)
    guild.voice_client = FakeVoice()
    player.enqueue_query(QueueItem("A - One", title="One", artist="A"))
    await player._advance()  # One is now playing; queue has only one track
    assert resolver.calls == ["A - One"]

    await player.enqueue(QueueItem("A - Two", title="Two", artist="A"))
    assert player._prefetch_task is not None
    await player._prefetch_task

    assert resolver.calls == ["A - One", "A - Two"]
    assert player._prefetched is not None
    assert player._prefetched[0] is player.queue[1]


@pytest.mark.asyncio
async def test_ensure_voice_uses_requester_channel(tmp_path):
    class FakeChannel:
        id = 55
        name = "Vibe Pit"
        members = []

        def __init__(self):
            self.connect_calls = 0
            self.voice = FakeVoice(channel=self)

        async def connect(self, **kwargs):
            self.connect_calls += 1
            return self.voice

    resolver = FakeResolver(tmp_path / "a.flac")
    player, guild = make_player(tmp_path, resolver)
    channel = FakeChannel()

    voice = await player._ensure_voice(channel)

    assert channel.connect_calls == 1
    assert voice is channel.voice
    assert player.state.voice_channel_id == 55
