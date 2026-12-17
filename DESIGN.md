# Discord Music Bot — Design

**Date:** 2026-11-22
**Status:** awaiting approval
**Host:** PC1 (`D:\AISHIT\music-bot`, Windows) — interim; moves to a dedicated bot box later

## Intent

Derek says `/play never gonna give you up` in Discord and the bot joins his voice
channel and plays it. The hard part is not Discord plumbing — it is resolving an
arbitrary song name to the best available audio *reliably*, fast, without the bot
dying on a rate limit or a dead provider.

Secondary goal that turned out to be the real prize: every fetch lands in a cache as
a real, correctly-tagged FLAC, so the bot slowly builds a lossless library of its own.

## Goals

- `/play <free text>` resolves and plays audio in voice, first try, most of the time.
- Three tiers with automatic fallback: local NAS → Qobuz → YouTube.
- Replays never re-resolve: a normalised `query → file` map makes them instant and
  offline-proof.
- Survives bot restarts and provider outages without wedging.
- Queue with skip/stop/pause/resume/volume, durable across restarts.
- Never hangs an interaction; every failure produces a human-readable reason.

## Non-goals

- No web UI (the WatchParty project owns that space).
- No Spotify or Tidal tiers — both are dead ends in 2026 (Spotify refuses audio keys
  for newer accounts; Tidal moved to DASH manifests and broke every downloader).
- No multi-guild sharding, no public bot listing, no per-user libraries.
- No lyrics, no playlist import/export, no recommendations in v1.
- Automatic writes into `\\192.168.50.28\Media\Music` are limited to newly downloaded
  Qobuz/YouTube tracks (`nas_sync.py`). Existing NAS files are never overwritten or
  deleted; library-sourced cache copies and local clips are never uploaded.

## Constraints

- **One Discord application + token for this bot.** It cannot share PlexBot's token —
  two processes on one token get kicked.
- **Qobuz ToS.** Ripping Qobuz breaches their terms. Personal-use tool on a paid Studio
  subscription. Stated once, not relitigated.
- **Qobuz stream endpoints are undocumented and signed.** They will break eventually; the
  fix path is documented below and must stay reproducible.
- `yt-dlp` rots every few weeks by design.
- Discord re-encodes everything to Opus at the channel's bitrate cap (64 kbps unboosted,
  up to 384 with boosts). Source quality still matters: a clean FLAC→Opus transcode beats
  lossy→lossy.
- **Host portability:** the bot runs on PC1 (Windows) now and moves to a Linux bot box
  later. All host-specific values live in `config.json`; no Windows-only assumptions in
  the resolver or player layers.

## Approaches considered

| Approach | Trade-off | Verdict |
|---|---|---|
| **A. yt-dlp only** | Any song, zero cost. ~130 kbps Opus ceiling, video-sourced edits, breaks periodically, throttles on queues. | Rejected as primary — it's the safety net, not the floor. |
| **B. spotDL** | MIT, 26.9k stars. But it is Spotify metadata + **YouTube audio** — no quality gain over A, and a large dependency tree. | Rejected: same well, more moving parts. |
| **C. Zotify / librespot (real Spotify audio)** | Direct Spotify audio. Dead for accounts created after the 2025 DRM migration (`audio key 0 1`, no known workaround), and requires handing a stranger's binary your Spotify password. | Rejected on availability and security. |
| **D. Qobuz Studio + own client** | **Real 24-bit FLAC, verified working 2026-11-22.** Needs one browser token grab; the signing scheme must be reverse-engineered and owned by us. | **Chosen.** |
| **E. Community proxies (free)** | FLAC sometimes, no account. Proxies (squid, lucida, monochrome) largely dead or throttled; you download bytes from strangers. | Rejected: unreliable and unattributable. |

## Chosen design

### Source tiers (resolve in order, cache every hit)

1. **Local NAS** — `\\192.168.50.28\Media\Music` (3,480 FLACs, 505 artist folders).
   Indexed once into `data/library_index.json`, refreshed every 6 h and on `/refresh`.
   Matched on tags, not filenames. If the share is unreachable, tier 1 is skipped with
   a log line — it never blocks the bot.
2. **Qobuz** — `catalog/search` → pick best match → `track/getFileUrl` → download FLAC
   (format 7 = up to 24-bit) → tag → cache → play.
3. **YouTube via yt-dlp** — anything Qobuz lacks. Cached as the original `.webm`/`.opus`
   (no pointless transcode); played with `FFmpegOpusAudio` when already Opus, else
   `FFmpegPCMAudio`.

### Qobuz client

Verified working 2026-11-22.

- **Auth:** `x-user-auth-token` header (86 chars) + `x-app-id` (`798273057`).
  `x-session-id` is **not** required for any endpoint we use.
- **Runtime secrets source:** `qobuz.json` — it already holds `app_id`,
  `user_auth_token`, `signing_secret`, `user_agent`, `user_id`, `format_id`.
  **Load it; do not parse `bundle.js` at runtime.** Bundle parsing is the *recovery*
  path for when Qobuz rotates the secret (see Risks).
- **Signing:** for endpoint `object/method` with params `p`:
  `sig = md5( prefix + "".join(name + value for name in sorted(p)) + str(ts) + signing_secret )`
  - `prefix` = `object.replace("/", "") + method`, i.e. `catalogsearch`, `trackget`,
    `trackgetFileUrl`.
  - Values are used raw (no URL-encoding) in the hashed string, `request_ts` is
    **not** part of the sorted-params block, and `ts` is unix seconds.
  - Send `request_ts` and `request_sig` as query params alongside `p`.
  - The `berlin` timezone secret is the one that validated; the literal `appSecret`
    shipped in the bundle does **not** validate.
- **Download:** `track/getFileUrl` returns a plain, unencrypted FLAC URL on
  `streaming-qobuz-std.akamaized.net`.
- **Avoid:** the newer `file/url` endpoint returns 23 encrypted fMP4 segments
  (`profile=sec-1`, `qbz-1.<id>.<32-byte key>.<16-byte IV>`). Not needed.
- **Credentials:** `qobuz.json` on the host, ACL-locked to Derek, never in git, never
  echoed to a log or a chat message.

### Matching rules

- Parse `artist - title` when the user writes it that way; otherwise free-text search.
- Score candidates on: title similarity, artist token overlap, duration proximity,
  and a penalty for `live|remix|remaster|cover|karaoke|sped up|instrumental` unless
  the query itself contains that word.
- **Duration gate:** applied only when a reference duration exists (a tier-1 library
  entry, or the previous candidate for the same query). A candidate differing by
  >15 % is rejected. With no reference, the gate is skipped — never invent a duration.
- Cache hits bypass matching entirely.

### Cache and indexes

```
D:\AISHIT\music-bot\
  cache\<Artist>\<Album>\<track#> - <Title>.flac   (or .webm/.opus for tier 3)
  data\index.json          # normalised query -> cache file  (replay map)
  data\library_index.json  # tier-1 index: normalised key -> NAS path + tags
  data\state.json          # per-guild queue + binding + last position
  data\nas_sync.json       # cache files still waiting to be copied to the NAS
  data\history.json        # last 200 plays
```

- **Normalisation:** NFKD → strip diacritics → lowercase → non-alphanumerics to single
  spaces → collapse. `"Beyoncé - Halo"` and `"beyonce halo"` map to the same key.
  One key = `norm(artist)|norm(title)`; the free-text query that produced it is stored
  as an alias so both forms hit.
- **Eviction:** cap at 50 GB, LRU by mtime, never evict a file referenced by
  `index.json` younger than 30 days. Check free space before a fetch; below 2 GB the
  bot refuses with a message instead of half-writing a file.
- Tags written with `mutagen` from Qobuz metadata. A cached file must be a correct FLAC
  with correct tags — it is meant to be readable by Plex/Navidrome later, not a private
  blob format.
- **NAS upload:** after every Qobuz or YouTube download is cached, `nas_sync.NasLibrary`
  copies it to the same `Artist\Album\<file>` path under `music_dir`, written as `.part`
  then atomically replaced. If the destination already exists it is left untouched and
  treated as synced. Failures stay in `data\nas_sync.json` and are retried at boot and
  every 5 minutes; `"nas_upload": false` disables the mirror.

### Voice and queue

- `discord.py`, `FFmpegPCMAudio`/`FFmpegOpusAudio`, and `PCMVolumeTransformer` for
  `/volume` (bare `FFmpegPCMAudio` has no gain control).
- Queue per guild, one `asyncio.Lock` per guild guarding mutations. **Two `/play`s in the
  same guild:** the second appends and reports its queue position; it never races the
  first for the voice connection. One global `Semaphore(1)` guards *resolution* (network
  fetch), so parallel guilds serialise downloads but not playback.
- **Prefetch:** while track N plays, resolve/download N+1 into the cache. A queue that
  resolves on track-end leaves a silent gap the length of the fetch.
- **Durability:** `state.json` written on every queue mutation (atomic tmp+replace). On
  restart the bot restores the queue *in memory*, but cannot be in voice while offline —
  so it posts in the bound text channel "Queue restored (N tracks). `/resume` to continue"
  and waits. This is the honest version of "the queue recovers".
- **Track end:** playback uses the `after=` callback, not a sleep — an ffmpeg crash or a
  truncated file advances to the next track with a chat notice rather than hanging.
- Auto-disconnect ~2 min after the channel empties; `/stop` clears the queue and the state.
- All resolution in `asyncio.to_thread` after `interaction.response.defer()`. The 3-second
  ack deadline is the #1 cause of "the application did not respond".

### Commands (v1)

| Command | Options | Behaviour |
|---|---|---|
| `/play` | `query: str` | Defer, resolve, enqueue, join voice if needed. Ephemeral ack, public "now playing". |
| `/skip` | — | Advance; errors if nothing playing. |
| `/pause` / `/resume` | — | Toggle voice pause. |
| `/volume` | `level: int 0-200` | `PCMVolumeTransformer.volume = level/100`. |
| `/queue` | `page: int = 1` | Ephemeral list. |
| `/nowplaying` | — | Title, artist, source tier, elapsed/duration, cache path. |
| `/stop` | — | Clear queue, leave voice, clear persisted state. |
| `/refresh` | — | Rebuild `library_index.json` (admin only). |
| `/qobuz` | — | Admin: token probe result, tier, format, cache size. |

Voice failures get distinct messages: *you're not in a voice channel*, *I can't join that
channel (permissions)*, *channel is full*, *connection timed out, retrying once*.

### Hosting (PC1, interim)

- Project dir `D:\AISHIT\music-bot`, dedicated venv `.venv` (never ambient `python` —
  PATH order on this box is unreliable and a half-installed Python 3.14 shadows things).
- Launchers `start-musicbot.bat` / `stop-musicbot.bat` in
  `C:\Users\Derek\Desktop\Scripts\` matching the existing convention; PID-matched kill,
  never `taskkill /IM python.exe` (other Python services run on this box).
- Autostart via a Startup-folder `.vbs` wrapper (same pattern as WatchParty), so it comes
  up at logon without a console window.
- Structured log at `D:\AISHIT\music-bot\logs\musicbot.log`, rotating 5 MB × 5.
  **Never diagnose from print output.**
- Migration later = copy the dir, rebuild the venv, swap the launcher for a systemd unit.
  Config is host-agnostic by design.

## Build order (highest risk first)

1. **Qobuz client + fixture.** Signed `catalog/search` → `getFileUrl` → download → ffprobe.
   Save one known-good (params, ts, sig) triple as a test fixture so the signing scheme is
   regression-tested without hitting the API.
2. **Resolve → prefetch → play in voice**, one concurrent resolver, verified with real
   audio from a second Discord account.
3. **Library index**: measure a cold 3,480-file tag scan, then pin normalisation and the
   `index.json` replay map against it.

## Risks and their mitigations

| Risk | Mitigation |
|---|---|
| Qobuz rotates the signing secret | Recovery: fetch `play.qobuz.com/resources/<ver>/bundle.js`, re-derive per-timezone secrets (`initialSeed(...)` + `info`/`extras`, drop last 44 chars, base64-decode), verify the new secret against the saved sig fixture. Only the secret changes; the construction is pinned by the fixture. |
| Qobuz token expires | Startup probe calls `track/get`. On 401: log a clear line, `/qobuz` reports "token expired", tiers 1 and 3 keep working. Re-grab = open play.qobuz.com logged in, DevTools → Network → right-click any `api.json` request → Copy as cURL, extract `x-user-auth-token`, update `qobuz.json`. |
| `yt-dlp` rots | Probed at startup; tier 3 fails *over* with a message instead of hanging. |
| Wrong song matched | Duration gate where a reference exists + variant penalties. |
| Windows path translation | All paths native absolute; ffprobe-validate every cached file before it is ever played; MSYS paths never passed to native binaries. |
| Disk fills | 50 GB LRU cap, pre-fetch free-space check, refuse rather than half-write. |

## Verification

- A 30-query test set (typos, `artist - title`, remixes, live versions, non-English
  titles, one song Qobuz lacks) run before shipping; log which tier served each.
- Real audio confirmed from a second Discord account in the voice channel — not from logs.
- Kill the bot mid-track, restart: queue is restored, bot reports it, `/resume` continues.
- Play a cached track with the network disabled: it plays (proves the replay map).
