"""Local HTTP API + static file server for the web UI."""
from __future__ import annotations

import json
import csv
import io
import math
import mimetypes
import os
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from gui.webapp.state import (
    STATE,
    _cookie_profile,
    read_cookie_profiles,
    cookie_profiles_public,
    add_cookie_profile,
    update_cookie_profile,
    delete_cookie_profile,
    unlink_recording_sidecars,
)
from gui.webapp import stream as stream_mod
from utils.enums import Info
from utils.request_metrics import snapshot as request_snapshot, reset as reset_request_metrics

# The in-app video editor is an optional companion module. Keep the import
# tolerant so the API module still loads if that file is not installed yet;
# tests replace these names with fakes rather than running ffmpeg.
try:
    from gui.webapp.video_editor import JOBS, probe_video, trim_clip, TrimError
except Exception:  # pragma: no cover - only when the editor module is absent
    JOBS = None

    class TrimError(Exception):
        """Fallback error type while video_editor is unavailable."""

    def probe_video(path, ffmpeg_path="ffmpeg"):
        return None

    def trim_clip(*args, **kwargs):
        raise TrimError("Video editor is unavailable")


WEB_DIR = Path(__file__).resolve().parent / "web"
VERSION = str(Info.VERSION)

# Requests with a body are bounded: an unbounded (or negative) Content-Length
# makes rfile.read() block forever or exhaust memory.
MAX_BODY_BYTES = 1024 * 1024
_EXPORT_KINDS = ("summary", "sessions", "samples")


class _RequestError(Exception):
    """A client error that must be returned verbatim (no internal details)."""

    def __init__(self, message: str, code: int = 400):
        super().__init__(message)
        self.message = message
        self.code = code


def _coerce_setting_number(data: dict, current: dict, key: str, default,
                           minimum: float, maximum: float | None = None,
                           integer: bool = True):
    """Validate one numeric setting, returning a clamped int/float.

    Raises ``_RequestError`` for non-numeric input so callers can reject the
    whole settings payload before touching STATE.settings.
    """
    raw = data[key] if key in data else current.get(key, default)
    if raw is None or raw == "":
        raw = default
    if isinstance(raw, bool):
        raise _RequestError(f"{key} must be a number")
    try:
        value = int(raw) if integer else float(raw)
    except (TypeError, ValueError, OverflowError):
        raise _RequestError(f"{key} must be a number")
    if isinstance(value, float) and not math.isfinite(value):
        raise _RequestError(f"{key} must be a number")
    value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


def _json_bytes(obj) -> bytes:
    return json.dumps(obj, default=str).encode("utf-8")


# ---- Human-like request settings -------------------------------------------
# Validation rules for the settings exposed by the "Human-like requests" card.
# All of these have sane defaults registered in state.DEFAULT_SETTINGS, so
# existing users see no behaviour change unless they explicitly opt in.
_HUMAN_KEYS = (
    "fingerprint_profile", "locale", "http2_enabled", "tls_version",
    "request_timeout_s", "min_request_gap_ms", "gap_jitter_ms",
    "jitter_profile", "jitter_cv", "jitter_min_s", "jitter_max_s",
    "phase_spread", "scheduler_tick_s", "respect_retry_after",
    "adaptive_enabled", "max_detect_delay_s", "human_window_enabled",
)
_HUMAN_CHOICES = {
    "fingerprint_profile": ("chrome136",),
    "tls_version": ("auto", "1.2", "1.3"),
    "jitter_profile": ("lognormal", "uniform"),
}
_HUMAN_NUMBERS = {
    # key: (minimum, maximum, must be an integer)
    "request_timeout_s": (1, 120, False),
    "min_request_gap_ms": (0, 5000, True),
    "gap_jitter_ms": (0, 5000, True),
    "jitter_cv": (0, 2, False),
    "jitter_min_s": (0, 300, False),
    "jitter_max_s": (0, 3600, False),
    "scheduler_tick_s": (1, 120, True),
    "max_detect_delay_s": (65, 600, False),
}
_HUMAN_BOOLS = (
    "http2_enabled", "phase_spread", "respect_retry_after",
    "adaptive_enabled", "human_window_enabled",
)
_LOCALE_RE = re.compile(r"^[A-Za-z]{2}-[A-Za-z]{2}$")


def _validate_human_settings(data: dict, settings: dict) -> str | None:
    """Validate/normalise new request settings found in an incoming payload.

    Returns an error message when a value is invalid, otherwise ``None``.
    Numeric values are coerced in place on ``data`` so the normal settings
    loop stores canonical ints/floats. Only keys actually supplied are
    checked; cross-field checks fall back to the current (defaulted) values.
    """
    for key, value in list(data.items()):
        if key in _HUMAN_CHOICES:
            choices = _HUMAN_CHOICES[key]
            if not isinstance(value, str) or value not in choices:
                return f"{key} must be one of: {', '.join(choices)}"
        elif key == "locale":
            if not isinstance(value, str) or not _LOCALE_RE.fullmatch(value):
                return "locale must be in xx-YY format (e.g. en-US)"
        elif key in _HUMAN_NUMBERS:
            low, high, integer = _HUMAN_NUMBERS[key]
            if isinstance(value, bool) or not isinstance(value, (int, float, str)):
                return f"{key} must be a number"
            try:
                number = int(value) if integer else float(value)
            except (TypeError, ValueError):
                return f"{key} must be a number"
            if not (low <= number <= high):
                return f"{key} must be between {low} and {high}"
            data[key] = number
        elif key in _HUMAN_BOOLS:
            if not isinstance(value, bool):
                return f"{key} must be a boolean"
    if "jitter_max_s" in data or "jitter_min_s" in data:
        max_s = data.get("jitter_max_s", settings.get("jitter_max_s", 25))
        min_s = data.get("jitter_min_s", settings.get("jitter_min_s", 3))
        if max_s < min_s:
            return "jitter_max_s must be greater than or equal to jitter_min_s"
    return None


# ---- In-app video editor ----------------------------------------------------
_VIDEO_MODES = ("precise", "fast")
_VIDEO_NAME_RE = re.compile(r"^[A-Za-z0-9 _.-]+$")
_VIDEO_MAX_NAME = 80
_VIDEO_MIN_CLIP = 0.1
_VIDEO_DURATION_TOLERANCE = 1.0
_VIDEO_MAX_COLLISIONS = 99
# Only recognised video extensions are replaced; dots inside names (dates,
# session timestamps) are part of the stem and must be preserved.
_VIDEO_STRIPPED_EXTENSIONS = (
    ".mov", ".avi", ".mkv", ".webm", ".flv", ".m4v", ".wmv",
    ".mpg", ".mpeg", ".ts", ".3gp",
)


def _video_number(value, field: str) -> float:
    """Accept a finite real number only (JSON booleans are not numbers)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _RequestError(f"{field} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise _RequestError(f"{field} must be a finite number")
    return number


def _video_duration(raw) -> float | None:
    """Read seconds from probe_video's result, whatever shape it returns."""
    if isinstance(raw, dict):
        raw = raw.get("duration")
        if isinstance(raw, dict):
            raw = raw.get("duration")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    value = float(raw)
    return value if math.isfinite(value) and value > 0 else None


def _video_output_name(raw, source: Path) -> str:
    """Build a safe output basename, defaulting to ``<source stem>_trim``."""
    if raw is None:
        stem = f"{source.stem}_trim"
    else:
        if not isinstance(raw, str):
            raise _RequestError("name must be a string")
        stem = raw.strip()
        if not stem:
            raise _RequestError("name must not be empty")
        if len(stem) > _VIDEO_MAX_NAME:
            raise _RequestError(f"name must be at most {_VIDEO_MAX_NAME} characters")
        if not _VIDEO_NAME_RE.fullmatch(stem):
            raise _RequestError(
                "name may only contain letters, digits, spaces, dots, dashes and underscores"
            )
        if stem.startswith("."):
            raise _RequestError("name must not start with a dot")
        # Replace a known video extension; other dots belong to the name.
        if not stem.lower().endswith(".mp4"):
            lower = stem.lower()
            if any(lower.endswith(ext) for ext in _VIDEO_STRIPPED_EXTENSIONS):
                stem = stem[: stem.rfind(".")]
            stem = stem.rstrip(".")
            if not stem:
                raise _RequestError("name must not be empty")
    name = stem[:-4] + ".mp4" if stem.lower().endswith(".mp4") else stem + ".mp4"
    if len(name) > _VIDEO_MAX_NAME:
        raise _RequestError(f"name must be at most {_VIDEO_MAX_NAME} characters")
    if name.lower() == source.name.lower():
        raise _RequestError("name must differ from the source recording")
    return name


def _video_output_path(folder: Path, name: str) -> tuple[Path, str]:
    """Pick a free output name, appending -2, -3, … on collision."""
    stem = name[:-4]
    for index in range(1, _VIDEO_MAX_COLLISIONS + 1):
        candidate = f"{stem}.mp4" if index == 1 else f"{stem}-{index}.mp4"
        path = folder / candidate
        if not path.exists():
            return path, candidate
    raise _RequestError("Could not find a free output name")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "TikTokRecorderUI"

    # ------------------------------------------------------------- utilities
    def log_message(self, fmt, *args):  # silence noisy request logs
        return

    def _send(self, code: int, body: bytes, ctype="application/json", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _json(self, obj, code=200):
        self._send(code, _json_bytes(obj))

    def _error(self, message: str, code=400):
        self._json({"error": message}, code)

    def _origin_allowed(self, origin: str) -> bool:
        """Only the page served by this very server may mutate state."""
        try:
            parsed = urlparse(origin.strip())
            if parsed.scheme != "http" or parsed.username or parsed.password:
                return False
            if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
                return False
            host = (parsed.hostname or "").lower()
            # A server bound on ::1 is still reached through loopback names.
            if host not in ("127.0.0.1", "localhost", "::1"):
                return False
            if parsed.port != self.server.server_address[1]:
                return False
        except (TypeError, ValueError):
            return False
        return True

    def _read_body_bytes(self) -> bytes:
        """Read a validated body once (also used by handlers that ignore it)."""
        cached = getattr(self, "_cached_body", None)
        if cached is not None:
            return cached
        transfer = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in transfer:
            raise _RequestError("Length Required", 411)
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            self._cached_body = b""
            return b""
        try:
            length = int(raw_length.strip())
        except (AttributeError, TypeError, ValueError):
            raise _RequestError("Invalid Content-Length")
        if length < 0:
            raise _RequestError("Invalid Content-Length")
        if length > MAX_BODY_BYTES:
            raise _RequestError("Payload Too Large", 413)
        self._cached_body = self.rfile.read(length)
        return self._cached_body

    def _guard(self):
        """Reject cross-origin and malformed mutating requests before handling."""
        # Drain the declared body *before* rejecting the request. Closing a
        # connection with unread bytes makes Windows abort the client socket
        # (WinError 10053) while it is still reading the error response.
        self._read_body_bytes()
        origin = self.headers.get("Origin")
        if origin is not None and not self._origin_allowed(origin):
            raise _RequestError("Forbidden origin", 403)
        ctype = self.headers.get("Content-Type")
        if ctype is not None and ctype.split(";", 1)[0].strip().lower() != "application/json":
            raise _RequestError("Unsupported Media Type", 415)

    def _body(self) -> dict:
        try:
            raw = self._read_body_bytes()
            if not raw:
                return {}
            return json.loads(raw.decode("utf-8") or "{}")
        except _RequestError:
            raise
        except Exception:
            return {}

    def _chunk_start(self, ctype: str, extra=None):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()

    def _chunk(self, data: bytes):
        if not data:
            return
        self.wfile.write(f"{len(data):X}\r\n".encode("ascii"))
        self.wfile.write(data)
        self.wfile.write(b"\r\n")
        self.wfile.flush()

    def _chunk_end(self):
        try:
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except Exception:
            pass

    # -------------------------------------------------------- file streaming
    def _send_range_error(self, size: int):
        body = _json_bytes({"error": "Invalid Range"})
        self.send_response(416)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Range", f"bytes */{size}")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _serve_file_range(self, path: Path, size: int, ctype: str):
        """Serve a recording with real Range support, without loading it into RAM."""
        header = (self.headers.get("Range") or "").strip()
        if size == 0:
            # An empty file is a complete, zero-length response. The generic
            # path below would advertise Content-Length: 1 and hang the client.
            if header:
                return self._send_range_error(size)
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        start, end = 0, max(0, size - 1)
        partial = False
        if header:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", header)
            if not match or (not match.group(1) and not match.group(2)):
                return self._send_range_error(size)
            first, last = match.group(1), match.group(2)
            if first:
                start = int(first)
                end = int(last) if last else size - 1
            else:
                # suffix range: bytes=-N means "last N bytes"
                count = int(last)
                if count <= 0:
                    return self._send_range_error(size)
                start = max(0, size - count)
            if start >= size or start > end:
                return self._send_range_error(size)
            end = min(end, size - 1)
            partial = True
        length = end - start + 1
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if partial:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command == "HEAD":
            return
        try:
            with path.open("rb") as fh:
                fh.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = fh.read(min(64 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
            pass

    # ------------------------------------------------------------------ HEAD
    def do_HEAD(self):
        parsed = urlparse(self.path)
        if parsed.path != "/api/recordings/file":
            return self._error("Not found", 404)
        recording = STATE.safe_recording_path(
            parse_qs(parsed.query).get("path", [""])[0], must_exist=True
        )
        if not recording or recording.suffix.lower() != ".mp4":
            return self._error("File not found", 404)
        try:
            size = recording.stat().st_size
        except OSError:
            return self._error("Unable to read recording", 500)
        ctype = mimetypes.guess_type(str(recording))[0] or "video/mp4"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(size))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    # --------------------------------------------------------------- OPTIONS
    def do_OPTIONS(self):
        # The local UI uses same-origin JSON requests; there is nothing to
        # preflight, so answer explicitly instead of BaseHTTPRequestHandler's
        # 501 (and never advertise CORS to other origins).
        self.close_connection = True
        return self._send(
            405,
            _json_bytes({"error": "Method Not Allowed"}),
            extra={"Allow": "GET, HEAD, POST, PUT, PATCH, DELETE"},
        )

    # ------------------------------------------------------------------ GET
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        try:
            if path == "/" or path == "/index.html":
                return self._static("index.html")
            if path.startswith("/vendor/") or path in ("/app.js", "/styles.css", "/favicon.svg"):
                return self._static(path.lstrip("/"))
            if path == "/api/bootstrap":
                return self._json(self._bootstrap())
            if path == "/api/accounts":
                return self._json({"accounts": STATE.accounts_public()})
            if path == "/api/settings":
                return self._json({"settings": STATE.settings})
            if path == "/api/recordings":
                return self._json({"recordings": STATE.recordings()})
            if path == "/api/recordings/thumb":
                recording = STATE.safe_recording_path(
                    qs.get("path", [""])[0], must_exist=True
                )
                if recording and recording.suffix.lower() != ".mp4":
                    recording = None
                thumb = recording.with_suffix(".jpg") if recording else None
                if not thumb or not thumb.is_file():
                    return self._error("Thumbnail not found", 404)
                try:
                    body = thumb.read_bytes()
                except OSError:
                    return self._error("Unable to read thumbnail", 500)
                return self._send(200, body, "image/jpeg")
            if path == "/api/recordings/metadata":
                recording = STATE.safe_recording_path(
                    qs.get("path", [""])[0], must_exist=True
                )
                if not recording or recording.suffix.lower() != ".mp4":
                    return self._error("File not found", 404)
                return self._json(STATE.recording_metadata(recording))
            if path == "/api/video/job":
                job_id = qs.get("id", [""])[0]
                job = JOBS.get(job_id) if JOBS and job_id else None
                if not job:
                    return self._error("Job not found", 404)
                return self._json({"job": job.public()})
            if path == "/api/recordings/file":
                recording = STATE.safe_recording_path(
                    qs.get("path", [""])[0], must_exist=True
                )
                if not recording or recording.suffix.lower() != ".mp4":
                    return self._error("File not found", 404)
                try:
                    size = recording.stat().st_size
                except OSError:
                    return self._error("Unable to read recording", 500)
                ctype = mimetypes.guess_type(str(recording))[0] or "video/mp4"
                return self._serve_file_range(recording, size, ctype)
            if path == "/api/stats":
                return self._json(STATE.stats_public())
            if path == "/api/stats/export":
                # Never interpolate query text into a response header: an
                # unknown kind (including CRLF payloads) falls back to summary.
                kind = qs.get("kind", ["summary"])[0]
                if kind not in _EXPORT_KINDS:
                    kind = "summary"
                stats = STATE.stats_public()
                output = io.StringIO()
                writer = csv.writer(output)
                if kind == "sessions":
                    writer.writerow(
                        ["username", "start", "end", "seconds", "status", "output"]
                    )
                    for session in stats.get("sessions_log", []):
                        writer.writerow(
                            [
                                session.get("username"),
                                session.get("start"),
                                session.get("end"),
                                session.get("seconds"),
                                session.get("status"),
                                session.get("output"),
                            ]
                        )
                elif kind == "samples":
                    writer.writerow(["username", "timestamp", "viewers"])
                    for name, data in stats.get("per_account", {}).items():
                        for sample in data.get("samples") or []:
                            if len(sample) > 1:
                                writer.writerow([name, sample[0], sample[1]])
                else:
                    writer.writerow(
                        [
                            "username", "sessions", "seconds", "peak_viewers",
                            "last_viewers", "samples",
                        ]
                    )
                    for name, data in stats.get("per_account", {}).items():
                        writer.writerow(
                            [
                                name,
                                data.get("sessions", 0),
                                data.get("seconds", 0),
                                data.get("peak_viewers", 0),
                                data.get("last_viewers", 0),
                                data.get("sample_count", 0),
                            ]
                        )
                filename = f"stats-{kind}.csv"
                return self._send(
                    200,
                    output.getvalue().encode("utf-8-sig"),
                    "text/csv; charset=utf-8",
                    {"Content-Disposition": f'attachment; filename="{filename}"'},
                )
            if path == "/api/logs":
                return self._json({"logs": list(STATE.logs)})
            if path == "/api/events":
                return self._events()
            if path.startswith("/api/preview/"):
                name = unquote(path[len("/api/preview/"):])
                return self._preview(name, qs)
            if path.startswith("/stream/"):
                name = unquote(path[len("/stream/"):])
                return self._stream(name, qs)
            if path.startswith("/hls/"):
                return self._hls(path, qs)
            if path == "/api/health":
                return self._json({"ok": True, "version": VERSION, **STATE.health_public()})
            if path == "/api/request-stats":
                counts = request_snapshot()
                # "Saved" means requests that were avoided, not work that was
                # performed. Full checks are reported separately below.
                saved = (
                    counts.get("batch_skipped", 0)
                    + counts.get("batch_skipped_recording", 0)
                    + counts.get("batch_skipped_scheduled", 0)
                )
                return self._json(
                    {
                        "counts": counts,
                        "full_checks": counts.get("checks_full", 0),
                        "skipped_checks": saved,
                        "estimated_saved": saved,
                        # Human-like request derived values (sourced from
                        # request_metrics.snapshot(), which keeps its existing
                        # counter keys intact).
                        "rate_limit_hits": counts.get("rate_limit_hits", 0),
                        "p95_latency_ms": counts.get("p95_latency_ms", 0),
                        "adaptive_factor": counts.get("adaptive_factor", 1.0),
                        "outcome_count": counts.get("outcome_count", 0),
                    }
                )
            if path == "/api/cookie-profiles":
                return self._json({"profiles": cookie_profiles_public()})
            if path.startswith("/api/cookie-profiles/"):
                try:
                    index = int(path.rsplit("/", 1)[-1])
                except ValueError:
                    return self._error("Invalid profile index")
                profiles = read_cookie_profiles()
                if not 0 <= index < len(profiles):
                    return self._error("Profile not found", 404)
                return self._json(
                    {
                        "profile": {
                            "index": index,
                            "name": profiles[index]["name"],
                            "cookies": profiles[index]["cookies"],
                            "device_id": profiles[index]["device_id"],
                        }
                    }
                )
            if path == "/api/recordings/export":
                output = io.StringIO()
                writer = csv.DictWriter(output, fieldnames=["name", "path", "size", "mtime", "status"])
                writer.writeheader()
                writer.writerows(
                    {key: item.get(key, "") for key in writer.fieldnames}
                    for item in STATE.recordings()
                )
                return self._send(
                    200,
                    output.getvalue().encode("utf-8-sig"),
                    "text/csv; charset=utf-8",
                    {"Content-Disposition": 'attachment; filename="recordings.csv"'},
                )
            return self._error("Not found", 404)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            return
        except Exception as e:
            # Don't expose filesystem paths or internal details to the client.
            STATE.log("error", f"Request failed: {e}")
            try:
                return self._error("Internal server error", 500)
            except Exception:
                return

    # ----------------------------------------------------------------- POST
    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            self._guard()
            if path == "/api/accounts":
                data = self._body()
                acc = STATE.add_account(data.get("username", ""))
                if not acc:
                    return self._error("Invalid username")
                threading.Thread(target=STATE.check_account, args=(acc["username"],), daemon=True).start()
                return self._json({"account": acc})
            if path == "/api/accounts/quick-add":
                # Must be matched before the generic /api/accounts/<name>/<action>
                # routes at the bottom of this method.
                data = self._body()
                username = data.get("username")
                if not isinstance(username, str) or not username.strip():
                    return self._error("Username is required")
                account, added, error = STATE.quick_add_and_resolve(username)
                if not account:
                    return self._error("Invalid username")
                return self._json(
                    {
                        "account": account,
                        "added": bool(added),
                        "live": bool(account.get("live")),
                        "error": error,
                    }
                )
            if path == "/api/accounts/reorder":
                data = self._body()
                STATE.reorder(data.get("order") or [])
                return self._json({"ok": True})
            if path == "/api/check-all":
                if not STATE.check_all():
                    return self._error(
                        "Check all is cooling down. Please wait 65 seconds.",
                        429,
                    )
                return self._json({"ok": True})
            if path == "/api/stop-all":
                STATE.stop_all()
                return self._json({"ok": True})
            if path == "/api/retry":
                data = self._body()
                account = STATE.start_recording(str(data.get("username") or ""))
                if not account:
                    return self._error("Account not found", 404)
                return self._json({"account": account})
            if path == "/api/logs/clear":
                with STATE.lock:
                    STATE.logs.clear()
                return self._json({"ok": True})
            if path == "/api/request-stats/reset":
                reset_request_metrics()
                return self._json({"ok": True})
            if path == "/api/recordings/delete":
                data = self._body()
                p = STATE.safe_recording_path(data.get("path", ""), must_exist=True)
                if p and p.suffix.lower() == ".mp4":
                    p.unlink()
                    unlink_recording_sidecars(p)
                    STATE.log("info", f"Deleted {p.name}")
                    return self._json({"ok": True})
                return self._error("File not found", 404)
            if path == "/api/recordings/reveal":
                data = self._body()
                p = STATE.safe_recording_path(data.get("path", ""), must_exist=True)
                if not p or p.suffix.lower() != ".mp4":
                    return self._error("File not found", 404)
                if sys.platform.startswith("win"):
                    subprocess.Popen(["explorer", "/select,", str(p)])
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", "-R", str(p)])
                else:
                    subprocess.Popen(["xdg-open", str(p.parent)])
                return self._json({"ok": True})
            if path == "/api/recordings/play":
                data = self._body()
                p = STATE.safe_recording_path(data.get("path", ""), must_exist=True)
                if not p or p.suffix.lower() != ".mp4":
                    return self._error("File not found", 404)
                if sys.platform.startswith("win"):
                    os.startfile(str(p))  # noqa: S606
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", str(p)])
                else:
                    subprocess.Popen(["xdg-open", str(p)])
                return self._json({"ok": True})
            if path == "/api/open-folder":
                folder = Path(STATE.settings.get("output_dir") or ".")
                folder.mkdir(parents=True, exist_ok=True)
                if sys.platform.startswith("win"):
                    os.startfile(str(folder))  # noqa: S606
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", str(folder)])
                else:
                    subprocess.Popen(["xdg-open", str(folder)])
                return self._json({"ok": True})
            if path == "/api/maintenance/retention":
                return self._json({"deleted": STATE.cleanup_retention()})
            if path == "/api/recordings/optimize":
                data = self._body()
                if not STATE.optimize_recording(data.get("path", "")):
                    return self._error("Could not optimize recording", 500)
                return self._json({"ok": True})
            if path == "/api/recordings/optimize-all":
                threading.Thread(
                    target=STATE.optimize_all_recordings,
                    daemon=True,
                    name="optimize-all",
                ).start()
                return self._json({"ok": True})
            if path == "/api/recordings/repair":
                data = self._body()
                threading.Thread(
                    target=STATE.repair_timestamps,
                    args=(data.get("path", ""),),
                    daemon=True,
                    name="repair-timestamps",
                ).start()
                return self._json({"ok": True})
            if path == "/api/video/trim":
                if JOBS is None:
                    return self._error("Video editor is unavailable", 503)
                data = self._body()
                if not isinstance(data, dict):
                    data = {}
                raw_path = data.get("path")
                if not isinstance(raw_path, str):
                    return self._error("File not found", 404)
                source = STATE.safe_recording_path(raw_path, must_exist=True)
                if not source or source.suffix.lower() != ".mp4":
                    return self._error("File not found", 404)
                start = _video_number(data.get("start"), "start")
                end = _video_number(data.get("end"), "end")
                if start < 0 or end <= start:
                    return self._error("start and end must satisfy 0 <= start < end")
                mode = data.get("mode", "precise")
                if mode not in _VIDEO_MODES:
                    return self._error("mode must be precise or fast")
                name = _video_output_name(data.get("name"), source)
                ffmpeg_path = str(STATE.settings.get("ffmpeg_path") or "ffmpeg")
                encoder = str(STATE.settings.get("encoder") or "auto")
                try:
                    duration = _video_duration(probe_video(source, ffmpeg_path))
                except Exception:
                    duration = None  # probing is best-effort; validation still applies
                if duration is not None:
                    if start >= duration:
                        return self._error("start is beyond the end of the recording")
                    if end > duration + _VIDEO_DURATION_TOLERANCE:
                        return self._error("end is beyond the end of the recording")
                    end = min(end, duration)
                if end - start < _VIDEO_MIN_CLIP:
                    return self._error(
                        f"Clip must be at least {_VIDEO_MIN_CLIP} seconds long"
                    )
                folder = STATE.output_folder()
                folder.mkdir(parents=True, exist_ok=True)
                output_path, output_name = _video_output_path(folder, name)

                def _trim_done(job):
                    # Runs on the editor's background thread: never let a
                    # logging/broadcast failure affect the job itself.
                    try:
                        finished = getattr(job, "status", None) == "done"
                        label = getattr(job, "output_name", None) or "clip"
                        message = getattr(job, "message", None) or ""
                        STATE.log(
                            "success" if finished else "error",
                            f"Trim {label}: {message}",
                        )
                        STATE.broadcast("recordings", {})
                    except Exception as exc:  # pragma: no cover - defensive
                        STATE.log("error", f"Trim completion callback failed: {exc}")

                try:
                    job = JOBS.start(
                        source,
                        output_path,
                        start,
                        end,
                        output_name=output_name,
                        ffmpeg_path=ffmpeg_path,
                        encoder=encoder,
                        mode=mode,
                        on_complete=_trim_done,
                    )
                except TrimError as e:
                    return self._error(str(e), 400)
                STATE.log(
                    "info",
                    f"Trimming {source.name} [{start:.2f}s → {end:.2f}s] to "
                    f"{output_name} ({mode} mode).",
                )
                return self._json(
                    {"job": job.public(), "path": str(output_path), "name": output_name}
                )
            if path == "/api/cookie-profiles":
                data = self._body()
                profiles = add_cookie_profile(
                    str(data.get("name") or ""), data.get("cookies")
                )
                if profiles is None:
                    return self._error("Invalid profile: provide a non-empty cookies object")
                STATE.log("info", "Added a cookie profile.")
                return self._json({"profiles": profiles})
            if path == "/api/backup":
                backup = STATE.output_folder() / "tiktok-recorder-backup.json"
                backup.parent.mkdir(parents=True, exist_ok=True)
                # The database may be empty on a fresh install; export the
                # live state as JSON so a backup always has a valid payload.
                backup.write_text(STATE.export_json(), encoding="utf-8")
                return self._json({"path": str(backup)})

            # /api/accounts/<name>/<action>
            if path.startswith("/api/accounts/"):
                parts = [p for p in path.split("/") if p]
                if len(parts) == 4:
                    name = unquote(parts[2])
                    action = parts[3]
                    if action == "check":
                        info = STATE.check_account(name)
                        return self._json({"account": info})
                    if action == "record":
                        info = STATE.start_recording(name)
                        return self._json({"account": info})
                    if action == "stop":
                        STATE.stop_recording(name)
                        return self._json({"ok": True, "account": STATE.public_account(name)})
            return self._error("Not found", 404)
        except _RequestError as e:
            self.close_connection = True
            return self._error(e.message, e.code)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            return
        except Exception as e:
            # Don't expose filesystem paths or internal details to the client.
            STATE.log("error", f"Request failed: {e}")
            try:
                return self._error("Internal server error", 500)
            except Exception:
                return

    # ----------------------------------------------------------------- PATCH
    def do_PATCH(self):
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            self._guard()
            if path.startswith("/api/cookie-profiles/"):
                try:
                    index = int(path.rsplit("/", 1)[-1])
                except ValueError:
                    return self._error("Invalid profile index")
                try:
                    profiles = update_cookie_profile(index, self._body())
                except ValueError as e:
                    return self._error(str(e))
                if profiles is None:
                    return self._error("Profile not found", 404)
                STATE.log("info", f"Updated cookie profile {index}.")
                return self._json({"profiles": profiles})
            if path.startswith("/api/accounts/"):
                name = unquote(path[len("/api/accounts/"):])
                data = self._body()
                if "auto_record" in data:
                    STATE.set_auto_record(name, bool(data["auto_record"]))
                account = STATE.update_account(name, data)
                return self._json({"ok": True, "account": account})
            return self._error("Not found", 404)
        except _RequestError as e:
            self.close_connection = True
            return self._error(e.message, e.code)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            return
        except Exception as e:
            STATE.log("error", f"PATCH {path} failed: {e}")
            try:
                return self._error("Internal server error", 500)
            except Exception:
                return

    # ----------------------------------------------------------------- DELETE
    def do_DELETE(self):
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            self._guard()
            if path.startswith("/api/cookie-profiles/"):
                try:
                    index = int(path.rsplit("/", 1)[-1])
                except ValueError:
                    return self._error("Invalid profile index")
                profiles = delete_cookie_profile(index)
                if profiles is None:
                    return self._error("Profile not found", 404)
                STATE.log("info", f"Deleted cookie profile {index}.")
                return self._json({"profiles": profiles})
            if path.startswith("/api/accounts/"):
                name = unquote(path[len("/api/accounts/"):])
                STATE.remove_account(name)
                return self._json({"ok": True})
            return self._error("Not found", 404)
        except _RequestError as e:
            self.close_connection = True
            return self._error(e.message, e.code)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            return
        except Exception as e:
            STATE.log("error", f"DELETE {path} failed: {e}")
            try:
                return self._error("Internal server error", 500)
            except Exception:
                return

    # ------------------------------------------------------------------- PUT
    def do_PUT(self):
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            self._guard()
            if path == "/api/settings":
                data = self._body()
                error = _validate_human_settings(data, STATE.settings)
                if error:
                    return self._error(error)
                bool_keys = (
                    "auto_record", "notify_all_live", "telegram", "use_tikrec",
                    "notify_on_live", "notify_on_start", "notify_on_finish",
                    "notify_on_error", "notify_sound", "rate_saver",
                )
                numeric = {}
                for key, default, minimum, maximum, integer in (
                    ("poll_interval", 90, 65, None, True),
                    ("check_concurrency", 3, 1, 8, True),
                    ("offline_backoff_max", 900, 65, 7200, True),
                    ("min_free_gb", 0, 0, None, False),
                    ("retention_days", 0, 0, None, True),
                    ("max_recording_seconds", 0, 0, None, True),
                    # A zero here would block every future recording forever.
                    ("max_concurrent", 9, 1, None, True),
                ):
                    numeric[key] = _coerce_setting_number(
                        data, STATE.settings, key, default, minimum, maximum, integer
                    )

                # Build the whole update before touching live settings: a bad
                # value must not leave STATE.settings half-written.
                updates = {}
                for k, v in data.items():
                    if k in STATE.settings or k in _HUMAN_KEYS:
                        if k in bool_keys and not isinstance(v, bool):
                            v = str(v).lower() in ("1", "true", "yes", "on")
                        updates[k] = v
                updates.update(numeric)
                if updates.get("theme", STATE.settings.get("theme")) not in ("dark", "light"):
                    updates["theme"] = "dark"
                with STATE.lock:
                    STATE.settings.update(updates)
                    STATE.save()
                    settings = dict(STATE.settings)
                STATE.log("info", "Settings saved.")
                return self._json({"settings": settings})
            return self._error("Not found", 404)
        except _RequestError as e:
            self.close_connection = True
            return self._error(e.message, e.code)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            return
        except Exception as e:
            STATE.log("error", f"Request failed: {e}")
            try:
                return self._error("Internal server error", 500)
            except Exception:
                return

    # --------------------------------------------------------------- helpers
    def _bootstrap(self):
        recordings = STATE.recordings()
        return {
            "version": VERSION,
            "accounts": STATE.accounts_public(),
            "settings": STATE.settings,
            "stats": STATE.stats_public(),
            "recordings": recordings[:60],
            # The UI only receives the first 60 recordings, so give it the
            # true total here instead of undercounting storage usage.
            "storage_bytes": sum(r.get("size") or 0 for r in recordings),
            "logs": list(STATE.logs)[-150:],
        }

    def _static(self, rel: str):
        target = (WEB_DIR / rel).resolve()
        if not target.is_relative_to(WEB_DIR.resolve()) or not target.exists():
            return self._error("Not found", 404)
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if target.suffix == ".js":
            ctype = "application/javascript"
        try:
            body = target.read_bytes()
        except Exception:
            return self._error("Read error", 500)
        return self._send(200, body, ctype)

    def _events(self):
        q = STATE.subscribe()
        try:
            # subscribe() must always be paired with unsubscribe(), even when
            # starting the response itself fails.
            self._chunk_start("text/event-stream", {"Connection": "keep-alive"})
            self._chunk(b"retry: 2000\n\n")
            self._chunk(
                b"event: hello\ndata: "
                + _json_bytes({"ok": True, "version": VERSION})
                + b"\n\n"
            )
            while True:
                try:
                    msg = q.get(timeout=15)
                    self._chunk(b"data: " + _json_bytes(msg) + b"\n\n")
                except Exception:
                    self._chunk(b": ping\n\n")
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
            pass
        finally:
            STATE.unsubscribe(q)
            self._chunk_end()

    def _preview(self, name: str, qs: dict):
        key = name.lower()
        acc = STATE.accounts.get(key)
        if not acc:
            return self._error("Unknown account", 404)
        streams = acc.get("streams") or []
        if not streams:
            # try to refresh once
            STATE.check_account(key)
            acc = STATE.accounts.get(key) or acc
            streams = acc.get("streams") or []
        if not streams:
            return self._error("No stream available", 409)
        try:
            idx = int((qs.get("q") or ["0"])[0])
        except Exception:
            idx = 0
        idx = max(0, min(idx, len(streams) - 1))
        sel = streams[idx]
        if sel.get("format") == "hls":
            url = f"/hls/{quote(acc['username'])}/playlist.m3u8?q={idx}"
            mode = "hls"
        else:
            url = f"/stream/{quote(acc['username'])}?q={idx}"
            mode = "flv"
        return self._json(
            {
                "mode": mode,
                "url": url,
                "quality": sel.get("label"),
                "qualities": [
                    {"label": s.get("label"), "format": s.get("format")}
                    for s in streams
                ],
                "username": acc["username"],
            }
        )

    def _stream(self, name: str, qs: dict):
        key = name.lower()
        acc = STATE.accounts.get(key)
        if not acc:
            return self._error("Unknown account", 404)
        streams = acc.get("streams") or []
        if not streams:
            return self._error("No stream", 409)
        try:
            idx = int((qs.get("q") or ["0"])[0])
        except Exception:
            idx = 0
        idx = max(0, min(idx, len(streams) - 1))
        url = streams[idx].get("url")
        if not url:
            return self._error("No stream", 409)

        self._chunk_start("video/x-flv")
        profile = _cookie_profile(acc.get("cookie_profile"))
        gone = threading.Event()

        def write_chunk(data: bytes):
            try:
                self._chunk(data)
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                gone.set()
                raise

        try:
            stream_mod.pipe_flv(
                url,
                write=write_chunk,
                cookies=profile["cookies"],
                device_id=profile["device_id"],
                should_stop=gone.is_set,
                proxy=STATE.settings.get("proxy") or None,
                on_splice=lambda n: STATE.log(
                    "info",
                    f"Preview: repaired {n} timestamp jump(s) — live picture stays continuous.",
                ),
                # A CDN connection ends on its own every few minutes. Reconnect
                # upstream on the same HTTP response so the player never sees
                # an EOF, instead of freezing until the user clicks again.
                reconnect=True,
            )
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            pass
        finally:
            self._chunk_end()

    def _hls(self, path: str, qs: dict):
        # /hls/<name>/playlist.m3u8  or  /hls/<name>/asset?u=...
        parts = [p for p in path.split("/") if p]
        if len(parts) < 3:
            return self._error("Bad HLS path", 400)
        name = unquote(parts[1])
        kind = parts[2]
        acc = STATE.accounts.get(name.lower())
        if not acc:
            return self._error("Unknown account", 404)
        try:
            idx = int((qs.get("q") or ["0"])[0])
        except Exception:
            idx = 0
        streams = acc.get("streams") or []
        idx = max(0, min(idx, len(streams) - 1)) if streams else 0

        if kind == "playlist.m3u8":
            if not streams:
                return self._error("No stream", 409)
            url = streams[idx].get("url")
            try:
                profile = _cookie_profile(acc.get("cookie_profile"))
                text = stream_mod.fetch_playlist(
                    url,
                    acc["username"],
                    idx,
                    profile["cookies"],
                    profile["device_id"],
                    proxy=STATE.settings.get("proxy") or None,
                )
            except Exception as e:
                return self._error(f"Playlist error: {e}", 502)
            return self._send(200, text.encode("utf-8"), "application/vnd.apple.mpegurl")

        if kind == "asset":
            target = (qs.get("u") or [""])[0]
            if not target:
                return self._error("Missing url", 400)
            self._chunk_start("video/mp2t")
            try:
                profile = _cookie_profile(acc.get("cookie_profile"))
                stream_mod.pipe_asset(
                    target,
                    write=self._chunk,
                    cookies=profile["cookies"],
                    device_id=profile["device_id"],
                    proxy=STATE.settings.get("proxy") or None,
                )
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                pass
            finally:
                self._chunk_end()
            return
        return self._error("Not found", 404)


class _QuietServer(ThreadingHTTPServer):
    """Preview streams get aborted all the time; that is not an error worth logging."""

    daemon_threads = True

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


def create_server(host="127.0.0.1", port=0):
    httpd = _QuietServer((host, port), Handler)
    return httpd


def serve_background(host="127.0.0.1", port=0):
    httpd = create_server(host, port)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True, name="webui")
    thread.start()
    return httpd, httpd.server_address[1]
