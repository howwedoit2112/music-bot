from types import SimpleNamespace
import discord
from discord.ext import commands
import pytest
from musicbot.bot import register_commands, URL_GUIDANCE, NO_VOICE
from musicbot.state import StateStore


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


def make_interaction(voice=None, perms=True):
    return SimpleNamespace(
        response=FakeResponse(),
        followup=FakeFollowup(),
        user=SimpleNamespace(voice=voice, guild_permissions=SimpleNamespace(manage_guild=perms)),
        guild=SimpleNamespace(id=1, voice_channels=[], voice_client=None),
        channel_id=99,
    )


def make_bot(tmp_path):
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    register_commands(bot, StateStore(tmp_path / "state.json"), SimpleNamespace(), 0.0)
    return bot


@pytest.mark.asyncio
async def test_play_defers_first(tmp_path):
    bot = make_bot(tmp_path)
    cmd = bot.tree.get_command("play")
    interaction = make_interaction(voice=None)
    await cmd.callback(interaction, query="https://open.spotify.com/track/abc")
    assert interaction.response.calls and interaction.response.calls[0][0] == "defer"
    assert interaction.response.calls[0][1] is True  # thinking=True


@pytest.mark.asyncio
async def test_url_query_returns_guidance(tmp_path):
    bot = make_bot(tmp_path)
    cmd = bot.tree.get_command("play")
    interaction = make_interaction()
    await cmd.callback(interaction, query="https://open.spotify.com/track/abc")
    assert interaction.followup.sent == [URL_GUIDANCE]
    assert "song name" in interaction.followup.sent[0].lower()


@pytest.mark.asyncio
async def test_not_in_voice_says_so(tmp_path):
    bot = make_bot(tmp_path)
    cmd = bot.tree.get_command("play")
    interaction = make_interaction(voice=None)
    await cmd.callback(interaction, query="halo beyonce")
    assert interaction.followup.sent == [NO_VOICE]
