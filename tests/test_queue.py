from types import SimpleNamespace
from musicbot.player import GuildPlayer
from musicbot.resolver import Resolution
from musicbot.state import StateStore
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FLAC = ROOT / "tests/fixtures/tiny.flac"


class FakeGuild:
    def __init__(self, gid=1):
        self.id = gid
        self.voice_channels = []
        self.voice_client = None


def make_player(tmp_path, resolver=None):
    store = StateStore(tmp_path / "state.json")
    bot = SimpleNamespace(loop=None)
    return GuildPlayer(bot, FakeGuild(), store, resolver or SimpleNamespace())


def test_two_plays_queue_in_order(tmp_path):
    p = make_player(tmp_path)
    assert p.enqueue_query("one") == 1
    assert p.enqueue_query("two") == 2
    assert list(p.queue) == ["one", "two"]


def test_duplicate_query_not_queued_twice(tmp_path):
    p = make_player(tmp_path)
    p.enqueue_query("halo")
    assert p.enqueue_query("HALO") == 1
    assert list(p.queue) == ["halo"]


def test_duplicate_qobuz_track_not_queued_twice(tmp_path):
    from musicbot.state import QueueItem

    p = make_player(tmp_path)
    p.enqueue_query(QueueItem("Artist - Title", qobuz_id=42))
    assert p.enqueue_query(QueueItem("Different Label", qobuz_id=42)) == 1
    assert len(p.queue) == 1


def test_queue_survives_new_player_instance(tmp_path):
    p = make_player(tmp_path)
    p.enqueue_query("one")
    p.enqueue_query("two")
    restored = make_player(tmp_path)
    assert list(restored.queue) == ["one", "two"]


def test_volume_clamped(tmp_path):
    p = make_player(tmp_path)
    assert p.set_volume(500) == 200
    assert p.set_volume(-5) == 0
