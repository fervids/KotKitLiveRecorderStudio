"""GitHub Releases update checker and one-click updater.

The app is shipped as a portable PyInstaller *onedir* folder. Releases publish a
single ``TikTokLiveRecorder-vX.Y.Z-win64.zip`` asset, so an update is just:

1. ask ``/releases/latest`` for the newest tag, zip and matching ``.sha256``
   checksum asset,
2. stream the zip into the per-user app-data folder while hashing it,
3. refuse to stage anything unless the digest matches the published checksum,
   every archive entry passes a containment check, and the host is allow-listed,
4. hand off to a detached Windows batch helper that waits for this process to
   exit, copies the staged files over the installed folder and relaunches it.

Nothing is written into the installed folder while the app is running, and the
update source is always HTTPS with the asset host verified. A release without a
checksum file is never installable: an unsigned, unverifiable package is exactly
how a fake "update" can deliver malware. Source checkouts can check for updates
but cannot replace themselves, so ``can_install`` is false outside a frozen
build.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests

from gui.webapp.paths import APP_DATA_DIR, ensure_app_data_dir
from utils.enums import Info
from utils.logger_manager import logger

__all__ = ["UPDATER", "UpdateManager", "is_newer_version", "parse_version"]

REPO = "fervids/TikTokLiveRecorderStudio"
API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_URL = f"https://github.com/{REPO}/releases"
EXE_NAME = "TikTokLiveRecorder.exe"
ASSET_RE = re.compile(r"^TikTokLiveRecorder-v\d+\.\d+\.\d+-win64\.zip$", re.I)
CHECKSUM_ASSET_RE = re.compile(
    r"^TikTokLiveRecorder-v\d+\.\d+\.\d+-win64\.zip\.sha256$", re.I
)
PACKAGE_RE = re.compile(r"^TikTokLiveRecorder-v\d+\.\d+\.\d+-win64$", re.I)
VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$", re.I)
# Only these entries may appear at the root of a release archive. Everything
# else must live under the versioned package folder or ``_internal``.
SAFE_TOP_LEVEL = frozenset({
    "_internal",
    EXE_NAME,
    "LICENSE",
    "FFMPEG-LICENSE.txt",
    "FFMPG-LICENSE",
    "README.md",
    "live-recorder-studio-logo.png",
    "live-recorder-studio-logo.svg",
})

UPDATE_DIR = APP_DATA_DIR / "updates"
STAGING_DIR = UPDATE_DIR / "staging"
PART_PATH = UPDATE_DIR / "release.zip.part"
BATCH_PATH = UPDATE_DIR / "apply-update.bat"
LOG_PATH = UPDATE_DIR / "updater.log"

CHECK_TIMEOUT = (5, 12)
DOWNLOAD_TIMEOUT = (10, 60)
CHUNK_BYTES = 64 * 1024
MAX_ASSET_BYTES = 300 * 1024 * 1024
MAX_CHECKSUM_BYTES = 8 * 1024
CHECK_COOLDOWN_S = 60

# GitHub release assets redirect to one of their own CDN hosts. Both names
# occur in the wild (the newer releases use release-assets.githubusercontent.com).
_ALLOWED_HOSTS = {
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "github-releases.githubusercontent.com",
}
_INACTIVE_STATES = {"idle", "up_to_date", "unavailable", "error", "available"}


def parse_version(value) -> tuple[int, int, int] | None:
    """Return ``(major, minor, patch)`` for ``vX.Y.Z`` / ``X.Y.Z``."""
    match = VERSION_RE.match(str(value or "").strip())
    if not match:
        return None
    return tuple(int(part) for part in match.groups())


def is_newer_version(candidate, current) -> bool:
    """True when ``candidate`` is a strictly newer release than ``current``."""
    new = parse_version(candidate)
    old = parse_version(current)
    if new is None or old is None:
        return False
    return new > old


class UpdateManager:
    """Small thread-safe state machine shared by the API and the UI."""

    def __init__(self):
        self._lock = threading.RLock()
        self._status = self._blank_status()
        self._last_check = 0.0
        self._package: Path | None = None
        self._restarting = False
        self._private_url = ""
        self._private_checksum_url = ""

    # -------------------------------------------------------------- status
    @staticmethod
    def _blank_status() -> dict:
        return {
            "state": "idle",
            "version": str(Info.VERSION),
            "available": False,
            "latest": "",
            "tag": "",
            "notes": "",
            "url": RELEASES_URL,
            "asset": "",
            "size": 0,
            "published_at": "",
            "progress": 0,
            "can_install": bool(getattr(sys, "frozen", False)),
            "error": "",
        }

    def status(self) -> dict:
        with self._lock:
            result = dict(self._status)
        result["version"] = str(Info.VERSION)
        result["can_install"] = bool(getattr(sys, "frozen", False))
        return result

    def _set(self, **changes):
        with self._lock:
            self._status.update(changes)
            snapshot = dict(self._status)
        self._broadcast("update_status", {"update": snapshot})
        return snapshot

    @staticmethod
    def _broadcast(kind: str, payload: dict):
        """Notify SSE subscribers. Imported lazily to avoid an import cycle."""
        try:
            from gui.webapp.state import STATE

            STATE.broadcast(kind, payload)
        except Exception as exc:  # a UI notification must never break an update
            logger.warning("Update notification failed: %s", exc)

    @staticmethod
    def _save_last_check() -> None:
        try:
            from gui.webapp.state import STATE

            with STATE.lock:
                STATE.settings["update_last_check"] = datetime.now(timezone.utc).isoformat()
                STATE.save()
        except Exception as exc:
            logger.warning("Could not persist last update check: %s", exc)

    @staticmethod
    def _recordings_active() -> bool:
        try:
            from gui.webapp.state import STATE

            return any(job.is_running() for job in STATE.jobs.values())
        except Exception:
            return False

    @staticmethod
    def _allowed_url(url: str) -> bool:
        """Only HTTPS downloads from GitHub's own hosts are ever requested."""
        parsed = urlparse(str(url or ""))
        return parsed.scheme == "https" and parsed.hostname in _ALLOWED_HOSTS

    @classmethod
    def _find_asset(cls, data: dict, pattern: re.Pattern) -> dict | None:
        """Pick the single HTTPS release asset matching ``pattern``."""
        for item in data.get("assets") or []:
            if (
                isinstance(item, dict)
                and pattern.match(str(item.get("name") or ""))
                and cls._allowed_url(item.get("browser_download_url"))
            ):
                return item
        return None

    @staticmethod
    def parse_checksum(text: str, asset_name: str) -> str:
        """Parse a ``sha256sum``-style line and return the expected digest.

        Both ``<hash>  <name>`` (what the build produces) and a bare hash are
        accepted. The name must match the package we are about to install so a
        checksum file for a different asset can never authorize this download.
        """
        fields = text.strip().split()
        if not fields:
            raise ValueError("Checksum file is empty")
        digest = fields[0]
        name = asset_name if len(fields) == 1 else fields[-1].lstrip("*")
        if not DIGEST_RE.fullmatch(digest):
            raise ValueError("Checksum file does not contain a SHA-256 digest")
        if name != asset_name:
            raise ValueError("Checksum file names a different release asset")
        return digest.lower()

    @staticmethod
    def _download_checksum(url: str, asset_name: str) -> str:
        """Fetch and validate the published checksum for ``asset_name``."""
        if not UpdateManager._allowed_url(url):
            raise ValueError("Checksum URL is not an allowed HTTPS host")
        with requests.get(url, timeout=CHECK_TIMEOUT) as response:
            response.raise_for_status()
            if urlparse(response.url).hostname not in _ALLOWED_HOSTS:
                raise ValueError("Checksum came from an unexpected host")
            raw = response.content
        if not raw or len(raw) > MAX_CHECKSUM_BYTES:
            raise ValueError("Checksum file has an unexpected size")
        return UpdateManager.parse_checksum(raw.decode("ascii"), asset_name)

    # --------------------------------------------------------------- check
    def check(self, current=None, force=False) -> dict:
        """Query GitHub once (optionally throttled) and return the new status."""
        current = str(current or Info.VERSION)
        now = time.monotonic()
        if not force and now - self._last_check < CHECK_COOLDOWN_S:
            return self.status()
        if self._status["state"] in ("downloading", "staging", "ready", "restarting"):
            return self.status()

        self._last_check = now
        status = self._set(state="checking", error="", progress=0, version=current)
        try:
            response = requests.get(
                API_URL,
                timeout=CHECK_TIMEOUT,
                headers={
                    "Accept": "application/vnd.github+json",
                    "User-Agent": "TikTokLiveRecorder-Studio",
                },
            )
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict):
                raise ValueError("Unexpected release response")

            tag = str(data.get("tag_name") or "").strip()
            latest = parse_version(tag)
            if latest is None:
                raise ValueError("Release tag is not a version number")

            asset = self._find_asset(data, ASSET_RE)
            checksum_asset = self._find_asset(data, CHECKSUM_ASSET_RE)
            newest = is_newer_version(tag, current)
            base = {
                "latest": ".".join(str(n) for n in latest),
                "tag": tag,
                "notes": str(data.get("body") or "")[:4000],
                "published_at": str(data.get("published_at") or ""),
                "url": str(data.get("html_url") or RELEASES_URL),
                "asset": str(asset.get("name") or "") if asset else "",
                "size": int(asset.get("size") or 0) if asset else 0,
                "download_url": str(asset.get("browser_download_url") or "") if asset else "",
                "checksum_url": (
                    str(checksum_asset.get("browser_download_url") or "")
                    if checksum_asset else ""
                ),
                "version": current,
            }
            # Direct asset URLs are kept private: the UI only needs the release
            # page, and nothing unauthenticated should be handed to the browser.
            with self._lock:
                self._private_url = base.pop("download_url")
                self._private_checksum_url = base.pop("checksum_url")
            self._save_last_check()

            if not newest:
                self._set(state="up_to_date", available=False, progress=100, **base)
                return self.status()
            if not asset:
                self._set(
                    state="unavailable",
                    available=True,
                    error="No Windows package was attached to the release.",
                    **base,
                )
                return self.status()
            if not checksum_asset:
                self._set(
                    state="unavailable",
                    available=False,
                    error=(
                        "The release has no published SHA-256 checksum, so it "
                        "cannot be installed safely. Download it manually only "
                        "from the official release page."
                    ),
                    **base,
                )
                return self.status()

            self._set(state="available", available=True, progress=0, **base)
            self._broadcast("update_available", {"update": self.status()})
            return self.status()
        except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
            logger.warning("Update check failed: %s", exc)
            return self._set(
                state="error", error="Could not check for updates. Try again later."
            )

    def start_check(self, current=None, force=True) -> dict:
        if self._status["state"] in ("downloading", "staging", "ready", "restarting"):
            return self.status()
        threading.Thread(
            target=self.check, args=(current, force), daemon=True, name="update-check"
        ).start()
        return self.status()

    # ------------------------------------------------------------- install
    def start_install(self, current=None) -> dict:
        """Begin a background download + stage. Only frozen builds can apply it."""
        with self._lock:
            state = self._status["state"]
            if state in ("downloading", "staging", "ready", "restarting"):
                return dict(self._status)
        if not getattr(sys, "frozen", False):
            return self._set(
                state="error",
                error="Automatic updates work in the installed Windows app only.",
            )
        if (
            not self._status["available"]
            or not self._status["asset"]
            or not self._private_checksum_url
        ):
            return self._set(
                state="error",
                error="No verified update is ready to install.",
            )
        if self._recordings_active():
            return self._set(
                state="available",
                error="Stop active recordings before installing an update.",
            )
        threading.Thread(
            target=self._install_worker, args=(current,), daemon=True, name="update-install"
        ).start()
        return self._set(state="downloading", progress=0, error="")

    def _install_worker(self, current=None) -> None:
        url = getattr(self, "_private_url", "")
        checksum_url = getattr(self, "_private_checksum_url", "")
        asset_name = str(self._status.get("asset") or "")
        try:
            if (
                not self._allowed_url(url)
                or not self._allowed_url(checksum_url)
                or not asset_name
            ):
                raise ValueError("Release metadata is incomplete or not HTTPS")
            ensure_app_data_dir()
            UPDATE_DIR.mkdir(parents=True, exist_ok=True)

            self._set(state="downloading", progress=0, error="")
            expected_digest = self._download_checksum(checksum_url, asset_name)

            expected = int(self._status.get("size") or 0)
            written = 0
            digest = hashlib.sha256()
            with requests.get(url, stream=True, timeout=DOWNLOAD_TIMEOUT) as response:
                response.raise_for_status()
                if urlparse(response.url).hostname not in _ALLOWED_HOSTS:
                    raise ValueError("Update asset came from an unexpected host")
                with PART_PATH.open("wb") as handle:
                    for chunk in response.iter_content(CHUNK_BYTES):
                        if not chunk:
                            continue
                        written += len(chunk)
                        if written > MAX_ASSET_BYTES:
                            raise ValueError("Update package is too large")
                        digest.update(chunk)
                        handle.write(chunk)
            if written == 0:
                raise ValueError("Update package is empty")
            if expected and written != expected:
                raise ValueError("Update package size does not match the release")
            if not hmac.compare_digest(digest.hexdigest(), expected_digest):
                raise ValueError("Update package failed SHA-256 verification")

            self._set(state="staging", progress=92)
            package = self._stage(PART_PATH)
            self._package = package
            self._set(state="ready", progress=100)
            self._broadcast("update_ready", {"update": self.status()})
            logger.info("Update %s staged at %s", self._status.get("latest"), package)
            # One click is enough: hand off automatically once the UI has had a
            # moment to show the "ready" banner.
            threading.Timer(3.0, self.request_restart).start()
        except Exception as exc:
            logger.warning("Update installation failed: %s", exc)
            # Never leave an unverified archive behind where a later run or a
            # local process could pick it up as trusted.
            PART_PATH.unlink(missing_ok=True)
            self._set(
                state="error",
                error="Download failed verification. Nothing was installed.",
            )

    @staticmethod
    def _stage(archive: Path) -> Path:
        """Validate and extract a release zip; return its package root."""
        if STAGING_DIR.exists():
            shutil.rmtree(STAGING_DIR, ignore_errors=True)
        STAGING_DIR.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(archive) as bundle:
            for info in bundle.infolist():
                name = info.filename
                parts = name.replace("\\", "/").split("/")
                if (
                    not name
                    or name.startswith(("/", "\\"))
                    or re.match(r"^[A-Za-z]:", name)
                    or ".." in parts
                    or "\x00" in name
                ):
                    raise ValueError("Unsafe path in update archive")
                if stat.S_ISLNK(info.external_attr >> 16):
                    raise ValueError("Update archive contains a symbolic link")
                top = parts[0]
                if top not in SAFE_TOP_LEVEL and not PACKAGE_RE.match(top):
                    raise ValueError("Unexpected entry in update archive")
                if len(parts) > 1 and top != "_internal" and not PACKAGE_RE.match(top):
                    raise ValueError("Unexpected nested entry in update archive")
            bundle.extractall(STAGING_DIR)

        roots = [
            path for path in STAGING_DIR.iterdir()
            if path.is_dir() and PACKAGE_RE.match(path.name)
        ]
        if len(roots) == 1 and (roots[0] / EXE_NAME).is_file():
            return roots[0]
        if (STAGING_DIR / EXE_NAME).is_file():
            return STAGING_DIR
        raise ValueError("Update archive does not contain the application")

    # ------------------------------------------------------------- restart
    def request_restart(self) -> dict:
        """Launch the detached swap helper and exit so files can be replaced."""
        with self._lock:
            if self._restarting or self._status["state"] != "ready":
                return dict(self._status)
            package = self._package
            self._restarting = True
        if package is None or not package.is_dir():
            self._restarting = False
            return self._set(state="error", error="Staged update is missing. Try again.")
        if self._recordings_active():
            self._restarting = False
            return self._set(
                state="ready",
                error="A recording is still running. Use Restart when it finishes.",
            )
        if os.name != "nt":
            self._restarting = False
            return self._set(state="error", error="Automatic restart needs Windows.")

        target = Path(sys.executable).resolve().parent
        exe = target / EXE_NAME
        if not exe.is_file():
            self._restarting = False
            return self._set(state="error", error="Installed application was not found.")

        try:
            ensure_app_data_dir()
            UPDATE_DIR.mkdir(parents=True, exist_ok=True)
            BATCH_PATH.write_text(
                self._batch_script(target, package, exe, os.getpid()),
                encoding="utf-8",
            )
            flags = 0x00000008 | 0x08000000  # DETACHED_PROCESS | CREATE_NO_WINDOW
            subprocess.Popen(
                ["cmd", "/c", str(BATCH_PATH)],
                cwd=str(target),
                creationflags=flags,
                close_fds=True,
            )
        except Exception as exc:
            self._restarting = False
            logger.warning("Could not start update helper: %s", exc)
            return self._set(state="error", error="Could not start the updater.")

        self._set(state="restarting", progress=100)
        logger.info("Update helper started; exiting for file replacement.")
        threading.Timer(2.0, lambda: os._exit(0)).start()
        return self.status()

    @staticmethod
    def _batch_script(target: Path, package: Path, exe: Path, pid: int) -> str:
        """Build a tiny cmd helper that swaps files after this process exits.

        robocopy is part of Windows 10/11 and copies over a running executable
        once its process is gone; a separate cmd process does not hold a lock on
        the old EXE. The script deletes itself when finished.
        """
        return (
            "@echo off\r\n"
            "setlocal\r\n"
            f'set "TARGET={target}"\r\n'
            f'set "STAGING={package}"\r\n'
            f'set "EXE={exe}"\r\n'
            f"set \"PID={int(pid)}\"\r\n"
            ":wait\r\n"
            'tasklist /FI "PID eq %PID%" /NH | findstr /R /C:" *%PID% " >nul\r\n'
            "if not errorlevel 1 (\r\n"
            "  ping -n 2 127.0.0.1 >nul\r\n"
            "  goto wait\r\n"
            ")\r\n"
            "ping -n 2 127.0.0.1 >nul\r\n"
            f'robocopy "%STAGING%" "%TARGET%" /E /R:5 /W:1 /NFL /NDL /NJH /NJS /NP > "{LOG_PATH}" 2>&1\r\n'
            'start "" "%EXE%"\r\n'
            'del "%~f0" >nul 2>&1\r\n'
        )


UPDATER = UpdateManager()
