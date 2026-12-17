from types import SimpleNamespace
from unittest.mock import patch

import discord
from discord.ext import commands
import pytest

from musicbot.bot import register_commands, URL_GUIDANCE, NO_VOICE
from musicbot.playlists import Playlist, PlaylistError
from musicbot.state import QueueItem, StateStore


class FakeResponse:
    def __init__(self):
        self.calls = []

    async def defer(self, thinking=False, ephemeral=False):
        self.calls.append(("defer", thinking))

    async def send_message(self, content=None, ephemeral=False):
        self.calls.append(("send", content))


class FakeFollowup:
    def __init__(self):
        self.sent = []

    async def send(self, content=None, **kw):
        self.sent.append(content)


class FakePlayer:
    def __init__(self, queued=1, skipped=0, position=1):
        self.state = SimpleNamespace(text_channel_id=None)
        self.queue = []
        self.enqueue_calls = []
        self.enqueue_items_calls = []
        self._queued = queued
        self._skipped = skipped
        self._position = position

    async def enqueue(self, item, channel=None):
        self.enqueue_calls.append((item, channel))
        return self._position

    async def enqueue_items(self, items, channel=None):
        self.enqueue_items_calls.append((list(items), channel))
        return self._queued, self._skipped


def make_channel():
    return SimpleNamespace(id=55, name="Vibe Pit", members=[])


def make_interaction(voice=None, perms=True, guild_id=1):
    return SimpleNamespace(
        response=FakeResponse(),
        followup=FakeFollowup(),
        user=SimpleNamespace(voice=voice, guild_permissions=SimpleNamespace(manage_guild=perms)),
        guild=SimpleNamespace(id=guild_id, voice_channels=[], voice_client=None),
        channel_id=99,
    )


def make_bot(tmp_path, player=None, resolver=None):
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    resolver = resolver or SimpleNamespace(qobuz="Q", youtube="Y")
    register_commands(bot, StateStore(tmp_path / "state.json"), resolver, 0.0)
    bot._players = {}
    if player is not None:
        bot._players[1] = player
    return bot


@pytest.mark.asyncio
async def test_play_defers_first(tmp_path):
    bot = make_bot(tmp_path)
    cmd = bot.tree.get_command("play")
    interaction = make_interaction(voice=None)
    await cmd.callback(interaction, query="halo beyonce")
    assert interaction.response.calls and interaction.response.calls[0][0] == "defer"
    assert interaction.response.calls[0][1] is True  # thinking=True


@pytest.mark.asyncio
async def test_unsupported_url_returns_guidance(tmp_path):
    bot = make_bot(tmp_path)
    cmd = bot.tree.get_command("play")
    interaction = make_interaction()
    await cmd.callback(interaction, query="https://example.com/playlist/123")
    assert interaction.followup.sent == [URL_GUIDANCE]
    assert "playlist" in interaction.followup.sent[0].lower()


@pytest.mark.asyncio
async def test_not_in_voice_says_so(tmp_path):
    bot = make_bot(tmp_path)
    cmd = bot.tree.get_command("play")
    interaction = make_interaction(voice=None)
    await cmd.callback(interaction, query="halo beyonce")
    assert interaction.followup.sent == [NO_VOICE]


@pytest.mark.asyncio
async def test_plain_query_enqueues_with_requester_channel(tmp_path):
    player = FakePlayer(position=1)
    bot = make_bot(tmp_path, player)
    cmd = bot.tree.get_command("play")
    channel = make_channel()
    interaction = make_interaction(voice=SimpleNamespace(channel=channel))
    await cmd.callback(interaction, query="halo beyonce")
    assert player.enqueue_calls == [("halo beyonce", channel)]
    assert interaction.followup.sent == ["Playing **halo beyonce**."]


@pytest.mark.asyncio
async def test_playlist_link_expands_and_queues(tmp_path):
    player = FakePlayer(queued=2, skipped=0)
    bot = make_bot(tmp_path, player)
    cmd = bot.tree.get_command("play")
    channel = make_channel()
    interaction = make_interaction(voice=SimpleNamespace(channel=channel))
    items = [
        QueueItem("Daft Punk - One More Time", title="One More Time",
                  artist="Daft Punk", qobuz_id=1),
        QueueItem("Daft Punk - Aerodynamic", title="Aerodynamic",
                  artist="Daft Punk", qobuz_id=2),
    ]
    seen = {}

    def fake_expand(spec, limit, qobuz, youtube, spotify=None):
        seen["spec"] = spec
        seen["limit"] = limit
        return Playlist("Daft Punk", items[:limit], total=5)

    with patch("musicbot.bot.expand_link", fake_expand):
        await cmd.callback(interaction, query="https://play.qobuz.com/playlist/5774278",
                           limit=2)

    assert seen["spec"].service == "qobuz" and seen["limit"] == 2
    assert player.enqueue_items_calls == [(items, channel)]
    reply = interaction.followup.sent[0]
    assert "Queued 2 tracks from **Daft Punk**" in reply
    assert "first 2 of 5 tracks" in reply


@pytest.mark.asyncio
async def test_playlist_link_reports_duplicates(tmp_path):
    player = FakePlayer(queued=1, skipped=1)
    bot = make_bot(tmp_path, player)
    cmd = bot.tree.get_command("play")
    interaction = make_interaction(voice=SimpleNamespace(channel=make_channel()))
    items = [QueueItem("A - One", qobuz_id=1), QueueItem("A - Two", qobuz_id=2)]

    with patch("musicbot.bot.expand_link",
               lambda *a, **k: Playlist("List", items)):
        await cmd.callback(interaction, query="https://play.qobuz.com/playlist/1")

    reply = interaction.followup.sent[0]
    assert "Queued 1 track from **List**" in reply
    assert "1 duplicate skipped" in reply


@pytest.mark.asyncio
async def test_single_track_link_plays_item(tmp_path):
    player = FakePlayer(position=1)
    bot = make_bot(tmp_path, player)
    cmd = bot.tree.get_command("play")
    channel = make_channel()
    interaction = make_interaction(voice=SimpleNamespace(channel=channel))
    item = QueueItem("Daft Punk - Around the World", title="Around the World",
                     artist="Daft Punk", qobuz_id=1065482)

    with patch("musicbot.bot.expand_link",
               lambda *a, **k: Playlist("Qobuz track", [item])):
        await cmd.callback(interaction,
                           query="https://play.qobuz.com/track/1065482")

    assert player.enqueue_calls == [(item, channel)]
    assert interaction.followup.sent == ["Playing **Around the World** — Daft Punk."]


@pytest.mark.asyncio
async def test_spotify_uri_reaches_classifier(tmp_path):
    player = FakePlayer(position=1)
    bot = make_bot(tmp_path, player)
    cmd = bot.tree.get_command("play")
    channel = make_channel()
    interaction = make_interaction(voice=SimpleNamespace(channel=channel))
    item = QueueItem("Artist - Song", title="Song", artist="Artist",
                     spotify_uri="spotify:track:aaa")

    with patch("musicbot.bot.expand_link",
               lambda *a, **k: Playlist("Spotify track", [item])):
        await cmd.callback(interaction, query="spotify:track:aaa")

    assert player.enqueue_calls == [(item, channel)]
    assert interaction.followup.sent == ["Playing **Song** — Artist."]


@pytest.mark.asyncio
async def test_playlist_unknown_total_uses_soft_cap_wording(tmp_path):
    player = FakePlayer(queued=2, skipped=0)
    bot = make_bot(tmp_path, player)
    cmd = bot.tree.get_command("play")
    interaction = make_interaction(voice=SimpleNamespace(channel=make_channel()))
    items = [QueueItem("A - One", qobuz_id=1), QueueItem("A - Two", qobuz_id=2)]

    with patch("musicbot.bot.expand_link",
               lambda *a, **k: Playlist("List", items)):
        await cmd.callback(interaction, query="https://open.spotify.com/playlist/abc", limit=2)

    reply = interaction.followup.sent[0]
    assert "up to 2 tracks" in reply


@pytest.mark.asyncio
async def test_playlist_error_is_reported(tmp_path):
    bot = make_bot(tmp_path, FakePlayer())
    cmd = bot.tree.get_command("play")
    interaction = make_interaction(voice=SimpleNamespace(channel=make_channel()))

    def boom(*a, **k):
        raise PlaylistError("YouTube: Private video")

    with patch("musicbot.bot.expand_link", boom):
        await cmd.callback(interaction, query="https://www.youtube.com/playlist?list=PL1")

    assert "Private video" in interaction.followup.sent[0]


@pytest.mark.asyncio
async def test_clips_message_fits_discord_limit_with_long_names(tmp_path):
    long_clips = [SimpleNamespace(name="x" * 200) for _ in range(40)]
    resolver = SimpleNamespace(
        clips=SimpleNamespace(all=lambda: long_clips, directory="local"),
        qobuz="Q", youtube="Y",
    )
    bot = make_bot(tmp_path, resolver=resolver)
    cmd = bot.tree.get_command("clips")
    interaction = make_interaction()
    await cmd.callback(interaction)

    content = interaction.response.calls[0][1]
    assert len(content) <= 2000
    assert "more" in content


def test_play_has_limit_option_default_50(tmp_path):
    bot = make_bot(tmp_path)
    cmd = bot.tree.get_command("play")
    option = next(p for p in cmd.parameters if p.name == "limit")
    assert option.default == 50
    assert option.min_value == 1 and option.max_value == 100
