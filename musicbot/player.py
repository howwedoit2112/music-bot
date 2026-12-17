"""Per-guild queue and voice playback.

Two concurrency rules, both load-bearing:
  * queue mutation happens under a per-guild asyncio.Lock (two /play calls
    land in order, the second never races the first for the voice client);
  * the ``after=`` callback never does work in the ffmpeg thread -- it hands
    the advance back to the event loop.  An ffmpeg crash therefore advances
    the queue instead of wedging it.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from pathlib import Path

import discord

from .resolver import Resolution, ResolutionFailed, Resolver
from .state import GuildState, QueueItem, StateStore

log = logging.getLogger(__name__)

FFMPEG_OPTIONS = "-nostdin"


class NotConnectedToVoice(RuntimeError):
    """The caller is not in a voice channel."""


class GuildPlayer:
    def __init__(
        self,
        bot: discord.Client,
        guild: discord.Guild,
        state_store: StateStore,
        resolver: Resolver,
        log_: logging.Logger | None = None,
    ) -> None:
        self.bot = bot
        self.guild = guild
        self.state_store = state_store
        self.resolver = resolver
        self.log = log_ or log
        self.state: GuildState = state_store.load().get(guild.id) or GuildState(guild_id=guild.id)
        self.queue: deque[str] = deque(self.state.queue)
        self.notices: list[str] = []
        self._lock = asyncio.Lock()
        self._current: Resolution | None = None
        self._volume = max(0, min(200, int(self.state.volume or 100)))

    # ---- persistence -----------------------------------------------------
    def _persist(self) -> None:
        self.state.queue = list(self.queue)
        self.state.current = self.queue[0] if self.queue else None
        self.state.volume = self._volume
        states = self.state_store.load()
        states[self.guild.id] = self.state
        self.state_store.save(states)

    # ---- queue -----------------------------------------------------------
    def enqueue_query(self, query: "str | QueueItem") -> int:
        """Queue a query/item synchronously and return its 1-based position."""
        if isinstance(query, QueueItem):
            item = query
        else:
            item = QueueItem((query or "").strip())
        if not str(item).strip():
            raise ValueError("empty query")
        for index, queued in enumerate(self.queue, start=1):
            if str(queued).lower() == str(item).lower():
                return index
            if item.qobuz_id is not None and queued.qobuz_id == item.qobuz_id:
                return index
            if item.youtube_url and queued.youtube_url == item.youtube_url:
                return index
        self.queue.append(item)
        self._persist()
        return len(self.queue)

    async def enqueue(self, query: str) -> int:
        async with self._lock:
            position = self.enqueue_query(query)
            voice = await self._ensure_voice()
            if voice and not voice.is_playing() and not voice.is_paused():
                await self._advance()
            return position

    async def skip(self) -> None:
        voice = self.guild.voice_client
        if voice and (voice.is_playing() or voice.is_paused()):
            voice.stop()  # triggers _after -> _advance
        else:
            await self._advance()

    async def stop(self) -> None:
        self.queue.clear()
        self._current = None
        self._persist()
        voice = self.guild.voice_client
        if voice:
            voice.stop()
            await voice.disconnect(force=True)

    def set_volume(self, level: int) -> int:
        self._volume = max(0, min(200, int(level)))
        self._persist()
        source = getattr(self.guild.voice_client, "source", None)
        if isinstance(source, discord.PCMVolumeTransformer):
            source.volume = self._volume / 100
        return self._volume

    # ---- voice -----------------------------------------------------------
    async def _ensure_voice(self) -> discord.VoiceClient | None:
        channel = None
        for vc in self.guild.voice_channels:
            for member in vc.members:
                if not member.bot:
                    channel = vc
                    break
            if channel:
                break
        if channel is None:
            return self.guild.voice_client

        voice = self.guild.voice_client
        if voice is None:
            self.log.info("joining voice channel '%s' (id=%s)", channel.name, channel.id)
            try:
                voice = await channel.connect(timeout=15, reconnect=True)
                self.log.info("voice connected: connected=%s channel=%s",
                              voice.is_connected(), getattr(voice.channel, 'name', None))
            except (asyncio.TimeoutError, discord.ClientException) as exc:
                self.log.error("voice join failed for '%s': %r", channel.name, exc)
                raise NotConnectedToVoice(f"could not join {channel.name}: {exc}") from exc
        elif voice.channel != channel:
            await voice.move_to(channel)
        self.state.voice_channel_id = getattr(channel, "id", None)
        return voice

    async def _wait_for_encryption(self, voice, timeout: float = 4.0) -> bool:
        """Discord drops unencrypted voice frames when E2EE (DAVE) is active.

        The session object exists the moment we join, but it is only *ready*
        after the MLS handshake completes. Playing before that produces
        silence with no error, so wait for it.
        """
        conn = getattr(voice, "_connection", None)
        if conn is None:
            return False
        started = time.monotonic()
        while time.monotonic() - started < timeout:
            if getattr(conn, "can_encrypt", False):
                elapsed = time.monotonic() - started
                self.log.info("dave session ready after %.2fs", elapsed)
                return True
            await asyncio.sleep(0.1)
        self.log.warning(
            "dave session still not ready after %.1fs (ver=%r ready=%r)",
            timeout, getattr(conn, "dave_protocol_version", None),
            getattr(getattr(conn, "dave_session", None), "ready", None),
        )
        # discord.py does this itself when it downgrades to protocol 0: tell the
        # session to accept plaintext frames for a while. Discord tolerates
        # passthrough audio while a transition is pending, which is the only way
        # to get sound out when the MLS welcome never arrives.
        sess = getattr(conn, "dave_session", None)
        if sess is not None:
            try:
                sess.set_passthrough_mode(True, 600)
                self.log.warning(
                    "forced dave passthrough for 600s (can_passthrough=%r)",
                    getattr(sess, "can_passthrough", None),
                )
            except Exception:
                self.log.exception("could not set passthrough mode")
        return False

    # ---- playback --------------------------------------------------------
    async def _advance(self) -> None:
        if not self.queue:
            self._current = None
            self._persist()
            return

        query = self.queue[0]
        try:
            resolution = await asyncio.to_thread(self.resolver.resolve, query)
        except ResolutionFailed as exc:
            self.queue.popleft()
            self._persist()
            self._notice(f"Couldn't play **{query}** — {exc.reasons[0] if exc.reasons else 'unknown reason'}")
            if self.queue:
                await self._advance()
            return

        self._current = resolution
        voice = self.guild.voice_client
        if voice is None:
            voice = await self._ensure_voice()
        if voice is None:
            self._notice("I'm not in a voice channel.")
            return

        await self._wait_for_encryption(voice)

        stderr_path = Path(str(resolution.path) + ".ffmpeg.log")
        stderr_file = open(stderr_path, "wb")
        try:
            raw_source = discord.FFmpegPCMAudio(
                str(resolution.path), before_options=FFMPEG_OPTIONS, stderr=stderr_file
            )
            source = discord.PCMVolumeTransformer(raw_source, volume=self._volume / 100)
            voice.play(source, after=self._after)
        except Exception as exc:
            self.log.exception("voice.play() raised")
            self._notice(f"Could not start playback: {exc}")
            return
        conn = getattr(voice, "_connection", None)
        sess = getattr(conn, "dave_session", None)
        st = getattr(conn, "_state", None)
        self.log.info(
            "play() issued: connected=%s playing=%s vol=%s latency=%r mode=%r "
            "state=%s dave_ver=%r dave_ready=%r dave_status=%r can_encrypt=%r ip=%r port=%r ws=%s",
            voice.is_connected(), voice.is_playing(), self._volume,
            getattr(voice, "latency", None), getattr(voice, "mode", None),
            getattr(st, "name", st),
            getattr(conn, "dave_protocol_version", None),
            getattr(sess, "ready", None),
            getattr(sess, "status", None),
            getattr(conn, "can_encrypt", None),
            getattr(conn, "ip", None), getattr(conn, "port", None),
            "yes" if getattr(conn, "ws", None) else "NONE",
        )
        if resolution.source == "local":
            self._notice(f"▶ **{resolution.title}** (local clip, {resolution.duration:.0f}s)")
        else:
            self._notice(f"▶ **{resolution.title}** — {resolution.artist or 'unknown'} "
                         f"({resolution.source}, {resolution.duration:.0f}s)")

    def _after(self, error: Exception | None) -> None:
        """ffmpeg's completion callback. Never block here."""
        try:
            loop = self.bot.loop
            coro = self._on_track_done(error)
            asyncio.run_coroutine_threadsafe(coro, loop)
        except Exception:
            self.log.exception("could not schedule queue advance")

    async def _on_track_done(self, error: Exception | None) -> None:
        if error is not None:
            self.log.error("playback failed: %s", error)
            self._notice(f"Playback error, skipping: {error}")
        async with self._lock:
            if self.queue:
                self.queue.popleft()
            self._persist()
            await self._advance()

    # ---- helpers ---------------------------------------------------------
    def _notice(self, text: str) -> None:
        self.notices.append(text)
        self.log.info("%s", text)

    async def drain(self) -> None:
        """Testing helper: advance until the queue is empty."""
        for _ in range(len(self.queue) + 1):
            if not self.queue:
                return
            await self._advance()
            if self.queue:
                self.queue.popleft()
