# Discord Music Bot Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Discord bot where `/play <free text>` resolves a song to the best available audio and plays it in voice, caching every fetch as a real tagged file.

**Architecture:** Three-tier resolver (local NAS FLAC → Qobuz 24-bit FLAC → yt-dlp) behind one `Resolver.resolve(query) -> Resolution`. Everything network-bound runs in `asyncio.to_thread` after the interaction is deferred. Playback is discord.py's `FFmpegPCMAudio` source wrapped in `PCMVolumeTransformer`, driven by a per-guild queue persisted to `data/state.json` and advanced by the `after=` callback.

**Tech Stack:** Python 3.11+, discord.py 2.7.x, requests, mutagen, yt-dlp, pytest. Windows host (PC1), ffmpeg/ffprobe on PATH.

**Spec:** `D:\AISHIT\music-bot\DESIGN.md`

## Global Constraints

- One dedicated Discord application token; never PlexBot's. Read from `config.json`, never logged.
- `format_id = 7` for Qobuz downloads (up to 24-bit); fall back to `6` only if 7 errors.
- Signing: `md5(prefix + "".join(name+value for name in sorted(params)) + str(ts) + signing_secret)`; `request_ts` is NOT inside the sorted block; values are not URL-encoded.
- `signing_secret`, `user_auth_token`, and the bot token never appear in git, logs, chat, or test output.
- All filesystem paths native absolute (`D:\...` / `\\192.168.50.28\...`); MSYS-style `/d/...` paths never reach a native binary or an ffmpeg argument.
- Every cached file is ffprobe-validated before it is indexed or played; a file that fails validation is deleted and the attempt is recorded as a failure.
- Resolution never runs on the event loop: `await interaction.response.defer()` then `asyncio.to_thread(...)`.
- Cache cap 50 GB, LRU by mtime; refuse a fetch when free space < 2 GB.
- Python is the project venv interpreter (`D:\AISHIT\music-bot\.venv\Scripts\python.exe`), never ambient `python`.

## Review Focus

Input/failure classes the spec implies but whose tests would otherwise be missing. Each gets pinned by a test in the task named.

1. **Query is a URL or an ID, not a name.** A reasonable user pastes `https://open.spotify.com/track/...` or a YouTube link. Expected: it either resolves by title (YouTube links) or returns a clear "give me a song name" message — never a hang or a crash. *(Task 5)*
2. **Titles that are illegal Windows filenames.** `AC/DC`, `What?`, `Song: Part 1`, emoji, and non-Latin scripts. Expected: file lands on disk with a sanitised name, tags keep the real title. *(Task 4)*
3. **Two `/play` commands in the same guild within a second.** Expected: both enqueue in order, one voice connection, no duplicate download of the same track. *(Task 10)*
4. **ffmpeg dies mid-track** (truncated file, codec refusal). Expected: `after=` callback logs, notifies the channel, and advances — the queue never stalls. *(Task 11)*
5. **Qobuz token expires while the bot is running.** Expected: tier 2 fails over to tier 3 with a logged reason; `/qobuz` reports the expiry; the bot does not crash or retry forever. *(Task 9)*

---

### Task 1: Project skeleton, config, and venv

**Files:**
- Create: `musicbot/__init__.py`, `musicbot/config.py`, `requirements.txt`, `tests/test_config.py`, `.gitignore`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) QobuzCreds: app_id: str, user_auth_token: str, signing_secret: str, user_agent: str, format_id: int`
  - `@dataclass(frozen=True) Config: root: Path, music_dir: Path, cache_dir: Path, data_dir: Path, log_dir: Path, discord_token: str, cache_cap_gb: int, qobuz: QobuzCreds`
  - `load_config(root: Path) -> Config` — reads `<root>/config.json` and `<root>/qobuz.json`, creates `cache/data/logs` dirs, raises `ConfigError` naming the missing key.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_config.py
import json
from pathlib import Path
import pytest
from musicbot.config import load_config, ConfigError

def make(tmp_path: Path, **over):
    cfg = {"discord_token": "tok", "music_dir": "//192.168.50.28/Media/Music",
           "cache_cap_gb": 50, "qobuz": {"app_id": "798273057", "user_auth_token": "u",
           "user_agent": "UA", "format_id": 7, "signing_secret": "s"}}
    cfg.update(over)
    (tmp_path / "config.json").write_text(json.dumps(cfg))
    return tmp_path

def test_loads_and_creates_dirs(tmp_path):
    cfg = load_config(make(tmp_path))
    assert cfg.cache_dir.is_dir() and cfg.data_dir.is_dir() and cfg.log_dir.is_dir()
    assert cfg.qobuz.format_id == 7

def test_missing_token_raises_with_key_name(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"music_dir": "x"}))
    with pytest.raises(ConfigError, match="discord_token"):
        load_config(tmp_path)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_config.py -v`
Expected: FAIL — `ModuleNotFoundError: musicbot`

- [ ] **Step 3: Implement `config.py`**

Write `requirements.txt` first (`discord.py==2.7.1`, `requests`, `mutagen`, `yt-dlp`, `pytest`), create the venv and install, then implement `load_config` as a straight JSON read with an explicit required-key list; every missing key raises `ConfigError(f"config.json: missing {key}")`. `discord_token` may live in `config.json` or in a sibling `token.txt` (used if the JSON value is empty).

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_config.py -v` → 2 passed

- [ ] **Step 5: Commit**

```bash
git init && git add . && git commit -m "feat: project skeleton, config loader, venv"
```
`.gitignore` must include `qobuz.json`, `token.txt`, `cache/`, `data/`, `logs/`, `.venv/`.

---

### Task 2: Qobuz request signing, pinned by a fixture

**Files:**
- Create: `musicbot/qobuz.py`, `tests/fixtures/sig_fixture.json`, `tests/test_qobuz_signing.py`

**Interfaces:**
- Consumes: `QobuzCreds` (Task 1)
- Produces:
  - `class QobuzClient: def __init__(self, creds: QobuzCreds, session: requests.Session | None = None)`
  - `def sign(self, endpoint: str, params: dict[str, str | int], ts: int | None = None) -> tuple[str, str]` returning `(request_ts, request_sig)`
  - `QobuzClient.creds: QobuzCreds`

- [ ] **Step 1: Write the fixture**

`tests/fixtures/sig_fixture.json` — captured 2026-11-22 from a live request, secret excluded (test reads it from `qobuz.json`):

```json
{"endpoint": "file/url", "params": {"format_id": "7", "intent": "stream", "track_id": "459275745"},
 "ts": "1795406097", "expected_sig": "b2218ee587a8dde73af63b25a5a4d238"}
```

- [ ] **Step 2: Write the failing test**

```python
# tests/test_qobuz_signing.py
import json
from pathlib import Path
from musicbot.qobuz import QobuzClient
from musicbot.config import load_config

ROOT = Path("D:/AISHIT/music-bot")

def test_signature_matches_captured_request():
    fx = json.loads((ROOT / "tests/fixtures/sig_fixture.json").read_text())
    client = QobuzClient(load_config(ROOT).qobuz)
    ts, sig = client.sign(fx["endpoint"], fx["params"], ts=int(fx["ts"]))
    assert ts == fx["ts"] and sig == fx["expected_sig"]

def test_prefix_is_object_plus_method():
    assert QobuzClient(load_config(ROOT).qobuz)._prefix("track/getFileUrl") == "trackgetFileUrl"
    assert QobuzClient(load_config(ROOT).qobuz)._prefix("catalog/search") == "catalogsearch"
```

- [ ] **Step 3: Run test to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_qobuz_signing.py -v`
Expected: FAIL — no module/attribute

- [ ] **Step 4: Implement signing only**

`_prefix(endpoint)` = `endpoint.replace("/", "")`. `sign()` sorts param names, concatenates `name + str(value)`, appends ts and `creds.signing_secret`, returns `hashlib.md5(...).hexdigest()`. No HTTP yet.

- [ ] **Step 5: Run test to verify it passes**

Expected: 2 passed. This is the regression that catches a Qobuz secret rotation.

- [ ] **Step 6: Commit** — `feat: qobuz request signing with pinned fixture`

---

### Task 3: Qobuz client — search, metadata, file URL

**Files:**
- Modify: `musicbot/qobuz.py`
- Create: `tests/test_qobuz_live.py`

**Interfaces:**
- Produces:
  - `@dataclass Track: id: int, title: str, artist: str, album: str, duration: float, track_number: int, bit_depth: int | None, sampling_rate: int | None`
  - `QobuzClient.search_tracks(query: str, limit: int = 10) -> list[Track]`
  - `QobuzClient.get_track(track_id: int) -> Track`
  - `QobuzClient.get_file_url(track_id: int, format_id: int = 7) -> str`
  - `QobuzClient.health() -> bool` (True when `track/get` authenticates)

- [ ] **Step 1: Write the failing test (network-marked)**

```python
# tests/test_qobuz_live.py
import pytest
from pathlib import Path
from musicbot.qobuz import QobuzClient
from musicbot.config import load_config
pytestmark = pytest.mark.network
ROOT = Path("D:/AISHIT/music-bot")

def client(): return QobuzClient(load_config(ROOT).qobuz)

def test_search_returns_tracks():
    hits = client().search_tracks("daft punk one more time", limit=3)
    assert hits and any("one more time" in t.title.lower() for t in hits)
    assert hits[0].id and hits[0].duration > 0

def test_get_file_url_is_flac_cdn():
    url = client().get_file_url(1068442, 7)
    assert "streaming-qobuz-std.akamaized.net" in url

def test_health_true():
    assert client().health() is True
```

- [ ] **Step 2: Run to verify it fails** → `FAILED ... AttributeError: search_tracks`

- [ ] **Step 3: Implement the three calls**

`search_tracks` → `catalog/search` with `query`, `limit`, `type="tracks"`, reading `tracks.items` defensively (`or {}` / `or []`). `get_track` → `track/get?track_id=`. `get_file_url` → `track/getFileUrl` with `format_id`, `intent="stream"`, returning `["url"]`; raise `QobuzUnavailable` on non-200 or a missing `url`. Headers on every call: `x-app-id`, `x-user-auth-token`, `user-agent` from creds. 20 s timeout. No retries in this task.

- [ ] **Step 4: Run to verify it passes** → 3 passed (needs network; `pytest -m network`)

- [ ] **Step 5: Commit** — `feat: qobuz search, track metadata, signed file url`

---

### Task 4: Cache — layout, tags, replay map, eviction

**Files:**
- Create: `musicbot/cache.py`, `tests/test_cache.py`

**Interfaces:**
- Consumes: `Track` (Task 3)
- Produces:
  - `def sanitize(component: str) -> str` — strips `<>:"/\|?*`, control chars, trailing dots/spaces; truncates to 80 chars; returns `"Unknown"` when empty.
  - `@dataclass CacheEntry: path: Path, key: str, title: str, artist: str, album: str, source: str, duration: float`
  - `class Cache: def __init__(self, root: Path, cap_gb: int = 50)`
  - `Cache.key_for(artist: str, title: str) -> str`
  - `Cache.lookup(query: str) -> CacheEntry | None`
  - `Cache.store(src: Path, track: Track, source: str) -> CacheEntry`
  - `Cache.free_space_ok(need_bytes: int = 0) -> bool`
  - `Cache.evict() -> int` (bytes freed)
  - `Cache.total_bytes() -> int`

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_cache.py
from pathlib import Path
import shutil, pytest
from musicbot.cache import Cache, sanitize
from musicbot.qobuz import Track

FLAC = Path("D:/AISHIT/music-bot/tests/fixtures/tiny.flac")  # 3 s silent FLAC, committed

def track(**kw):
    base = dict(id=1, title="Halo", artist="Beyoncé", album="I Am...", duration=3.0,
                track_number=4, bit_depth=24, sampling_rate=44100)
    base.update(kw); return Track(**base)

def test_sanitize_illegal_windows_chars():
    assert sanitize('AC/DC: What?') == "AC DC What"
    assert sanitize("..") == "Unknown"
    assert len(sanitize("x" * 300)) == 80

def test_store_writes_under_artist_album_and_indexes(tmp_path):
    c = Cache(tmp_path)
    shutil.copy(FLAC, tmp_path / "in.flac")
    e = c.store(tmp_path / "in.flac", track(), "qobuz")
    assert e.path.parent.parent.name == "Beyoncé" and e.path.parent.name == "I Am..."
    assert c.lookup("beyonce halo").key == e.key
    assert c.lookup("Beyoncé - Halo").path == e.path

def test_store_rejects_invalid_audio(tmp_path):
    bad = tmp_path / "bad.flac"; bad.write_bytes(b"not audio")
    with pytest.raises(ValueError, match="ffprobe"):
        Cache(tmp_path).store(bad, track(), "qobuz")

def test_free_space_refuses_below_floor(tmp_path, monkeypatch):
    c = Cache(tmp_path)
    monkeypatch.setattr(c, "_free_bytes", lambda: 1024**3)
    assert c.free_space_ok() is False
```

- [ ] **Step 2: Run to verify it fails** → `ModuleNotFoundError: musicbot.cache`

- [ ] **Step 3: Implement**

`store()` ffprobe-validates the source (`ffprobe -v error -show_entries stream=codec_name,duration -of json`, native Windows path), writes tags with `mutagen.flac.FLAC` (title/artist/album/tracknumber), moves the file into `cache/<Artist>/<Album>/<nn - Title><ext>`, then rewrites `data/index.json` atomically (`tmp` + `os.replace`) with both the canonical key and the raw query as aliases. `lookup()` normalises via `musicbot.matching.normalize` — import it lazily inside the function to avoid a circular import with Task 5.

- [ ] **Step 4: Run to verify it passes** → 4 passed

- [ ] **Step 5: Commit** — `feat: cache with tagging, replay index, free-space guard`

---

### Task 5: Query normalisation, matching, duration gate

**Files:**
- Create: `musicbot/matching.py`, `tests/test_matching.py`

**Interfaces:**
- Produces:
  - `normalize(text: str) -> str` — NFKD, drop combining marks, lowercase, non-alnum → space, collapse.
  - `parse_artist_title(query: str) -> tuple[str | None, str]`
  - `score(query: str, candidate: Track) -> float` (0.0–1.0)
  - `best_match(query: str, candidates: list[Track], ref_duration: float | None = None, tolerance: float = 0.15) -> Track | None`
  - `is_url(query: str) -> bool`

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_matching.py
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
```

- [ ] **Step 2: Run to verify it fails**

- [ ] **Step 3: Implement**

`score` = 0.6 × `difflib.SequenceMatcher` on normalised title + 0.4 × artist token overlap, minus 0.25 when a variant keyword (`live|remix|remaster|cover|karaoke|sped up|instrumental`) appears in the candidate but not the query. `best_match` filters by the duration gate first, then returns the highest scorer above 0.35, else `None`.

- [ ] **Step 4: Run to verify it passes** → 7 passed

- [ ] **Step 5: Commit** — `feat: matching with variant penalties and duration gate`

---

### Task 6: Local library index (tier 1)

**Files:**
- Create: `musicbot/library.py`, `tests/test_library.py`

**Interfaces:**
- Produces:
  - `@dataclass LibraryTrack: path: Path, title: str, artist: str, album: str, duration: float`
  - `class Library: def __init__(self, music_dir: Path, index_path: Path)`
  - `Library.build() -> int` — walks the share, reads tags with mutagen, writes `index_path` atomically, returns count.
  - `Library.load() -> bool` — True when an index was read.
  - `Library.search(query: str, limit: int = 5) -> list[LibraryTrack]`
  - `Library.available: bool`

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_library.py
from pathlib import Path
from musicbot.library import Library

def test_build_and_search(tmp_path):
    lib = Library(Path("D:/AISHIT/music-bot/tests/fixtures/library"), tmp_path / "idx.json")
    n = lib.build()
    assert n >= 1
    hits = lib.search("beyonce halo")
    assert len(hits) >= 1 and hits[0].title.lower() == "halo"

def test_unreadable_dir_reports_unavailable(tmp_path):
    lib = Library(Path("Z:/definitely/not/here"), tmp_path / "idx.json")
    assert lib.build() == 0 and lib.available is False and lib.search("halo") == []

def test_load_roundtrip(tmp_path):
    src = Library(Path("D:/AISHIT/music-bot/tests/fixtures/library"), tmp_path / "idx.json")
    src.build()
    dst = Library(Path("D:/AISHIT/music-bot/tests/fixtures/library"), tmp_path / "idx.json")
    assert dst.load() is True and dst.search("halo")
```

- [ ] **Step 2: Run to verify it fails**

- [ ] **Step 3: Implement**

Use `os.walk` (bounded by a `max_files=20000` guard), skip `.trash*` and `$RECYCLE.BIN`, catch `mutagen` errors per file and count them. `search` scores with `matching.score`-equivalent logic over `LibraryTrack` (reuse `normalize` + simple ratio), returning the top `limit`. `available` is False when `build()`/`load()` found zero files.

- [ ] **Step 4: Run to verify it passes** → 3 passed

- [ ] **Step 5: Commit** — `feat: local library index with unavailable-share handling`

---

### Task 7: YouTube tier

**Files:**
- Create: `musicbot/youtube.py`, `tests/test_youtube.py`

**Interfaces:**
- Produces:
  - `class YouTubeSource: def __init__(self, work_dir: Path, timeout: int = 120)`
  - `YouTubeSource.probe() -> bool`
  - `YouTubeSource.fetch(query: str) -> Path` — raises `YouTubeUnavailable` on failure; returns the downloaded media path.
  - `YouTubeSource.validate(path: Path) -> bool` (ffprobe)

- [ ] **Step 1: Write the failing test (network-marked)**

```python
def test_fetch_returns_playable_file(tmp_path):
    src = YouTubeSource(tmp_path)
    assert src.probe() is True
    p = src.fetch("daft punk one more time")
    assert p.exists() and src.validate(p)
```

- [ ] **Step 2: Run to verify it fails**

- [ ] **Step 3: Implement**

`probe()` runs `yt-dlp --simulate --no-warnings "ytsearch1:<x>"` once at startup and caches the bool. `fetch()` runs `yt-dlp -x --audio-format opus -o "<work_dir>/%(id)s.%(ext)s" "ytsearch1:<query>"` with `subprocess.run(timeout=...)`, no shell, list args, then picks the newest file in `work_dir`. Any nonzero exit → `YouTubeUnavailable(stderr tail)`.

- [ ] **Step 4: Run to verify it passes**

- [ ] **Step 5: Commit** — `feat: youtube fallback tier via yt-dlp`

---

### Task 8: Resolver — tier ordering and failover

**Files:**
- Create: `musicbot/resolver.py`, `tests/test_resolver.py`

**Interfaces:**
- Consumes: `Cache` (4), `Library` (6), `QobuzClient` (3), `YouTubeSource` (7)
- Produces:
  - `@dataclass Resolution: path: Path, source: str, title: str, artist: str, duration: float` with `source in {"cache", "library", "qobuz", "youtube"}`
  - `class Resolver: def __init__(self, cache: Cache, library: Library, qobuz: QobuzClient, youtube: YouTubeSource, log: logging.Logger)`
  - `Resolver.resolve(query: str) -> Resolution` — raises `ResolutionFailed(reasons: list[str])` when every tier fails.

- [ ] **Step 1: Write the failing tests**

```python
def test_cache_hit_skips_all_tiers(fake_cache, fake_library, failing_qobuz, failing_yt):
    r = Resolver(fake_cache, fake_library, failing_qobuz, failing_yt, log)
    assert r.resolve("beyonce halo").source == "cache"

def test_qobuz_used_when_missing_locally(fake_cache, empty_library, fake_qobuz, failing_yt):
    assert Resolver(...).resolve("beyonce halo").source == "qobuz"

def test_falls_through_to_youtube_when_qobuz_raises(fake_cache, empty_library, broken_qobuz, fake_yt):
    res = Resolver(...).resolve("beyonce halo")
    assert res.source == "youtube" and res.path.exists()

def test_all_tiers_fail_raises_with_reasons(empty_cache, empty_library, broken_qobuz, failing_yt):
    with pytest.raises(ResolutionFailed) as ei: Resolver(...).resolve("nope")
    assert len(ei.value.reasons) == 2  # qobuz + youtube; library miss is not a failure
```

- [ ] **Step 2: Run to verify it fails**

- [ ] **Step 3: Implement**

Order: cache lookup → library search (copy/hardlink into cache via `Cache.store(..., "library")`) → Qobuz (search, `best_match`, `get_file_url` with 7 then 6, stream download to a temp file, `Cache.store`) → YouTube. Each tier wrapped in `try/except Exception as e:` appending `f"{tier}: {e}"` to `reasons`; the resolver never raises anything but `ResolutionFailed`.

- [ ] **Step 4: Run to verify it passes** → 4 passed

- [ ] **Step 5: Commit** — `feat: three-tier resolver with failover and reasons`

---

### Task 9: Token health and failover behaviour

**Files:**
- Modify: `musicbot/qobuz.py`, `musicbot/resolver.py`
- Create: `tests/test_token_health.py`

**Interfaces:**
- Produces: `QobuzClient.health() -> bool`, `QobuzClient.last_error: str | None`; `Resolver.on_token_expired: Callable[[], None] | None` invoked once per expiry, not per track.

- [ ] **Step 1: Write the failing test**

```python
def test_expired_token_fails_over_and_reports(monkeypatch, ...):
    q = QobuzClient(creds_with_bad_token)
    assert q.health() is False
    r = Resolver(cache, empty_library, q, fake_yt, log)
    res = r.resolve("beyonce halo")
    assert res.source == "youtube"            # tier 3 served it
    assert ("token" in q.last_error.lower()) or q.last_error is not None
    assert r._expiry_notified is True         # one notice, not one per track
```

- [ ] **Step 2: Run to verify it fails**

- [ ] **Step 3: Implement**

`health()` calls `track/get` for a fixed track id and returns `response.status_code == 200`. A 401 sets `last_error = "Qobuz token expired (HTTP 401)"` and flips a `disabled_until` timestamp 10 minutes out so the resolver stops trying (avoids a 401 on every track). The resolver records the first expiry and calls `on_token_expired` once.

- [ ] **Step 4: Run to verify it passes**

- [ ] **Step 5: Commit** — `feat: qobuz token health, single-notice failover`

---

### Task 10: Queue, state persistence, and voice playback

**Files:**
- Create: `musicbot/state.py`, `musicbot/player.py`, `tests/test_state.py`, `tests/test_queue.py`

**Interfaces:**
- Produces:
  - `@dataclass GuildState: guild_id: int, text_channel_id: int | None, voice_channel_id: int | None, queue: list[str], current: str | None, volume: int`
  - `class StateStore: def __init__(self, path: Path)`; `.load() -> dict[int, GuildState]`; `.save(states: dict[int, GuildState]) -> None`
  - `class GuildPlayer: __init__(bot, guild, state_store, resolver, log)`; `enqueue_query(query: str) -> int` (sync, queue-only, returns position — what tests and the command both call); `async enqueue(query: str) -> int` (queue + ensure voice + start playback); `async skip()`, `async stop()`, `def set_volume(level: int)`; `.state: GuildState`; `async drain()` (playback loop used in tests)

- [ ] **Step 1: Write the failing tests**

```python
def test_state_roundtrip_atomic(tmp_path):
    s = StateStore(tmp_path / "state.json")
    s.save({1: GuildState(1, 2, 3, ["a song"], "a song", 100)})
    assert s.load()[1].queue == ["a song"]
    assert not (tmp_path / "state.json.tmp").exists()

def test_two_plays_queue_in_order(tmp_path):
    p = GuildPlayer(...)                      # fake bot/resolver, no real voice
    assert p.enqueue_query("one") == 1
    assert p.enqueue_query("two") == 2
    assert p.state.queue == ["one", "two"]

def test_duplicate_query_not_downloaded_twice(tmp_path, counting_resolver):
    p.enqueue_query("halo"); p.enqueue_query("halo")
    assert counting_resolver.calls.count("halo") == 1
```

- [ ] **Step 2: Run to verify it fails**

- [ ] **Step 3: Implement**

`StateStore` writes `json.dump` to `path.with_suffix(".tmp")` then `os.replace`. `GuildPlayer` holds `asyncio.Lock` per guild for queue mutation and delegates voice to `discord.VoiceClient`; playback = `discord.PCMVolumeTransformer(discord.FFmpegPCMAudio(str(path), before_options="-nostdin"))` passed to `voice.play(source, after=self._after)`. Deduplicate by `cache.key_for` so the same song queued twice resolves once.

- [ ] **Step 4: Run to verify it passes** → 3 passed

- [ ] **Step 5: Commit** — `feat: durable per-guild queue and voice playback`

---

### Task 11: `after=` advancement and mid-track failure

**Files:**
- Modify: `musicbot/player.py`
- Create: `tests/test_after_callback.py`

**Interfaces:**
- Produces: `GuildPlayer._after(error: Exception | None) -> None`, `GuildPlayer.on_track_error: Callable[[Exception], Awaitable[None]]`

- [ ] **Step 1: Write the failing test**

```python
def test_error_advances_queue_and_notifies(player_with_two_tracks):
    p = player_with_two_tracks
    p._after(RuntimeError("ffmpeg died"))       # simulate codec failure
    asyncio.run(p.drain())
    assert p.state.current == "second"
    assert "skipped" in p.notices[-1].lower()
```

- [ ] **Step 2: Run to verify it fails**

- [ ] **Step 3: Implement**

`_after` schedules `_advance()` on the loop (`asyncio.run_coroutine_threadsafe`) — never does work in the callback thread. On error: log at ERROR with the exception, delete the offending file if `ffprobe` now rejects it, post one channel notice, then advance. On normal end: advance silently.

- [ ] **Step 4: Run to verify it passes**

- [ ] **Step 5: Commit** — `feat: resilient queue advancement via after callback`

---

### Task 12: Discord command surface

**Files:**
- Create: `musicbot/bot.py`, `musicbot/__main__.py`, `tests/test_commands.py`

**Interfaces:**
- Consumes: everything above.
- Produces: `create_bot(config: Config, deps) -> discord.Client`; slash commands exactly as specified in the design's command table.

- [ ] **Step 1: Write the failing tests** (no live gateway — call the command callbacks with a fake `Interaction`)

```python
@pytest.mark.asyncio
async def test_play_defers_before_resolving(fake_interaction, bot_with_fake_resolver):
    await play.callback(fake_interaction, query="halo")
    assert fake_interaction.response.defer.await_args.kwargs["thinking"] is True
    assert fake_interaction.response.defer.call_args < fake_interaction.followup.send.call_args

@pytest.mark.asyncio
async def test_play_with_url_returns_guidance(fake_interaction, bot_with_fake_resolver):
    await play.callback(fake_interaction, query="https://open.spotify.com/track/abc")
    assert "song name" in fake_interaction.followup.send.call_args.kwargs["content"].lower()

@pytest.mark.asyncio
async def test_play_not_in_voice_says_so(fake_interaction_no_voice, bot_with_fake_resolver):
    await play.callback(fake_interaction_no_voice, query="halo")
    assert "voice channel" in fake_interaction_no_voice.followup.send.call_args.kwargs["content"].lower()
```

- [ ] **Step 2: Run to verify it fails**

- [ ] **Step 3: Implement**

`/play` → defer → reject `is_url(query)` with guidance → `await asyncio.to_thread(resolver.resolve, query)` → enqueue → followup. `/qobuz`, `/refresh` gated on `interaction.user.guild_permissions.manage_guild`. Every command body wrapped so an exception becomes a followup with the reason, never a silent failure. `__main__.py` wires config → deps → `bot.run(token)`, and runs `library.build()` in a background thread so startup never blocks.

- [ ] **Step 4: Run to verify it passes**

- [ ] **Step 5: Commit** — `feat: discord command surface with defer-first contract`

---

### Task 13: Windows launchers, logging, autostart

**Files:**
- Create: `start-musicbot.bat`, `stop-musicbot.bat` (in `C:\Users\Derek\Desktop\Scripts\`), `musicbot/logging_setup.py`, `MusicBot.vbs` (Startup folder)

**Interfaces:**
- Produces: `setup_logging(log_dir: Path) -> logging.Logger` — rotating 5 MB × 5 at `logs/musicbot.log`.

- [ ] **Step 1: Verify logging exists before wiring the launcher**

Run the bot for 10 s with a bad token; then `type D:\AISHIT\music-bot\logs\musicbot.log` and confirm a line containing the auth failure. Expected: a real message on disk, not an empty file.

- [ ] **Step 2: Write the launchers**

`start-musicbot.bat` hard-codes `D:\AISHIT\music-bot\.venv\Scripts\python.exe`, guards on a port/PID check so a second instance cannot start, and fails loudly with the venv rebuild command when the interpreter is missing. `stop-musicbot.bat` kills by matched command line (`.venv\Scripts\python.exe .*musicbot`), never `taskkill /IM python.exe`.

- [ ] **Step 3: Verify start/stop**

Run start → `curl` the log for "logged in as", run stop → confirm the process is gone and the port/voice is released. Expected: exactly one live process each time.

- [ ] **Step 4: Commit** — `feat: launchers, rotating log, logon autostart`

---

### Task 14: End-to-end verification

**Files:**
- Create: `tests/test_acceptance.py`, `data/query_set.txt`

- [ ] **Step 1: Write the 30-query acceptance set** — typos (`beyonce halo`), `artist - title`, a remix, a live version, a non-English title, an emoji title, one song Qobuz lacks, one already cached, one that must fail.
- [ ] **Step 2: Run it against the real resolver, logging `query → tier → path`** to `data/acceptance_report.txt`.
- [ ] **Step 3: Verify from a second Discord account** in a real voice channel — sound must be audible. Record what was heard, not what the log says.
- [ ] **Step 4: Restart test** — queue three tracks, kill the process mid-track, restart, confirm the restore message appears and `/resume` continues.
- [ ] **Step 5: Offline test** — disconnect the NAS share and disable the network, play a cached track, confirm it plays (proves the replay map, not just the cache).
- [ ] **Step 6: Commit** — `test: acceptance set, restart and offline verification`
