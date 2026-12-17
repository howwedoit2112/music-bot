import pytest

from musicbot.links import LinkSpec, classify_link

CASES = [
    ("https://www.youtube.com/playlist?list=PLFgquLnL59alCl_2TQvOiD5Vgm1hCaGSI",
     ("youtube", "playlist", "PLFgquLnL59alCl_2TQvOiD5Vgm1hCaGSI")),
    ("https://music.youtube.com/playlist?list=OLAK5uy_abc123&si=x",
     ("youtube", "playlist", "OLAK5uy_abc123")),
    ("https://www.youtube.com/watch?v=fOT0BUpITw8&list=PLFgquLnL59alCl_2TQvOiD5Vgm1hCaGSI&index=3",
     ("youtube", "playlist", "PLFgquLnL59alCl_2TQvOiD5Vgm1hCaGSI")),
    ("https://www.youtube.com/watch?v=fOT0BUpITw8", ("youtube", "track", "fOT0BUpITw8")),
    ("https://youtu.be/fOT0BUpITw8", ("youtube", "track", "fOT0BUpITw8")),
    ("https://youtu.be/fOT0BUpITw8?t=42", ("youtube", "track", "fOT0BUpITw8")),
    ("https://youtu.be/fOT0BUpITw8?list=PLFgquLnL59alCl_2TQvOiD5Vgm1hCaGSI",
     ("youtube", "playlist", "PLFgquLnL59alCl_2TQvOiD5Vgm1hCaGSI")),
    ("https://music.youtube.com/watch?v=fOT0BUpITw8", ("youtube", "track", "fOT0BUpITw8")),
    ("https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M?si=abc",
     ("spotify", "playlist", "37i9dQZF1DXcBWIGoYBM5M")),
    ("https://open.spotify.com/intl-de/track/0KZi2EIPlUGzm75Mcp9MGo",
     ("spotify", "track", "0KZi2EIPlUGzm75Mcp9MGo")),
    ("spotify:playlist:37i9dQZF1DXcBWIGoYBM5M", ("spotify", "playlist", "37i9dQZF1DXcBWIGoYBM5M")),
    ("spotify:track:0KZi2EIPlUGzm75Mcp9MGo", ("spotify", "track", "0KZi2EIPlUGzm75Mcp9MGo")),
    ("https://play.qobuz.com/playlist/5774278", ("qobuz", "playlist", "5774278")),
    ("https://open.qobuz.com/playlist/5526649", ("qobuz", "playlist", "5526649")),
    ("https://www.qobuz.com/us-en/playlists/daft-punk/5774278",
     ("qobuz", "playlist", "5774278")),
    ("https://play.qobuz.com/track/1065482", ("qobuz", "track", "1065482")),
    ("https://open.qobuz.com/track/1065482", ("qobuz", "track", "1065482")),
]


@pytest.mark.parametrize("url,expected", CASES)
def test_classifies_supported_links(url, expected):
    spec = classify_link(url)
    assert isinstance(spec, LinkSpec)
    assert (spec.service, spec.kind, spec.source_id) == expected


@pytest.mark.parametrize("url", [
    "https://example.com/playlist/123",
    "not a url",
    "https://open.spotify.com/album/abc",
    "https://www.youtube.com/channel/UC123",
    "",
])
def test_unknown_links_return_none(url):
    assert classify_link(url) is None
