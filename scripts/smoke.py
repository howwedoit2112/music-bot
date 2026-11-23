"""End-to-end resolver smoke test against the real Qobuz account."""
import json, logging, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from musicbot.cache import Cache, probe
from musicbot.config import QobuzCreds
from musicbot.library import Library
from musicbot.qobuz import QobuzClient
from musicbot.resolver import Resolver, ResolutionFailed
from musicbot.youtube import YouTubeSource

logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")
ROOT = Path(__file__).resolve().parent.parent
raw = json.loads((ROOT / "qobuz.json").read_text())

resolver = Resolver(
    Cache(ROOT / "cache", 50),
    Library(ROOT / "tests/fixtures/library", ROOT / "data/library_index.json"),
    QobuzClient(QobuzCreds(str(raw["app_id"]), raw["user_auth_token"],
                           raw["signing_secret"], raw.get("user_agent", "UA"),
                           int(raw.get("format_id", 7)))),
    YouTubeSource(ROOT / "data/yt-work"),
    logging.getLogger("smoke"),
)
resolver.library.build()

for query in ["daft punk - one more time", "daft punk - one more time", "beyonce halo"]:
    started = time.time()
    try:
        res = resolver.resolve(query)
    except ResolutionFailed as exc:
        print(f"FAIL  {query!r}: {exc.reasons}")
        continue
    info = probe(res.path)
    print(f"OK    {query!r} -> [{res.source}] {res.title} / {res.artist} "
          f"| {info['duration']:.1f}s | {info['codec']} | {res.path.stat().st_size/1e6:.1f} MB "
          f"| {time.time()-started:.1f}s")
    print(f"      {res.path}")
