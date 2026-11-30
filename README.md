<div align="center">

<img src="assets/live-recorder-studio-logo.png" alt="Live Recorder Studio" width="120">

# TikTok Live Recorder — Studio

*TikTok Live Recorder is a tool for recording TikTok live streams.*

[![Python](https://img.shields.io/badge/PYTHON-3776AB?style=flat&logo=python&logoColor=white)](https://www.python.org/) [![License](https://img.shields.io/badge/LICENSE-MIT-4cb782?style=flat)](LICENSE) [![Release](https://img.shields.io/badge/RELEASE-v7.7.2-0078D4?style=flat)](https://github.com/fervids/TikTokLiveRecorderStudio/releases) [![Tests](https://img.shields.io/badge/TESTS-524-4cb782?style=flat)](tests/) [![Windows](https://img.shields.io/badge/WINDOWS-10%2F11-0078D4?style=flat&logo=windows&logoColor=white)](https://www.microsoft.com/) [![Local only](https://img.shields.io/badge/NETWORK-localhost%20only-5e6ad2?style=flat)](#privacy-and-your-files)

<a href="https://github.com/fervids/TikTokLiveRecorderStudio/releases/latest"><img src="https://img.shields.io/badge/Download-Latest%20release-2ea043?style=for-the-badge&logo=github&logoColor=white" alt="Download the latest release"></a>

**A local, privacy-first desktop app — no cloud, no Electron, no browser toolbar.**

</div>

---

## Contents

- [What you can do](#what-you-can-do)
- [Screenshots](#screenshots)
- [Download and install](#download-and-install)
- [Verifying downloads](#verifying-downloads)
- [Your first recording](#your-first-recording)
- [A tour of the app](#a-tour-of-the-app)
- [Playback and trimming](#playback-and-trimming)
- [Keyboard shortcuts](#keyboard-shortcuts)
- [Settings worth knowing](#settings-worth-knowing)
- [Automatic updates](#automatic-updates)
- [Privacy and your files](#privacy-and-your-files)
- [Troubleshooting](#troubleshooting)
- [For developers](#for-developers)
- [Version history](#version-history)
- [Credits and license](#credits-and-license)

---

## What you can do

**TikTok Live Recorder — Studio** watches a list of creators, shows their live streams in a fast portrait-first player, and saves clean MP4 files you can play, seek, trim, and archive.

- **Preview live** in a low-latency player before deciding to record.
- **Record one or many streams at once**, up to a cap you choose.
- **Get clean MP4s with a continuous timeline** — reconnects and timestamp jumps are fixed while recording, so files don't freeze or run for hours.
- **Trim clips** in the app without touching the original recording.
- **Track stats** like viewers, sessions, and recording time.
- **Stay private** — the app runs entirely on your PC and its server only listens on `127.0.0.1`.
- **Update in one click** — published releases can be downloaded and installed from inside the app.

No signup, no cloud service, no browser full of tabs: it opens in its own native window.

---

## Screenshots

<p align="center"><img src="assets/screenshots/01-studio.png" alt="Studio dashboard" width="720"></p>
<p align="center"><sub>Studio — live preview, watchlist and recording controls</sub></p>

<p align="center"><img src="assets/screenshots/02-accounts.png" alt="Accounts page" width="720"></p>
<p align="center"><sub>Accounts — track creators, set tags and choose who records automatically</sub></p>

<p align="center"><img src="assets/screenshots/03-recordings.png" alt="Recordings page" width="720"></p>
<p align="center"><sub>Recordings — play, trim, optimize, repair and export finished MP4s</sub></p>

<p align="center"><img src="assets/screenshots/04-settings.png" alt="Settings page" width="720"></p>
<p align="center"><sub>Settings — recording, automation and network options</sub></p>

<p align="center"><img src="assets/screenshots/05-player.png" alt="Recording player" width="720"></p>
<p align="center"><sub>Built-in player — filmstrip scrubbing, frame stepping and zoom</sub></p>

---

## Download and install

### Windows 10/11 — recommended

1. Click the green **Download — Latest release** button above and download `TikTokLiveRecorder-vX.Y.Z-win64.zip` from GitHub Releases.
2. Extract the zip anywhere (for example `C:\Tools\TikTokLiveRecorder`). No Python installation is needed.
3. Double-click **`TikTokLiveRecorder.exe`** to start the app.
4. Keep the whole folder together — the `.exe` needs the `_internal` folder beside it. To uninstall, just delete the folder.

> [!WARNING]
> Only download from the official **GitHub Releases** page linked above. Do not
> trust mirrors, ads, or "Download" buttons on other sites — lookalike pages are
> a common way to distribute malware. See [Verifying downloads](#verifying-downloads)
> before running the file.

**Needs:** Windows 10/11 and the WebView2 Runtime (preinstalled on most Windows systems and shipped with Edge). Release zips include FFmpeg for conversion, so adding its `bin` folder to `path` is optional. If your build doesn't include it, install [FFmpeg](https://ffmpeg.org/download.html) or set the executable path under **Settings → ffmpeg_path** (paths with spaces are fine).

### Optional: run from source

If you prefer Python:

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe gui.py
```

That uses Python 3.11+ and starts the same desktop app. A source checkout can check for updates, but automatic installation is only available in the packaged Windows build.

---

## Verifying downloads

Fake "download" buttons and mirror sites are a common way to distribute malware.
A few checks take seconds and make sure the file you run is the one we published:

1. **Check the source.** The URL in your browser must be
   `github.com/fervids/TikTokLiveRecorderStudio/releases`. If you arrived from a
   search ad, a forum link, or a site that calls itself an official mirror, go to
   the repository directly instead.
2. **Check the SHA-256 hash.** Every release zip ships a `.sha256` file with the
   same name plus that extension. In PowerShell, from the folder with both files:

   ```powershell
   $zip = "TikTokLiveRecorder-vX.Y.Z-win64.zip"
   (Get-FileHash $zip -Algorithm SHA256).Hash.ToLowerInvariant()
   Get-Content "$zip.sha256"
   ```

   The two values must match exactly. A mismatch means the file was changed or
   corrupted — delete it and download again from the official release page.
3. **Verify the signed build provenance (free, no certificate needed).** Every
   release is attested by GitHub Actions with a Sigstore signature that proves
   which repository, commit and workflow produced the zip. Install the
   [GitHub CLI](https://cli.github.com/) and run:

   ```powershell
   gh attestation verify TikTokLiveRecorder-vX.Y.Z-win64.zip --repo fervids/TikTokLiveRecorderStudio
   ```

   The result must say the attestation was verified and show this repository.
   A raw copy of the signed bundle is also attached to the release as
   `release-attestation.sigstore.json`. If verification fails, do not run the file.
4. **Check the publisher, when an Authenticode-signed build is available.**
   Right-click the `.exe` → **Properties → Digital Signatures**. Signed builds
   show `TikTok Live Recorder` as the signer and a valid signature. An *invalid*
   or unexpected signature is a reason to stop. Unsigned builds have no such tab;
   the signed-provenance check above is the substitute.
5. **Read the SmartScreen warning carefully.** An unsigned executable shows
   **"Windows protected your PC — Unknown publisher"**. That warning means the
   file has no code signature; it is not proof of malware, but it is not proof of
   safety either. Removing it requires a paid code-signing certificate, which this
   project does not ship. Do **not** click **Run anyway** unless the URL, the
   checksum, and the attestation all check out above. If you cannot verify the
   file, delete it and [run from source](#optional-run-from-source) instead.

Automatic updates follow the same rules: the app fetches only HTTPS assets from
the official GitHub release, requires a published `.sha256` checksum, hashes the
download as it arrives, and refuses to stage or install anything if the checksum
is missing, names a different asset, or does not match. A release without a
checksum is never installed automatically.

---

## Your first recording

1. **Start the app.** The Studio opens with an empty player and a "Live now" strip.
2. **Add a creator**: type `@username` or a TikTok profile/live URL in the top box and press Enter. Short links work too.
3. **Click the creator's tile** (or **Check live**). If they're live, the preview starts automatically.
4. **Click Record.** The Activity page shows progress in real time.
5. **Click Stop** when you're done. The file is converted to MP4, gets a thumbnail, and appears under **Recordings**.
6. Open **Settings** to change where files are saved, turn on automatic recording, or adjust quality.

> To add many creators, paste one per line/URL and use the **Add account** button, or manage them on the **Accounts** page where you can add notes, tags, and priority.

---

## A tour of the app

| Page | Shortcut | What it's for |
|---|---|---|
| **Studio** | `Alt+1` | Live preview, quality picker, audio, fullscreen, record/stop, live strip, multiview |
| **Accounts** | `Alt+2` | Add/remove creators, notes/tags/priority, per-account auto-record, cookie profiles, drag to reorder |
| **Cookies** | `Alt+3` | Add and manage cookie profiles for restricted streams — secrets are never shown |
| **Recordings** | `Alt+4` | Play, search, trim, optimize, repair, export, reveal, delete |
| **Stats** | `Alt+5` | Viewer charts, sessions, request counters, CSV export |
| **Activity** | `Alt+6` | Live log of checks, recordings, reconnects and errors |
| **Settings** | `Alt+7` | Recording folder, notifications, updates, theme, safety limits |

---

## Playback and trimming

The built-in player has a filmstrip timeline with hover previews and frame stepping at the recording's real frame rate. Scroll to zoom (100–800%), double-click to toggle 200%, drag to pan.

To cut a clip, open **Recordings** (`Alt+4`) and choose **Edit**:

- Drag the in/out handles, or play to a point and use **Mark in** / **Mark out**. The range must be at least 0.1 seconds.
- **Precise** re-encodes for frame-accurate cuts. **Fast** stream-copies and snaps to the nearest keyframe.
- The new clip is saved next to your recordings as `<name>_trim.mp4`. Your original file is never changed.

Other recording tools: **Optimize** makes an MP4 immediately seekable, **Repair** fixes old frozen files with timestamp jumps, **Retention** deletes recordings older than a chosen number of days, and **Export CSV** creates an inventory.

---

## Keyboard shortcuts

| Key | Action |
|---|---|
| `Alt+1` … `Alt+7` | Jump between Studio, Accounts, Cookies, Recordings, Stats, Activity, Settings |
| `Space` | Play / pause |
| `,` / `.` | Previous / next frame |
| `J` / `L` or `Shift+←` / `Shift+→` | Back / forward 1 second |
| `K` | Pause |
| `Home` / `End` | Start / end of recording |
| `+` / `-` | Zoom in / out |
| `0` | Reset zoom to fit |
| `F` | Toggle fill frame |
| `Esc` | Close player |

---

## Settings worth knowing

Everything is editable in the **Settings** page. A few of the most useful options:

| Setting | Default | What it does |
|---|---|---|
| Output folder | `Videos\TikTokRecorder` | Where MP4s, thumbnails and sidecars are saved |
| Poll interval | 90 s | How often creators are checked for going live |
| Auto-record | Off | Record automatically when a tracked account goes live |
| Max concurrent | 9 | How many streams can record at once |
| Quality / encoder | Best / Auto | Preview rendition and video encoder (GPU detected automatically) |
| Min free disk space | 5 GB | Stop recording before the disk fills up |
| Retention | Off | Delete recordings older than N days |
| Notifications | On for go-live/finish/error | Desktop alerts, optional sound and Discord-compatible webhook |
| Theme | Dark | Dark or light |
| Check for updates on startup | On | Alert you when a newer version is published |

The **Settings → Backup** button exports a JSON snapshot of your settings — treat that file as sensitive because it can contain proxy or webhook URLs.

---

## Automatic updates

Installed Windows builds check GitHub Releases once at startup. When a new version is published, a banner appears at the top of the app:

- **Update now** downloads the release, installs it after the app closes, and reopens the app automatically.
- **Later** hides the banner until the next launch.
- **Check for updates** in Settings runs a check on demand; the checkbox beside it turns startup checks off.

Updates never replace files while the app is running, and a recording in progress blocks installation until it finishes. Every update package must have a matching SHA-256 checksum on the release; if verification fails, nothing is extracted or installed. If you're running from source, the banner links to the release page instead.

---

## Privacy and your files

Everything happens on your PC. The local server only listens on `127.0.0.1`, and closing the window stops it. Nothing is uploaded except what you explicitly configure (webhook, Telegram).

Your data lives here:

| Location | Contents |
|---|---|
| `%LOCALAPPDATA%\TikTokLiveRecorder\gui_state.sqlite3` | Accounts, settings and session history |
| `%LOCALAPPDATA%\TikTokLiveRecorder\cookies*.json` | Optional cookie profiles for restricted streams |
| `%LOCALAPPDATA%\TikTokLiveRecorder\updates\` | Downloaded update packages |
| `Videos\TikTokRecorder\` | Recordings, thumbnails and sidecars |

Cookie profiles contain authentication secrets: keep them private and never share them. The app never displays their values, and state backups deliberately leave cookie values out.

---

## Troubleshooting

<details>
<summary><b>"WinError 2" / "ffmpeg was not found"</b></summary>

Preview still works, but recordings stay as raw `.flv` until FFmpeg is available. Install FFmpeg and add its `bin` folder to `PATH`, or set the full path to `ffmpeg.exe` under **Settings → ffmpeg_path**, then restart the app.

</details>

<details>
<summary><b>The app window won't open</b></summary>

The native window needs the WebView2 Runtime, which is preinstalled on most Windows 10/11 systems. Install it from Microsoft if missing. Advanced users can set `TLR_ALLOW_BROWSER_FALLBACK=1` to use an Edge/Chrome app window instead.

</details>

<details>
<summary><b>A recording froze or ran for hours</b></summary>

That's the old timestamp-jump symptom. Open **Recordings → Repair** on that file to re-encode it onto a continuous timeline. New recordings are normalized as they arrive, so this should not happen again.

</details>

<details>
<summary><b>A recording is shorter than the stream</b></summary>

Check **Activity** for reconnects or timestamp jumps. Dead time from a disconnect is removed, so media duration can be shorter than wall-clock time. Footage sent during a hard disconnect cannot be recovered.

</details>

<details>
<summary><b>Live preview freezes</b></summary>

Switch quality (FLV ↔ HLS) and check **Activity** for network errors. A stalled CDN connection makes the player reconnect after about 2.5 seconds.

</details>

<details>
<summary><b>"Captcha required" / country blocked / private stream</b></summary>

Use a VPN, a room ID, or a cookie profile from an account that can see the stream. Add cookies on the **Cookies** page; the Activity log shows the specific reason.

</details>

<details>
<summary><b>Rate-limit warnings or no stream info</b></summary>

Increase the poll interval, keep the rate-limit saver enabled, lower concurrent checks, and avoid repeatedly clicking **Check all** — it has a 65-second cooldown by design.

</details>

---

## For developers

Short version — full implementation notes live in the source:

- **Run from source:** create a Python 3.11+ venv, install `requirements.txt`, then `python gui.py`.
- **Tests:** `.venv\Scripts\python.exe -m unittest discover -s tests -t .` — 524 tests, all passing.
- **Build:** `scripts\build.bat` produces `dist\TikTokLiveRecorder-vX.Y.Z-win64\`, a matching zip, and a `.zip.sha256` checksum file (one-folder PyInstaller build; distribute the whole folder).
- **Sign releases (optional):** add base64 PFX and password as the `SIGNING_CERTIFICATE_BASE64` / `SIGNING_CERT_PASSWORD` repository secrets. CI then Authenticode-signs the executable, which removes the "Unknown publisher" SmartScreen warning. With GitHub CLI installed and authenticated, `scripts\set-signing-secrets.ps1` sets them from a local PFX without printing the secrets. Without a certificate, builds stay unsigned — but CI still attaches free Sigstore build-provenance attestations, which users can verify with `gh attestation verify`.
- **Publish:** bump `pyproject.toml`, `version_info.txt` and `src/utils/enums.py`, commit, then push tag `vX.Y.Z`. CI verifies the checksum, attaches both the zip and its checksum to the GitHub release, and the in-app updater installs only verified packages. Optionally set the `FFMPEG_SHA256` repository variable to pin the FFmpeg bundle used by CI.
- **Code map:** `src/gui/webapp/` holds the loopback-only API (`server.py`), state (`state.py`/`storage.py`), paths (`paths.py`), updater (`updater.py`) and web UI (`web/`). The video trim core is `video_editor.py`.
- **Dependencies:** `curl_cffi` and `requests` for HTTP, `pywebview` for the native WebView2 window, `telethon` for optional Telegram upload, `ffmpeg-python` for legacy conversion helpers.

### FFmpeg discovery

The recorder looks for a usable FFmpeg in this order: `ffmpeg_path` in settings,
`ffmpeg` on `path`, then a bundled or standard installation (including
`imageio-ffmpeg` when present). An explicit setting always wins, which is useful
when several copies are installed. Release zips contain a bundled copy, so a
system-wide install is not required.

### Live preview pipeline

Preview plays the rendition straight from the CDN in WebView2 with HLS/mpegts.js;
recording writes the stream to disk and normalizes timestamps before FFmpeg
converts it to MP4. A missing encoder only affects conversion — preview keeps
working.

---

## Version history

### 7.7.2 — current

- Added one-click automatic updates from GitHub Releases, with a startup check toggle and on-demand check button.
- Updates now require a published SHA-256 checksum and verify every download before installing; releases ship a `.zip.sha256` file.
- CI attaches free Sigstore build-provenance attestations; Authenticode signing is available when a certificate is configured.
- Replaced the "Run anyway" advice with explicit download-verification guidance.

### 7.7.1

- Fixed FLV timestamp jumps from CDN reconnects, mid-stream headers, and frozen previews.
- Added automatic GPU encoder detection and activity-log repair reports.

### Earlier highlights

- Multiview, filmstrip scrubber, cookie profiles in-app, webhooks, retention cleanup, alternate-CDN failover.

---

## Credits and license

Based on [Michele0303/tiktok-live-recorder](https://github.com/Michele0303/tiktok-live-recorder). Released under the [MIT License](LICENSE) — Copyright (c) 2023 Michele.

> **Disclaimer:** Not affiliated with, endorsed by, or connected to TikTok. Use it at your own risk and respect the terms of service of the platforms you access.
