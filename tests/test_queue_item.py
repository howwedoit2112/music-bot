from musicbot.state import GuildState, QueueItem, StateStore


def test_queue_item_is_a_string_with_metadata():
    item = QueueItem("Daft Punk - One More Time", title="One More Time",
                     artist="Daft Punk", duration=320.0, qobuz_id=1065482,
                     origin="Discovery")
    assert item == "Daft Punk - One More Time"
    assert item.query == "Daft Punk - One More Time"
    assert item.title == "One More Time"
    assert item.artist == "Daft Punk"
    assert item.duration == 320.0
    assert item.qobuz_id == 1065482
    assert item.origin == "Discovery"


def test_queue_item_roundtrip_to_from_dict():
    item = QueueItem("Artist - Title", title="Title", artist="Artist", duration=123.0,
                     youtube_url="https://www.youtube.com/watch?v=abc123",
                     spotify_uri="spotify:track:xyz", origin="My Playlist")
    row = item.to_dict()
    assert isinstance(row, dict) and row["query"] == "Artist - Title"
    back = QueueItem.from_dict(row)
    assert back == item
    assert (back.title, back.artist, back.duration) == ("Title", "Artist", 123.0)
    assert back.youtube_url == "https://www.youtube.com/watch?v=abc123"
    assert back.spotify_uri == "spotify:track:xyz"
    assert back.origin == "My Playlist"


def test_legacy_string_queue_migrates_to_queue_items(tmp_path):
    path = tmp_path / "state.json"
    path.write_text('[{"guild_id": 1, "queue": ["a song"], "volume": 80}]')
    loaded = StateStore(path).load()[1]
    assert loaded.queue == ["a song"]
    assert isinstance(loaded.queue[0], QueueItem)
    assert loaded.queue[0].query == "a song"


def test_queue_item_metadata_survives_save_and_load(tmp_path):
    store = StateStore(tmp_path / "state.json")
    item = QueueItem("Artist - Title", title="Title", artist="Artist",
                     duration=200.0, qobuz_id=42, origin="List")
    store.save({1: GuildState(1, queue=[item])})
    loaded = store.load()[1].queue[0]
    assert isinstance(loaded, QueueItem)
    assert loaded.qobuz_id == 42 and loaded.origin == "List"
    assert (loaded.title, loaded.artist, loaded.duration) == ("Title", "Artist", 200.0)
