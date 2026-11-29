"""Locate a usable ffmpeg/ffprobe binary for every call site.

A bare ``ffmpeg`` command fails on Windows with ``WinError 2`` when the app is
started without ffmpeg on PATH (double-clicking ``gui.py``, a scheduled task,
etc.), even when a perfectly good copy ships inside the app, the venv, or a
package manager install.  Keeping discovery in one place means every recorder,
preview, trim and health check agrees on which binary exists, and callers can
turn the cryptic OSError into an actionable message.

Explicitly configured paths are *always* honoured verbatim: users may point at
a custom build, and tests pass fake paths and stub ``subprocess``.  Discovery
only substitutes a binary when the default ``ffmpeg`` name cannot be found.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Iterator

DEFAULT_FFMPEG = "ffmpeg"
DEFAULT_FFPROBE = "ffprobe"

#: Human-readable, actionable guidance shared by every conversion failure.
MISSING_FFMPEG_MESSAGE = (
    "ffmpeg was not found on PATH or in a bundled/standard install location. "
    "Install FFmpeg (https://ffmpeg.org/download.html) and add its bin folder "
    "to PATH, or set ffmpeg_path in Settings to the full path of ffmpeg.exe. "
    "The raw .flv capture is kept until ffmpeg is available."
)

_EXE_NAMES = ("ffmpeg.exe", "ffmpeg") if os.name == "nt" else ("ffmpeg",)


def _is_default_name(raw: str) -> bool:
    """True for the canonical ffmpeg command names (not explicit paths).

    Settings commonly contains ``ffmpeg.exe`` instead of ``ffmpeg``; both must
    get the same bundled/standard-location fallback or WinError 2 returns.
    """
    lowered = raw.lower() if os.name == "nt" else raw
    return lowered in ("ffmpeg", "ffmpeg.exe")


def _is_explicit_path(raw: str) -> bool:
    """True for an absolute path, a relative path, or a Windows drive path.

    A plain command name such as ``ffmpeg`` or ``ffmpeg-test`` is *not* a path;
    it must be looked up on PATH.  ``C:/bin/ffmpeg.exe`` and ``bin\\ffmpeg.exe``
    are paths and must be preserved exactly as configured.
    """
    return (
        os.path.isabs(raw)
        or "/" in raw
        or "\\" in raw
        or (len(raw) >= 2 and raw[1] == ":")
    )


def _env_path(variable: str, *parts: str) -> Path | None:
    value = os.environ.get(variable, "").strip()
    return Path(value, *parts) if value else None


def _roots() -> list[Path]:
    roots: list[Path] = []
    # In a frozen build, PyInstaller's contents dir holds the bundled ffmpeg;
    # search it before generic locations (explicit user paths still win in
    # resolve_ffmpeg, which returns those unchanged).
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            roots.append(Path(meipass))
    source_root = Path(__file__).resolve().parents[2]  # .../src/utils/ffmpeg.py
    appdata = _env_path("LOCALAPPDATA")
    program_files = _env_path("ProgramFiles")
    program_files_x86 = _env_path("ProgramFiles(x86)")
    candidates = [
        source_root,
        Path.cwd(),
        _env_path("TIKTOK_RECORDER_DATA_DIR"),
        appdata / "TikTokLiveRecorder" if appdata else None,
        appdata / "Microsoft" / "WinGet" / "Packages" if appdata else None,
        _env_path("USERPROFILE", "scoop", "current", "bin"),
        program_files / "ffmpeg" / "bin" if program_files else None,
        program_files_x86 / "ffmpeg" / "bin" if program_files_x86 else None,
        _env_path("ProgramData", "chocolatey", "bin"),
    ]
    for path in candidates:
        if path is not None:
            roots.append(path)
    return roots


def _candidates() -> Iterator[str]:
    """Yield paths of likely ffmpeg binaries that actually exist on disk."""
    seen: set[str] = set()

    def add(path: str | Path) -> Iterator[str]:
        try:
            candidate = Path(path)
            if not candidate.is_file():
                return
            if os.name != "nt" and not os.access(candidate, os.X_OK):
                return
            key = str(candidate.resolve())
        except (OSError, ValueError):
            key = str(path)
        if key in seen:
            return
        seen.add(key)
        yield str(path)

    # Explicit environment overrides and imageio-ffmpeg's vendored binary.
    for variable in ("IMAGEIO_FFMPEG_EXE", "FFMPEG_BINARY"):
        value = os.environ.get(variable, "").strip()
        if value:
            yield from add(value)
    try:
        import imageio_ffmpeg  # optional dependency; never required

        vendored = imageio_ffmpeg.get_ffmpeg_exe()
        if vendored:
            yield from add(vendored)
    except Exception:
        pass

    # Well-known install locations: app/source root, venv, package managers.
    for root in _roots():
        bases = (
            root,
            root / "bin",
            root / "Scripts",  # Windows venv
            root / ".venv" / "Scripts",
            root / ".venv" / "bin",
        )
        for base in bases:
            for name in _EXE_NAMES:
                yield from add(base / name)

    # WinGet keeps binaries under <package id>/<version>/bin, where the package
    # id does not necessarily start with "ffmpeg" (e.g. Gyan.FFmpeg_...).
    appdata = _env_path("LOCALAPPDATA")
    if appdata is not None:
        packages = appdata / "Microsoft" / "WinGet" / "Packages"
        patterns = ("*/*/bin/ffmpeg.exe", "ffmpeg*/**/ffmpeg.exe", "*/**/ffmpeg.exe")
        matches: list[Path] = []
        for pattern in patterns:
            try:
                matches.extend(sorted(packages.glob(pattern))[:20])
            except OSError:
                pass
        for match in matches[:20]:
            yield from add(match)


def resolve_ffmpeg(configured: str | None = None) -> str:
    """Return the ffmpeg executable to use.

    * A configured path (absolute or relative) is returned unchanged.
    * A configured bare command is returned from PATH when present, otherwise
      unchanged so the caller's error handling still describes what was asked.
    * The default ``ffmpeg`` is replaced by a discovered binary when it is not
      on PATH but a known install location contains one.
    """
    raw = str(configured or "").strip() or DEFAULT_FFMPEG
    if _is_explicit_path(raw):
        return raw
    found = shutil.which(raw)
    if found:
        return found
    if not _is_default_name(raw):
        return raw
    for candidate in _candidates():
        return candidate
    # Keep the configured spelling so a later failure still names what the
    # user asked for (e.g. "ffmpeg.exe" rather than silently "ffmpeg").
    return raw


def _sibling_probe(ffmpeg_path: str) -> str:
    """Return the ffprobe path beside *ffmpeg_path* without rewriting separators."""
    name = Path(ffmpeg_path).name
    if "ffprobe" in name.lower():
        return ffmpeg_path
    prefix = ffmpeg_path[: len(ffmpeg_path) - len(name)] if name else ffmpeg_path
    suffix = Path(name).suffix
    return f"{prefix}ffprobe{suffix}"


def resolve_ffprobe(ffmpeg_path: str | None = None) -> str:
    """Derive the matching ffprobe executable next to *ffmpeg_path*.

    Explicit paths keep the historical sibling-name behaviour even when the
    file does not exist (tests stub subprocess).  A default/bare ffmpeg falls
    back to ``ffprobe`` on PATH; a vendored binary without a sibling probe
    (imageio-ffmpeg) also resolves to ``ffprobe`` on PATH.
    """
    raw = str(ffmpeg_path or "").strip() or DEFAULT_FFMPEG
    if _is_explicit_path(raw):
        # Keep the caller's separators/spelling verbatim (Path would rewrite
        # "C:/bin/..." into "C:\\bin\\...", breaking exact-match callers).
        return _sibling_probe(raw)

    ffmpeg = resolve_ffmpeg(raw)
    if ffmpeg != DEFAULT_FFMPEG:
        probe = _sibling_probe(ffmpeg)
        if Path(probe).is_file():
            return probe
    return shutil.which(DEFAULT_FFPROBE) or DEFAULT_FFPROBE


def is_ffmpeg_available(configured: str | None = None) -> bool:
    """True when ffmpeg can actually be launched by the configured name/path."""
    raw = str(configured or "").strip() or DEFAULT_FFMPEG
    if _is_explicit_path(raw):
        try:
            path = Path(raw)
            return path.is_file() and (os.name != "posix" or os.access(path, os.X_OK))
        except OSError:
            return False
    if shutil.which(raw):
        return True
    # Only canonical ffmpeg command names get the bundled/standard-location
    # fallback; a custom bare name is the user's explicit choice and must fail
    # loudly rather than silently substituting a different binary.
    if _is_default_name(raw):
        for candidate in _candidates():
            return True
    return False
