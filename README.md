<div align="center">

<img src="assets/live-recorder-studio-logo.png" alt="Live Recorder Studio" width="120">

# TikTok Live Recorder Studio

*A desktop app for recording TikTok live streams.*

[![Python](https://img.shields.io/badge/PYTHON-3776AB?style=flat&logo=python&logoColor=white)](https://www.python.org/) [![License](https://img.shields.io/badge/LICENSE-MIT-4cb782?style=flat)](LICENSE) [![Release](https://img.shields.io/badge/RELEASE-v7.7.5-0078D4?style=flat)](https://github.com/fervids/TikTokLiveRecorderStudio/releases) [![Tests](https://img.shields.io/badge/TESTS-543-4cb782?style=flat)](tests/) [![Windows](https://img.shields.io/badge/WINDOWS-10%2F11-0078D4?style=flat&logo=windows&logoColor=white)](https://www.microsoft.com/) [![Local only](https://img.shields.io/badge/NETWORK-localhost%20only-5e6ad2?style=flat)](#privacy-and-your-files)

<a href="https://github.com/fervids/TikTokLiveRecorderStudio/releases/latest"><img src="https://img.shields.io/badge/Download-Latest%20release-2ea043?style=for-the-badge&logo=github&logoColor=white" alt="Download the latest release"></a>

**It runs on your own PC. No cloud, no Electron, no browser toolbar.**

</div>

---

## Contents

- [What it does](#what-it-does)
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

## What it does

TikTok Live Recorder Studio keeps an eye on a list of creators, lets you watch their streams in a portrait-style player, and saves the recordings as MP4 files you can play, seek, trim and archive.

- **Watch before you record.** The low-latency preview lets you check a stream first.
- **Record several streams at once**, up to a limit you set.
- **Get MP4s that play properly.** Reconnects and timestamp jumps get fixed while recording, so files don't freeze or claim to run for hours.
- **Trim clips** inside the app. The original recording is never touched.
- **Keep track of stats** like viewers, sessions and recording time.
- **Stay private.** Everything runs on your PC, and the app's server only listens on `127.0.0.1`.
- **Update from inside the app.** Published releases can be downloaded and installed with one click.

There's no signup and no cloud service. The app opens in its own native window, not in a browser tab.

---

## Screenshots

<p align="center"><img src="assets/screenshots/01-studio.png" alt="Studio dashboard" width="720"></p>
<p align="center"><sub>Studio: live preview, watchlist and recording controls</sub></p>

<p align="center"><img src="assets/screenshots/02-accounts.png" alt="Accounts page" width="720"></p>
<p align="center"><sub>Accounts: track creators, add tags, and choose who records automatically</sub></p>

<p align="center"><img src="assets/screenshots/03-recordings.png" alt="Recordings page" width="720"></p>
<p align="center"><sub>Recordings: play, trim, optimize, repair and export finished MP4s</sub></p>

<p align="center"><img src="assets/screenshots/04-settings.png" alt="Settings page" width="720"></p>
<p align="center"><sub>Settings: recording, automation and network options</sub></p>

<p align="center"><img src="assets/screenshots/05-player.png" alt="Recording player" width="720"></p>
<p align="center"><sub>The built-in player: filmstrip scrubbing, frame stepping and zoom</sub></p>

---

## Download and install

### Windows 10/11 (recommended)

1. Click the green **Download Latest release** button above and grab `TikTokLiveRecorder-vX.Y.Z-win64.zip` from GitHub Releases.
2. Extract the zip wherever you like, for example `C:\Tools\TikTokLiveRecorder`. You don't need to install Python.
3. Double-click **`TikTokLiveRecorder.exe`** to start the app.
4. Keep the whole folder together, because the `.exe` needs the `_internal` folder next to it. To uninstall, delete the folder.

> [!WARNING]
> Only download from the official **GitHub Releases** page linked above. Don't
> trust mirrors, ads, or "Download" buttons on other sites. Lookalike pages are
> a common way to spread malware. Read [Verifying downloads](#verifying-downloads)
> before you run the file.

**You'll need:** Windows 10/11 and the WebView2 Runtime. Most Windows systems already have it, and it ships with Edge. Release zips include FFmpeg for conversion, so adding its `bin` folder to `path` is optional. If your build doesn't include it, install [FFmpeg](https://ffmpeg.org/download.html) or set the path to the executable under **Settings → ffmpeg_path**. Paths with spaces are fine.

### Optional: run from source

If you'd rather use Python:

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe gui.py
```

This needs Python 3.11 or newer and starts the same desktop app. A source checkout can check for updates, but automatic installation only works in the packaged Windows build.

---

## Verifying downloads

Fake download buttons and mirror sites are a common way to hand out malware. These checks take a few seconds and confirm that the file you're about to run is the one we published.

1. **Check the source.** The URL in your browser should be
   `github.com/fervids/TikTokLiveRecorderStudio/releases`. If you got here from
   a search ad, a forum link, or a site calling itself an official mirror, go to
   the repository directly instead.
2. **Check the SHA-256 hash.** Every release zip comes with a `.sha256` file that
   has the same name plus that extension. In PowerShell, from the folder that
   holds both files:

   ```powershell
   $zip = "TikTokLiveRecorder-vX.Y.Z-win64.zip"
   (Get-FileHash $zip -Algorithm SHA256).Hash.ToLowerInvariant()
   Get-Content "$zip.sha256"
   ```

   The two values must match exactly. If they don't, the file was changed or
   corrupted. Delete it and download it again from the official release page.
3. **Verify the signed build provenance.** This is free and needs no certificate.
   Every release is attested by GitHub Actions with a Sigstore signature, which
   shows which repository, commit and workflow produced the zip. Install the
   [GitHub CLI](https://cli.github.com/) and run:

   ```powershell
   gh attestation verify TikTokLiveRecorder-vX.Y.Z-win64.zip --repo fervids/TikTokLiveRecorderStudio
   ```

   The output should say the attestation was verified and name this repository.
   A raw copy of the signed bundle is also attached to the release as
   `release-attestation.sigstore.json`. If verification fails, don't run the file.
4. **Check the publisher, if you have an Authenticode-signed build.**
   Right-click the `.exe` and open **Properties → Digital Signatures**. Signed
   builds show `TikTok Live Recorder` as the signer with a valid signature. An
   invalid or unexpected signature means you should stop. Unsigned builds don't
   have this tab, so the provenance check above is your substitute.
5. **Read the SmartScreen warning carefully.** An unsigned executable triggers
   **"Windows protected your PC: Unknown publisher"**. That only means the file
   has no code signature. It isn't proof of malware, but it isn't proof of
   safety either. Getting rid of it takes a paid code-signing certificate, and
   this project doesn't ship one. Don't click **Run anyway** unless the URL, the
   checksum and the attestation all check out. If you can't verify the file,
   delete it and [run from source](#optional-run-from-source) instead.

Automatic updates follow the same rules. The app only fetches HTTPS assets from
the official GitHub release, requires a published `.sha256` checksum, and hashes
the download as it arrives. If the checksum is missing, names a different asset,
or doesn't match, the app won't stage or install anything. A release without a
checksum is never installed automatically.

---

## Your first recording

1. **Start the app.** Studio opens with an empty player and a "Live now" strip.
2. **Add a creator.** Type `@username` or paste a TikTok profile or live URL into the box at the top, then press Enter. Short links work too.
3. **Click the creator's tile** (or **Check live**). If they're live, the preview starts on its own.
4. **Click Record.** The Activity page shows progress as it happens.
5. **Click Stop** when you're done. The file gets converted to MP4, gets a thumbnail, and shows up under **Recordings**.
6. Open **Settings** to change where files are saved, turn on automatic recording, or adjust quality.

> To add a lot of creators at once, paste one per line (or one URL per line) and use **Add account**. You can also manage them on the **Accounts** page, where you can add notes, tags and a priority.

---

## A tour of the app

| Page | Shortcut | What it's for |
|---|---|---|
| **Studio** | `Alt+1` | Live preview, quality picker, audio, fullscreen, record/stop, live strip, multiview |
| **Accounts** | `Alt+2` | Add or remove creators, notes/tags/priority, per-account auto-record, cookie profiles, drag to reorder |
| **Cookies** | `Alt+3` | Add and manage cookie profiles for restricted streams. Secrets are never shown |
| **Recordings** | `Alt+4` | Play, search, trim, optimize, repair, export, reveal, delete |
| **Stats** | `Alt+5` | Viewer charts, sessions, request counters, CSV export |
| **Activity** | `Alt+6` | Live log of checks, recordings, reconnects and errors |
| **Settings** | `Alt+7` | Recording folder, notifications, updates, theme, safety limits |

---

## Playback and trimming

The built-in player has a filmstrip timeline with hover previews, and it steps frame by frame at the recording's real frame rate. Scroll to zoom (100–800%), double-click to toggle 200%, and drag to pan.

To cut a clip, open **Recordings** (`Alt+4`) and choose **Edit**:

- Drag the in and out handles, or play to a point and use **Mark in** / **Mark out**. The range has to be at least 0.1 seconds.
- **Precise** re-encodes for frame-accurate cuts. **Fast** copies the stream and snaps to the nearest keyframe.
- The new clip is saved next to your recordings as `<name>_trim.mp4`. Your original file is never changed.

A few other recording tools:

- **Optimize** makes an MP4 seekable right away.
- **Repair** fixes old frozen files with timestamp jumps.
- **Retention** deletes recordings older than a number of days you choose.
- **Export CSV** creates an inventory of your recordings.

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

You can change everything on the **Settings** page. These are the options you're most likely to care about:

| Setting | Default | What it does |
|---|---|---|
| Output folder | `Videos\TikTokRecorder` | Where MP4s, thumbnails and sidecars are saved |
| Poll interval | 90 s | How often creators are checked for going live |
| Auto-record | Off | Records automatically when a tracked account goes live |
| Max concurrent | 9 | How many streams can record at once |
| Quality / encoder | Best / Auto | Preview rendition and video encoder (GPU is detected automatically) |
| Min free disk space | 5 GB | Stops recording before the disk fills up |
| Retention | Off | Deletes recordings older than N days |
| Notifications | On for go-live/finish/error | Desktop alerts, with optional sound and a Discord-compatible webhook |
| Theme | Dark | Dark or light |
| Check for updates on startup | On | Alerts you when a newer version is published |

The **Settings → Backup** button exports your settings as a JSON file. Treat that file as sensitive, since it can contain proxy or webhook URLs.

---

## Automatic updates

Installed Windows builds check GitHub Releases once at startup. When a new version is out, a banner appears at the top of the app:

- **Update now** downloads the release, installs it after the app closes, and reopens the app for you.
- **Later** hides the banner until the next launch.
- **Check for updates** in Settings runs a check whenever you want. The checkbox next to it turns startup checks off.

Updates never replace files while the app is running, and a recording in progress blocks installation until it finishes. Every update package needs a matching SHA-256 checksum on the release. If verification fails, nothing is extracted or installed. If you're running from source, the banner links to the release page instead.

---

## Privacy and your files

Everything happens on your PC. The local server only listens on `127.0.0.1`, and closing the window stops it. Nothing gets uploaded unless you set it up yourself (webhook, Telegram).

Your data lives here:

| Location | Contents |
|---|---|
| `%LOCALAPPDATA%\TikTokLiveRecorder\gui_state.sqlite3` | Accounts, settings and session history |
| `%LOCALAPPDATA%\TikTokLiveRecorder\cookies*.json` | Optional cookie profiles for restricted streams |
| `%LOCALAPPDATA%\TikTokLiveRecorder\updates\` | Downloaded update packages |
| `Videos\TikTokRecorder\` | Recordings, thumbnails and sidecars |

Cookie profiles contain login secrets, so keep them private and never share them. The app never displays their values, and state backups leave cookie values out on purpose.

---

## Troubleshooting

<details>
<summary><b>"WinError 2" / "ffmpeg was not found"</b></summary>

Preview still works, but recordings stay as raw `.flv` files until FFmpeg is available. Install FFmpeg and add its `bin` folder to your `PATH`, or set the full path to `ffmpeg.exe` under **Settings → ffmpeg_path**. Then restart the app.

</details>

<details>
<summary><b>The app window won't open</b></summary>

The native window needs the WebView2 Runtime. Most Windows 10/11 systems already have it. If yours doesn't, install it from Microsoft. If the native window still cannot open, the app automatically opens an Edge/Chrome app window instead; set `TLR_ALLOW_BROWSER_FALLBACK=0` to opt out.

If the app appears to do nothing after extracting a downloaded zip, Windows may have marked the extracted DLLs as blocked. This usually shows up as `Failed to resolve Python.Runtime.Loader.Initialize` in the log. After verifying the zip with the steps in [Verifying downloads](#verifying-downloads), you can remove the block:

```powershell
Get-ChildItem "C:\Path\To\TikTokLiveRecorder-vX.Y.Z-win64" -Recurse -File | Unblock-File
```

The automatic browser fallback means this unblocking step is optional.

</details>

<details>
<summary><b>A recording froze or ran for hours</b></summary>

That's the old timestamp-jump problem. Open **Recordings → Repair** on the file to re-encode it onto a continuous timeline. New recordings are fixed as they come in, so it shouldn't happen again.

</details>

<details>
<summary><b>A recording is shorter than the stream</b></summary>

Look at **Activity** for reconnects or timestamp jumps. Dead time from a disconnect gets removed, so the video can be shorter than the actual stream. Footage that was sent during a hard disconnect can't be recovered.

</details>

<details>
<summary><b>Live preview freezes</b></summary>

Switch the quality (FLV ↔ HLS) and check **Activity** for network errors. If the CDN connection stalls, the player reconnects after about 2.5 seconds.

</details>

<details>
<summary><b>"Captcha required" / country blocked / private stream</b></summary>

Try a VPN, a room ID, or a cookie profile from an account that can see the stream. Add cookies on the **Cookies** page. The Activity log tells you the specific reason.

</details>

<details>
<summary><b>Rate-limit warnings or no stream info</b></summary>

Raise the poll interval, keep the rate-limit saver on, and lower the number of concurrent checks. Try not to click **Check all** over and over. It has a 65-second cooldown on purpose.

</details>

---

## For developers

This is the short version. The source has the full notes.

- **Run from source:** create a Python 3.11+ venv, install `requirements.txt`, then run `python gui.py`.
- **Tests:** `.venv\Scripts\python.exe -m unittest discover -s tests -t .` runs all 543 tests, and they all pass.
- **Build:** `scripts\build.bat` produces `dist\TikTokLiveRecorder-vX.Y.Z-win64\`, a matching zip, and a `.zip.sha256` checksum file. It's a one-folder PyInstaller build, so distribute the whole folder.
- **Sign releases (optional):** add the base64 PFX and its password as the `SIGNING_CERTIFICATE_BASE64` and `SIGNING_CERT_PASSWORD` repository secrets. CI will then Authenticode-sign the executable, which removes the "Unknown publisher" SmartScreen warning. If you have the GitHub CLI installed and signed in, `scripts\set-signing-secrets.ps1` sets the secrets from a local PFX without printing them. Without a certificate, builds stay unsigned, but CI still attaches free Sigstore build-provenance attestations that users can check with `gh attestation verify`.
- **Publish:** bump the version in `pyproject.toml`, `version_info.txt` and `src/utils/enums.py`, commit, then push the tag `vX.Y.Z`. CI verifies the checksum and attaches both the zip and its checksum to the GitHub release. The in-app updater only installs verified packages. You can also set the `FFMPEG_SHA256` repository variable to pin the FFmpeg bundle CI uses.
- **Code map:** `src/gui/webapp/` holds the loopback-only API (`server.py`), state (`state.py`/`storage.py`), paths (`paths.py`), the updater (`updater.py`) and the web UI (`web/`). The video trim core is `video_editor.py`.
- **Dependencies:** `curl_cffi` and `requests` for HTTP, `pywebview` for the native WebView2 window, `telethon` for optional Telegram upload, and `ffmpeg-python` for legacy conversion helpers.

### FFmpeg discovery

The recorder looks for a usable FFmpeg in this order: `ffmpeg_path` in settings, `ffmpeg` on `path`, then a bundled or standard installation (including `imageio-ffmpeg` if it's present). An explicit setting always wins, which helps when you have several copies installed. Release zips include a bundled copy, so you don't need a system-wide install.

### Live preview pipeline

The preview plays the rendition straight from the CDN in WebView2 using HLS/mpegts.js. Recording writes the stream to disk and normalizes the timestamps before FFmpeg converts it to MP4. If no encoder is available, only conversion is affected. Preview keeps working.

---

## Version history

### 7.7.5 (current)

- Added a branded "Starting Studio…" screen and a server-readiness check, so the app no longer shows a "127.0.0.1 refused to connect" page on a slow first launch.

### 7.7.4

- Fixed automatic updates: GitHub now serves release assets from a different CDN host, which the updater rejected during checksum verification. Updates install again.

### 7.7.3

- Fixed the brief console/terminal window that flashed whenever FFmpeg or FFprobe ran; all helper processes now launch without a console in the windowed app.
- Added a browser-window fallback for machines where the native WebView2 window cannot open.

### 7.7.2

- Added one-click automatic updates from GitHub Releases, with a startup-check toggle and a button to check on demand.
- Updates now need a published SHA-256 checksum, and every download is verified before it's installed. Releases ship a `.zip.sha256` file.
- CI attaches free Sigstore build-provenance attestations. Authenticode signing is available when a certificate is configured.
- Replaced the old "Run anyway" advice with clear download-verification steps.

### 7.7.1

- Fixed FLV timestamp jumps caused by CDN reconnects and mid-stream headers, and fixed frozen previews.
- Added automatic GPU encoder detection and repair reports in the activity log.

### Earlier highlights

- Multiview, the filmstrip scrubber, in-app cookie profiles, webhooks, retention cleanup, and alternate-CDN failover.

---

## Credits and license

Based on [Michele0303/tiktok-live-recorder](https://github.com/Michele0303/tiktok-live-recorder). Released under the [MIT License](LICENSE). Copyright (c) 2023 Michele.

> **Disclaimer:** This project isn't affiliated with, endorsed by, or connected to TikTok. Use it at your own risk, and respect the terms of service of the platforms you access.