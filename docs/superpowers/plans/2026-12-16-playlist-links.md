# Playlist & Track Links Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `/play <url>` accepts YouTube / YouTube Music, Spotify and Qobuz playlist and track links and queues all their tracks with source hints and next-track prefetch.

**Architecture:** `links.py` classifies URLs; `playlists.py` expands them via yt-dlp (YouTube), Qobuz API, and Spotify's public embed JSON; queue entries become `QueueItem` (a `str` subclass carrying metadata); `Resolver.resolve_item` uses hints (exact Qobuz id, direct YouTube URL, duration gate) with the existing tier order; `GuildPlayer` prefetches the next track.

**Tech Stack:** Python 3.12, discord.py 2.7.1, requests, yt-dlp in the project venv, pytest/pytest-asyncio.

**Spec:** `docs/superpowers/specs/2026-12-16-playlist-links-design.md`

## Global Constraints

- Keep tier order: local clip → cache → library → Qobuz → YouTube.
- Default playlist cap 50, hard max 100 via `/play` `limit` argument.
- Expansion is metadata-only, run via `asyncio.to_thread` from the command handler (defer first).
- Legacy string queue state must load without migration.
- All yt-dlp calls use `[sys.executable, "-m", "yt_dlp", ...]` (project venv).
- Do not ask Derek for execution-method menus; execute inline.
- Do not print credentials or tokens.

## Review Focus

- Playlist URLs with extra query params (`?si=`, `&feature=share`, `intl-de`) still classify and expand.
- Spotify embed `trackList` missing / page not HTML -> human-readable `PlaylistError`, not a crash.
- Prefetch of the next track that fails must not wedge playback; the failing track is skipped with a notice.
- Duplicate playlist entries (same track twice) and re-pasting a playlist already queued are skipped, with counts.
- YouTube playlist entries with music-video noise ("Official Video") still match the right Qobuz/library song, and duration gate rejects wrong versions.
- Mixed link: `watch?v=X&list=Y` treated as playlist Y; pure `watch?v=X` is a single track.

---

### Task 1: Link recognition (`musicbot/links.py`)

**Files:**
- Create: `musicbot/links.py`
- Test: `tests/test_links.py`

**Interfaces:**
- Produces: `LinkSpec(service: str, kind: str, source_id: str, url: str, playlist_id: str | None = None)` frozen dataclass; `classify_link(url: str) -> LinkSpec | None`. `service` in {"youtube","spotify","qobuz"}; `kind` in {"playlist","track"}. `source_id` = playlist id for playlists, track/video id for tracks.

- [ ] **Step 1: Write failing tests** in `tests/test_links.py`: table of URLs → expected `(service, kind, id)`:
  - `https://www.youtube.com/playlist?list=PLFgquLnL59alCl_2TQvOiD5Vgm1hCaGSI` → youtube/playlist/PLFgqu...
  - `https://music.youtube.com/playlist?list=OLAK5uy_abc123&si=x` → youtube/playlist/OLAK5uy_abc123
  - `https://www.youtube.com/watch?v=fOT0BUpITw8&list=PLFgquLnL59alCl_2TQvOiD5Vgm1hCaGSI&index=3` → youtube/playlist/PLFgqu...
  - `https://www.youtube.com/watch?v=fOT0BUpITw8` → youtube/track/fOT0BUpITw8
  - `https://youtu.be/fOT0BUpITw8` → youtube/track/fOT0BUpITw8
  - `https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M?si=abc` → spotify/playlist/37i9dQZF1DXcBWIGoYBM5M
  - `https://open.spotify.com/intl-de/track/0KZi2EIPlUGzm75Mcp9MGo` → spotify/track/0KZi2EIPlUGzm75Mcp9MGo
  - `spotify:playlist:37i9dQZF1DXcBWIGoYBM5M` → spotify/playlist/37i9dQZF1DXcBWIGoYBM5M
  - `spotify:track:0KZi2EIPlUGzm75Mcp9MGo` → spotify/track/0KZi2EIPlUGzm75Mcp9MGo
  - `https://play.qobuz.com/playlist/5774278` → qobuz/playlist/5774278
  - `https://open.qobuz.com/playlist/5526649` → qobuz/playlist/5526649
  - `https://www.qobuz.com/us-en/playlists/daft-punk/5774278` → qobuz/playlist/5774278
  - `https://play.qobuz.com/track/1065482` → qobuz/track/1065482
  - `https://open.qobuz.com/track/1065482` → qobuz/track/1065482
  - `https://example.com/playlist/123` and `not a url` → None
- [ ] **Step 2: Run tests, verify they fail** (`pytest tests/test_links.py -q`).
- [ ] **Step 3: Implement `links.py`** using `urllib.parse.urlparse` / `parse_qs` and regexes for the qobuz/spotify path shapes. Normalize `m.`/`www.`/`music.` hosts (lowercase, strip trailing dot).
- [ ] **Step 4: Run tests + full suite.**
- [ ] **Step 5: Commit** `feat(musicbot): recognize YouTube, Spotify and Qobuz playlist/track links`.

### Task 2: Queue entry model + state migration (`musicbot/state.py`, `player.py`)

**Files:**
- Modify: `musicbot/state.py`
- Test: `tests/test_state.py`, `tests/test_queue.py`

**Interfaces:**
- Produces: `QueueItem(str)` with `__new__(cls, query, *, title="", artist="", duration=0.0, qobuz_id=None, youtube_url=None, spotify_uri=None, origin=None)`; properties `.query` (= str value), `.title`, `.artist`, `.duration`, `.qobuz_id`, `.youtube_url`, `.spotify_uri`, `.origin`; `QueueItem.from_dict(row) -> QueueItem`; `.to_dict() -> dict` (adds `"_type": "queue_item"`); `StateStore.load()` turns str queue rows into `QueueItem(row)` and dict rows via `QueueItem.from_dict`; `GuildState.queue` is `list[dict]` on save, and the persisted row for each item is `item.to_dict()`.
- `GuildPlayer.queue` holds `QueueItem` objects; `enqueue_query(query)` wraps `QueueItem(query)`; dedupe is case-insensitive query equality (existing) plus non-None `qobuz_id` / `youtube_url` matches.

- [ ] **Step 1: Write failing tests**: QueueItem equality with `str`; `to_dict`/`from_dict` round-trip preserves all fields; `StateStore.load` reads old `["a song"]` as item equal to `"a song"`; new save stores dicts and reloads with metadata intact.
- [ ] **Step 2: Run, verify fail.**
- [ ] **Step 3: Implement** in `state.py`; `_persist` in `player.py` writes `[q.to_dict() if isinstance(q, QueueItem) else q for q in self.queue]` (state.py can also normalize in `save`). Update `enqueue_query` to wrap strings in QueueItem and dedupe on `str(queued).lower()` plus id handles.
- [ ] **Step 4: Run full suite** (existing queue/state/after-callback tests must stay green because `QueueItem` compares equal to strings).
- [ ] **Step 5: Commit** `feat(state): QueueItem queue entries with legacy string migration`.

### Task 3: Service expansion (`youtube.py`, `qobuz.py`, `spotify.py`, `playlists.py`)

**Files:**
- Modify: `musicbot/youtube.py`, `musicbot/qobuz.py`
- Create: `musicbot/spotify.py`, `musicbot/playlists.py`
- Test: `tests/test_playlists.py`

**Interfaces:**
- `YouTubeSource.list_entries(url: str, limit: int) -> tuple[str, list[QueueItem], int | None]` (playlist title, items with query/title/artist/duration/youtube_url/origin, total track count when the provider supplies `playlist_count`; single video returns title, one item, total 1). Runs `sys.executable -m yt_dlp --flat-playlist -J --playlist-end <limit> --no-warnings <url>`; uses `json.loads(stdout)`. Raise `YouTubeUnavailable` on failure.
- `YouTubeSource.fetch_url(url: str) -> Path` — like `fetch()` but with the URL directly (no `ytsearch1:`), `--no-playlist`.
- `QobuzClient.playlist(playlist_id: str, limit: int) -> tuple[str, list[Track], int | None]` — paginate `playlist/get` (extra="tracks", limit=100, offset) until limit/total; returns (name, tracks, total).
- `QobuzClient.track(track_id: int) -> Track` = existing `get_track`.
- `SpotifyMetadata(session=None).expand(kind: str, source_id: str, limit: int) -> tuple[str, list[QueueItem]]` — fetch `https://open.spotify.com/embed/{kind}/{source_id}` with browser UA; parse `<script id="__NEXT_DATA__">` JSON and return playlist/track metadata as `QueueItem` objects (title, subtitle→artists, duration ms→s, uri). Raise `ValueError` on HTTP/parse failure; `expand_link` wraps it as `PlaylistError`.
- `Playlist(name: str, items: list[QueueItem], total: int | None = None)` dataclass; `PlaylistError(RuntimeError)`; `expand_link(spec: LinkSpec, limit: int, qobuz, youtube, spotify=None) -> Playlist` (blocking; clamps limit 1..100; default applied by caller). YouTube noise strip regex on title: remove `(Official Video|Music Video|Lyric Video|Audio|Visualizer|HD|HQ)` variants and `[Official ...]`, `(feat. ...)` kept.

- [ ] **Step 1: Write failing tests** using fixture JSON (inline strings) + monkeypatched `subprocess.run` and fake HTTP session: YouTube playlist JSON (2 entries incl. "Song (Official Video)") → 2 QueueItems with `youtube_url`, cleaned query; single video JSON; yt-dlp failure → `YouTubeUnavailable`; Qobuz playlist pagination across offset (fake `_get` returns pages) respecting limit; Qobuz playlist failure → `PlaylistError`; Spotify embed HTML fixture (trimmed `__NEXT_DATA__` with 2 tracks, NBSP artist) → items with `spotify_uri`, seconds duration; Spotify bad HTML → `PlaylistError`; limit clamping.
- [ ] **Step 2: Run, verify fail.**
- [ ] **Step 3: Implement** modules.
- [ ] **Step 4: Run tests + full suite.**
- [ ] **Step 5: Commit** `feat(musicbot): expand YouTube, Spotify and Qobuz playlists to queue items`.

### Task 4: Resolver hints (`musicbot/resolver.py`)

**Files:**
- Modify: `musicbot/resolver.py`
- Test: `tests/test_resolver_hints.py`

**Interfaces:**
- `Resolver.resolve_item(item: QueueItem) -> Resolution`; `resolve(query: str)` keeps working (wraps into QueueItem).
- Order: local clip lookup on `item.title or item.query` (or item.query) → cache lookup query then "artist title" → library search + `best_match(query, hits, ref_duration=item.duration or None, floor=0.30)` → Qobuz exact `get_track(item.qobuz_id)` download if id present else search with duration gate → YouTube direct `fetch_url(item.youtube_url)` if present else existing `fetch(query)`.

- [ ] **Step 1: Write failing tests** with fakes: (a) item with qobuz_id calls get_track/download and never search_tracks; (b) item with duration rejects a library candidate differing >15%; (c) item with youtube_url calls `youtube.fetch_url`, not `fetch`; (d) local clip still wins; (e) plain `resolve("query")` path unchanged.
- [ ] **Step 2: Run, verify fail.**
- [ ] **Step 3: Implement** `resolve_item` refactoring tier helpers to take `(item)` while keeping `resolve(query)` wrapper.
- [ ] **Step 4: Run tests + full suite.**
- [ ] **Step 5: Commit** `feat(resolver): resolve queue items with source hints and duration gate`.

### Task 5: Player playlist enqueue, prefetch, requester channel

**Files:**
- Modify: `musicbot/player.py`
- Test: `tests/test_queue.py`, `tests/test_prefetch.py`, `tests/test_after_callback.py`, `tests/test_commands.py` (channel usage)

**Interfaces:**
- `async GuildPlayer.enqueue_items(items: Sequence[QueueItem], channel=None) -> tuple[int, int]` → (queued, skipped_duplicates); appends under lock, persists, ensures voice once via `_ensure_voice(channel)`, advances if idle or schedules prefetch if already playing.
- `async GuildPlayer.enqueue(query: str | QueueItem, channel=None) -> int` (keeps the int return; `/play` passes the requester's channel).
- `GuildPlayer.prefetch`: `self._prefetched: tuple[QueueItem, Resolution] | None`, `self._prefetch_task: asyncio.Task | None`; after `voice.play` starts, `_schedule_prefetch()` resolves `self.queue[1]` via `asyncio.to_thread(self.resolver.resolve_item, item)`; `_advance()` consumes matching prefetched resolution or awaits in-flight prefetch for the head; clears on `stop()`.
- `_ensure_voice(channel: discord.VoiceChannel | None = None)` uses the passed channel; when None falls back to existing scan. `/play` passes `interaction.user.voice.channel`.

- [ ] **Step 1: Write failing tests**: enqueue_items adds 3, skips duplicate qobuz_id; prefetch resolves queue[1] while queue[0] plays and `_advance` reuses it (count resolver calls == 2 for 2 tracks after prefetch); prefetch failure does not break advance; `_ensure_voice(channel)` connects to given channel (fake).
- [ ] **Step 2: Run, verify fail.**
- [ ] **Step 3: Implement** in `player.py`; keep `_after` scheduling intact.
- [ ] **Step 4: Run full suite.**
- [ ] **Step 5: Commit** `feat(player): playlist enqueue, next-track prefetch, requester voice channel`.

### Task 6: `/play` command link handling (`musicbot/bot.py`)

**Files:**
- Modify: `musicbot/bot.py`
- Test: `tests/test_commands.py`

**Interfaces:**
- `/play` gains `limit: app_commands.Range[int, 1, 100] = 50` (`@app_commands.describe` both args).
- `is_url` + `classify_link`: None → updated `URL_GUIDANCE` ("I can take song names or YouTube, Spotify and Qobuz playlist/track links…").
- Expansion: `Playlist = await asyncio.to_thread(expand_link, spec, limit, resolver.qobuz, resolver.youtube)`; `PlaylistError` → followup message; items passed to `player.enqueue_items(playlist.items)`; replies:
  - playlist: `Queued {queued} tracks from **{playlist.name}**` + `" (skipped N duplicate(s))"` if skipped + note when len(items) == limit: `f" — first {limit} tracks (use limit: up to 100 for more)"`.
  - track link: uses resolved/queued item title: `Playing **{title}** — {artist}` if position 1 else `Added **{title}** — {artist} at position N`.
- `NO_VOICE` check remains after URL classification/expansion? Expand only after voice check to avoid wasted work. Existing test `test_url_query_returns_guidance` updated to unsupported URL; new tests for playlist expansion and single track link; monkeypatch `expand_link` in bot module.

- [ ] **Step 1: Write failing tests** with fake resolver/player registry: unsupported URL guidance; playlist link expands and queues; duplicate/cap message; track link single queue reply; `limit` passes through and is clamped by Range type annotation (assert command option exists).
- [ ] **Step 2: Run, verify fail.**
- [ ] **Step 3: Implement** in `bot.py` (update `URL_GUIDANCE`, import `classify_link`, `expand_link`, `PlaylistError`).
- [ ] **Step 4: Run tests + full suite.**
- [ ] **Step 5: Commit** `feat(bot): /play accepts YouTube, Spotify and Qobuz playlist/track links`.

### Task 7: Live verification and deployment

- [ ] Offline suite green: `.venv/Scripts/python.exe -m pytest -q`.
- [ ] Live expansion probe script (scratch) against real YouTube playlist URL (183 items, limit 5), Qobuz playlist id 5774278 (limit 10), Spotify Today's Top Hits embed (limit 10) — counts, first item fields, duration.
- [ ] Restart bot clean (stop script / Start-Process with clean PYTHONPATH), confirm boot quartet + 12 commands synced, no davey warning.
- [ ] Ask Derek to paste a playlist link in Discord; check log expansion/prefetch/play notices.
- [ ] Commit remaining untracked files (local clips, reaction roles, design/plan docs) and push? (no remote configured; local commit only unless user asks).
