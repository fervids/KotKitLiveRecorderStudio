# TikTok Live Recorder

A local desktop app for previewing and recording TikTok live streams. It runs a
small local server and opens a native app window (Edge/Chrome WebView), so the UI
feels like a normal desktop program while staying lightweight.

## Quick start (Windows)

1. Install [Python 3.11+](https://www.python.org/downloads/) and tick
   **"Add python.exe to PATH"**.
2. Install [FFmpeg](https://ffmpeg.org/download.html) and add it to `PATH`
   (needed to convert recordings to MP4).
3. Double-click **`run.bat`**.

On the first run `run.bat` creates a local `.venv` and installs the dependencies.
After that it starts the app immediately.

You can also run it manually:

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe gui.py
```

## Adding creators

Paste any of these into the top bar — they all resolve to the same account:

```
@the.whimsy.house
https://www.tiktok.com/@the.whimsy.house
https://www.tiktok.com/@the.whimsy.house/live?enter_from=message&enter_from_merge=chat
https://vm.tiktok.com/<short-code>/          (redirect is followed once)
```

## Features

- **Live preview** — real video, muted, low-latency FLV with a quality picker
  and fullscreen. Click the speaker button to enable or mute live audio.
- **Portrait-first** — vertical TikTok lives are shown in full, never cropped.
- **Multiview** — up to 9 live streams side by side, each with its own
  Record/Stop button.
- **Multi-account recording** — per-account auto-record, drag-and-drop ordering,
  a concurrent-recording cap, and a live sessions rail.
- **Rate-limit-aware monitoring** — scheduled checks enforce a 65-second
  minimum, stagger requests with jitter, and back off after errors. Both manual
  and scheduled “Check all” runs use a bounded pool (3 concurrent checks by
  default, configurable in Settings) instead of bursting every account at once.
- **Lean room lookup** — live state, metadata and stream URLs come from a single
  room-info request. The third-party `tikrec` signer is optional (toggle in
  Settings) so checks keep working when it is unavailable.
- **Rate-limit saver** — one batched `check_alive` call gates a whole watchlist
  before any per-room room/info fetch; offline accounts back off progressively
  (up to 15 min by default), and recording accounts are never polled mid-stream.
  A 20-account offline watchlist goes from **20 requests to 1** per cycle.
  Live accounts still use the normal poll interval. The Stats page shows live
  request counters so you can verify the savings.
- **Automatic account checks** — all tracked accounts are checked periodically
  (90 seconds by default). The manual “Check all” buttons have a 65-second
  cooldown, including a server-side guard.
- **Independent live notifications** — enable the global notification switch
  to check all tracked accounts and alert once when any account transitions
  from offline to live, without enabling recording.
- **Recordings browser** — play, reveal, or delete finished files.
- **Viewer stats and activity log** — track viewers over time, compare peak and
  current viewers per account, browse a recording-sessions timeline, export
  CSVs, and watch the engine work in real time. Finished recordings get a JSON
  metadata sidecar and a JPG thumbnail.
- **Archive tools** — search and sort recordings, export a CSV inventory, and
  use retention cleanup for old files.
- **Enhanced recordings browser** — preview videos in-app, generate thumbnails,
  change playback speed, select multiple files, and reveal or delete them in
  bulk. Recordings are remuxed with `+faststart` so seeking works instantly;
  older files can be repaired with **Optimize** / **Optimize all**. The
  **Repair** action re-encodes files whose CDN reconnects caused multi-hour
  timestamp jumps (the "frozen frame for an hour" problem) onto a continuous
  timeline.
- **GPU encoding** — repair and re-encode jobs auto-detect a working GPU
  encoder (NVIDIA NVENC → Intel QSV → AMD AMF → CPU fallback) and expose an
  encoder selector in Settings. Detection caches a one-time probe per launch.
- **Cookie profiles in-app** — add, edit and delete cookie profiles on the
  **Cookies** page (`Alt+7`) without hand-editing JSON files. Profile files are
  cached by modification time, and secret values are never shown in summaries.
- **Proxy and webhooks** — set a global proxy URL and a Discord-compatible
  webhook in Settings, with granular alerts for go-live, recording start,
  completion and failure (plus an optional desktop sound).
- **Safety controls** — minimum free-space protection, safe recording-path
  validation, configurable maximum duration, and state backup.
- **Account organization** — store tags, notes, and priorities for tracked
  creators (double-click the account details row to edit them).
- **Frame-accurate scrubber** — the in-app player has a filmstrip timeline,
  buffered-range display, hover frame previews, and one-frame stepping using the
  recording's real frame rate (from ffprobe). Drag the timeline or use the
  keyboard for editor-style control.
- **Health and accessibility** — inspect disk/FFmpeg health, switch themes, and
  use `Alt+1` through `Alt+7` to navigate pages.

### Player shortcuts

| Key | Action |
|-----|--------|
| `Space` | Play / pause |
| `←` / `→` | Previous / next frame |
| `Shift+←` / `Shift+→` or `J` / `L` | Back / forward 1 second |
| `,` / `.` | Previous / next frame |
| `K` | Pause |
| `Home` / `End` | Start / end of recording |
| `Esc` | Close player |

## Data and settings

| File | Purpose |
|------|---------|
| `gui_state.json` | Accounts, settings, and stats (managed by the app) |
| `src/cookies.json` and `src/cookies-*.json` | TikTok cookie profiles for restricted streams |
| `src/telegram.json` | Optional Telegram upload credentials |

Recordings are saved to the output folder set in **Settings** (default
`Videos\TikTokRecorder`).

Cookie profiles are loaded from `src/cookies.json` and any additional
`src/cookies-*.json` files. The original `cookies.json` format (a single JSON
object) remains supported; additional files use this format:

```json
{
  "name": "account-2",
  "cookies": {
    "sessionid": "...",
    "sessionid_ss": "..."
  }
}
```

Accounts are assigned profiles in order. Each profile gets a stable device ID
derived from its session cookie, and checks, previews, and recordings use the
same isolated cookie/device connection. Cookie files contain authentication
secrets and should remain private.

## Requirements

- Windows 10/11 with Edge or Chrome
- Python 3.11+
- FFmpeg on `PATH` for MP4 conversion

The server only listens on `127.0.0.1`, so nothing is exposed to the network.
Closing the app window stops the server.

## Tests

A small standard-library test suite covers stream resolution, state persistence,
Range-enabled recording playback and recording health guards:

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -t .
```

## Credits

Based on [Michele0303/tiktok-live-recorder](https://github.com/Michele0303/tiktok-live-recorder).
Released under the MIT license — see [LICENSE](LICENSE).

This project is not affiliated with TikTok. Use it at your own risk.
