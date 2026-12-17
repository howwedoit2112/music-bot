"""Discord command surface.

The contract that matters: every command defers before doing any work.  The ack
deadline is three seconds and network resolution is ten.  Everything that can
fail with a human-usable sentence does.
"""
from __future__ import annotations

import asyncio
import logging

import discord
from discord import app_commands

from .links import classify_link
from .matching import is_url
from .player import GuildPlayer, NotConnectedToVoice
from .playlists import PlaylistError, expand_link
from .resolver import ResolutionFailed, Resolver
from .state import StateStore

log = logging.getLogger(__name__)

URL_GUIDANCE = (
    "I work from song names, and I can also take YouTube, Spotify or Qobuz "
    "playlist and track links — try `/play daft punk one more time` or paste a link."
)
NO_VOICE = "You need to be in a voice channel first."
NO_TRACK = "Nothing is playing right now."


def build_player(bot: discord.Client, guild: discord.Guild, store: StateStore,
                 resolver: Resolver) -> GuildPlayer:
    player = getattr(bot, "_players", {}).get(guild.id)
    if player is None:
        player = GuildPlayer(bot, guild, store, resolver)
        bot._players[guild.id] = player
    return player


def register_commands(bot: discord.Client, store: StateStore, resolver: Resolver,
                      started_at: float) -> None:
    tree = bot.tree

    @tree.command(name="play", description="Play a song by name, or a playlist/track link")
    @app_commands.describe(
        query="Song name, 'artist - title', or a YouTube/Spotify/Qobuz playlist or track link",
        limit="Max tracks to add from a playlist (1-100, default 50)",
    )
    async def play(
        interaction: discord.Interaction,
        query: str,
        limit: app_commands.Range[int, 1, 100] = 50,
    ) -> None:
        await interaction.response.defer(thinking=True)

        spec = classify_link(query)
        if is_url(query) and spec is None:
            await interaction.followup.send(URL_GUIDANCE)
            return

        if interaction.user.voice is None or interaction.user.voice.channel is None:
            await interaction.followup.send(NO_VOICE)
            return

        player = build_player(bot, interaction.guild, store, resolver)
        player.state.text_channel_id = interaction.channel_id
        channel = interaction.user.voice.channel
        try:
            if spec is None:
                position = await player.enqueue(query, channel=channel)
                if position > 1:
                    reply = f"Added **{query}** at position {position}."
                else:
                    reply = f"Playing **{query}**."
            else:
                playlist = await asyncio.to_thread(
                    expand_link, spec, limit, resolver.qobuz, resolver.youtube
                )
                log.info("expanded %s %s %s -> %d tracks (%s)",
                         spec.service, spec.kind, spec.source_id,
                         len(playlist.items), playlist.name)
                if not playlist.items:
                    await interaction.followup.send("That link had no playable tracks.")
                    return
                if spec.kind == "track":
                    item = playlist.items[0]
                    position = await player.enqueue(item, channel=channel)
                    label = f"**{item.title or item.query}**"
                    if item.artist:
                        label += f" — {item.artist}"
                    if position > 1:
                        reply = f"Added {label} at position {position}."
                    else:
                        reply = f"Playing {label}."
                else:
                    queued, skipped = await player.enqueue_items(playlist.items, channel=channel)
                    if queued == 0 and skipped:
                        reply = (f"All {skipped} track{'s' if skipped != 1 else ''} from "
                                 f"**{playlist.name}** are already queued.")
                    else:
                        reply = f"Queued {queued} track{'s' if queued != 1 else ''} from **{playlist.name}**"
                        if skipped:
                            reply += f" ({skipped} duplicate{'s' if skipped != 1 else ''} skipped)"
                        if playlist.total and playlist.total > len(playlist.items):
                            reply += f" — first {len(playlist.items)} of {playlist.total} tracks"
                            if len(playlist.items) >= limit:
                                reply += " (use limit: up to 100 for more)"
                        elif len(playlist.items) >= limit:
                            reply += (f" — up to {limit} tracks "
                                      "(use limit: up to 100 for more)")
                        reply += "."
        except NotConnectedToVoice as exc:
            await interaction.followup.send(f"I couldn't join your channel — {exc}")
            return
        except PlaylistError as exc:
            await interaction.followup.send(f"Couldn't read that link — {exc}")
            return
        except ResolutionFailed as exc:
            await interaction.followup.send(
                f"Couldn't find **{query}**. Tried: " + "; ".join(exc.reasons or ["nothing"])
            )
            return
        except Exception as exc:  # noqa: BLE001
            log.exception("/play failed")
            await interaction.followup.send(f"Something broke: {exc}")
            return

        await interaction.followup.send(reply)

    @tree.command(name="skip", description="Skip the current track")
    async def skip(interaction: discord.Interaction) -> None:
        await interaction.response.defer(thinking=False)
        player = build_player(bot, interaction.guild, store, resolver)
        if not player.queue:
            await interaction.followup.send(NO_TRACK)
            return
        await player.skip()
        await interaction.followup.send("Skipped.")

    @tree.command(name="pause", description="Pause playback")
    async def pause(interaction: discord.Interaction) -> None:
        voice = interaction.guild.voice_client
        if voice and voice.is_playing():
            voice.pause()
            await interaction.response.send_message("Paused.", ephemeral=True)
        else:
            await interaction.response.send_message(NO_TRACK, ephemeral=True)

    @tree.command(name="resume", description="Resume playback")
    async def resume(interaction: discord.Interaction) -> None:
        voice = interaction.guild.voice_client
        if voice and voice.is_paused():
            voice.resume()
            await interaction.response.send_message("Resumed.", ephemeral=True)
        else:
            await interaction.response.send_message(NO_TRACK, ephemeral=True)

    @tree.command(name="volume", description="Set playback volume (0-200)")
    @app_commands.describe(level="0 = silent, 100 = normal")
    async def volume(interaction: discord.Interaction, level: int) -> None:
        player = build_player(bot, interaction.guild, store, resolver)
        applied = player.set_volume(level)
        await interaction.response.send_message(f"Volume: {applied}%", ephemeral=True)

    @tree.command(name="queue", description="Show the queue")
    async def queue_cmd(interaction: discord.Interaction) -> None:
        player = build_player(bot, interaction.guild, store, resolver)
        if not player.queue:
            await interaction.response.send_message("Queue is empty.", ephemeral=True)
            return
        lines = [f"{i}. {q}" for i, q in enumerate(list(player.queue)[:15], start=1)]
        extra = "" if len(player.queue) <= 15 else f"\n…and {len(player.queue) - 15} more"
        await interaction.response.send_message("\n".join(lines) + extra, ephemeral=True)

    @tree.command(name="nowplaying", description="What's playing")
    async def nowplaying(interaction: discord.Interaction) -> None:
        player = build_player(bot, interaction.guild, store, resolver)
        current = player._current
        if current is None:
            await interaction.response.send_message(NO_TRACK, ephemeral=True)
            return
        await interaction.response.send_message(
            f"**{current.title}** — {current.artist or 'unknown'} "
            f"({current.source}, {current.duration:.0f}s)",
            ephemeral=True,
        )

    @tree.command(name="stop", description="Stop and clear the queue")
    async def stop(interaction: discord.Interaction) -> None:
        await interaction.response.defer(thinking=False)
        player = build_player(bot, interaction.guild, store, resolver)
        await player.stop()
        await interaction.followup.send("Stopped and cleared.")

    @tree.command(name="clips", description="List the named local clips (/play <name>)")
    async def clips_cmd(interaction: discord.Interaction) -> None:
        clips = resolver.clips.all() if resolver.clips else []
        if not clips:
            where = resolver.clips.directory if resolver.clips else "the bot's local/ folder"
            await interaction.response.send_message(
                f"No local clips yet — drop an audio file into {where}",
                ephemeral=True,
            )
            return
        names = sorted(clip.name for clip in clips)
        header = "Local clips — `/play <name>`:\n"
        lines: list[str] = []
        budget = 1900 - len(header)
        for name in names[:40]:
            line = f"• `{name}`"
            if lines and len(line) + 1 > budget:
                break
            lines.append(line)
            budget -= len(line) + 1
        extra = "" if len(lines) == len(names) else f"\n…and {len(names) - len(lines)} more"
        await interaction.response.send_message(
            header + "\n".join(lines) + extra,
            ephemeral=True,
        )

    @tree.command(name="refresh", description="Rebuild the local library index")
    async def refresh(interaction: discord.Interaction) -> None:
        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message("Admins only.", ephemeral=True)
            return
        await interaction.response.defer(thinking=True)
        count = await asyncio.to_thread(resolver.library.build)
        await interaction.followup.send(f"Indexed {count} tracks from the library.")

    @tree.command(name="diag", description="Voice connection internals (debugging)")
    async def diag(interaction: discord.Interaction) -> None:
        voice = interaction.guild.voice_client
        if voice is None:
            await interaction.response.send_message("Not in a voice channel.", ephemeral=True)
            return
        conn = getattr(voice, "_connection", None)
        dave = getattr(conn, "dave_session", None)
        fields = [
            f"connected={voice.is_connected()}",
            f"playing={voice.is_playing()} paused={voice.is_paused()}",
            f"channel={getattr(voice.channel, 'name', None)}",
            f"mode={getattr(voice, 'mode', None)}",
            f"latency={getattr(voice, 'latency', None)}",
            f"dave_session={'yes' if dave else 'NONE'}",
            f"can_encrypt={getattr(conn, 'can_encrypt', None)}",
            f"state={getattr(getattr(conn, '_state', None), 'name', None)}",
            f"dave_version={getattr(conn, 'dave_protocol_version', None)}",
            f"dave_ready={getattr(dave, 'ready', None)}",
            f"ip={getattr(conn, 'ip', None)} port={getattr(conn, 'port', None)}",
            f"ws={'yes' if getattr(conn, 'ws', None) else 'NONE'}",
            f"privacy_code={getattr(voice, 'privacy_code', None)}",
        ]
        await interaction.response.send_message(chr(10).join(fields), ephemeral=True)

    @tree.command(name="qobuz", description="Qobuz account and cache status")
    async def qobuz_status(interaction: discord.Interaction) -> None:
        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message("Admins only.", ephemeral=True)
            return
        await interaction.response.defer(thinking=True, ephemeral=True)
        healthy = await asyncio.to_thread(resolver.qobuz.health)
        cache_gb = resolver.cache.total_bytes() / 1024 ** 3
        await interaction.followup.send(
            f"Qobuz: {'OK' if healthy else 'TOKEN EXPIRED — re-grab needed'}\n"
            f"Format: {resolver.qobuz.creds.format_id}\n"
            f"Cache: {cache_gb:.1f} GB / {resolver.cache.cap_gb} GB",
            ephemeral=True,
        )
