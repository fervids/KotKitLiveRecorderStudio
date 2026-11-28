"""Focused regression tests for the verified GUI recorder/live-info bugs.

No real network or ffmpeg calls are made: APIs, subprocesses and the Telegram
upload seam are all replaced with in-process doubles.
"""
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests._path import *  # noqa: F401,F403
import gui.live_info as live_info_mod
import gui.recorder_service as rs
import upload.telegram as telegram_mod
from gui.live_info import LiveInfo, LiveInfoFetcher
from gui.recorder_service import FlvTimestampNormalizer, RecordingJob
from utils.custom_exceptions import LiveNotFound

FLV_HEADER = b"FLV\x01\x05\x00\x00\x00\x09" + b"\x00\x00\x00\x00"


def flv_tag(ts, data=b"abc"):
    size = len(data)
    header = bytes([
        18, (size >> 16) & 0xFF, (size >> 8) & 0xFF, size & 0xFF,
        (ts >> 16) & 0xFF, (ts >> 8) & 0xFF, ts & 0xFF, (ts >> 24) & 0xFF,
        0, 0, 0,
    ])
    return header + data + (11 + size).to_bytes(4, "big")


def tag_timestamps(raw):
    stamps = []
    pos = 13  # skip the FLV header + PreviousTagSize0
    while pos + 11 <= len(raw):
        size = (raw[pos + 1] << 16) | (raw[pos + 2] << 8) | raw[pos + 3]
        stamps.append(
            (raw[pos + 4] << 16) | (raw[pos + 5] << 8)
            | raw[pos + 6] | (raw[pos + 7] << 24)
        )
        pos += 11 + size + 4
    return stamps


class ReconnectHeaderTests(unittest.TestCase):
    """Fix 1: a near-complete old tag must not swallow a reconnect header."""

    def test_near_complete_pending_tag_does_not_swallow_new_header(self):
        normalizer = FlvTimestampNormalizer()
        out = normalizer.feed(FLV_HEADER + flv_tag(0))

        # The old tag declares 20 data bytes (35 total) but only 10 are here.
        # Once the new connection arrives it would look complete and a drain
        # done *before* the header scan would eat the fresh header.
        partial = bytes([9, 0, 0, 20]) + b"\x00" * 6
        out += normalizer.feed(partial)
        out += normalizer.feed(FLV_HEADER + flv_tag(0) + flv_tag(40))

        self.assertEqual(normalizer.reconnects, 1)
        self.assertEqual(out.count(b"FLV"), 1)  # only the original header
        self.assertEqual(tag_timestamps(out), [0, 40, 80])

    def test_complete_tags_before_partial_survive_reconnect(self):
        normalizer = FlvTimestampNormalizer()
        stream = FLV_HEADER + flv_tag(0) + flv_tag(40)
        partial = bytes([9, 0, 0, 20]) + b"\x00" * 6
        reconnect = FLV_HEADER + flv_tag(0)
        out = normalizer.feed(stream + partial + reconnect)

        self.assertEqual(normalizer.tag_count, 3)
        self.assertEqual(normalizer.reconnects, 1)
        self.assertEqual(out.count(b"FLV"), 1)
        self.assertEqual(tag_timestamps(out), [0, 40, 80])


class TailFlushTests(unittest.TestCase):
    """Fix 2: buffered bytes survive exceptions; write errors are truthful."""

    def test_unexpected_stream_error_keeps_buffered_bytes_and_reports_error(self):
        with tempfile.TemporaryDirectory() as folder:
            out = str(Path(folder) / "capture_flv.mp4")
            payload = b"x" * 5000

            class BoomApi:
                def download_live_stream(self, url):
                    yield payload
                    raise RuntimeError("unexpected decoder failure")

            job = RecordingJob(username="creator", stall_timeout=60)
            job._record_stream(BoomApi(), "creator", "123", ["https://cdn/a.flv"], out)

            # A fatal error keeps the buffered bytes but under an honest .flv
            # name: a partial capture must not be listed as a completed MP4.
            honest = Path(out).with_name("capture.flv")
            self.assertEqual(honest.read_bytes(), payload)
            self.assertFalse(Path(out).exists())
            self.assertEqual(job.stats.status, "error")
            self.assertIn("unexpected decoder failure", job.stats.message)

    def test_write_error_aborts_without_rotating_cdns(self):
        with tempfile.TemporaryDirectory() as folder:
            out = str(Path(folder) / "capture_flv.mp4")
            tried = []

            class Api:
                def download_live_stream(self, url):
                    tried.append(url)
                    yield b"x" * 5000
                    yield b"x" * 5000

            class FailingWriter:
                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def write(self, data):
                    raise OSError("disk full")

                def flush(self):
                    pass

            real_open = open

            def fake_open(file, mode="r", *args, **kwargs):
                if str(file) == out and "w" in mode:
                    return FailingWriter()
                return real_open(file, mode, *args, **kwargs)

            job = RecordingJob(username="creator", stall_timeout=60)
            with patch("builtins.open", side_effect=fake_open):
                job._record_stream(
                    Api(), "creator", "123",
                    ["https://cdn/a.flv", "https://cdn/b.flv"], out,
                )

            self.assertEqual(len(tried), 1)  # no silent CDN rotation
            self.assertEqual(job.stats.status, "error")
            self.assertIn("Write/disk error", job.stats.message)
            self.assertIn("disk full", job.stats.message)


class StopWiringTests(unittest.TestCase):
    """Fix 3: cooperative stop wakes the active API client."""

    def test_request_stop_wakes_active_api(self):
        events = []
        job = RecordingJob(username="creator")
        job.stats.status = "recording"
        job._api_client = SimpleNamespace(shutdown=lambda: events.append("shutdown"))
        with patch.object(job, "is_running", return_value=True):
            self.assertTrue(job.request_stop())
        self.assertTrue(job.stop_event.is_set())
        self.assertEqual(events, ["shutdown"])
        self.assertEqual(job.stats.status, "stopping")

    def test_run_finally_shuts_down_api(self):
        events = []
        job = RecordingJob(username="creator")
        job._api_client = SimpleNamespace(shutdown=lambda: events.append("shutdown"))
        with patch.object(job, "_run_once", side_effect=lambda: None):
            job._run()
        self.assertEqual(events, ["shutdown"])

    def test_superseded_proxy_client_is_shut_down(self):
        events = []
        first = SimpleNamespace(
            shutdown=lambda: events.append("first"),
            get_room_id_from_user=lambda u: "123",
            resolve_stream=lambda rid, user=None: (
                True, {}, [{"url": "https://cdn/a.flv"}]
            ),
        )
        second = SimpleNamespace(
            shutdown=lambda: events.append("second"),
            get_room_id_from_user=lambda u: "123",
            resolve_stream=lambda rid, user=None: (
                True, {}, [{"url": "https://cdn/a.flv"}]
            ),
            download_live_stream=lambda url: iter([b"x" * 5000]),
        )

        def fake_api(proxy_override="__unset__"):
            return first if proxy_override == "__unset__" else second

        with tempfile.TemporaryDirectory() as folder:
            job = RecordingJob(username="creator", proxy="http://proxy", output_dir=folder)
            with patch.object(job, "_api", side_effect=fake_api), \
                 patch.object(job, "_convert", side_effect=lambda p: (p, True)):
                job._run_once()
            self.assertIn("first", events)
            self.assertIs(job._api_client, second)

    def test_run_finally_closes_api_sessions(self):
        events = []
        job = RecordingJob(username="creator")
        job._api_client = SimpleNamespace(
            shutdown=lambda: events.append("shutdown"),
            close=lambda: events.append("close"),
        )
        with patch.object(job, "_run_once", side_effect=lambda: None):
            job._run()
        self.assertEqual(events, ["shutdown", "close"])

    def test_superseded_proxy_client_is_closed(self):
        events = []
        first = SimpleNamespace(
            shutdown=lambda: events.append("first-shutdown"),
            close=lambda: events.append("first-close"),
            get_room_id_from_user=lambda u: "123",
            resolve_stream=lambda rid, user=None: (
                True, {}, [{"url": "https://cdn/a.flv"}]
            ),
        )
        second = SimpleNamespace(
            shutdown=lambda: events.append("second"),
            get_room_id_from_user=lambda u: "123",
            resolve_stream=lambda rid, user=None: (
                True, {}, [{"url": "https://cdn/a.flv"}]
            ),
            download_live_stream=lambda url: iter([b"x" * 5000]),
        )

        def fake_api(proxy_override="__unset__"):
            return first if proxy_override == "__unset__" else second

        with tempfile.TemporaryDirectory() as folder:
            job = RecordingJob(username="creator", proxy="http://proxy", output_dir=folder)
            with patch.object(job, "_api", side_effect=fake_api), \
                 patch.object(job, "_convert", side_effect=lambda p: (p, True)):
                job._run_once()
            self.assertIn("first-shutdown", events)
            self.assertIn("first-close", events)
            self.assertIs(job._api_client, second)

    def test_close_api_is_defensive(self):
        events = []
        job = RecordingJob(username="creator")

        def broken_shutdown():
            raise RuntimeError("cannot wake waits")

        api = SimpleNamespace(
            shutdown=broken_shutdown,
            close=lambda: events.append("close"),
        )
        job._close_api(api)
        self.assertEqual(events, ["close"])
        job._close_api(SimpleNamespace())  # neither method exists
        job._close_api(None)  # nothing to tear down


class ElapsedTests(unittest.TestCase):
    """Fix 4: stats.elapsed is session-wide, not reset per CDN."""

    def test_elapsed_keeps_growing_across_cdn_rotation(self):
        with tempfile.TemporaryDirectory() as folder:
            out = str(Path(folder) / "capture_flv.mp4")
            clock = [1000.0]

            class Api:
                def download_live_stream(self, url):
                    if url.endswith("a.flv"):
                        yield b"x" * 100  # below minimum -> rotate CDN
                        clock[0] = 1010.0
                    else:
                        yield b"x" * 5000

            job = RecordingJob(username="creator", stall_timeout=60)
            fake_time_mod = SimpleNamespace(time=lambda: clock[0])
            with patch.object(rs, "time", fake_time_mod), \
                 patch.object(job, "_convert", side_effect=lambda p: (p, True)):
                job._record_stream(
                    Api(), "creator", "123",
                    ["https://cdn/a.flv", "https://cdn/b.flv"], out,
                )

            self.assertEqual(job.stats.started_at, 1000.0)
            self.assertGreaterEqual(job.stats.elapsed, 10.0)


class TelegramUploadTests(unittest.TestCase):
    """Fix 5: Telegram upload is bounded and stop-aware."""

    def test_timeout_and_stop_are_honoured(self):
        with tempfile.TemporaryDirectory() as folder:
            video = Path(folder) / "clip.mp4"
            video.write_bytes(b"x")
            job = RecordingJob(username="creator")
            messages = []
            job.on_event = lambda kind, payload: messages.append(payload.get("message", ""))
            started = threading.Event()
            release = threading.Event()

            def slow_upload(path):
                started.set()
                release.wait(5)
                return True

            try:
                with patch.object(rs, "_do_telegram_upload", side_effect=slow_upload):
                    job._telegram_upload(str(video), timeout=0.05)
                    self.assertTrue(started.is_set())
                    self.assertFalse(job.stop_event.is_set())
                    self.assertTrue(any("timed out" in m for m in messages))

                    job.stop_event.set()
                    started.clear()
                    job._telegram_upload(str(video), timeout=1)
                    self.assertFalse(started.is_set())
            finally:
                release.set()  # let the daemon worker exit cleanly

    def test_timed_out_upload_does_not_block_later_uploads(self):
        """An abandoned worker must not leave the upload guard held forever.

        The first asyncio.run blocks past the parent's bounded join. With the
        old module-wide Lock held inside upload(), the second worker would wait
        on that abandoned worker's lock and never get to run.
        """
        with tempfile.TemporaryDirectory() as folder:
            video = Path(folder) / "clip.mp4"
            video.write_bytes(b"x")
            job = RecordingJob(username="creator")
            first_started = threading.Event()
            release_first = threading.Event()
            second_completed = threading.Event()
            calls = []

            def fake_run(coro):
                coro.close()  # never await the coroutine we are replacing
                calls.append(1)
                if len(calls) == 1:
                    first_started.set()
                    release_first.wait(10)
                else:
                    second_completed.set()
                return False

            try:
                with patch.object(telegram_mod.Telegram, "__init__", return_value=None), \
                     patch.object(telegram_mod.asyncio, "run", side_effect=fake_run):
                    job._telegram_upload(str(video), timeout=0.05)
                    self.assertTrue(first_started.is_set())

                    # The first worker is still alive, but the parent released
                    # the guard after the timeout, so this one must proceed.
                    job._telegram_upload(str(video), timeout=1.0)
                    self.assertTrue(second_completed.wait(0.5))
                    self.assertEqual(len(calls), 2)
            finally:
                release_first.set()  # let the abandoned daemon worker exit


class PathSuffixTests(unittest.TestCase):
    """Fix 6: only the filename's capture suffix is rewritten."""

    def test_renamed_only_changes_filename(self):
        path = str(Path("archive_flv.mp4") / "TK_creator_x_flv.mp4")
        self.assertEqual(rs._renamed(path, ".mp4"), str(Path("archive_flv.mp4") / "TK_creator_x.mp4"))
        self.assertEqual(rs._renamed(path, ".flv"), str(Path("archive_flv.mp4") / "TK_creator_x.flv"))

    def test_successful_conversion_keeps_parent_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            parent = Path(folder) / "archive_flv.mp4"
            parent.mkdir()
            src = parent / "TK_creator_x_flv.mp4"
            src.write_bytes(b"FLVDATA")

            def fake_run(cmd, **kwargs):
                Path(cmd[-1]).write_bytes(b"MP4DATA")
                return SimpleNamespace(returncode=0)

            with patch("gui.recorder_service.subprocess.run", side_effect=fake_run):
                job = RecordingJob(ffmpeg_path="ffmpeg")
                final, ok = job._convert(str(src))

            self.assertTrue(ok)
            self.assertEqual(Path(final), parent / "TK_creator_x.mp4")
            self.assertTrue(Path(final).exists())
            self.assertTrue(src.parent.exists())

    def test_failed_conversion_renames_only_filename(self):
        with tempfile.TemporaryDirectory() as folder:
            parent = Path(folder) / "archive_flv.mp4"
            parent.mkdir()
            src = parent / "TK_creator_x_flv.mp4"
            src.write_bytes(b"FLVDATA")

            job = RecordingJob(ffmpeg_path=sys.executable)
            final, ok = job._convert(str(src))

            self.assertFalse(ok)
            self.assertEqual(Path(final), parent / "TK_creator_x.flv")
            self.assertTrue(Path(final).exists())


class SysPathTests(unittest.TestCase):
    """Fix 7: repeated helper calls never grow sys.path."""

    def test_path_insertion_is_idempotent(self):
        target = rs._SRC_DIR
        before = sys.path.count(target)

        for _ in range(5):
            rs._ensure_src_path()
        with patch("core.tiktok_api.TikTokAPI"):
            for _ in range(5):
                RecordingJob(username="creator")._api()
            LiveInfoFetcher()._api()

        self.assertEqual(sys.path.count(target), before)


class StopReportingTests(unittest.TestCase):
    """Fix 8: a requested stop is never reported as an error."""

    def test_stop_during_stream_teardown_is_clean(self):
        with tempfile.TemporaryDirectory() as folder:
            out = str(Path(folder) / "capture_flv.mp4")

            class Api:
                def download_live_stream(self, url):
                    yield b"x" * 5000
                    job.stop_event.set()
                    raise RuntimeError("generator closed by stop")

            job = RecordingJob(username="creator", stall_timeout=60)
            with patch.object(job, "_convert", side_effect=lambda p: (p, True)):
                job._record_stream(Api(), "creator", "123", ["https://cdn/a.flv"], out)

            self.assertEqual(job.stats.status, "stopped")
            self.assertIn("Stopped", job.stats.message)

    def test_run_treats_exception_after_stop_as_clean(self):
        job = RecordingJob(username="creator")

        def stop_then_fail():
            job.stop_event.set()
            raise LiveNotFound("all CDNs failed")

        with patch.object(job, "_run_once", side_effect=stop_then_fail):
            job._run()
        self.assertEqual(job.stats.status, "stopped")


class StartResetTests(unittest.TestCase):
    """Fix 9: a job object can be reused for a new session."""

    def test_start_clears_stale_run_state(self):
        job = RecordingJob(username="creator")
        job._finished_sent = True
        job._last_push = 999.0
        job.stop_event.set()
        for field, value in (
            ("status", "done"), ("message", "old"), ("elapsed", 99.0),
            ("bytes_written", 1234), ("started_at", 12.0),
            ("live_url_index", 3), ("live_url_total", 4),
        ):
            setattr(job.stats, field, value)

        with patch.object(job, "_run", side_effect=lambda: None):
            job.start()
            job.thread.join(timeout=2)

        self.assertFalse(job._finished_sent)
        self.assertFalse(job.stop_event.is_set())
        self.assertEqual(job._last_push, 0.0)
        self.assertEqual(job.stats.status, "idle")
        self.assertEqual(job.stats.message, "")
        self.assertEqual(job.stats.elapsed, 0.0)
        self.assertEqual(job.stats.bytes_written, 0)
        self.assertEqual(job.stats.started_at, 0.0)
        self.assertEqual(job.stats.live_url_index, 0)
        self.assertEqual(job.stats.live_url_total, 0)


class ApiFactoryTests(unittest.TestCase):
    """Fix 10: signature introspection instead of a broad TypeError catch."""

    def test_unsupported_extras_are_omitted(self):
        profile, pacing = object(), object()
        job = RecordingJob(username="creator", profile=profile, pacing=pacing)

        class OldApi:
            def __init__(self, proxy, cookies, device_id=None, use_tikrec=True):
                self.args = (proxy, cookies, device_id, use_tikrec)
                self.profile = None
                self.pacing = None

        with patch("core.tiktok_api.TikTokAPI", OldApi):
            api = job._api()
        self.assertEqual(api.args, (None, None, None, True))

    def test_supported_extras_are_kept(self):
        profile, pacing = object(), object()
        job = RecordingJob(username="creator", profile=profile, pacing=pacing)
        seen = {}

        class NewApi:
            def __init__(self, proxy, cookies, device_id=None, use_tikrec=True,
                         profile=None, pacing=None):
                seen["profile"] = profile
                seen["pacing"] = pacing

        with patch("core.tiktok_api.TikTokAPI", NewApi):
            job._api()
        self.assertIs(seen["profile"], profile)
        self.assertIs(seen["pacing"], pacing)

    def test_real_constructor_errors_are_not_swallowed(self):
        job = RecordingJob(username="creator")

        class BrokenApi:
            def __init__(self, **kwargs):
                raise ValueError("real constructor bug")

        with patch("core.tiktok_api.TikTokAPI", BrokenApi):
            with self.assertRaisesRegex(ValueError, "real constructor bug"):
                job._api()


class LiveInfoAsyncTests(unittest.TestCase):
    """Fix 11: a failing callback cannot kill the fetch worker."""

    def test_callback_exception_is_logged_not_raised(self):
        fetcher = LiveInfoFetcher()

        def bad_callback(info):
            raise ValueError("bad callback")

        with patch.object(fetcher, "fetch", return_value=LiveInfo(is_live=True)), \
             patch.object(live_info_mod._log, "exception") as log_exc:
            thread = fetcher.fetch_async("creator", callback=bad_callback)
            thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        log_exc.assert_called_once()

    def test_fetch_exception_is_logged_not_raised(self):
        fetcher = LiveInfoFetcher()
        with patch.object(fetcher, "fetch", side_effect=RuntimeError("boom")), \
             patch.object(live_info_mod._log, "exception") as log_exc:
            thread = fetcher.fetch_async("creator")
            thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        log_exc.assert_called_once()


if __name__ == "__main__":
    unittest.main()
