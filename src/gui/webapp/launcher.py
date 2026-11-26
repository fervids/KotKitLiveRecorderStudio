"""Launcher: starts the local API server and opens a native WebView2 window."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import webbrowser
from pathlib import Path

from gui.webapp.server import serve_background


def _edge_path() -> str | None:
    candidates = [
        shutil.which("msedge"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe"),
    ]
    for c in candidates:
        if c and Path(c).exists():
            return c
    return None


def _chrome_path() -> str | None:
    candidates = [
        shutil.which("chrome"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for c in candidates:
        if c and Path(c).exists():
            return c
    return None


def _cleanup_old_profiles(root: Path, keep: Path) -> None:
    """Remove profile folders left behind by earlier launches."""
    cutoff = time.time() - 7 * 24 * 3600
    for path in root.glob("tiktok-live-recorder-ui-*"):
        if path == keep:
            continue
        try:
            if path.is_dir() and path.stat().st_mtime < cutoff:
                shutil.rmtree(path, ignore_errors=True)
        except OSError:
            pass


def launch():
    httpd, port = serve_background("127.0.0.1", 0)
    url = f"http://127.0.0.1:{port}/"
    print(f"[*] TikTok Live Recorder UI running at {url}")
    print("[*] Close the app window to stop the server.")

    # A unique profile per launch guarantees a fresh browser process that stays
    # alive for this window. A shared profile makes Edge/Chrome hand the URL to
    # an existing instance and exit immediately, which would stop the server.
    profile = Path(tempfile.mkdtemp(prefix="tiktok-live-recorder-ui-"))
    _cleanup_old_profiles(profile.parent, profile)

    browser = _edge_path() or _chrome_path()
    proc = None
    if browser:
        args = [
            browser,
            f"--app={url}",
            "--window-size=1480,940",
            f"--user-data-dir={profile}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-background-networking",
            "--autoplay-policy=no-user-gesture-required",
        ]
        try:
            proc = subprocess.Popen(args)
        except Exception as e:
            print(f"[!] Could not open app window ({e}); using default browser.")
            webbrowser.open(url)
    else:
        print("[!] Edge/Chrome not found; opening in your default browser.")
        webbrowser.open(url)

    try:
        if proc is not None:
            proc.wait()
        else:
            while True:
                time.sleep(1)
    except KeyboardInterrupt:
        print("\n[*] Shutting down…")
    finally:
        try:
            from gui.webapp.state import STATE
            STATE.shutdown()
        except Exception:
            pass
        try:
            httpd.shutdown()
        except Exception:
            pass
        try:
            if proc is not None and proc.poll() is None:
                proc.terminate()
        except Exception:
            pass
        try:
            shutil.rmtree(profile, ignore_errors=True)
        except Exception:
            pass


if __name__ == "__main__":
    launch()
