"""Reaction roles: emoji -> role grants driven by data/reaction_roles.json.

Config schema:
  {"messages": {"<message_id>": {"emoji_roles": {"<emoji>": "<role_id>"},
                                  "exclusive": ["<role_id>", ...]  # optional; reacting to one
                                                                 # removes the others}}}}

Raw gateway events + raw REST role writes, so no privileged intents are needed.
Config is re-read per event — edits apply without a restart.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

import discord
from discord.http import Route

log = logging.getLogger("musicbot.reaction_roles")


class ReactionRoles:
    def __init__(self, root: Path):
        self._path = Path(root) / "data" / "reaction_roles.json"
        self._config: dict = {}

    def reload(self) -> None:
        try:
            self._config = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self._config = {}
        except json.JSONDecodeError:
            log.exception("reaction_roles.json is broken — ignoring")
            self._config = {}

    @staticmethod
    def _emoji_key(emoji: discord.PartialEmoji) -> str:
        if emoji.is_unicode_emoji():
            return emoji.name
        return f"<:{emoji.name}:{emoji.id}>" if emoji.id else (emoji.name or "")

    async def handle(self, bot: discord.Client, payload: discord.RawReactionActionEvent,
                     adding: bool) -> None:
        self.reload()
        msg = self._config.get("messages", {}).get(str(payload.message_id))
        if not msg:
            return
        role_id = msg.get("emoji_roles", {}).get(self._emoji_key(payload.emoji))
        if not role_id or payload.guild_id is None:
            return
        guild_id, user_id = payload.guild_id, payload.user_id
        http = bot.http
        verb = "add" if adding else "remove"
        try:
            if adding:
                await http.request(
                    Route("PUT", f"/guilds/{guild_id}/members/{user_id}/roles/{role_id}"),
                    reason="reaction role",
                )
                exclusive = msg.get("exclusive") or []
                if role_id in exclusive:
                    member = await http.request(
                        Route("GET", f"/guilds/{guild_id}/members/{user_id}"))
                    for rid in member.get("roles", []):
                        if rid in exclusive and rid != role_id:
                            try:
                                await http.request(
                                    Route("DELETE",
                                                 f"/guilds/{guild_id}/members/{user_id}/roles/{rid}"),
                                    reason="reaction role swap")
                            except discord.HTTPException:
                                pass
            else:
                await http.request(
                    Route("DELETE", f"/guilds/{guild_id}/members/{user_id}/roles/{role_id}"),
                    reason="reaction role removal",
                )
            log.info("reaction role %s: user %s %s", role_id, user_id, verb)
        except discord.HTTPException as exc:
            log.warning("reaction role %s %s failed: %s", verb, role_id, exc)