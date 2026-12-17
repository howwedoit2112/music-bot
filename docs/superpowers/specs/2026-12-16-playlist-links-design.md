# Playlist & Track Links — Design

Date: 2026-12-16
Status: proposed (awaiting approval)

## Intent

`/play` currently refuses every URL ("I work from song names, not links"). Derek wants to paste a
link to a playlist — YouTube / YouTube Music, Spotify, or Qobuz — and have the bot queue its songs
at once, so a whole playlist request is one paste instead of fifty commands. Single-track links
from the same services should work naturally.

Success: paste a playlist URL → the bot replies with the playlist name and how many tracks it
queued, and the tracks play in order through the existing quality tiers (local clip → cache →
library → Qobuz → YouTube), without the usual pause between songs.

## Goals

- `/play <url>` accepts playlist and single-track URLs from YouTube, YouTube Music, Spotify, and Qobuz.
- Playlist expansion is quick (metadata only, no audio download) and bounded: default 50 tracks,
  optional `limit` up to 100.
- Each queued track still resolves by preference: local clip → cache → library → Qobuz → YouTube.
- Exact source handles are preserved so resolution is accurate:
  - Qobuz playlist tracks carry their Qobuz track id (exact FLAC download, no search guess).
  - YouTube playlist/video entries carry the canonical video URL as a YouTube-tier fallback.
  - All playlist entries carry title/artist/duration for matching and the duration gate.
- Next track is resolved while the current track plays (prefetch), so queued playlists don't
  stall 3–10 s between tracks.
- Legacy queue state (plain strings) migrates transparently; existing behaviour is unchanged for
  typed queries and local clips.

## Non-goals

- Downloading from Spotify (metadata only; Spotify audio is not available to the bot).
- Album links, Apple Music, Deezer, SoundCloud, Pandora.
- Shuffle / reorder commands, playlist saving, per-track skip-index.
- Raising the Spotify embed cap (would need Spotify Web API client credentials; revisit if needed).

## Constraints

- **Spotify** has no public track-list API without credentials. The public embed page
  (`https://open.spotify.com/embed/playlist/<id>`) contains `__NEXT_DATA__` → `props.pageProps.state.data.entity.trackList`
  with `title`, `subtitle` (artists, NBSP-separated), `duration` (ms), `uri` (`spotify:track:<id>`).
  No total count is exposed — embed caps the visible list (50 observed on a 50-track list).
- **YouTube** playlists: `yt-dlp --flat-playlist -J` returns entries in ~2 s for 180+ videos
  (`id`, `title`, `channel`, `duration`, `url`); single videos work with `--no-playlist -J`.
  Private/age-restricted/region-blocked playlists fail — surface the yt-dlp error.
- **Qobuz** `playlist/get?extra=tracks&limit=&offset=` works with the stored Studio token and
  returns `tracks.items[]` (`id`, `title`, `performer.name`, `duration`) with `limit`/`offset`/`total`
  pagination. URL forms: `play.qobuz.com/playlist/<id>`, `open.qobuz.com/playlist/<id>`,
  `www.qobuz.com/<locale>/playlists/<slug>/<id>`; tracks: `play/open.qobuz.com/track/<id>`.
- `/play` must keep deferring immediately; link expansion runs in `asyncio.to_thread`.
- The bot must keep running with the project venv (`PYTHONPATH` guard already added).

## Approaches considered

1. **Expand to plain search queries** — extract `"Artist - Title"` strings and enqueue them as if
   typed. Least code, but drops exact Qobuz ids and video URLs; every song is a fresh search, so
   covers/remixes can win. Rejected: accuracy matters more than code size.
2. **Rich queue entries + next-track prefetch** — chosen. Each track is a structured queue entry
   with metadata and source handles; resolver uses them (exact Qobuz id, YouTube URL fallback,
   duration gate). Prefetch removes the inter-track fetch gap.
3. **Pre-resolve entire playlist before replying** — rejected: 50 tracks would hold the interaction
   for minutes and hammer Qobuz/YouTube; failures would block the whole request.

## Design

### 1. Link recognition — `musicbot/links.py`

`classify_link(url: str) -> LinkSpec | None`; `LinkSpec(service, kind, source_id, url, playlist_id | None)`:
- YouTube: `youtube.com/playlist?list=ID`, `music.youtube.com/playlist?list=ID`,
  `youtube.com/watch?v=VID[&list=ID]`, `youtu.be/VID[?list=ID]`, `music.youtube.com/watch?...`.
  If `list=` present (`PL…`, `OLAK…`, `RDCLAK…`, `VL…`): playlist (the `v` is ignored as entry point).
  Otherwise single video.
- Spotify: `open.spotify.com/[intl-xx/]playlist/<id>`, `open.spotify.com/[intl-xx/]track/<id>`
  (strip `?si=…`); also `spotify:playlist:<id>` / `spotify:track:<id>` URI forms.
- Qobuz: `play.qobuz.com/playlist/<id>`, `open.qobuz.com/playlist/<id>`,
  `www.qobuz.com/<locale>/playlists/<slug>/<id>`, `play/open.qobuz.com/track/<id>`.
- Anything else returns `None` → existing guidance reply, updated to name supported links.

### 2. Queue model — `musicbot/state.py`

`QueueItem` is a `str` subclass: the string value is `query` (display + fallback search text,
`"Artist - Title"`), and the metadata lives in attributes / `to_dict()`:
```
query: str              # str(item); display + fallback search text
title: str = ""         # cleaned title for YouTube entries (noise suffix stripped)
artist: str = ""
duration: float = 0.0
qobuz_id: int | None = None
youtube_url: str | None = None
spotify_uri: str | None = None
origin: str | None = None   # playlist name, if from a playlist
```
`GuildState.queue` holds `QueueItem` objects at runtime; `StateStore.save()` persists each as the
`to_dict()` JSON dict and `StateStore.load()` accepts both dict rows and legacy plain-string rows
(converting strings to `QueueItem(query=s)`). `str(item)` yields `query`; equality with a plain
string works. Player holds `deque[QueueItem]`. Dedupe: normalized `query` (existing behaviour) plus identical `qobuz_id` /
`youtube_url`; duplicates within the expanded playlist and against the current queue are skipped
(count reported back). Plain typed `/play` creates `QueueItem(query=<typed text>)`.

### 3. Expansion — `musicbot/playlists.py`

`expand_link(spec, limit, qobuz, youtube, spotify=None) -> Playlist(name, items: list[QueueItem], total: int | None = None)` (blocking):
- **YouTube**: `YouTubeSource.list_entries(url, limit)` runs
  `sys.executable -m yt_dlp --flat-playlist -J --playlist-end <limit> --no-warnings <url>`
  (single video: `--no-playlist -J`). Entries → `QueueItem(query="<channel or uploader> - <title>",
  title, artist=channel, duration, youtube_url="https://www.youtube.com/watch?v=<id>",
  origin=playlist title, title=<cleaned title>)`. Common video noise is stripped from the title
  (e.g. "(Official Video)", "[Official Audio]", "Official Music Video", "Lyric Video",
  "(Video Oficial)", "(Performance Video)") and the cleaned title is stored on the item as well as
  used in the query, so exact local-clip and library matches see `Song`, not `Song (Official Video)`.
  Remaster/version markers are preserved because matching treats them as meaningful variants.
- **Qobuz**: add `QobuzClient.playlist(playlist_id, limit)` paginating `playlist/get` at 100/page
  until `limit` or `total`; single track via `get_track(id)`. Items carry `qobuz_id`, title,
  artist, duration, query, origin=playlist name.
- **Spotify**: `SpotifyMetadata.expand(spec)` GETs the embed URL with a browser UA, extracts
  `__NEXT_DATA__`, walks to `state.data.entity`: playlist → `trackList[]`; track → entity itself.
  Fields: title, subtitle → artists (replace `\xa0`), `duration` ms → s, `uri`. Items carry
  `spotify_uri`, metadata, query; no audio handle (resolved like a search with duration gate).
  `origin` = entity name (playlist) / "Spotify track".
- Errors (private playlist, network, parse) → `PlaylistError` with one human sentence.
- Cap: `limit` clamped 1..100, default 50; expansion requests only `limit` entries from each
  service (Qobuz page size / yt-dlp `--playlist-end` / Spotify takes the first `limit` of trackList).

### 4. Resolution with hints — `musicbot/resolver.py`

Keep `resolve(query: str) -> Resolution`; add `resolve_item(item: QueueItem) -> Resolution`.
Tier order unchanged:
1. Local clip: exact lookup on `item.title or item.query`.
2. Cache: `lookup(item.query)`, then `lookup(f"{artist} {title}")`.
3. Library: `search(item.query)` → `best_match(item.query, hits, ref_duration=item.duration or None, floor=0.30)`.
4. Qobuz: if `item.qobuz_id`: `get_track(qobuz_id)` (verify/download by id); else
   `search_tracks(item.query)` → `best_match(..., ref_duration=item.duration or None)`.
5. YouTube: if `item.youtube_url`: `youtube.fetch_url(url)` (direct URL download); else search.
   Validate + cache as today.
A tier that raises does not kill later tiers (existing behaviour). Cache aliases include
`item.query` and `f"{artist} {title}"`.

### 5. Player — `musicbot/player.py`

- `enqueue_items(items) -> tuple[int, int]` (queued count, skipped duplicates): appends under the
  guild lock, persists, ensures voice once, advances if idle. `enqueue(query)` delegates to it.
- `_advance()` accepts either pending prefetch or resolves `self.queue[0]` in a thread, as today.
- **Prefetch**: after `voice.play(...)` starts, spawn `self._prefetch_task = asyncio.create_task(...)`
  that resolves `queue[1]` via `asyncio.to_thread(resolver.resolve_item, item)` and stores
  `self._prefetched = (item, resolution)`. On `_advance()`, if `self._prefetched` matches the
  current head, consume it; otherwise await `_prefetch_task` if it is resolving that same item
  before starting another resolve. Clear prefetch on `stop()`; failures are logged and retried
  normally on advance.
- Fix `_ensure_voice(channel: discord.VoiceChannel | None)`: use the requester's channel
  (`interaction.user.voice.channel`) rather than scanning for any human-occupied channel; fall
  back to the scan only when no channel was passed (restored queue / tests).
- `skip()` while prefetching keeps prefetch for the new head if the item matches, else discards.

### 6. Command surface — `musicbot/bot.py`

```
/play query:<str> [limit:<int 1..100 = 50>]
```
- Defer first. If `is_url(query)`: `spec = classify_link(query)`; `None` → guidance reply.
  Expand via `await asyncio.to_thread(expand_link, spec, limit, resolver.qobuz, resolver.youtube)`;
  failures → `PlaylistError` sentence.
- Single item (non-playlist link or plain query): reply "Playing/Added **Title** — Artist".
- Playlist: enqueue all items; reply e.g.
  `Queued 50 tracks from **Daft Punk** — first 50 of 183 tracks (use limit: up to 100 for more).`
  Truncation wording uses the provider's total only when one is supplied (Qobuz total, YouTube
  `playlist_count`); when the total is unknown (Spotify embed) and `len(items) >= limit` it says
  `up to <limit> tracks`. A playlist whose length exactly equals the limit is never claimed
  truncated. `/queue` and `/nowplaying` display `item.query` / resolved title as today.
- Existing `URL_GUIDANCE` replaced with a short message naming YouTube / Spotify / Qobuz playlist
  and track links.

### 7. Tests (pytest, offline; no `network` marker)

- `test_links.py`: every URL shape → spec; unsupported URL → None.
- `test_playlists.py`: YouTube flat JSON fixture (monkeypatched subprocess) → items + noise strip;
  Spotify embed fixture (tiny trimmed `__NEXT_DATA__` HTML) → playlist and single track; Qobuz
  pagination with fake client/session; limit clamps; error mapping.
- `test_queue.py`: enqueue items, duplicate skipping (by query and by qobuz_id), legacy string
  state migration, persistence round-trip, dedupe inside a playlist.
- `test_resolver_hints.py`: duration gate uses item.duration; qobuz_id path bypasses search;
  youtube_url path calls direct fetch; local clip beats everything.
- `test_commands.py`: update URL test (unsupported URL guidance; playlist expansion queues items;
  single track link queues one); voice channel passed through.
- `test_prefetch.py`: next item resolved during current playback and reused on advance; prefetch
  error doesn't wedge queue.

### 8. Verification

1. Offline tests: `.venv/Scripts/python.exe -m pytest -q`.
2. Live expansion probe (no Discord needed): real YouTube playlist, real Qobuz playlist
   (e.g. id 5774278), real Spotify playlist embed → counts and first entries; compare limit
   behaviour.
3. Restart bot clean; confirm boot quartet (`qobuz OK`, `yt-dlp True`, logged in, synced 13
   commands if `/play` signature counts unchanged — command count stays 12).
4. Ask Derek to paste one real playlist in Discord; verify log shows expansion count, prefetch,
   and successful playback; confirm FLAC source chosen where library/Qobuz has the song.

## Designer's calls (flag if you disagree)

- Cap defaults to 50, hard max 100, reported in the reply when truncated.
- Spotify embed path chosen over Spotify Web API (no developer app/credentials needed); embed
  truncation accepted for now.
- Track links supported for all three services alongside playlists.
- Prefetch only the immediate next track (one ahead), not a sliding window.
- Next-track resolution stays lazy (at playback), not upfront.
- Legacy queue strings remain valid in persisted state; no data migration script needed.

## Open questions

None blocking. If a Spotify playlist longer than the embed exposes needs to work, we add Spotify
Web API client credentials later as a separate change.
