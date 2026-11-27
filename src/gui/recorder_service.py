"""Threaded, GUI-friendly recording engine.

Wraps the same TikTok webcast APIs as the CLI recorder but:
- runs in threads (not processes) so the GUI stays alive
- supports cooperative stop via threading.Event
- reports progress (elapsed, bytes, file) through callbacks
- converts FLV->MP4 with ffmpeg after recording (same as CLI)
"""
from __future__ import annotations

import inspect
import random
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

# The project's ``src`` directory is the parent of this file's package. Add it
# once at import time instead of re-inserting it on every API/helper call (which
# grew sys.path without bound during long GUI sessions).
_SRC_DIR = str(Path(__file__).resolve().parent.parent)


def _ensure_src_path():
    if _SRC_DIR not in sys.path:
        sys.path.insert(0, _SRC_DIR)


_ensure_src_path()


def _renamed(path: str, extension: str) -> str:
    """Return ``path`` with only its *filename* changed to ``extension``.

    A plain ``str.replace("_flv.mp4", ...)`` also rewrites parent directories
    that happen to contain that substring, sending the output to a path nobody
    created. Only the final name is a capture suffix.
    """
    p = Path(path)
    name = p.name
    if name.endswith("_flv.mp4"):
        base = name[:-len("_flv.mp4")]
    else:
        base = p.stem
    return str(p.with_name(base + extension))


def _do_telegram_upload(file_path: str) -> bool:
    """Single, patchable seam for the (potentially blocking) Telegram upload."""
    from upload.telegram import Telegram
    return bool(Telegram().upload(file_path))


class FlvTimestampNormalizer:
    """Splice FLV reconnects onto one continuous timeline.

    TikTok CDN reconnects can resume with a tag timestamp tens of minutes ahead
    of the bytes already written. Remuxing that raw concatenation gives a video
    that freezes until the clock catches up. On each backward or oversized
    forward jump we shift the rest of that segment by a constant offset, so the
    tags play back-to-back while keeping their original frame spacing.
    """

    def __init__(self, gap_ms: int = 2000, step_ms: int = 40, on_splice=None):
        self.buffer = bytearray()
        self.header_done = False
        self.first_tag_size_done = False
        self.passthrough = False
        self.last_ts = 0
        self.ts_offset = 0
        self.tag_count = 0
        self.splices = 0
        self.reconnects = 0
        self.pending_resync = False
        self.gap_ms = gap_ms
        self.step_ms = step_ms
        self.on_splice = on_splice

    def feed(self, chunk: bytes) -> bytes:
        if not chunk:
            return b""
        self.buffer.extend(chunk)
        out = bytearray()

        if not self.header_done:
            if len(self.buffer) < 9:
                return b""
            if bytes(self.buffer[:3]) != b"FLV":
                # Not FLV (e.g. HLS): pass bytes through untouched.
                self.passthrough = True
                self.header_done = True
                out.extend(self.buffer)
                self.buffer.clear()
                return bytes(out)
            out.extend(self.buffer[:9])  # FLV signature/flags: keep as-is
            del self.buffer[:9]
            self.header_done = True

        # An FLV file has a 4-byte PreviousTagSize field (zero) between the
        # 9-byte header and the first real tag. Without consuming it we would
        # parse those bytes as a tag header, lose sync with the stream and
        # silently discard almost all of the recording.
        if not self.first_tag_size_done:
            if len(self.buffer) < 4:
                return bytes(out)
            out.extend(self.buffer[:4])  # keep the bytes, just don't parse them
            del self.buffer[:4]
            self.first_tag_size_done = True

        if self.passthrough:
            out.extend(self.buffer)
            self.buffer.clear()
            return bytes(out)

        # Scan the RAW buffer for a reconnect header before draining tags. An
        # IncompleteRead can leave a partial tag pending whose declared size
        # reaches into the next connection: once enough new bytes arrive that
        # partial tag looks "complete", and draining first would swallow the
        # fresh FLV header (plus the first new tag) into its data. Validate the
        # full 9-byte header plus PreviousTagSize0 so payload bytes that happen
        # to look like "FLV\x01" are not mistaken for a reconnect.
        idx = self._find_reconnect_header()
        if idx >= 0:
            old = self.buffer[:idx]          # old connection, header excluded
            new = self.buffer[idx + 13:]     # new connection, header excluded
            # Drain only complete tags from the old connection. The trailing
            # incomplete old tag is discarded together with the header, so no
            # _drain_tags call can ever consume bytes past a detected header.
            self.buffer = bytearray(old)
            self._drain_tags(out)
            self.buffer = bytearray(new)
            self.reconnects += 1
            self.pending_resync = True
            self._drain_tags(out)
            return bytes(out)

        self._drain_tags(out)
        return bytes(out)

    def _find_reconnect_header(self) -> int:
        """Index of a valid reconnect FLV header in the raw buffer, or -1."""
        idx = self.buffer.find(b"FLV\x01")
        while idx >= 0 and idx + 13 <= len(self.buffer):
            if (
                self.buffer[idx + 4] in (1, 4, 5)  # audio/video flags
                and self.buffer[idx + 5] == 0
                and self.buffer[idx + 6] == 0
                and self.buffer[idx + 7] == 0
                and self.buffer[idx + 8] == 9  # header length
                and self.buffer[idx + 9:idx + 13] == b"\x00\x00\x00\x00"
            ):
                return idx
            idx = self.buffer.find(b"FLV\x01", idx + 1)
        return -1

    def _drain_tags(self, out: bytearray):
        """Rewrite and emit every complete tag currently in the buffer."""
        while len(self.buffer) >= 11:
            data_size = (self.buffer[1] << 16) | (self.buffer[2] << 8) | self.buffer[3]
            total = 11 + data_size + 4  # tag header + data + PreviousTagSize
            if len(self.buffer) < total:
                break
            tag = bytearray(self.buffer[:total])
            del self.buffer[:total]

            ts = (tag[4] << 16) | (tag[5] << 8) | tag[6] | (tag[7] << 24)
            adjusted = ts + self.ts_offset
            if self.pending_resync:
                # New connection: its clock restarts at 0. Force this first tag
                # onto the existing timeline regardless of its timestamp.
                self.ts_offset = self.last_ts + self.step_ms - ts
                adjusted = self.last_ts + self.step_ms
                self.pending_resync = False
                self.splices += 1
                if self.on_splice:
                    self.on_splice(self.splices)
            elif (
                self.tag_count
                and (adjusted < self.last_ts or adjusted - self.last_ts > self.gap_ms)
            ):
                # Shift this whole segment by a constant offset rather than
                # rewriting every tag to last_ts + step_ms: the latter keeps the
                # timeline continuous but stretches playback to ~half
                # speed when TikTok starts a stream with a large timestamp.
                self.ts_offset = self.last_ts + self.step_ms - ts
                adjusted = self.last_ts + self.step_ms
                self.splices += 1
                if self.on_splice:
                    self.on_splice(self.splices)
            adjusted = max(0, adjusted)
            self.last_ts = adjusted
            tag[4] = (adjusted >> 16) & 0xFF
            tag[5] = (adjusted >> 8) & 0xFF
            tag[6] = adjusted & 0xFF
            tag[7] = (adjusted >> 24) & 0xFF
            out.extend(tag)
            self.tag_count += 1

    def finish(self) -> bytes:
        """Return any trailing bytes (only meaningful in passthrough mode)."""
        out = bytes(self.buffer) if self.passthrough else b""
        self.buffer.clear()
        return out


@dataclass
class RecordingStats:
    username: str = ""
    room_id: str | None = None
    output_file: str = ""
    elapsed: float = 0.0
    bytes_written: int = 0
    status: str = "idle"  # idle | starting | recording | converting | done | error | stopped
    message: str = ""
    started_at: float = 0.0
    live_url_index: int = 0
    live_url_total: int = 0


class RecordingJob:
    def __init__(
        self,
        username: str = "",
        live_url: str = "",
        room_id: str | None = None,
        mode: str = "manual",
        automatic_interval: int = 5,
        output_dir: str = "",
        duration: int | None = None,
        proxy=None,
        cookies=None,
        device_id=None,
        bitrate: str | None = None,
        ffmpeg_path: str = "ffmpeg",
        use_telegram: bool = False,
        use_tikrec: bool = True,
        min_free_gb: float = 0.0,
        stall_timeout: float = 30.0,
        encoder: str = "auto",
        profile=None,    # shared BrowserProfile (identity only)
        pacing=None,     # shared RequestPacer (never sleeps for us)
        on_event=None,   # fn(kind: str, payload: dict)
        on_stats=None,   # fn(stats: RecordingStats)
    ):
        self.username = (username or "").strip().lstrip("@")
        self.live_url = (live_url or "").strip()
        self.room_id = (room_id or "").strip() or None
        self.mode = mode
        self.automatic_interval = max(1, int(automatic_interval or 5))
        self.output_dir = output_dir or ""
        self.duration = duration  # seconds or None
        self.proxy = proxy or None
        self.cookies = cookies
        self.device_id = device_id
        self.bitrate = bitrate or None
        self.ffmpeg_path = ffmpeg_path or "ffmpeg"
        self.use_telegram = bool(use_telegram)
        self.use_tikrec = bool(use_tikrec)
        self.min_free_gb = max(0.0, float(min_free_gb or 0))
        self.stall_timeout = max(5.0, float(stall_timeout or 30))
        self.encoder = encoder or "auto"
        self.profile = profile
        self.pacing = pacing
        self.on_event = on_event
        self.on_stats = on_stats

        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.stats = RecordingStats(username=self.username, room_id=self.room_id)
        self._start_time: float = 0.0
        self._finished_sent = False
        self._last_push = 0.0
        # Kept on the job so request_stop() can interrupt pacing/backoff waits
        # inside the active API client instead of waiting out the full sleep.
        self._api_client = None

    # -- helpers ---------------------------------------------------------
    def _emit(self, kind: str, **payload):
        try:
            if self.on_event:
                self.on_event(kind, payload)
        except Exception:
            pass

    def _push_stats(self):
        try:
            if self.on_stats:
                self.on_stats(self.stats)
        except Exception:
            pass

    def _wait_jittered(self, seconds: float, spread: float = 0.25, low: float | None = None) -> bool:
        """Cooperative jittered wait; True means a stop was requested."""
        try:
            base = max(0.0, float(seconds))
        except (TypeError, ValueError):
            base = 0.0
        spread = min(1.0, max(0.0, float(spread)))
        lower = 1.0 - spread if low is None else max(0.0, float(low))
        delay = base * random.uniform(lower, 1.0 + spread)
        return self.stop_event.wait(delay)

    def _api(self, proxy_override="__unset__"):
        _ensure_src_path()
        from core.tiktok_api import TikTokAPI
        proxy = self.proxy if proxy_override == "__unset__" else proxy_override
        kwargs = dict(
            proxy=proxy,
            cookies=self.cookies,
            device_id=self.device_id,
            use_tikrec=self.use_tikrec,
        )
        extras = {}
        if self.profile is not None:
            extras["profile"] = self.profile
        if self.pacing is not None:
            extras["pacing"] = self.pacing

        # Decide from the signature rather than catching TypeError from the
        # whole constructor: the latter also hides genuine constructor bugs and
        # silently drops profile/pacing even on builds that do support them.
        try:
            params = inspect.signature(TikTokAPI).parameters
        except (TypeError, ValueError):
            params = {}
        accepts_var_kw = any(
            p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
        )

        def supported(name: str) -> bool:
            return accepts_var_kw or name in params

        if not supported("profile"):
            extras.pop("profile", None)
        if not supported("pacing"):
            extras.pop("pacing", None)
        return TikTokAPI(**kwargs, **extras)

    def _shutdown_api(self):
        """Interrupt pacing/backoff waits in the currently active API client.

        Kept deliberately lightweight: request_stop() calls this from the GUI
        thread to wake in-flight waits, without tearing down sockets that the
        recorder thread may still be using.
        """
        api = getattr(self, "_api_client", None)
        if api is None:
            return
        try:
            shutdown = getattr(api, "shutdown", None)
            if callable(shutdown):
                shutdown()
        except Exception:
            pass

    def _close_api(self, api):
        """Best-effort full teardown of an API client that will not be reused.

        ``shutdown()`` only sets a stop event; ``close()`` releases the HTTP
        sessions. Both are optional on older/alternative API implementations,
        so each is guarded independently and failures are never fatal.
        """
        if api is None:
            return
        shutdown = getattr(api, "shutdown", None)
        if callable(shutdown):
            try:
                shutdown()
            except Exception:
                pass
        close = getattr(api, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass

    def _build_output_path(self, user: str) -> str:
        filename = f"TK_{user}_{time.strftime('%Y.%m.%d_%H-%M-%S', time.localtime())}_flv.mp4"
        if self.output_dir:
            Path(self.output_dir).mkdir(parents=True, exist_ok=True)
            return str(Path(self.output_dir) / filename)
        return filename

    # -- public ----------------------------------------------------------
    def start(self):
        if self.thread and self.thread.is_alive():
            return
        # A job object may be started again for a new session: clear all
        # per-run state so stale stats or a spent "finished" flag cannot leak.
        self.stop_event.clear()
        self._finished_sent = False
        self._last_push = 0.0
        self._api_client = None
        fresh = RecordingStats(username=self.username, room_id=self.room_id)
        self.stats.__dict__.update(fresh.__dict__)
        self.thread = threading.Thread(target=self._run, daemon=True, name=f"rec-{self.username or self.room_id}")
        self.thread.start()

    def request_stop(self) -> bool:
        """Ask the job to stop. Returns True when a stop was actually requested."""
        if not self.is_running():
            return False
        self.stop_event.set()
        # Wake the API's cooperative waits now; otherwise the recorder can stay
        # stuck in pacing/backoff sleeps long after the watchdog fired.
        self._shutdown_api()
        # Report "stopping" right away so the UI never claims it is still recording.
        if self.stats.status in ("starting", "recording"):
            self.stats.status = "stopping"
            self.stats.message = "Stopping…"
            self._push_stats()
        return True

    def stop(self):
        self.request_stop()

    def is_running(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def _finish(self, file: str | None = None):
        """Emit the finished event exactly once, whatever path ended the job."""
        if self._finished_sent:
            return
        self._finished_sent = True
        payload = {"stats": self.stats}
        if file:
            payload["file"] = file
        self._emit("finished", **payload)

    def _session_done(self, file: str | None = None):
        """One recording session ended.

        In automatic mode the job keeps watching after a session, so emitting
        ``finished`` here would make the UI think the whole job is done after
        the first recording. Emit a per-session event instead; ``finished`` is
        reserved for the job actually exiting.
        """
        if self.mode != "automatic":
            self._finish(file=file)
            return
        payload = {"stats": self.stats, "file": file}
        self._emit("session_saved", **payload)

    # -- main loop -------------------------------------------------------
    def _run(self):
        self.stats.status = "starting"
        self.stats.message = "Resolving stream…"
        self._push_stats()
        try:
            if self.mode == "automatic":
                self._run_automatic()
            else:
                self._run_once()
        except Exception as e:
            if self.stop_event.is_set():
                # Closing a stream during a requested stop commonly surfaces as
                # a connection/generator error; that is a clean stop, not a bug.
                self.stats.status = "stopped"
                self.stats.message = "Stopped by user"
                self._emit("log", message=f"Stopped: {e}")
            else:
                self.stats.status = "error"
                self.stats.message = str(e)
                self._emit("error", message=str(e))
        finally:
            # The API is no longer used on any exit path: release its sessions,
            # not just its pacing event. request_stop() still uses the lighter
            # _shutdown_api() for cross-thread stop signalling.
            self._close_api(getattr(self, "_api_client", None))
            # Every exit path must land on a terminal status and emit "finished",
            # otherwise the UI keeps believing the job is still running.
            if self.stats.status in ("starting", "recording", "stopping"):
                stopped = self.stop_event.is_set()
                self.stats.status = "stopped" if stopped else "error"
                self.stats.message = "Stopped" if stopped else "Recording ended unexpectedly"
            self._push_stats()
            if self.mode == "automatic":
                # Sessions were already reported via session_saved; a final
                # "finished" here would be counted as one extra recording.
                self._emit("job_ended", stats=self.stats)
            else:
                self._finish()

    def _run_automatic(self):
        _ensure_src_path()
        from utils.custom_exceptions import LiveNotFound, UserLiveError
        self._emit("log", message=f"Automatic mode: watching @{self.username} every {self.automatic_interval} min")
        while not self.stop_event.is_set():
            try:
                self._run_once()
                if self.stop_event.is_set():
                    break
                # _run_once returns after a recording finished; keep watching
                self._emit("log", message=f"Waiting ~{self.automatic_interval} min before recheck…")
                if self._wait_jittered(self.automatic_interval * 60, spread=0.25, low=0.8):
                    break
            except (UserLiveError, LiveNotFound) as ex:
                self.stats.status = "starting"
                self.stats.message = str(ex)
                self._emit("log", message=f"{ex} — retry in ~{self.automatic_interval} min")
                self._push_stats()
                if self._wait_jittered(self.automatic_interval * 60, spread=0.25, low=0.8):
                    break
            except Exception as ex:
                self._emit("log", message=f"Automatic loop error: {ex}")
                if self._wait_jittered(60, spread=0.25, low=0.8):
                    break
        if self.stats.status not in ("done", "error"):
            self.stats.status = "stopped"
            self.stats.message = "Stopped"
            self._push_stats()

    def _run_once(self):
        _ensure_src_path()
        from utils.custom_exceptions import LiveNotFound, UserLiveError

        if self.stop_event.is_set():
            return
        api = self._api()
        self._api_client = api

        user = self.username or None
        room_id = self.room_id
        url = self.live_url or None

        if url and not user and not room_id:
            user, room_id = api.get_room_and_user_from_url(url)
        if not user and room_id:
            try:
                user = api.get_user_from_room_id(room_id)
            except Exception:
                user = self.username or user
        if not room_id and user:
            room_id = api.get_room_id_from_user(user)

        if not room_id:
            raise UserLiveError("Could not resolve room — user may have never been live.")
        if not user:
            user = self.username or "unknown"

        self.stats.username = user
        self.stats.room_id = room_id

        # direct connection for download if proxy was used for checks. The
        # first client is superseded, so tear it down fully before dropping it.
        if self.proxy:
            try:
                new_api = self._api(proxy_override=None)
                old_api = api
                self._close_api(old_api)
                api = new_api
                self._api_client = api
            except Exception:
                pass

        # One resolver call replaces is_room_alive() + get_live_url_candidates()
        # and their two separate room/info requests.
        alive, _payload, streams = api.resolve_stream(room_id, user=user)
        if not alive:
            raise UserLiveError(f"@{user} is not live right now.")
        live_urls = [s.get("url") for s in streams if s.get("url")]
        if not live_urls:
            raise LiveNotFound("Unable to retrieve live stream URL.")
        self.stats.live_url_total = len(live_urls)

        output = self._build_output_path(user)
        self.stats.output_file = output
        if self.stop_event.is_set():
            return
        self._emit("log", message=f"Recording @{user} → {Path(output).name} (1/{len(live_urls)} streams)")
        self._record_stream(api, user, room_id, live_urls, output)

    def _record_stream(self, api, user, room_id, live_urls, output):
        _ensure_src_path()
        from utils.custom_exceptions import LiveNotFound

        min_stream_bytes = 4096
        # One timer for the whole session. stats.elapsed must agree with the
        # started_at recorded once below, even when recording rotates CDNs.
        session_start = time.time()
        self._start_time = session_start
        self.stats.status = "recording"
        self.stats.message = "Recording…"
        self.stats.started_at = session_start
        self.stats.elapsed = 0
        self.stats.bytes_written = 0
        last_disk_check = 0.0
        # A duration/disk limit ends the whole job; a stall only rotates CDNs.
        abort_job = False

        for index, live_url in enumerate(live_urls, start=1):
            if self.stop_event.is_set():
                break
            self.stats.live_url_index = index
            self._emit("log", message=f"Trying stream {index}/{len(live_urls)}…")
            buffer_size = 512 * 1024
            buffer = bytearray()
            normalizer = FlvTimestampNormalizer()
            bytes_written = 0
            # Per-CDN timer, used only for stall detection.
            last_chunk_ts = time.time()
            stop_this = False
            stream_ended = False

            Path(output).parent.mkdir(parents=True, exist_ok=True)
            io_error = None
            stream_error = None
            try:
                with open(output, "wb") as out_file:
                    try:
                        while not self.stop_event.is_set() and not stop_this:
                            try:
                                now = time.time()
                                # The stream itself is the liveness signal: while
                                # bytes arrive the room is live, so we never poll
                                # the API mid-recording. A stall rotates CDNs.
                                if self.min_free_gb > 0 and now - last_disk_check >= 30:
                                    last_disk_check = now
                                    try:
                                        free = shutil.disk_usage(Path(output).parent).free / (1024 ** 3)
                                        if free < self.min_free_gb:
                                            self._emit("log", message=f"Low disk space ({free:.1f} GB) — stopping.")
                                            self.stats.message = "Stopped: low disk space"
                                            self.stop_event.set()
                                            stop_this = True
                                            break
                                    except OSError:
                                        pass

                                for chunk in api.download_live_stream(live_url):
                                    if self.stop_event.is_set():
                                        stop_this = True
                                        break
                                    if chunk:
                                        fixed = normalizer.feed(chunk)
                                        if fixed:
                                            buffer.extend(fixed)
                                            bytes_written += len(fixed)
                                        last_chunk_ts = time.time()
                                    if len(buffer) >= buffer_size:
                                        # Clear first so a failed write cannot
                                        # leave bytes to be written twice in the
                                        # guaranteed tail flush below.
                                        pending = bytes(buffer)
                                        buffer.clear()
                                        out_file.write(pending)
                                    self.stats.elapsed = time.time() - session_start
                                    self.stats.bytes_written = bytes_written
                                    # throttle UI updates: push every ~0.5s
                                    self._push_stats_throttled()
                                    if self.duration and (time.time() - session_start) >= self.duration:
                                        self._emit("log", message=f"Duration limit reached ({self.duration}s).")
                                        self.stats.message = "Stopped: duration limit reached"
                                        stop_this = True
                                        abort_job = True
                                        break
                                else:
                                    stream_ended = True
                                if (
                                    not stop_this
                                    and not stream_ended
                                    and time.time() - last_chunk_ts >= self.stall_timeout
                                ):
                                    self._emit("log", message=f"No data for {int(self.stall_timeout)}s — trying next stream…")
                                    stop_this = True
                                if stream_ended or stop_this:
                                    break
                            except ConnectionError:
                                self._emit("log", message="Connection hiccup — retrying shortly…")
                                if time.time() - last_chunk_ts >= self.stall_timeout:
                                    self._emit("log", message="Stream stalled — trying next stream…")
                                    stop_this = True
                                    break
                                if self._wait_jittered(2.0, spread=0.5, low=0.75):
                                    stop_this = True
                                    break
                            except Exception as ex:
                                # requests / http errors are retried; anything
                                # else is fatal and reported truthfully below.
                                name = type(ex).__name__
                                if "Request" in name or "HTTP" in name or "Chunk" in name or "Connect" in name:
                                    self._emit("log", message=f"Network hiccup ({ex}) — retrying shortly…")
                                    if time.time() - last_chunk_ts >= self.stall_timeout:
                                        self._emit("log", message="Stream stalled — trying next stream…")
                                        stop_this = True
                                        break
                                    if self._wait_jittered(2.0, spread=0.5, low=0.75):
                                        stop_this = True
                                        break
                                else:
                                    raise
                    finally:
                        # Always persist buffered bytes, including when the loop
                        # exits via an exception. Skipping this used to lose up
                        # to 512 KiB and the next CDN's "wb" truncated the file.
                        try:
                            tail = normalizer.finish()
                            if tail:
                                buffer.extend(tail)
                            if buffer:
                                out_file.write(bytes(buffer))
                            out_file.flush()
                        except Exception as ex:
                            # A write/OS failure is not a network hiccup: never
                            # silently rotate CDNs and claim a healthy capture.
                            io_error = ex
                        finally:
                            buffer.clear()
            except Exception as ex:
                stream_error = ex

            error = io_error or stream_error
            if error is not None:
                if self.stop_event.is_set():
                    # Teardown errors after a stop request are expected.
                    self._emit("log", message=f"Stream {index} ended while stopping: {error}")
                    break
                kind = "Write/disk error" if io_error is not None else "Recording error"
                self.stats.status = "error"
                self.stats.message = f"{kind}: {error}"
                self._emit("log", message=f"Stream {index} error: {self.stats.message}")
                self._emit("error", message=self.stats.message)
                self._push_stats()
                return

            if normalizer.splices or normalizer.reconnects:
                parts = []
                if normalizer.reconnects:
                    parts.append(f"{normalizer.reconnects} CDN reconnect(s)")
                if normalizer.splices:
                    parts.append(f"{normalizer.splices} timestamp jump(s)")
                self._emit(
                    "log",
                    message=(
                        f"Repaired {' and '.join(parts)} in stream {index} — "
                        "playback will stay continuous."
                    ),
                )
            self.stats.bytes_written = bytes_written
            self.stats.elapsed = time.time() - session_start
            self._push_stats()

            if self.stop_event.is_set():
                self.stats.status = "stopped"
                if not self.stats.message.startswith("Stopped:"):
                    self.stats.message = "Stopped by user"
                self._push_stats()
                self._emit("log", message=f"Recording stopped: {Path(output).name}")
                break

            if abort_job:
                self.stats.status = "stopped"
                self._push_stats()
                self._emit("log", message=f"Recording stopped: {Path(output).name}")
                break

            if bytes_written >= min_stream_bytes:
                break
            self._emit("log", message=f"Stream {index} returned only {bytes_written} bytes — trying next…")
        else:
            if self.stop_event.is_set():
                # All CDNs were exhausted at the same moment a stop arrived;
                # that is a clean stop, not "all CDNs failed".
                self.stats.status = "stopped"
                self.stats.message = "Stopped by user"
                self._push_stats()
                return
            try:
                Path(output).unlink(missing_ok=True)
            except Exception:
                pass
            raise LiveNotFound("Unable to retrieve live stream URL (all CDNs failed).")

        # Convert + optional telegram upload
        if Path(output).exists() and Path(output).stat().st_size >= min_stream_bytes:
            # Converting a partial capture is useful, but it must not rewrite a
            # user/disk/duration stop into a successful "done" recording.
            stopped = self.stop_event.is_set() or abort_job
            stop_reason = (
                self.stats.message
                if self.stats.message.startswith("Stopped:")
                else "Stopped by user"
            )
            self.stats.status = "converting"
            self.stats.message = "Converting to MP4…"
            self._push_stats()
            self._emit("log", message="Converting to MP4…")
            final, converted = self._convert(output)
            self.stats.output_file = final
            if converted:
                self.stats.status = "stopped" if stopped else "done"
                self.stats.message = (
                    f"{stop_reason} — saved: {Path(final).name}"
                    if stopped
                    else f"Saved: {Path(final).name}"
                )
                self._push_stats()
                self._session_done(file=final)
                self._emit("log", message=f"Recording finished: {final}")
                if self.use_telegram and not stopped:
                    self._telegram_upload(final)
            else:
                # Never report a raw FLV as a successful MP4.
                self.stats.status = "error"
                self.stats.message = f"Conversion failed; raw capture kept: {Path(final).name}"
                self._push_stats()
                self._emit("error", message=self.stats.message)
                self._session_done(file=final)
        else:
            try:
                Path(output).unlink(missing_ok=True)
            except Exception:
                pass
            if self.stats.status != "stopped":
                self.stats.status = "error"
                self.stats.message = "Stream ended with no data."
                self._push_stats()

    _last_push = 0.0

    def _push_stats_throttled(self):
        now = time.time()
        if now - getattr(self, "_last_push", 0) > 0.5:
            self._last_push = now
            self._push_stats()

    def _convert(self, output: str) -> tuple[str, bool]:
        """Return (final_path, converted_ok).

        On failure the raw capture is kept under an honest .flv name so an FLV
        is never served/reported as a completed MP4.
        """
        out_mp4 = _renamed(output, ".mp4")
        try:
            # +faststart moves the moov index to the front so browsers can seek
            # without downloading the entire recording first.
            cmd = [self.ffmpeg_path or "ffmpeg", "-y", "-i", output,
                   "-fflags", "+genpts", "-avoid_negative_ts", "make_zero",
                   "-c", "copy", "-movflags", "+faststart", out_mp4]
            if self.bitrate:
                from utils.encoder import resolve_encoder, encoder_args
                enc = resolve_encoder(self.encoder, self.ffmpeg_path)
                cmd = [self.ffmpeg_path or "ffmpeg", "-y", "-i", output,
                       "-fflags", "+genpts", "-avoid_negative_ts", "make_zero",
                       *encoder_args(enc, bitrate=self.bitrate), "-c:a", "copy",
                       "-movflags", "+faststart", out_mp4]
            proc = subprocess.run(
                cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=600
            )
            if (
                proc.returncode != 0
                or not Path(out_mp4).exists()
                or Path(out_mp4).stat().st_size == 0
            ):
                raise RuntimeError("ffmpeg produced no usable MP4")
            try:
                Path(output).unlink(missing_ok=True)
            except Exception:
                pass
            return out_mp4, True
        except Exception as e:
            raw_path = output
            raw_flv = _renamed(output, ".flv")
            if raw_flv != output and Path(output).exists():
                try:
                    Path(output).rename(raw_flv)
                    raw_path = raw_flv
                except OSError:
                    pass
            self._emit("error", message=f"ffmpeg conversion failed — kept raw capture: {e}")
            return raw_path, False

    def _telegram_upload(self, file_path: str, timeout: float = 60.0):
        """Upload without blocking shutdown indefinitely.

        Telethon's upload can hang on a dead connection. Run it on a daemon
        worker, join with a bounded timeout, and honour stop requests before
        and after. A timed-out worker is left as a daemon so it cannot keep the
        process alive (Python cannot forcibly kill a thread).

        The single-upload guard is owned by *this* thread: it is acquired with
        the same bounded timeout and always released here, even when the worker
        is abandoned. A Python Lock cannot be released by a non-owner, so the
        guard is an ownership-free Semaphore from the telegram module. Each
        attempt also uses its own copy of the authorized Telethon session, so
        an abandoned worker cannot contend with a later upload's session file.
        """
        if self.stop_event.is_set():
            return
        try:
            limit = max(0.01, float(timeout))
        except (TypeError, ValueError):
            limit = 60.0

        _ensure_src_path()
        from upload import telegram as telegram_mod

        if not telegram_mod.acquire_upload_slot(limit):
            self._emit(
                "log",
                message="Telegram upload skipped: another upload is still in progress.",
            )
            return

        outcome = {}

        def _worker():
            try:
                outcome["ok"] = _do_telegram_upload(file_path)
            except Exception as e:
                outcome["error"] = e

        self._emit("log", message="Uploading to Telegram…")
        try:
            worker = threading.Thread(target=_worker, daemon=True, name="telegram-upload")
            worker.start()
            worker.join(limit)

            if self.stop_event.is_set():
                self._emit("log", message="Telegram upload skipped: stopping.")
                return
            if worker.is_alive():
                self._emit("log", message=f"Telegram upload timed out after {int(limit)}s; continuing.")
            elif "error" in outcome:
                self._emit("log", message=f"Telegram upload failed: {outcome['error']}")
            elif outcome.get("ok"):
                self._emit("log", message="Telegram upload finished.")
            else:
                self._emit("log", message="Telegram upload did not complete.")
        finally:
            # Always handed back by the parent, never left with a worker that
            # may still be stuck on a dead connection.
            telegram_mod.release_upload_slot()
