"""Subprocess options that stop a console window flashing in the frozen app.

Release builds are PyInstaller ``windowed`` apps (no console). Windows still
creates a short-lived console for any console child process, such as ffmpeg or
ffprobe, unless the caller asks it not to. That flash looks alarming and makes
a legitimate app resemble malware.

Call sites keep using ``subprocess.run`` / ``subprocess.Popen`` directly (so
existing mocks still work) and only merge in these extra keyword arguments::

    subprocess.run(cmd, **no_window.kwargs())

On non-Windows platforms the helper returns an empty dict.
"""
from __future__ import annotations

import os
import subprocess

__all__ = ["kwargs"]


def kwargs() -> dict:
    """Return subprocess kwargs that suppress a child console on Windows."""
    if os.name != "nt":
        return {}
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = subprocess.SW_HIDE
    return {
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        "startupinfo": info,
    }
