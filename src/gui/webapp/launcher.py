"""Launcher: start the local API server and open a native Edge/Chrome app window."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
import webbrowser
from pathlib import Path

from gui.webapp.server import serve_background
from utils.logger_manager import logger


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


def _open_default_browser(url: str) -> bool:
    """Open the URL in the registered default browser; report real failure."""
    try:
        return bool(webbrowser.open(url))
    except Exception as exc:
        logger.warning("Default browser could not be opened: %s", exc)
        return False


def _shutdown(httpd, proc, profile: Path | None) -> None:
    """Release state, HTTP server, browser process and temp profile.

    Every failure is logged rather than silently swallowed, and one failed
    step never prevents the remaining cleanup steps from running.
    """
    try:
        from gui.webapp.state import STATE

        shutdown = getattr(STATE, "shutdown", None)
        if callable(shutdown):
            shutdown()
    except Exception as exc:
        logger.warning("State shutdown failed: %s", exc)

    try:
        httpd.shutdown()
    except Exception as exc:
        logger.warning("HTTP server shutdown failed: %s", exc)
    try:
        httpd.server_close()
    except Exception as exc:
        logger.warning("HTTP server socket close failed: %s", exc)

    try:
        if proc is not None and proc.poll() is None:
            proc.terminate()
    except Exception as exc:
        logger.warning("Browser process termination failed: %s", exc)

    try:
        if profile is not None and profile.exists():
            shutil.rmtree(profile, ignore_errors=True)
    except Exception as exc:
        logger.warning("Browser profile cleanup failed: %s", exc)


def launch() -> int:
    """Start state + server, open the window, and block until it closes.

    Returns 0 on normal shutdown. A nonzero ``SystemExit`` is raised when the
    UI cannot be opened, so both ``gui.py`` and the console-script entry point
    report a real failure instead of hanging with no visible window.
    """
    from gui.webapp.state import STATE

    # Start the state store/scheduler *before* the server can accept requests.
    try:
        start = getattr(STATE, "start", None)
        if callable(start):
            start()
    except Exception as exc:
        logger.error("Failed to start application state: %s", exc)
        raise SystemExit(1) from exc

    try:
        httpd, port = serve_background("127.0.0.1", 0)
    except Exception as exc:
        logger.error("Could not start the local server: %s", exc)
        raise SystemExit(1) from exc

    url = f"http://127.0.0.1:{port}/"
    print(f"[*] TikTok Live Recorder UI running at {url}")
    print("[*] Close the app window to stop the server.")

    exit_code = 0
    profile: Path | None = None
    proc = None
    opened = False

    try:
        # A unique profile per launch guarantees a fresh browser process that
        # stays alive for this window. A shared profile makes Edge/Chrome hand
        # the URL to an existing instance and exit immediately, which would
        # stop the server.
        try:
            profile = Path(tempfile.mkdtemp(prefix="tiktok-live-recorder-ui-"))
            _cleanup_old_profiles(profile.parent, profile)
        except OSError as exc:
            logger.warning("Could not create browser profile (%s).", exc)

        browser = _edge_path() or _chrome_path()
        if browser and profile is not None:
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
                opened = True
            except Exception as exc:
                logger.warning("Could not open app window (%s); using default browser.", exc)
                opened = _open_default_browser(url)
        else:
            print("[!] Edge/Chrome not found; opening in your default browser.")
            opened = _open_default_browser(url)

        if not opened:
            # Never sit in an infinite loop with no UI to close.
            print(f"[!] Could not open a browser window. Open this URL manually: {url}")
            exit_code = 1
        else:
            try:
                if proc is not None:
                    proc.wait()
                else:
                    while True:
                        time.sleep(1)
            except KeyboardInterrupt:
                print("\n[*] Shutting down…")
    finally:
        _shutdown(httpd, proc, profile)

    if exit_code:
        raise SystemExit(exit_code)
    return 0


if __name__ == "__main__":
    launch()
