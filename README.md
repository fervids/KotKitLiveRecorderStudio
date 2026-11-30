<div align="center">

<img src="assets/live-recorder-studio-logo.png" alt="Live Recorder Studio" width="120">

# TikTok Live Recorder Studio

*A desktop app for recording TikTok live streams. Made by one person, for people who actually watch them.*

[![Python](https://img.shields.io/badge/PYTHON-3776AB?style=flat&logo=python&logoColor=white)](https://www.python.org/) [![License](https://img.shields.io/badge/LICENSE-MIT-4cb782?style=flat)](LICENSE) [![Release](https://img.shields.io/badge/RELEASE-v7.7.6-0078D4?style=flat)](https://github.com/fervids/TikTokLiveRecorderStudio/releases) [![Tests](https://img.shields.io/badge/TESTS-522-4cb782?style=flat)](tests/) [![Windows](https://img.shields.io/badge/WINDOWS-10%2F11-0078D4?style=flat&logo=windows&logoColor=white)](https://www.microsoft.com/) [![Local only](https://img.shields.io/badge/NETWORK-localhost%20only-5e6ad2?style=flat)](#privacy-and-your-files)

<a href="https://github.com/fervids/TikTokLiveRecorderStudio/releases/latest"><img src="https://img.shields.io/badge/Download-Latest%20release-2ea043?style=for-the-badge&logo=github&logoColor=white" alt="Download the latest release"></a>

**It all runs on your own PC. No cloud, no Electron, no browser toolbar getting in the way.**

</div>

<h3 align="center">Build status</h3>

<p align="center">
  <a href="https://github.com/fervids/TikTokLiveRecorderStudio/releases/latest"><img src="https://img.shields.io/badge/WINDOWS-PRODUCTION%20READY-2ea043?style=for-the-badge&logo=windows&logoColor=white" alt="Windows: Production ready"></a>
  <img src="https://img.shields.io/badge/ANDROID-BETA%20NOT%20OUT-f2c94c?style=for-the-badge&logo=android&logoColor=white" alt="Android: Beta not released yet">
</p>
<p align="center"><sub>🪟 Windows build is production ready · 🤖 Android beta hasn't been released yet, <a href="#android-beta">beta testers wanted</a></sub></p>

---

## Contents

- [Why I made this](#why-i-made-this)
- [What it does](#what-it-does)
- [Android beta](#android-beta)
- [Screenshots](#screenshots)
- [Download and install](#download-and-install)
- [Verifying downloads](#verifying-downloads)
- [Your first recording](#your-first-recording)
- [A tour of the app](#a-tour-of-the-app)
- [Playback and trimming](#playback-and-trimming)
- [Keyboard shortcuts](#keyboard-shortcuts)
- [Settings worth knowing](#settings-worth-knowing)
- [Update notifications](#update-notifications)
- [Privacy and your files](#privacy-and-your-files)
- [Troubleshooting](#troubleshooting)
- [For developers](#for-developers)
- [Version history](#version-history)
- [Community](#community)
- [Credits and license](#credits-and-license)

---

## Why I made this

I wanted to save streams without signing up for another service or handing my viewing habits to somebody else's server. So I built a small tool that does one job and stays out of the way. It's still just me maintaining it, which means features land when I have time and bug reports come straight to me. That's the trade-off with indie software, and I think it's a fair one.

---

## What it does

Here's the gist. Add the creators you care about and the app keeps an eye on them. When one goes live, you can watch in a portrait-style player and save it as a plain MP4. After that you can play it back, scrub around, trim out the bits you don't want, or just leave it where it is.

- **Look before you record.** The preview has low latency, so you can see what's actually happening before you hit record.
- **Record more than one stream at a time.** Up to whatever limit you pick.
- **Get files that actually play.** Reconnects and timestamp jumps are handled while recording, so you don't end up with a frozen video that claims to be six hours long.
- **Trim clips without worry.** Your original recording is never touched.
- **See your numbers.** Viewers, sessions and recording time are all tracked.
- **Keep it private.** Everything stays on your PC, and the app's server only listens on `127.0.0.1`.
- **Update alerts.** You'll get a small "New update" notice with a link to the latest release page.

No account, no cloud, no browser tab. It opens in its own window like a normal app.

---

## Android beta

The Android build is still in progress, and the beta hasn't been released yet. I'm hoping to put it out soon, and I'm looking for a few people to try it on their own devices and tell me where it falls over once it's available.

If you'd like to be a beta tester when it releases:

- Open an [issue](https://github.com/fervids/TikTokLiveRecorderStudio/issues) to say you're interested, and include your phone model and Android version
- Once the beta is out, I'll follow up there with how to get the build
- When you've tried it, tell me what happened — screenshots and screen recordings help more than you'd think
- Crashes, weird layouts, things that only happen on a tablet, all of it is useful

You don't need to be a developer. If you can say what you expected and what actually happened, that's enough. I read every report myself, so it might take me a day or two to get back to you.

---

## Screenshots

<p align="center"><img src="assets/screenshots/01-studio.png" alt="Studio dashboard" width="720"></p>
<p align="center"><sub>Studio: live preview, watchlist and recording controls</sub></p>

<p align="center"><img src="assets/screenshots/02-accounts.png" alt="Accounts page" width="720"></p>
<p align="center"><sub>Accounts: track creators, add tags, and pick who records automatically</sub></p>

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
2. Unzip it anywhere you like, for example `C:\Tools\TikTokLiveRecorder`. You don't need to install Python.
3. Double-click **`TikTokLiveRecorder.exe`** and you're in.
4. Leave the folder as it is. The `.exe` needs the `_internal` folder sitting next to it. To uninstall, just delete the folder.

> [!WARNING]
> Only download from the official **GitHub Releases** page linked above. Skip
> mirrors, ads, and "Download" buttons on other sites, because lookalike pages
> are a common way to spread malware. Take a minute to read
> [Verifying downloads](#verifying-downloads) before you run the file.

**What you need:** Windows 10/11 and the WebView2 Runtime. Most Windows systems already have it, since it comes with Edge. Release zips include FFmpeg for conversion, so adding its `bin` folder to `PATH` is optional. If your build doesn't have it, install [FFmpeg](https://ffmpeg.org/download.html) or point the app at it under **Settings → ffmpeg_path**. Paths with spaces are fine.

### Optional: run from source

If you'd rather use Python:

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe gui.py
```

You'll need Python 3.11 or newer. It starts the same desktop app. A source checkout can check for updates too, and the banner links to the release page.

---

## Verifying downloads

Fake download buttons and mirror sites are a common way to hand out malware. The checks below take a few seconds and confirm that the file you're about to run is the one that was actually published.

1. **Check where you are.** The URL in your browser should be
   `github.com/fervids/TikTokLiveRecorderStudio/releases`. If you got here from
   a search ad, a forum link, or a site that calls itself an official mirror,
   go to the repository directly instead.
2. **Check the SHA-256 hash.** Every release zip comes with a `.sha256` file that
   has the same name plus that extension. In PowerShell, from the folder that
   holds both files:

   ```powershell
   $zip = "TikTokLiveRecorder-vX.Y.Z-win64.zip"
   (Get-FileHash $zip -Algorithm SHA256).Hash.ToLowerInvariant()
   Get-Content "$zip.sha256"
   ```

   The two values have to match exactly. If they don't, the file was changed or
   corrupted. Delete it and download it again from the official release page.
3. **Verify the signed build provenance.** This one's free and needs no
   certificate. Every release is attested by GitHub Actions with a Sigstore
   signature, which shows which repository, commit and workflow produced the
   zip. Install the [GitHub CLI](https://cli.github.com/) and run:

   ```powershell
   gh attestation verify TikTokLiveRecorder-vX.Y.Z-win64.zip --repo fervids/TikTokLiveRecorderStudio
   ```

   The output should say the attestation was verified and name this repository.
   A raw copy of the signed bundle is also attached to the release as
   `release-attestation.sigstore.json`. If verification fails, don't run the file.
4. **Check the publisher, if you have an Authenticode-signed build.**
   Right-click the `.exe` and open **Properties → Digital Signatures**. Signed
   builds show `TikTok Live Recorder` as the signer with a valid signature. If
   the signature is invalid or the name is unexpected, stop. Unsigned builds
   don't have this tab, so the provenance check above is your substitute.
5. **Take the SmartScreen warning seriously.** An unsigned executable triggers
   **"Windows protected your PC: Unknown publisher"**. That only means the file
   has no code signature. It isn't proof of malware, but it isn't proof of
   safety either. Making it go away takes a paid code-signing certificate, and
   this project doesn't have one. Don't click **Run anyway** unless the URL, the
   checksum and the attestation all check out. If you can't verify the file,
   delete it and [run from source](#optional-run-from-source) instead.

The in-app update check only reads GitHub's public release info over HTTPS. It
never downloads or installs anything by itself. The notice just opens the
release page in your browser so you can verify and install it yourself.

---

## Your first recording

1. **Start the app.** Studio opens with an empty player and a "Live now" strip.
2. **Add a creator.** Type `@username`, or paste a TikTok profile or live URL, into the box at the top and press Enter. Short links work too.
3. **Click the creator's tile** (or **Check live**). If they're live, the preview starts by itself.
4. **Click Record.** The Activity page shows what's happening as it happens.
5. **Click Stop** when you've got what you need. The file is converted to MP4, gets a thumbnail, and appears under **Recordings**.
6. Open **Settings** to change where files are saved, turn on automatic recording, or adjust the quality.

> Adding a lot of creators? Paste one per line (or one URL per line) and use **Add account**. You can also manage them on the **Accounts** page, where you can add notes, tags and a priority.

---

## A tour of the app

Here's where everything lives.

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

The built-in player has a filmstrip timeline with hover previews, and it steps frame by frame at the recording's real frame rate. Scroll to zoom (100–800%), double-click to jump to 200% and back, and drag to pan around.

To cut a clip, open **Recordings** (`Alt+4`) and choose **Edit**:

- Drag the in and out handles, or play to a spot and use **Mark in** / **Mark out**. The range has to be at least 0.1 seconds.
- **Precise** re-encodes, which gives you frame-accurate cuts. **Fast** copies the stream instead and snaps to the nearest keyframe.
- The new clip is saved next to your recordings as `<name>_trim.mp4`. Your original file is never changed.

A few other tools live on the same page:

- **Optimize** makes an MP4 seekable right away.
- **Repair** fixes old frozen files with timestamp jumps.
- **Retention** deletes recordings older than a number of days you choose.
- **Export CSV** gives you an inventory of your recordings.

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

Everything is on the **Settings** page. These are the options most people end up touching:

| Setting | Default | What it does |
|---|---|---|
| Output folder | `Videos\TikTokRecorder` | Where MP4s, thumbnails and sidecars are saved |
| Poll interval | 90 s | How often creators are checked for going live |
| Auto-record | Off | Records automatically when a tracked account goes live |
| Max concurrent | 9 | How many streams can record at once |
| Quality / encoder | Best / Auto | Preview rendition and video encoder (your GPU is detected automatically) |
| Min free disk space | 5 GB | Stops recording before the disk fills up |
| Retention | Off | Deletes recordings older than N days |
| Notifications | On for go-live/finish/error | Desktop alerts, with optional sound and a Discord-compatible webhook |
| Theme | Dark | Dark or light |
| Check for updates on startup | On | Lets you know when a newer version is out |

**Settings → Backup** exports your settings as a JSON file. Be careful with it, since it can contain proxy or webhook URLs.

---

## Update notifications

The app checks GitHub Releases once at startup. If a newer version exists, a banner appears at the top:

> **New update: vX.Y.Z** · [Open release]

- **Open release** takes you straight to the newest release page in your browser. Download and install from there. The app never changes its own files.
- **Later** hides the banner until the next launch.
- **Check for updates** in Settings runs a check on demand; the checkbox next to it turns startup checks off.

---

## Privacy and your files

Everything happens on your PC. The local server only listens on `127.0.0.1`, and closing the window shuts it down. Nothing is uploaded unless you set it up yourself (a webhook or Telegram, for example).

Here's where your data lives:

| Location | Contents |
|---|---|
| `%LOCALAPPDATA%\TikTokLiveRecorder\gui_state.sqlite3` | Accounts, settings and session history |
| `%LOCALAPPDATA%\TikTokLiveRecorder\cookies*.json` | Optional cookie profiles for restricted streams |
| `Videos\TikTokRecorder\` | Recordings, thumbnails and sidecars |

Cookie profiles contain login secrets, so keep them to yourself. The app never shows their values, and backups leave them out on purpose.

---

## Troubleshooting

<details>
<summary><b>"WinError 2" / "ffmpeg was not found"</b></summary>

Preview still works, but recordings stay as raw `.flv` files until FFmpeg is available. Install FFmpeg and add its `bin` folder to your `PATH`, or put the full path to `ffmpeg.exe` under **Settings → ffmpeg_path**. Then restart the app.

</details>

<details>
<summary><b>The app window won't open</b></summary>

The native window needs the WebView2 Runtime. Most Windows 10/11 systems have it already. If yours doesn't, install it from Microsoft. If the native window still can't open, the app falls back to an Edge/Chrome app window on its own. If you'd rather it didn't, set `TLR_ALLOW_BROWSER_FALLBACK=0`.

If the app seems to do nothing after you extract a downloaded zip, Windows may have blocked the extracted DLLs. You'll usually see `Failed to resolve Python.Runtime.Loader.Initialize` in the log when that happens. Once you've verified the zip using [Verifying downloads](#verifying-downloads), you can lift the block like this:

```powershell
Get-ChildItem "C:\Path\To\TikTokLiveRecorder-vX.Y.Z-win64" -Recurse -File | Unblock-File
```

Thanks to the browser fallback, this step is optional.

</details>

<details>
<summary><b>A recording froze or ran for hours</b></summary>

That's the old timestamp-jump bug. Open **Recordings → Repair** on the file to re-encode it onto a continuous timeline. New recordings are fixed as they come in, so it shouldn't happen again.

</details>

<details>
<summary><b>A recording is shorter than the stream</b></summary>

Check **Activity** for reconnects or timestamp jumps. Dead time from a disconnect is cut out, so the video can come out shorter than the real stream. Anything sent during a hard disconnect can't be recovered.

</details>

<details>
<summary><b>Live preview freezes</b></summary>

Try switching the quality (FLV ↔ HLS) and look at **Activity** for network errors. If the CDN connection stalls, the player reconnects after about 2.5 seconds.

</details>

<details>
<summary><b>"Captcha required" / country blocked / private stream</b></summary>

Try a VPN, a room ID, or a cookie profile from an account that can see the stream. You can add cookies on the **Cookies** page. The Activity log will tell you the exact reason.

</details>

<details>
<summary><b>Rate-limit warnings or no stream info</b></summary>

Raise the poll interval, keep the rate-limit saver on, and lower the number of concurrent checks. Try not to click **Check all** over and over. It has a 65-second cooldown on purpose.

</details>

---

## For developers

Here's the short version. The source has all the details.

- **Run from source:** create a Python 3.11+ venv, install `requirements.txt`, then run `python gui.py`.
- **Tests:** `.venv\Scripts\python.exe -m unittest discover -s tests -t .` runs all 522 tests, and they all pass.
- **Build:** `scripts\build.bat` produces `dist\TikTokLiveRecorder-vX.Y.Z-win64\`, a matching zip, and a `.zip.sha256` checksum file. It's a one-folder PyInstaller build, so distribute the whole folder.
- **Sign releases (optional):** add the base64 PFX and its password as the `SIGNING_CERTIFICATE_BASE64` and `SIGNING_CERT_PASSWORD` repository secrets. CI will then Authenticode-sign the executable, which gets rid of the "Unknown publisher" SmartScreen warning. If you have the GitHub CLI installed and signed in, `scripts\set-signing-secrets.ps1` sets the secrets from a local PFX without printing them. Without a certificate, builds stay unsigned, but CI still attaches free Sigstore build-provenance attestations that people can check with `gh attestation verify`.
- **Publish:** bump the version in `pyproject.toml`, `version_info.txt` and `src/utils/enums.py`, commit, then push the tag `vX.Y.Z`. CI verifies the checksum and attaches both the zip and its checksum to the GitHub release. The in-app checker only links people to that page. You can also set the `FFMPEG_SHA256` repository variable to pin the FFmpeg bundle that CI uses.
- **Code map:** `src/gui/webapp/` holds the loopback-only API (`server.py`), state (`state.py`/`storage.py`), paths (`paths.py`), the updater (`updater.py`) and the web UI (`web/`). The video trim core is `video_editor.py`.
- **Dependencies:** `curl_cffi` and `requests` for HTTP, `pywebview` for the native WebView2 window, `telethon` for optional Telegram upload, and `ffmpeg-python` for legacy conversion helpers.

### FFmpeg discovery

The recorder looks for a usable FFmpeg in this order: `ffmpeg_path` in settings, `ffmpeg` on `PATH`, then a bundled or standard installation (including `imageio-ffmpeg` if it's there). An explicit setting always wins, which is handy when you have several copies installed. Release zips come with a bundled copy, so you don't need a system-wide install.

### Live preview pipeline

The preview plays the rendition straight from the CDN in WebView2 using HLS/mpegts.js. Recording writes the stream to disk and normalizes the timestamps before FFmpeg converts it to MP4. If no encoder is available, only conversion is affected. Preview keeps working.

---

## Version history

### 7.7.6 (current)

- Simplified update checks to a "New update: vX.Y.Z" notice with an **Open release** link. The app no longer downloads, verifies or installs updates by itself.

### 7.7.5

- Added a branded "Starting Studio…" screen and a server-readiness check. On a slow first launch, the app no longer shows a "127.0.0.1 refused to connect" page.

### 7.7.4

- Fixed automatic updates. GitHub now serves release assets from a different CDN host, and the updater was rejecting it during checksum verification. Updates install again.

### 7.7.3

- Fixed the console window that flashed briefly whenever FFmpeg or FFprobe ran. All helper processes now start without a console in the windowed app.
- Added a browser-window fallback for machines where the native WebView2 window can't open.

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

## Community

It's just me behind this project, so thanks for being here. Bug reports, feature ideas and pull requests all go in [GitHub Issues](https://github.com/fervids/TikTokLiveRecorderStudio/issues).

- [Contributing guide](CONTRIBUTING.md)
- [Code of conduct](CODE_OF_CONDUCT.md)
- [Security policy](SECURITY.md)
- [Android beta](#android-beta), if you want to be a beta tester when it releases

---

## Credits and license

Based on [Michele0303/tiktok-live-recorder](https://github.com/Michele0303/tiktok-live-recorder). Released under the [MIT License](LICENSE). Copyright (c) 2023 Michele.

> **Disclaimer:** This project isn't affiliated with, endorsed by, or connected to TikTok. Use it at your own risk, and respect the terms of service of the platforms you access.