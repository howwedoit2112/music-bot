"""Entrypoint: wire config -> deps -> Discord, and keep startup non-blocking."""
from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

import discord
from discord.ext import commands

from .bot import build_player, register_commands
from .cache import Cache
from .config import load_config
from .library import Library
from .local import LocalClips
from .logging_setup import setup_logging
from .nas_sync import NasLibrary
from .qobuz import QobuzClient
from .reaction_roles import ReactionRoles
from .resolver import Resolver
from .state import StateStore
from .youtube import YouTubeSource

log = logging.getLogger("musicbot")


class MusicBot(commands.Bot):
    def __init__(self, *, store: StateStore, resolver: Resolver, started_at: float,
                 reaction_roles: ReactionRoles | None = None, **kwargs):
        super().__init__(command_prefix=commands.when_mentioned, **kwargs)
        self._players: dict[int, object] = {}
        self._store = store
        self._resolver = resolver
        self._started_at = started_at
        self._reaction_roles = reaction_roles or ReactionRoles(Path.cwd())

    async def setup_hook(self) -> None:
        register_commands(self, self._store, self._resolver, self._started_at)
        asyncio.create_task(self._warm_library())
        asyncio.create_task(self._nas_sync_loop())

    async def _nas_sync_loop(self) -> None:
        """Retry pending NAS uploads at boot and every 5 minutes."""
        nas = getattr(self._resolver, "nas", None)
        while nas is not None:
            try:
                synced = await asyncio.to_thread(nas.flush)
                if synced:
                    log.info("nas sync: uploaded %d pending track(s)", synced)
            except Exception:
                log.exception("nas sync flush failed")
            await asyncio.sleep(300)

    async def _warm_library(self) -> None:
        try:
            count = await asyncio.to_thread(self._resolver.library.build)
            log.info("library warm: %d tracks", count)
        except Exception:
            log.exception("library warm-up failed (tier 1 unavailable)")

    async def on_ready(self) -> None:
        log.info("logged in as %s (%s guilds)", self.user, len(self.guilds))
        # Guild-scoped sync is instant; global sync can take up to an hour.
        for guild in self.guilds:
            try:
                self.tree.copy_global_to(guild=guild)
                synced = await self.tree.sync(guild=guild)
                log.info("synced %d slash commands to guild %s", len(synced), guild.id)
            except Exception:
                log.exception("guild command sync failed for %s", guild.id)

        # Restore queues, and tell the channel we did. The bot cannot be in
        # voice after a restart, so this is a notice, not a resumption.
        for guild in self.guilds:
            state = self._store.load().get(guild.id)
            if not state or not state.queue:
                continue
            player = build_player(self, guild, self._store, self._resolver)
            channel = guild.get_channel(state.text_channel_id) if state.text_channel_id else None
            if isinstance(channel, discord.TextChannel):
                try:
                    await channel.send(
                        f"Queue restored ({len(state.queue)} tracks). `/resume` won't help — "
                        f"run `/play` again or `/skip` to start from the top."
                    )
                except discord.DiscordException:
                    log.warning("could not announce queue restore in guild %s", guild.id)

    async def on_guild_join(self, guild: discord.Guild) -> None:
        """Sync slash commands the moment the bot is added to a new server.

        Guild-scoped sync is instant; without this the new guild has no
        commands until the next restart, which reads like "the bot was added
        but the command doesn't work".
        """
        log.info("joined guild %s (%s) — now in %d guilds", guild.name, guild.id, len(self.guilds))
        try:
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            log.info("synced %d slash commands to guild %s", len(synced), guild.id)
        except Exception:
            log.exception("guild command sync failed for %s", guild.id)

    async def on_guild_remove(self, guild: discord.Guild) -> None:
        log.info("removed from guild %s (%s) — now in %d guilds", guild.name, guild.id, len(self.guilds))

    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        await self._reaction_roles.handle(self, payload, True)

    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent) -> None:
        await self._reaction_roles.handle(self, payload, False)

    async def on_voice_state_update(self, member, before, after) -> None:
        """Leave ~2 minutes after the channel empties."""
        if member.bot:
            return
        voice = member.guild.voice_client
        if voice is None or voice.channel is None:
            return
        humans = [m for m in voice.channel.members if not m.bot]
        if humans:
            return
        await asyncio.sleep(120)
        voice = member.guild.voice_client
        if voice and voice.channel and not [m for m in voice.channel.members if not m.bot]:
            player = self._players.get(member.guild.id)
            if player:
                await player.stop()
            else:
                await voice.disconnect(force=True)
            log.info("left empty voice channel in guild %s", member.guild.id)


def main(root: Path | None = None) -> None:
    started_at = time.time()
    root = Path(root or Path(__file__).resolve().parent.parent)
    config = load_config(root)
    setup_logging(config.log_dir)

    # A polluted PYTHONPATH (e.g. launched from a Hermes shell) shadows the
    # project venv: discord.py loads from elsewhere without voice support.
    venv_root = (root / ".venv").resolve()
    discord_path = Path(discord.__file__).resolve()
    if venv_root not in discord_path.parents:
        log.critical(
            "discord.py loaded from %s, not the project venv %s — "
            "PYTHONPATH is shadowing it; launch with a clean environment",
            discord_path, venv_root,
        )
        raise SystemExit(1)

    cache = Cache(config.cache_dir, config.cache_cap_gb)
    library = Library(config.music_dir, config.data_dir / "library_index.json")
    if not library.load():
        log.info("no library index yet — building in background")
    qobuz = QobuzClient(config.qobuz)
    youtube = YouTubeSource(config.data_dir / "yt-work")
    clips = LocalClips(config.local_dir)
    log.info("local clips indexed: %d", clips.scan())
    nas = NasLibrary(cache.root, config.music_dir, config.data_dir / "nas_sync.json",
                     enabled=config.nas_upload)
    log.info("nas uploads: %s -> %s", "enabled" if config.nas_upload else "disabled",
             config.music_dir)
    resolver = Resolver(cache, library, qobuz, youtube, log, clips=clips, nas=nas)
    store = StateStore(config.data_dir / "state.json")

    log.info("qobuz token health: %s", "OK" if qobuz.health() else "EXPIRED")
    log.info("yt-dlp probe: %s", youtube.probe())

    intents = discord.Intents.default()
    intents.voice_states = True
    intents.guilds = True

    bot = MusicBot(
        store=store, resolver=resolver, started_at=started_at,
        reaction_roles=ReactionRoles(root),
        intents=intents, activity=discord.Game(name="/play"),
    )

    try:
        bot.run(config.discord_token, log_handler=None)
    except discord.LoginFailure:
        log.error("Discord rejected the token — check token.txt / config.json")
        raise


if __name__ == "__main__":
    main()
