from pathlib import Path
from musicbot.library import Library

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests/fixtures/library"


def test_build_and_search(tmp_path):
    lib = Library(FIXTURE, tmp_path / "idx.json")
    assert lib.build() >= 1
    hits = lib.search("beyonce halo")
    assert len(hits) >= 1 and hits[0].title.lower() == "halo"


def test_unreadable_dir_reports_unavailable(tmp_path):
    lib = Library(Path("Z:/definitely/not/here"), tmp_path / "idx.json")
    assert lib.build() == 0
    assert lib.available is False
    assert lib.search("halo") == []


def test_load_roundtrip(tmp_path):
    index = tmp_path / "idx.json"
    Library(FIXTURE, index).build()
    other = Library(FIXTURE, index)
    assert other.load() is True
    assert other.search("halo")
