<div align="center">

<img src="assets/live-recorder-studio-logo.png" alt="Live Recorder Studio" width="140">

# TikTok Live Recorder — Studio

**A local, privacy-first desktop app for previewing and recording TikTok live streams — with a fast, modern web UI that behaves like a native program.**

`v7.7.1` · Windows 10/11 · Python 3.11+ · MIT License

[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/Platform-Windows-0078D4?logo=windows&logoColor=white)](https://www.microsoft.com/)
[![License](https://img.shields.io/badge/License-MIT-4cb782)](LICENSE)
[![Tests](https://img.shields.io/badge/tests-288%20passing-4cb782)](tests/)
[![Local only](https://img.shields.io/badge/network-localhost%20only-5e6ad2)](#security-and-privacy)

</div>

---

## Table of contents

- [What it is](#what-it-is)
- [Why it exists](#why-it-exists)
- [Feature map](#feature-map)
- [Quick start](#quick-start)
- [Requirements](#requirements)
- [First-run walkthrough](#first-run-walkthrough)
- [Adding creators](#adding-creators)
- [The UI, page by page](#the-ui-page-by-page)
  - [Trimming a recording](#trimming-a-recording)
- [Keyboard shortcuts](#keyboard-shortcuts)
- [How recording works](#how-recording-works)
  - [The FLV timeline problem](#the-flv-timeline-problem)
  - [Timestamp normalization](#timestamp-normalization)
  - [CDN reconnects](#cdn-reconnects)
  - [Conversion to MP4](#conversion-to-mp4)
  - [FFmpeg discovery](#ffmpeg-discovery)
  - [Live preview pipeline](#live-preview-pipeline)
- [Rate-limit saver](#rate-limit-saver)
- [Hardware encoder detection](#hardware-encoder-detection)
- [Settings reference](#settings-reference)
- [Data files and privacy](#data-files-and-privacy)
- [Cookie profiles](#cookie-profiles)
- [Notifications and webhooks](#notifications-and-webhooks)
- [Archive and maintenance tools](#archive-and-maintenance-tools)
- [Local HTTP API](#local-http-api)
- [Project structure](#project-structure)
- [Troubleshooting](#troubleshooting)
- [Tests](#tests)
- [Development](#development)
- [Building a Windows app](#building-a-windows-app)
- [Version history](#version-history)
- [Credits and license](#credits-and-license)

---

## What it is

**TikTok Live Recorder — Studio** is a lightweight desktop application that:

1. **Watches** a list of TikTok creators for when they go live.
2. **Previews** any live stream instantly in a low-latency, portrait-first player.
3. **Records** one or many streams at once, directly from TikTok's CDN.
4. **Produces clean MP4 files** with a continuous timeline, ready to play, seek, archive, or upload.

The app is a small Python server (`http.server`, standard library only) that serves a polished web UI and opens it in a **native WebView2 window** (via pywebview) — no browser toolbar, tabs, or Edge/Chrome app window. It does **not** use Electron, Node, or a cloud service. Everything runs on your machine, and the server only binds to `127.0.0.1`.

> **In one sentence:** it turns "I want to watch and save this livestream" into a single click, without freezing videos or hammering TikTok's APIs.

---

## Why it exists

TikTok's live CDN is not a normal file server. It has two quirks that break naive recorders:

| Quirk | Naive recorder result | This app's answer |
|---|---|---|
| A reconnect can resume with a tag timestamp **tens of minutes ahead** of the bytes already written | A 2-minute stream becomes a 77-minute file that freezes until the clock catches up | `FlvTimestampNormalizer` splices every jump onto one continuous timeline |
| A dropped connection causes `IncompleteRead`; the reopened connection starts with a **new FLV header** and a reset clock | The new header is parsed as a ~5 MB tag, all later bytes are buffered forever, and the recording silently dies | Mid-stream headers are detected, removed, and the new clock is force-spliced |
| Live room info is expensive and rate-limited | Every account checked = one request; a 20-account watchlist gets throttled or blocked | One batched `check_alive` gate, bounded pools, jitter, backoff |

The result is recordings whose **duration matches the footage**, with no frozen frames, plus a watchlist that can be polled all day without tripping rate limits.

---

## Feature map

<details>
<summary><b>Live viewing</b></summary>

- Real low-latency FLV preview through a same-origin local proxy (browsers cannot play TikTok FLV directly because of CORS and codec constraints).
- HLS fallback with playlist and segment rewriting through the same proxy.
- Quality picker (all advertised renditions, FLV and HLS).
- Portrait-first stage: vertical streams are shown in full, never cropped.
- Muted by default; click the speaker button for live audio.
- Fullscreen, multiview (up to 9 streams), per-tile record/stop buttons.
- The preview applies the same timestamp normalization as the recorder, so a reconnect cannot freeze the live picture either.

</details>

<details>
<summary><b>Recording</b></summary>

- Manual and automatic recording modes, with per-account auto-record toggles.
- Concurrent-recording cap (default 9), drag-and-drop account ordering, live sessions rail.
- Multiple CDN URL candidates with automatic failover on stalls and empty responses.
- Disk-space guard, configurable maximum duration, honest failure handling (a failed conversion keeps the raw capture under a `.flv` name instead of pretending it is an MP4).
- Video and audio are kept in sync by splicing timestamps rather than rewriting every frame.
- FLV → MP4 conversion with `+genpts`, `avoid_negative_ts=make_zero`, and `+faststart`.
- Activity log reports every timestamp jump and CDN reconnect it repaired, in real time.

</details>

<details>
<summary><b>Monitoring and rate-limit awareness</b></summary>

- Periodic checks (90 s default), with a 65 s minimum interval and jitter.
- Bounded check pool (3 concurrent by default) for both manual and scheduled "Check all" runs.
- Batched `check_alive` gate: one request can skip an entire offline watchlist.
- Progressive offline backoff up to 15 minutes, configurable.
- Recording accounts are never polled mid-stream — the stream itself is the liveness signal.
- Optional `tikrec` signer, toggleable, so checks still work when it is unavailable.
- Stats page with live request counters so the savings are verifiable.

</details>

<details>
<summary><b>Library, archive, and playback</b></summary>

- Recordings browser with in-app playback, thumbnails, search, sort, and CSV inventory export.
- Filmstrip scrubber with buffered-range display, hover frame previews, and one-frame stepping at the recording's real frame rate (from `ffprobe`).
- Range-enabled file serving: seeking works instantly, without downloading the whole file.
- Bulk select, reveal, delete, `Optimize` (`+faststart` remux), `Optimize all`, and `Repair`.
- In-app trim editor with drag handles or mark in/out, precise and fast modes, and non-destructive output clips.
- JSON metadata sidecar and JPG thumbnail for every finished recording.
- Retention cleanup for old files.

</details>

<details>
<summary><b>Integrations and safety</b></summary>

- Cookie-profile management in-app, with secret values never shown in summaries.
- Global proxy support, Discord-compatible webhooks, granular go-live/start/finish/error alerts, optional desktop sound.
- Optional Telegram upload.
- Theme switcher (dark/light), state backup, safe recording-path validation.

</details>

---

## Quick start

### Windows (recommended)

1. Install [Python 3.11+](https://www.python.org/downloads/) and tick **"Add python.exe to PATH"**.
2. Install [FFmpeg](https://ffmpeg.org/download.html) (needed for FLV → MP4 conversion). Adding its `bin` folder to `PATH` is optional: the app also auto-discovers bundled and standard install locations (see [FFmpeg discovery](#ffmpeg-discovery)).
3. Double-click **`run.bat`**.

On the first run, `run.bat` creates a local `.venv` and installs dependencies. Subsequent runs start immediately. It deliberately ignores the Microsoft Store Python stub and checks the actual version.

If FFmpeg is not found, the app still starts and preview works, but it warns that recordings will stay as raw `.flv` until FFmpeg is available.

### Manual / development setup

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe gui.py
```

### Installed entry point

The package also exposes a console script that launches the **same desktop app** (there is no CLI recorder):

```powershell
.venv\Scripts\python.exe -m pip install -e .
tiktok-live-recorder
```

`run.bat --setup` performs only environment setup and exits (useful for CI or pre-installing).

---

## Requirements

| Requirement | Notes |
|---|---|
| Windows 10/11 | The native window is a WebView2 window (no browser window) |
| Python 3.11+ | Enforced by `run.bat`; the package metadata requires `>=3.11` |
| FFmpeg | Used for conversion, thumbnails, metadata probing, `+faststart`, and repair; auto-discovered from `PATH`, bundled/standard locations, or `ffmpeg_path` in Settings |
| WebView2 Runtime | Provides the native app window; preinstalled on most Windows 10/11 installs (and shipped with Edge). An Edge/Chrome fallback can be opted into with `TLR_ALLOW_BROWSER_FALLBACK=1` |
| Optional: `tikrec` | Third-party signer for restricted streams; can be disabled in Settings |

Python dependencies (from `requirements.txt` / `pyproject.toml`; `requirements.txt` mirrors the package metadata):

```
ffmpeg-python>=0.2.0,<0.3
telethon>=1.42.0,<2
distro>=1.9.0,<2
curl_cffi>=0.12.0,<0.18
requests>=2.32.0,<3
pywebview>=6,<7
```

`pywebview` provides the native WebView2 window; `requests` and `curl_cffi` are core HTTP/transport dependencies; `telethon` is loaded lazily for the optional Telegram upload. `ffmpeg-python` is retained for the legacy recorder core's conversion helper (the web UI builds ffmpeg arguments directly), and `distro` is used by Termux detection in the shared HTTP client; both are intentionally kept for compatibility for now.

---

## First-run walkthrough

1. **Start the app.** The Studio opens with an empty hero stage and a "Live now" strip.
2. **Add an account** by pasting `@username` or a TikTok URL into the top bar and pressing Enter (or clicking **Add account**).
3. **Click the account tile** (or **Check live**) to resolve the room. If they are live, the hero preview starts automatically.
4. **Click Record.** The activity log shows the stream being tried, then progress bytes and elapsed time.
5. **Click Stop** when done. The file is converted to MP4, gets a JSON sidecar and a thumbnail, and appears in **Recordings**.
6. Open **Settings** to change the output folder, enable auto-record, configure the encoder, or add webhooks.

> **Tip:** `Alt+1` … `Alt+7` jump between pages. See [Keyboard shortcuts](#keyboard-shortcuts).

---

## Adding creators

The quick-add box accepts all of these and resolves them to the same account:

```
@the.whimsy.house
https://www.tiktok.com/@the.whimsy.house
https://www.tiktok.com/@the.whimsy.house/live?enter_from=message&enter_from_merge=chat
https://vm.tiktok.com/<short-code>/        # redirect is followed once
```

Accounts can also store **tags**, **notes**, and a **priority** (double-click the account details row to edit). Drag-and-drop reorders the watchlist, which matters when the concurrent-recording cap is reached.

---

## The UI, page by page

| Page | Shortcut | What you can do |
|---|---|---|
| **Studio** | `Alt+1` | Live hero preview, quality picker, audio toggle, fullscreen, record/stop, live-now strip, hero/multiview switch, active sessions rail |
| **Accounts** | `Alt+2` | Add/remove accounts, edit tags/notes/priority, per-account auto-record, room IDs, cookie-profile assignment, drag-to-reorder |
| **Cookies** | `Alt+3` | Add, edit, and delete cookie profiles without hand-editing JSON; secrets are never displayed |
| **Recordings** | `Alt+4` | Browse/play/search/sort records, thumbnails, player scrubber, trim (**Edit**), bulk select/reveal/delete, export CSV, optimize and repair |
| **Stats** | `Alt+5` | Viewer time series, peak vs current viewers, sessions timeline, request counters, CSV export |
| **Activity** | `Alt+6` | Real-time log of checks, recordings, repairs, reconnects, and errors; clear log |
| **Settings** | `Alt+7` | Output folder, polling, concurrency, bitrate, encoder, proxy, webhooks, notifications, theme, retention, safety limits |

### The player

The in-app recording player behaves like an editor:

- Filmstrip timeline with buffered-range display and hover frame previews.
- Frame stepping uses the recording's **real** frame rate, read from `ffprobe` (not a hard-coded 30 fps).
- Drag the scrubber or use the keyboard for precise control.
- Cursor-anchored zoom from 100–800%: scroll to zoom, double-click to toggle 200%, drag (or pinch) to pan, and use the toolbar's `−` / `+` / `100%` / fill controls. Panning is clamped so the frame cannot be lost.

### Trimming a recording

Select a recording and choose **Edit** on the **Recordings** page (`Alt+4`) to open the trim editor:

- Drag the **in** and **out** handles on the timeline, or play to a point and use **Mark in** / **Mark out** to set the same range at the current position. The selected range must be at least 0.1 seconds long; the server clamps an out point that runs slightly past the end of the file.
- **Precise** (the default) re-encodes the selected range with the configured encoder for frame-accurate boundaries. **Fast** stream-copies the video, which is much quicker but snaps the cut to the nearest keyframe.
- The clip is saved in the **output folder** (the same folder as your recordings) as `<name>_trim.mp4` — or the name you enter. If that name is taken, `-2`, `-3`, … is appended before `.mp4`. The original MP4, its sidecar and its thumbnail are never modified.
- Trimming runs as a background **job**: the editor polls `GET /api/video/job?id=…` for status and progress, and the finished clip appears in **Recordings** automatically through the live event stream. Jobs are kept in memory for the session (`id`, `status`, `progress`, `message`, `output_path`, `duration`, `error`, timestamps).

Two JSON endpoints back the editor:

| Endpoint | Purpose |
|---|---|
| `POST /api/video/trim` | Start a trim with `{path, start, end, name?, mode?}`; returns `{job, path, name}` |
| `GET /api/video/job?id=…` | Poll the live job; `404 {"error": "Job not found"}` for an unknown or missing id |

The server validates the source (an existing MP4 in the output folder), the times (finite numbers, `0 <= start < end`), the mode (`precise` or `fast`) and the name (a safe basename that cannot overwrite the source). Bad requests return `400` — or `404` for a missing file — with a `{"error": "..."}` body.

---

## Keyboard shortcuts

### Navigation

| Key | Action |
|---|---|
| `Alt+1` … `Alt+7` | Studio → Accounts → Cookies → Recordings → Stats → Activity → Settings |

### Recording player

| Key | Action |
|---|---|
| `Space` | Play / pause |
| `,` / `.` | Previous / next frame |
| `Shift+←` / `Shift+→` or `J` / `L` | Back / forward 1 second |
| `K` | Pause |
| `Home` / `End` | Start / end of recording |
| `+` / `-` | Zoom in / out (centered) |
| `0` | Reset zoom to fit |
| `F` | Toggle fill frame |
| `Esc` | Close player |

---

## How recording works

```
TikTok CDN (FLV)
      │  raw chunks, 4096 bytes at a time
      ▼
FlvTimestampNormalizer
      │  parses FLV tags as they arrive
      │  · keeps the 9-byte header + PreviousTagSize0 once
      │  · splices backward/oversized timestamp jumps to a 40 ms step
      │  · detects mid-stream reconnects and splices their reset clock
      ▼
continuous FLV capture (*_flv.mp4)
      │  ffmpeg -fflags +genpts -avoid_negative_ts make_zero
      │        -c copy (or encoder when bitrate is set) -movflags +faststart
      ▼
final MP4 + .json sidecar + .jpg thumbnail
```

### The FLV timeline problem

Every FLV tag carries a 32-bit millisecond timestamp. When TikTok's CDN reconnects, it can resume with a timestamp tens of minutes ahead of the bytes already written. Remuxing that raw concatenation produces a file whose **clock runs through dead time**: the player shows a frozen frame until the clock catches up. A 2-minute stream can appear as a 77-minute file.

The legacy symptom was described as *"a frozen frame for an hour."*

### Timestamp normalization

`FlvTimestampNormalizer` (in `src/gui/recorder_service.py`) parses tags incrementally:

- It consumes the 9-byte FLV header and the 4-byte `PreviousTagSize0` exactly once. Missing that second field would desynchronize the parser and silently discard almost the whole recording.
- For every tag, it compares the adjusted timestamp to the previous one. A backward jump or a forward jump larger than **2000 ms** is treated as a reconnect.
- It shifts the **rest of that segment** by a constant offset so tags play back-to-back while preserving their original frame spacing. Rewriting every tag to `last_ts + step` instead would stretch playback to roughly half speed when TikTok starts a stream with a large timestamp.
- The splice step is **40 ms**. Every repaired jump increments `splices` and, when a callback is attached, is reported to the Activity log immediately.

### CDN reconnects

An `IncompleteRead` means the connection broke mid-chunk:

```
Network hiccup (('Connection broken: IncompleteRead(3771 bytes read, 325 more expected)', ...)) — retrying…
```

The recorder reopens the URL. The new connection starts with a **fresh FLV header** and its timestamps restart at zero. Two things must happen:

1. The new header must never be written into the middle of the FLV file — parsing `FLV\x01…` as a tag yields a bogus ~5 MB data size, so the normalizer would buffer every subsequent byte waiting for a tag that never completes, silently freezing the recording.
2. The new connection's clock must be force-spliced onto the existing timeline, regardless of its first timestamp.

The normalizer scans pending bytes for the FLV signature (including inside a partial tag left behind by the truncated chunk), discards the orphaned bytes and header, sets `pending_resync`, and splices the first tag of the new segment. `reconnects` is counted alongside `splices`, and the Activity log reports both:

```
Repaired 1 CDN reconnect(s) and 2 timestamp jump(s) in stream 1 — playback will stay continuous.
```

> **Important:** footage transmitted *after* a hard disconnect was never written to disk and cannot be recovered from the MP4. The repair prevents the freeze; it cannot invent missing seconds.

### Conversion to MP4

The raw capture is remuxed with:

```text
-fflags +genpts -avoid_negative_ts make_zero -c copy -movflags +faststart
```

`+faststart` moves the `moov` index to the front so browsers can seek without downloading the entire file. When a bitrate is configured, the video is re-encoded with the selected GPU encoder while audio is copied.

If conversion fails, the raw capture is kept under an honest `.flv` name and the failure is logged — an FLV is never served or reported as a completed MP4.

### FFmpeg discovery

Every conversion, thumbnail, probe and repair uses the same shared locator (`src/utils/ffmpeg.py`). It picks a binary in this order:

1. **`ffmpeg_path` in Settings** — used verbatim: a bare name (e.g. `ffmpeg.exe`) is looked up on `PATH`, an explicit path is used as given.
2. **`ffmpeg` on `PATH`**.
3. **Bundled or standard locations** — source/app root, current folder, data directory, `%LOCALAPPDATA%\TikTokLiveRecorder`, the local `.venv`, WinGet, scoop, Chocolatey and `Program Files`.
4. **`imageio-ffmpeg`** — its vendored binary, when that optional package is installed.

Set **Settings → ffmpeg_path** to `ffmpeg.exe` (a PATH name) or to the full path of your `ffmpeg.exe` (paths with spaces work). Leave it at the default `ffmpeg` to use auto-discovery. When no binary is found, the app reports the missing-binary guidance instead of a cryptic `WinError 2`, and keeps the raw `.flv` capture.

### Live preview pipeline

Browsers cannot play TikTok FLV directly (CORS + no native FLV support), so the server:

1. Resolves CDN URLs server-side.
2. Proxies FLV bytes through `/stream/<name>` as chunked `video/x-flv`.
3. Rewrites HLS playlists so every segment goes through `/hls/<name>/asset`.
4. Runs FLV bytes through the **same** `FlvTimestampNormalizer` used for recording, so the browser player cannot freeze on a reconnect either.

The frontend uses `mpegts.js` for FLV and `hls.js` for HLS, with live latency chasing enabled.

---

## Rate-limit saver

The watchlist is designed to be polled continuously without hammering TikTok:

| Mechanism | Detail |
|---|---|
| Batch gate | One `check_alive` call decides whether any account in the watchlist is worth checking; a 20-account offline list goes from **20 requests to 1** per cycle |
| Minimum interval | 65 s between checks, including a server-side guard on manual "Check all" |
| Jitter | Staggered requests instead of bursts |
| Bounded pool | 3 concurrent checks by default, configurable via `check_concurrency` |
| Offline backoff | Progressive, up to `offline_backoff_max` (900 s / 15 min) |
| No mid-stream polling | While bytes arrive, the stream is the liveness signal; recording accounts are never re-checked |
| Optional signer | `tikrec` can be disabled if it is unavailable |

The **Stats** page exposes live request counters (and a reset button), so you can verify the savings rather than trust them.

---

## Human-like requests

On top of the rate-limit saver, these settings make the client coherent and polite rather than "stealthy":

- **One identity.** A single Chrome 136 profile is used consistently across the user agent, client hints and TLS profile (`fingerprint_profile`; `locale` for the `xx-YY` locale).
- **Request-type headers.** Headers are matched to each request type, and cookies are scoped so they are never sent to signers, CDNs or static assets.
- **Pacing.** Per-account scheduling is jittered (lognormal by default, tunable via `jitter_cv` / `jitter_min_s` / `jitter_max_s`) and requests are staggered with `min_request_gap_ms`, `gap_jitter_ms` and `phase_spread`. `scheduler_tick_s` controls the scheduler cadence.
- **Politeness.** `respect_retry_after` honors `429` / `Retry-After`, and `adaptive_enabled` slows the client down under rate limiting, bounded by `max_detect_delay_s`.
- **Unchanged paths.** Media streaming and webhook delivery are deliberately untouched, so recording behavior is identical.

Everything has conservative, on-by-default values so existing users see no regression: `chrome136` / `en-US`, HTTP/2 and TLS `auto`, a 15 s request timeout, 500 ms minimum gap plus up to 700 ms jitter, lognormal jitter (`cv` 0.35, 3–25 s), 10 s scheduler tick, phase spreading, Retry-After and adaptive slowdown on, and a 120 s maximum detection delay. `human_window_enabled` is **off** by default. HTTP/2 and TLS settings are reversible flags (`http2_enabled`, `tls_version`). All values are validated when saved in Settings.

**Verify it:** open **Stats → Request activity**. Alongside the existing counters you get `Rate-limit hits`, `p95 latency (ms)`, `Adaptive factor` and `Outcomes tracked`, so the politeness behavior is observable rather than assumed.

**Responsibility:** these settings are for being a well-behaved client, not for CAPTCHA or ban evasion. Do not use them to circumvent service protections, and respect each platform's Terms of Service and applicable law.

---

## Hardware encoder detection

Repair and bitrate-limited conversion jobs pick the best available H.264 encoder:

```
h264_nvenc  →  h264_qsv  →  h264_amf  →  h264_mf  →  libx264
```

- Detection runs **once per launch** with a tiny test encode, then caches the result.
- NVENC is probed at a realistic 320×240 size because it rejects very small frames.
- The chosen encoder is shown in **Settings** and can be overridden explicitly.
- System health surfaces the active encoder.

---

## Settings reference

All settings live in the embedded `gui_state.sqlite3` database and are editable in the **Settings** page (a JSON snapshot can be exported from **Settings → Backup**). Defaults:

| Key | Default | Meaning |
|---|---|---|
| `output_dir` | `%USERPROFILE%\Videos\TikTokRecorder` | Where finished MP4s, sidecars, and thumbnails are saved |
| `poll_interval` | `90` | Seconds between automatic account checks |
| `auto_record` | `false` | Global automatic recording toggle |
| `notify_all_live` | `false` | Alert when any tracked account goes live |
| `max_concurrent` | `9` | Cap on simultaneous recordings |
| `bitrate` | `""` | Optional target bitrate; empty means stream copy |
| `ffmpeg_path` | `ffmpeg` | Bare command name or explicit path to the FFmpeg binary; the default enables auto-discovery |
| `telegram` | `false` | Enable Telegram upload |
| `preview_quality` | `best` | Preferred preview rendition |
| `strip_limit` | `9` | Maximum tiles in the live strip / multiview |
| `min_free_gb` | `5` | Stop recording below this much free disk space |
| `retention_days` | `0` | Delete recordings older than N days (0 disables) |
| `max_recording_seconds` | `0` | Per-recording duration cap (0 disables) |
| `theme` | `dark` | `dark` or `light` |
| `use_tikrec` | `true` | Use the optional third-party signer |
| `check_concurrency` | `3` | Parallel account checks |
| `proxy` | `""` | Global HTTP(S) proxy URL |
| `webhook_url` | `""` | Discord-compatible webhook endpoint |
| `notify_on_live` | `true` | Notify on offline → live transition |
| `notify_on_start` | `false` | Notify when a recording starts |
| `notify_on_finish` | `true` | Notify when a recording completes |
| `notify_on_error` | `true` | Notify on failures |
| `notify_sound` | `true` | Optional desktop notification sound |
| `encoder` | `auto` | `auto` or an explicit encoder name |
| `rate_saver` | `true` | Enable the batched rate-limit gate |
| `offline_backoff_max` | `900` | Maximum offline backoff in seconds |
| `fingerprint_profile` | `chrome136` | Coherent browser identity across UA, client hints and TLS |
| `locale` | `en-US` | Locale advertised with that identity (`xx-YY`) |
| `http2_enabled` | `true` | Use native HTTP/2 (reversible flag) |
| `tls_version` | `auto` | `auto`, `1.2` or `1.3` (TLS 1.3 preferred when available) |
| `request_timeout_s` | `15` | Per-request timeout, 1–120 seconds |
| `min_request_gap_ms` | `500` | Minimum gap between requests, 0–5000 ms |
| `gap_jitter_ms` | `700` | Extra random gap, 0–5000 ms |
| `jitter_profile` | `lognormal` | `lognormal` or `uniform` timing distribution |
| `jitter_cv` | `0.35` | Jitter coefficient of variation, 0–2 |
| `jitter_min_s` | `3` | Minimum scheduler jitter, 0–300 seconds |
| `jitter_max_s` | `25` | Maximum scheduler jitter, ≥ min and ≤ 3600 seconds |
| `phase_spread` | `true` | Stagger requests across accounts |
| `scheduler_tick_s` | `10` | Scheduler tick, 1–120 seconds |
| `respect_retry_after` | `true` | Honor `429` / `Retry-After` |
| `adaptive_enabled` | `true` | Adaptive slowdown under rate limiting |
| `max_detect_delay_s` | `120` | Upper bound on detection delay, 65–600 seconds |
| `human_window_enabled` | `false` | Optional human-active window (off by default) |

---

## Data files and privacy

| File | Purpose |
|---|---|
| `%LOCALAPPDATA%\TikTokLiveRecorder\gui_state.sqlite3` | **Live state**: accounts, settings, stats and session log in an embedded SQLite database |
| `%LOCALAPPDATA%\TikTokLiveRecorder\cookies.json`, `cookies-*.json` | TikTok cookie profiles for restricted streams (legacy `src/cookies*.json` files are still read) |
| `%LOCALAPPDATA%\TikTokLiveRecorder\tiktok-recorder-<pid>.log` | Per-process debug log; one file per running instance avoids Windows file-lock rollover errors |
| `gui_state.json` | Legacy state file, imported once into SQLite on first launch after upgrading; kept only as a backup and never written again |
| `src/telegram.json` | Optional Telegram credentials (template only; keep real credentials private) |
| `%USERPROFILE%\Videos\TikTokRecorder\` | Recordings, `.json` sidecars, `.jpg` thumbnails, and the JSON state backup |

The app-data directory can be overridden with `TIKTOK_RECORDER_DATA_DIR`; logs further accept `TIKTOK_RECORDER_LOG_DIR` and `TIKTOK_RECORDER_LOG_FILE=0` (disables file logging, useful in CI).

<details>
<summary><b>Security and privacy notes</b></summary>

- The server binds **only** to `127.0.0.1`; nothing is exposed to the LAN or internet.
- Closing the app window stops the server.
- Cookie files contain authentication secrets: keep them private and out of version control (`.gitignore` excludes them). Cookie **values** are not included in state backups.
- **State backups ARE sensitive.** Settings → Backup writes plain JSON into the output folder and includes settings such as `webhook_url` and `proxy`, which can embed tokens or credentials. Treat backups like secrets: do not commit or share them, and delete them when no longer needed.
- Recording paths are validated before any read/write/delete operation.
- Cookie profile summaries never reveal secret values.
- A state backup action is available in Settings.

</details>

---

## Cookie profiles

Cookie profiles live in the app-data folder (`%LOCALAPPDATA%\TikTokLiveRecorder`), with legacy `src/cookies.json` and `src/cookies-*.json` files still supported. The original single-object format is still supported:

```json
{
  "sessionid": "...",
  "sessionid_ss": "..."
}
```

Additional files use the named format:

```json
{
  "name": "account-2",
  "cookies": {
    "sessionid": "...",
    "sessionid_ss": "..."
  }
}
```

- Profiles are cached by modification time and size, so checks do not repeatedly hit the disk.
- Accounts are assigned profiles in order.
- Each profile gets a **stable device ID** derived from its session cookie, so checks, previews, and recordings use one isolated connection.
- Manage profiles on the **Cookies** page (`Alt+3`) — no manual JSON editing needed.

---

## Notifications and webhooks

- **Go-live notifications** can be enabled independently of recording: the app checks the whole watchlist and alerts once when any account transitions offline → live.
- **Discord-compatible webhook** with granular toggles for go-live, recording start, finish, and error.
- Optional **desktop sound** on notifications.
- Optional **Telegram upload** via `src/telegram.json`.

---

## Archive and maintenance tools

| Action | What it does |
|---|---|
| **Optimize** | Remux one MP4 with `+faststart` so it can be seeked immediately |
| **Optimize all** | Optimize every recording that is not already faststart |
| **Edit / Trim** | Cut a mark-in/mark-out range into a new MP4 in the output folder, precisely or by fast stream copy; the source is untouched |
| **Repair** | Re-encode a file with multi-hour timestamp jumps onto a continuous timeline using `setpts=N/FRAME_RATE/TB` and `asetpts=N/SR/TB` |
| **Retention cleanup** | Delete recordings older than `retention_days` |
| **Export CSV** | Inventory of recordings; stats exports also available |
| **Reveal / Delete** | Open the file in Explorer or remove it, with bulk selection support |

---

## Local HTTP API

The UI and the Python backend talk over a small JSON API on localhost. Everything is same-origin; static assets have `Cache-Control: no-store`.

### Read endpoints

| Endpoint | Purpose |
|---|---|
| `GET /api/bootstrap` | Initial state: accounts, settings, stats, logs |
| `GET /api/accounts` | Public account list |
| `GET /api/settings` | Current settings |
| `GET /api/recordings` | Recording inventory with metadata |
| `GET /api/recordings/file?path=…` | Stream a recording with full HTTP Range support |
| `GET /api/recordings/thumb?path=…` | Thumbnail JPEG |
| `GET /api/recordings/metadata?path=…` | ffprobe-derived metadata |
| `GET /api/video/job?id=…` | Live trim job status/progress |
| `GET /api/stats`, `/api/stats/export` | Stats and CSV export |
| `GET /api/logs`, `/api/events` | Activity log and Server-Sent Events stream |
| `GET /api/preview/<name>?q=…` | Resolve preview mode/URL |
| `GET /stream/<name>?q=…` | Normalized FLV proxy |
| `GET /hls/<name>/…` | HLS playlist/segment proxy |
| `GET /api/health` | Disk/FFmpeg/encoder health |
| `GET /api/request-stats` | Rate-limit counters |

### Action endpoints (POST)

| Endpoint | Purpose |
|---|---|
| `/api/accounts`, `/api/accounts/reorder`, `/api/accounts/<name>` | Manage watchlist |
| `/api/check-all`, `/api/stop-all`, `/api/retry` | Bulk control |
| `/api/cookie-profiles`, `/api/cookie-profiles/<id>` | Cookie profile CRUD |
| `/api/settings` | Update settings |
| `/api/recordings/delete`, `/reveal`, `/play`, `/export` | Recording actions |
| `/api/recordings/optimize`, `/optimize-all`, `/repair` | Maintenance |
| `/api/video/trim` | Start an async trim (returns job, path and name) |
| `/api/maintenance/retention`, `/api/backup` | Cleanup and backup |
| `/api/logs/clear`, `/api/request-stats/reset`, `/api/open-folder` | Utilities |

---

## Project structure

```text
jargon/
├── gui.py                         # Starts the local server + native WebView2 window
├── run.bat                        # Windows bootstrap (venv + deps + launch)
├── pyproject.toml                 # Package metadata and console script
├── requirements.txt               # Runtime dependencies (mirrors pyproject.toml)
├── efficiency.html                # Request-engine efficiency report
├── src/
│   ├── core/
│   │   ├── tiktok_api.py          # Room resolution, stream URLs, download, batch gate
│   │   └── tiktok_recorder.py     # Legacy recorder core (library; no CLI entry point)
│   ├── gui/
│   │   ├── recorder_service.py    # RecordingJob + FlvTimestampNormalizer
│   │   ├── live_info.py           # Viewer/metadata fetcher
│   │   └── webapp/
│   │       ├── server.py          # Local HTTP API, Range serving, SSE, proxies
│   │       ├── video_editor.py    # Trim core: probe, ffmpeg jobs, job registry
│   │       ├── state.py           # Accounts, settings, stats, jobs, maintenance
│   │       ├── storage.py         # Embedded SQLite state store (thread-safe, atomic)
│   │       ├── paths.py           # App-data directory / state and cookie paths
│   │       ├── stream.py          # FLV/HLS same-origin proxying
│   │       ├── launcher.py        # Native WebView2 window + server startup
│   │       └── web/
│   │           ├── index.html     # App shell and all page markup
│   │           ├── app.js         # UI logic, players, shortcuts
│   │           ├── styles.css     # Theme tokens and all component styles
│   │           └── vendor/        # Bundled hls.js and mpegts.js
│   ├── utils/
│   │   ├── encoder.py             # GPU encoder detection and args
│   │   ├── ffmpeg.py              # Shared ffmpeg/ffprobe discovery + guidance
│   │   ├── video_management.py    # Legacy FLV->MP4 helper
│   │   ├── logger_manager.py      # Console + per-process rotating file log
│   │   ├── notifier.py            # Webhook delivery
│   │   └── ...                    # Enums, config, request metrics
│   ├── http_utils/
│   │   ├── http_client.py         # Lean HTTP client / sessions
│   │   ├── fingerprint.py         # One coherent browser identity + headers
│   │   └── pacing.py              # Request spacing and jitter
│   └── upload/telegram.py         # Optional Telegram upload
├── tests/                         # 288 standard-library unittest cases
├── gui_state.sqlite3              # Legacy/local state DB (git-ignored)
└── gui_state.json                 # Legacy state / migration source (git-ignored)
```

---

## Troubleshooting

<details>
<summary><b>"WinError 2" / "ffmpeg was not found"</b></summary>

`WinError 2` only means Windows could not launch `ffmpeg` by name; preview still works and recordings stay as raw `.flv` until a binary is found. The app checks `ffmpeg_path`, `PATH`, bundled/standard install folders and `imageio-ffmpeg` automatically (see [FFmpeg discovery](#ffmpeg-discovery)). If none has a binary:

- Install FFmpeg from [ffmpeg.org](https://ffmpeg.org/download.html), add its `bin` folder to `PATH`, and restart the app; or
- Set **Settings → ffmpeg_path** to the full path of `ffmpeg.exe` (paths with spaces are fine).

</details>

<details>
<summary><b>A recording is much shorter than the session ran</b></summary>

Check the Activity log for `CDN reconnect(s)` or `timestamp jump(s)`. Dead time from a disconnect is spliced out, so media duration can be shorter than wall-clock recording time. Footage sent after a hard disconnect was never captured and cannot be recovered from the MP4.

</details>

<details>
<summary><b>A recording froze or ran for hours</b></summary>

This is the legacy timestamp-jump symptom. Open **Recordings → Repair** on that file; it re-encodes onto a continuous timeline with the detected GPU encoder. New recordings are normalized as they arrive, so this should not recur.

</details>

<details>
<summary><b>The live preview freezes or buffers</b></summary>

The preview now applies the same reconnect normalization as recordings. If it still stalls, switch quality (FLV ↔ HLS), then check the Activity log for a network error. A stalled CDN connection causes the browser player to reconnect after ~2.5 seconds.

</details>

<details>
<summary><b>"Captcha required or country blocked" / WAF blocked</b></summary>

Use a VPN, a room ID, or authenticated cookies. Set up a cookie profile on the **Cookies** page. Automatic/followers modes require an unblocked country.

</details>

<details>
<summary><b>Account is private / live is restricted</b></summary>

Add cookies for an account that can see the stream. The app reports the specific cause in the Activity log.

</details>

<details>
<summary><b>Rate-limit warnings or no stream info</b></summary>

Increase `poll_interval`, keep `rate_saver` enabled, lower `check_concurrency`, and avoid clicking "Check all" repeatedly — it has a 65-second cooldown by design.

</details>

<details>
<summary><b>"No playable stream"</b></summary>

The account may be offline, the room may be ended but still expose stale URLs, or all CDN candidates may have returned empty responses. The resolver rejects ended rooms and tries alternate URLs before giving up.

</details>

---

## Tests

The suite uses only the Python standard library (`unittest`) — no pytest required:

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -t .
```

**288 tests pass.** Coverage:

| File | Area |
|---|---|
| `test_tiktok_api.py` | Payload parsing, stream ordering, live/ended-room resolution, optional signer |
| `test_recorder_health.py` | FLV tag parsing, timestamp jumps, reconnect headers, conversion failure handling, disk guard |
| `test_preview_timestamps.py` | Preview proxy normalization, split chunks, non-FLV passthrough, opt-out |
| `test_server_ranges.py` | Range/HEAD requests, metadata endpoints, memory-safe file serving |
| `test_video_editor_api.py` | Trim API validation, job polling, name collisions and completion notifications |
| `test_state.py` | State persistence and safe defaults |
| `test_stats_and_limits.py` | Metrics, batch gate, stats enrichment and CSV export |
| `test_new_features.py` | Faststart detection, webhook formatting |
| `test_links.py` | Link/URL handling |
| `test_bugfixes.py` | Bug-hunt regressions: stop/duration status, rate-limit accounting, safe paths, avatar parsing, reconnect tag retention |
| `test_http_humanize.py` | Offline contract checks for browser identity, request pacing, Retry-After and metrics (stdlib `unittest`, no pytest) |
| `test_storage.py` | Embedded SQLite state store: round-trips, migrations, corrupt-file recovery and concurrent writes |
| `test_player_ui.py` | Player transport and zoom UI behaviour |

---

## Development

```powershell
# Setup
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt

# Run the app
.venv\Scripts\python.exe gui.py

# Run tests
.venv\Scripts\python.exe -m unittest discover -s tests -t .

# Build a distributable wheel/sdist
.venv\Scripts\python.exe -m pip install build
.venv\Scripts\python.exe -m build
```

Architecture notes:

- The backend uses only `http.server` from the standard library; `ThreadingHTTPServer` handles concurrent requests.
- The UI is plain HTML/CSS/JS with bundled `mpegts.js` and `hls.js` — no build step.
- Recording runs in threads (not processes) with a `threading.Event` for cooperative stop.
- State changes are broadcast to the UI over Server-Sent Events (`/api/events`).
- All time-sensitive repairs happen in `FlvTimestampNormalizer`, which is shared by the recorder and the preview proxy.

Contributions should keep new behavior covered by a `unittest` case in `tests/` and avoid adding secrets or local state to version control.

---

## Building a Windows app

A one-folder (`onedir`) Windows build with FFmpeg bundled, so the target PC needs no Python installation.

### Prerequisites

| Requirement | Notes |
|---|---|
| Windows 10/11 | The native window is a WebView2 window (no browser window) |
| Python 3.11+ | PyInstaller 6.22.3 supports Python 3.11 through 3.15 |
| PyInstaller | Via the `build` extra, or `pip install pyinstaller` |
| FFmpeg binaries | `ffmpeg.exe` + `ffprobe.exe` for bundling; see [FFmpeg bundling](#ffmpeg-bundling) |

### Build

```powershell
.venv\Scripts\python.exe -m pip install -e ".[build]"
scripts\build.bat
```

`pip install pyinstaller` is an alternative to the first command. The build script runs the unit tests first (set `SKIP_TESTS=1` to skip), builds with `build.spec`, and produces `dist\TikTokLiveRecorder-v7.7.1-win64\` plus a zip of the same name. If a packaged build fails to start silently, rebuild with `TLR_DEBUG_CONSOLE=1` to include a console with the traceback.

> **Important:** this is a one-folder (**onedir**) build — distribute the **whole folder or the zip**, not just the `.exe`. No Python install is needed on the target PC. State and cookies stay in `%LOCALAPPDATA%\TikTokLiveRecorder` as usual. The app opens a native WebView2 window, so the WebView2 Runtime must be available on the target PC (preinstalled on most Windows 10/11 systems). An Edge/Chrome app window is only used if `TLR_ALLOW_BROWSER_FALLBACK=1` is set.

### GitHub release build

`.github/workflows/build.yml` builds the same zip on a `windows-latest` runner and publishes it to the repository's **Releases** tab. Push a tag like `v7.7.1` (the filename version comes from `pyproject.toml`) or run the **Build Windows app** workflow manually from the Actions tab. Manual runs upload the zip as a workflow artifact; tagged runs also create/update the matching GitHub Release with the zip attached. CI downloads a pinned Gyan FFmpeg essentials build and bundles it, so the published zip is self-contained.

### Logo

`assets/live-recorder-studio-logo.svg` is used for the web favicon, the Windows exe, and the native app window. After changing the SVG, regenerate `assets/app.ico` and `assets/live-recorder-studio-logo.png` with `python scripts/make_icon.py` (needs Pillow and an installed Edge/Chrome browser), then rebuild.

### FFmpeg bundling

The build reads `TIKTOK_BUILD_FFMPEG_DIR` — a folder containing `ffmpeg.exe` and `ffprobe.exe`. If unset, it uses a locally installed WinGet FFmpeg when present; set `SKIP_FFMPEG=1` to build without bundled binaries.

Bundled FFmpeg builds are commonly GPL-licensed: the build copies the FFmpeg license into the release folder, and you must comply with its terms. If you prefer not to redistribute FFmpeg, build with `SKIP_FFMPEG=1` and install FFmpeg on the target machine (or set `ffmpeg_path` in Settings) instead.

### Task Manager and SmartScreen

| What you see | Why |
|---|---|
| `TikTokLiveRecorder.exe` | The process name in Task Manager |
| "TikTok Live Recorder — Studio" | The app window title |
| `msedgewebview2.exe` processes | The native WebView2 control behind the app window |

Unsigned builds may trigger Windows SmartScreen warnings.

---

## Version history

### 7.7.1 — current

- Fixed FLV timestamp jumps from CDN reconnects by normalizing tags as they arrive (40 ms splice step, 2 s gap threshold).
- Fixed the "frozen frame for an hour" class of bugs: pre-repaired files are re-encoded onto a continuous timeline.
- Added detection of mid-stream FLV headers caused by `IncompleteRead` reconnects, with forced clock splicing.
- Applied the same normalization to the live preview proxy, so previews no longer freeze on reconnect.
- Reports repairs and reconnects in the Activity log in real time.
- Added automatic GPU encoder detection (NVENC → QSV → AMF → MF → CPU) and an encoder selector in Settings.
- Added `-fflags +genpts`, `-avoid_negative_ts make_zero`, and `+faststart` to conversion.
- Added preview normalization and reconnect regression tests.

### Earlier highlights

- Batched `check_alive` rate-limit gate and progressive offline backoff.
- Multiview, filmstrip scrubber, cookie profiles in-app, webhooks, retention cleanup.
- Rejection of ended rooms with stale stream URLs and alternate-CDN failover.

---

## Credits and license

This project is based on [Michele0303/tiktok-live-recorder](https://github.com/Michele0303/tiktok-live-recorder).

Released under the [MIT License](LICENSE) — Copyright (c) 2023 Michele.

> **Disclaimer:** This project is not affiliated with, endorsed by, or connected to TikTok. Use it at your own risk and respect the terms of service of the platforms you access.
