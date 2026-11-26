"""Threaded, GUI-friendly recording engine.

Wraps the same TikTok webcast APIs as the CLI recorder but:
- runs in threads (not processes) so the GUI stays alive
- supports cooperative stop via threading.Event
- reports progress (elapsed, bytes, file) through callbacks
- converts FLV->MP4 with ffmpeg after recording (same as CLI)
"""
from __future__ import annotations

import random
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path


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

        # Drain complete tags first: the reconnect scan below discards bytes up
        # to a header and must not eat tags that were already complete.
        self._drain_tags(out)

        # A CDN reconnect opens a fresh connection whose bytes start with
        # another FLV header. An IncompleteRead can leave a partial tag pending
        # in the buffer, so the new header lands *inside* that tag's data and a
        # tag-boundary check misses it. Find it in the remaining (incomplete)
        # bytes, discard the orphaned partial tag and skip the header: parsing
        # it as a tag yields a bogus ~5 MB size that swallows the whole new
        # connection and silently freezes the recording. Validate the full
        # 9-byte header plus PreviousTagSize0 so payload bytes that happen to
        # look like "FLV\x01" are not mistaken for a reconnect.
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
                del self.buffer[:idx + 13]
                self.reconnects += 1
                self.pending_resync = True
                break
            idx = self.buffer.find(b"FLV\x01", idx + 1)

        self._drain_tags(out)
        return bytes(out)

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
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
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
        try:
            return TikTokAPI(**kwargs, **extras)
        except TypeError:
            # Older API signature — the recorder still honours its own waits.
            return TikTokAPI(**kwargs)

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
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._run, daemon=True, name=f"rec-{self.username or self.room_id}")
        self.thread.start()

    def request_stop(self) -> bool:
        """Ask the job to stop. Returns True when a stop was actually requested."""
        if not self.is_running():
            return False
        self.stop_event.set()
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
            self.stats.status = "error"
            self.stats.message = str(e)
            self._emit("error", message=str(e))
        finally:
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
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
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
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        from utils.custom_exceptions import LiveNotFound, UserLiveError

        if self.stop_event.is_set():
            return
        api = self._api()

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

        # direct connection for download if proxy was used for checks
        if self.proxy:
            try:
                api = self._api(proxy_override=None)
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
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        from utils.custom_exceptions import LiveNotFound

        min_stream_bytes = 4096
        self._start_time = time.time()
        self.stats.status = "recording"
        self.stats.message = "Recording…"
        self.stats.started_at = time.time()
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
            start_time = time.time()
            self._start_time = start_time
            last_chunk_ts = start_time
            stop_this = False
            stream_ended = False

            Path(output).parent.mkdir(parents=True, exist_ok=True)
            try:
                with open(output, "wb") as out_file:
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
                                    out_file.write(buffer)
                                    buffer.clear()
                                self.stats.elapsed = time.time() - start_time
                                self.stats.bytes_written = bytes_written
                                # throttle UI updates: push every ~0.5s
                                self._push_stats_throttled()
                                if self.duration and (time.time() - start_time) >= self.duration:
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
                            # requests / http errors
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
                    tail = normalizer.finish()
                    if tail:
                        buffer.extend(tail)
                    if buffer:
                        try:
                            out_file.write(buffer)
                        except Exception:
                            pass
                        buffer.clear()
                    try:
                        out_file.flush()
                    except Exception:
                        pass
            except Exception as ex:
                self._emit("log", message=f"Stream {index} error: {ex}")
                continue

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
            self.stats.elapsed = time.time() - start_time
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
        out_mp4 = output.replace("_flv.mp4", ".mp4")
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
            raw_flv = output.replace("_flv.mp4", ".flv")
            if raw_flv != output and Path(output).exists():
                try:
                    Path(output).rename(raw_flv)
                    raw_path = raw_flv
                except OSError:
                    pass
            self._emit("error", message=f"ffmpeg conversion failed — kept raw capture: {e}")
            return raw_path, False

    def _telegram_upload(self, file_path: str):
        try:
            import sys
            sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
            from upload.telegram import Telegram
            self._emit("log", message="Uploading to Telegram…")
            if Telegram().upload(file_path):
                self._emit("log", message="Telegram upload finished.")
            else:
                self._emit("log", message="Telegram upload did not complete.")
        except Exception as e:
            self._emit("log", message=f"Telegram upload failed: {e}")
