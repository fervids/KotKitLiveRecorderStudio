"""Detect a working hardware H.264 encoder and build ffmpeg arguments.

The build shipped with ffmpeg usually exposes several encoders, but only the
ones whose driver is actually installed will run. We probe with a tiny encode
once and cache the result.
"""
from __future__ import annotations

import subprocess
from functools import lru_cache

from utils.ffmpeg import resolve_ffmpeg
from utils.no_window import kwargs as _no_window_kwargs

_CANDIDATES = ("h264_nvenc", "h264_qsv", "h264_amf", "h264_mf", "libx264")


@lru_cache(maxsize=8)
def detect_encoder(ffmpeg_path: str = "ffmpeg") -> str:
    """Return the first working encoder; "auto" resolves to GPU when possible."""
    # Probe the binary the caller would actually run: a bare "ffmpeg" may be a
    # bundled binary discovered outside PATH.  The cache key stays the original
    # argument so equivalent configurations share one probe result.
    binary = resolve_ffmpeg(ffmpeg_path)
    for encoder in _CANDIDATES:
        try:
            proc = subprocess.run(
                [
                    binary or "ffmpeg", "-hide_banner", "-loglevel", "error",
                    # NVENC rejects frames below ~128px, so use a realistic size.
                    "-f", "lavfi", "-i", "testsrc=size=320x240:rate=30", "-t", "1",
                    "-c:v", encoder, "-f", "null", "-",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=20,
                **_no_window_kwargs(),
            )
            if proc.returncode == 0:
                return encoder
        except Exception:
            continue
    return "libx264"


def resolve_encoder(choice: str, ffmpeg_path: str = "ffmpeg") -> str:
    """Resolve an explicit encoder choice or "auto" to a concrete encoder."""
    if choice and choice != "auto":
        return str(choice)
    return detect_encoder(ffmpeg_path or "ffmpeg")


def encoder_args(encoder: str, bitrate: str | None = None, crf: int = 23) -> list[str]:
    """ffmpeg arguments for quality-controlled encoding with the chosen encoder."""
    if encoder == "h264_nvenc":
        if bitrate:
            return ["-c:v", "h264_nvenc", "-preset", "p4", "-b:v", bitrate]
        return ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", str(crf)]
    if encoder == "h264_qsv":
        if bitrate:
            return ["-c:v", "h264_qsv", "-preset", "medium", "-b:v", bitrate]
        return ["-c:v", "h264_qsv", "-preset", "medium", "-global_quality", str(crf)]
    if encoder == "h264_amf":
        if bitrate:
            return ["-c:v", "h264_amf", "-quality", "balanced", "-b:v", bitrate]
        return [
            "-c:v", "h264_amf", "-quality", "balanced", "-rc", "cqp",
            "-qp", str(crf),
        ]
    if encoder == "h264_mf":
        return ["-c:v", "h264_mf", "-b:v", bitrate or "4M"]
    if bitrate:
        return ["-c:v", "libx264", "-preset", "veryfast", "-b:v", bitrate]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf)]
