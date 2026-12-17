"""Text normalisation and candidate scoring.

The single most valuable rule in here is the duration gate: a candidate whose
length is wildly wrong is the wrong song, no matter how well the title matches.
"""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from typing import Protocol, Sequence

VARIANTS = re.compile(
    r"\b(live|remix|remaster(ed)?|cover|karaoke|instrumental|sped up|slowed|"
    r"acoustic|demo|edit|version)\b",
    re.IGNORECASE,
)
_URL = re.compile(r"^[a-z][a-z0-9+.-]*://", re.IGNORECASE)
_NON_ALNUM = re.compile(r"[^0-9a-z]+")
_VIDEO_NOISE = re.compile(
    r"\s*[\(\[]\s*(?:official\s+|oficial\s+|music\s+)*"
    r"(?:video|audio|lyric[s]?(?:\s+video)?|visualizer|performance\s+video|"
    r"hd|hq|4k|remaster(?:ed)?(?:\s+\d{4})?|explicit)"
    r"(?:\s+(?:oficial|official|video|lyric))*\s*[\)\]]",
    re.IGNORECASE,
)


def clean_title(title: str) -> str:
    """Strip YouTube noise like "(Official Video)" from a title."""
    return re.sub(r"\s+", " ", _VIDEO_NOISE.sub(" ", title or "")).strip(" -")


class Scorable(Protocol):
    title: str
    artist: str
    duration: float


def normalize(text: str) -> str:
    """NFKD, drop accents, lowercase, collapse anything non-alphanumeric."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return _NON_ALNUM.sub(" ", stripped.casefold()).strip()


def is_url(query: str) -> bool:
    return bool(_URL.match((query or "").strip()))


def parse_artist_title(query: str) -> tuple[str | None, str]:
    """Split ``artist - title`` on the first hyphen that looks like a separator."""
    raw = (query or "").strip()
    if " - " in raw:
        left, right = raw.split(" - ", 1)
        if left.strip() and right.strip():
            return left.strip(), right.strip()
    return None, raw


def _tokens(text: str) -> set[str]:
    return {token for token in normalize(text).split() if token}


def score(query: str, candidate: Scorable) -> float:
    """0.0-1.0 confidence that ``candidate`` is what the user asked for."""
    artist_hint, title_hint = parse_artist_title(query)
    wanted_title = normalize(title_hint)
    got_title = normalize(candidate.title)

    title_ratio = SequenceMatcher(None, wanted_title, got_title).ratio()
    if wanted_title and wanted_title in got_title:
        title_ratio = max(title_ratio, 0.9)

    wanted_tokens = _tokens(title_hint) | _tokens(artist_hint or "")
    got_tokens = _tokens(candidate.title) | _tokens(candidate.artist)
    overlap = (len(wanted_tokens & got_tokens) / len(wanted_tokens)) if wanted_tokens else 0.0

    artist_ratio = 0.0
    if artist_hint:
        artist_ratio = SequenceMatcher(None, normalize(artist_hint), normalize(candidate.artist)).ratio()

    result = 0.55 * title_ratio + 0.25 * overlap + 0.20 * artist_ratio

    # A variant the user did not ask for is almost always the wrong pick.
    wanted_variant = set(m.group(1).lower() for m in VARIANTS.finditer(query or ""))
    got_variant = set(m.group(1).lower() for m in VARIANTS.finditer(candidate.title))
    if got_variant - wanted_variant:
        result -= 0.25

    return max(0.0, min(1.0, result))


def best_match(
    query: str,
    candidates: Sequence[Scorable],
    ref_duration: float | None = None,
    tolerance: float = 0.15,
    floor: float = 0.35,
) -> Scorable | None:
    """Highest scoring candidate, or None.

    ``ref_duration`` enables the gate: a candidate more than ``tolerance``
    away from it is rejected outright. Without a reference there is nothing to
    compare against, so the gate is skipped rather than guessed at.
    """
    if not candidates:
        return None

    pool = list(candidates)
    if ref_duration and ref_duration > 0:
        pool = [
            c for c in pool
            if getattr(c, "duration", 0) and abs(c.duration - ref_duration) <= ref_duration * tolerance
        ]
        if not pool:
            return None

    ranked = sorted(pool, key=lambda c: score(query, c), reverse=True)
    top = ranked[0]
    return top if score(query, top) >= floor else None
