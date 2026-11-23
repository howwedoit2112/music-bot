from musicbot.state import GuildState, StateStore


def test_state_roundtrip_atomic(tmp_path):
    store = StateStore(tmp_path / "state.json")
    store.save({1: GuildState(1, 2, 3, ["a song"], "a song", 100)})
    loaded = store.load()[1]
    assert loaded.queue == ["a song"] and loaded.volume == 100
    assert not (tmp_path / "state.json.tmp").exists()


def test_corrupt_row_does_not_break_load(tmp_path):
    path = tmp_path / "state.json"
    path.write_text('[{"nonsense": true}]')
    assert StateStore(path).load() == {}
