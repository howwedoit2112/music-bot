from musicbot.matching import normalize, parse_artist_title, best_match, is_url
from musicbot.qobuz import Track


def t(id, title, artist, dur=200.0):
    return Track(id=id, title=title, artist=artist, album="A", duration=dur,
                 track_number=1, bit_depth=24, sampling_rate=44100)


def test_normalize_diacritics_and_case():
    assert normalize("Beyoncé - Halo") == normalize("beyonce halo")
    assert normalize("  AC/DC  ") == "ac dc"


def test_parse_artist_title():
    assert parse_artist_title("daft punk - one more time") == ("daft punk", "one more time")
    assert parse_artist_title("one more time") == (None, "one more time")


def test_prefers_studio_over_live():
    cands = [t(1, "One More Time (Live)", "Daft Punk", 260), t(2, "One More Time", "Daft Punk", 320)]
    assert best_match("daft punk one more time", cands).id == 2


def test_live_preferred_when_asked():
    cands = [t(1, "One More Time (Live)", "Daft Punk", 260), t(2, "One More Time", "Daft Punk", 320)]
    assert best_match("daft punk one more time live", cands).id == 1


def test_duration_gate_rejects_wrong_song():
    assert best_match("halo", [t(9, "Halo", "Beyoncé", 400.0)], ref_duration=260.0) is None


def test_no_reference_means_no_gate():
    assert best_match("halo", [t(9, "Halo", "Beyoncé", 400.0)], ref_duration=None).id == 9


def test_is_url():
    assert is_url("https://open.spotify.com/track/abc")
    assert not is_url("halo beyonce")
