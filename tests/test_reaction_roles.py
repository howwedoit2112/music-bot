import asyncio
import json
from types import SimpleNamespace

import pytest

from musicbot.reaction_roles import ReactionRoles


def test_animated_custom_emoji_key():
    emoji = SimpleNamespace(is_unicode_emoji=lambda: False, name="party",
                            id=123, animated=True)
    assert ReactionRoles._emoji_key(emoji) == "<a:party:123>"

    static = SimpleNamespace(is_unicode_emoji=lambda: False, name="party",
                             id=123, animated=False)
    assert ReactionRoles._emoji_key(static) == "<:party:123>"


@pytest.mark.asyncio
async def test_overlapping_exclusive_reactions_serialize(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "reaction_roles.json").write_text(json.dumps({
        "messages": {"1": {
            "emoji_roles": {"🔴": "roleA", "🔵": "roleB"},
            "exclusive": ["roleA", "roleB"],
        }}
    }))

    class FakeHTTP:
        def __init__(self):
            self.roles = set()

        async def request(self, route, **kwargs):
            await asyncio.sleep(0.01)
            role = route.url.rstrip("/").split("/")[-1]
            if route.method == "PUT":
                self.roles.add(role)
            elif route.method == "DELETE":
                self.roles.discard(role)
            elif route.method == "GET":
                return {"roles": list(self.roles)}
            return None

    http = FakeHTTP()
    bot = SimpleNamespace(http=http)

    def event(emoji):
        return SimpleNamespace(
            message_id=1, guild_id=10, user_id=20,
            emoji=SimpleNamespace(is_unicode_emoji=lambda: True, name=emoji, id=None),
        )

    roles = ReactionRoles(tmp_path)
    await asyncio.gather(
        roles.handle(bot, event("🔴"), True),
        roles.handle(bot, event("🔵"), True),
    )

    assert http.roles == {"roleB"}
