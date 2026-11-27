"""Regression tests for verified webapp bugs (no real network calls)."""
import http.client
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock, patch

from tests._path import *  # noqa: F401,F403
from gui.webapp import server as server_mod
from gui.webapp import state as state_mod
from gui.webapp import stream as stream_mod


def _request(port, method, target, body=None, headers=None, timeout=5):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    conn.request(method, target, body=body, headers=headers or {})
    res = conn.getresponse()
    payload = res.read()
    response_headers = dict((k.lower(), v) for k, v in res.getheaders())
    conn.close()
    return res.status, response_headers, payload


def _raw_request(port, head, timeout=3):
    """Send a raw request and return the beginning of the response."""
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
        sock.sendall(head)
        sock.settimeout(timeout)
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk
    return data


class _ServerTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self._old_output = server_mod.STATE.settings["output_dir"]
        server_mod.STATE.settings["output_dir"] = str(self.folder)
        self.httpd, self.port = server_mod.serve_background("127.0.0.1", 0)

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        server_mod.STATE.settings["output_dir"] = self._old_output
        self.tmp.cleanup()


class OriginAndBodyTests(_ServerTestCase):
    def test_cross_origin_mutation_is_rejected(self):
        server_mod.STATE.log("info", "keep-me")
        status, _headers, body = _request(
            self.port, "POST", "/api/logs/clear", body="{}",
            headers={
                "Content-Type": "application/json",
                "Origin": "https://evil.example",
            },
        )
        self.assertEqual(status, 403)
        self.assertNotIn(b"keep-me", body)
        self.assertTrue(any(e["message"] == "keep-me" for e in server_mod.STATE.logs))

    def test_wrong_loopback_port_is_rejected(self):
        status, _, _ = _request(
            self.port, "POST", "/api/stop-all", body="{}",
            headers={
                "Content-Type": "application/json",
                "Origin": f"http://127.0.0.1:{self.port + 1}",
            },
        )
        self.assertEqual(status, 403)

    def test_same_origin_and_localhost_are_accepted(self):
        for origin in (f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"):
            status, _, _ = _request(
                self.port, "POST", "/api/stop-all", body="{}",
                headers={"Content-Type": "application/json", "Origin": origin},
            )
            self.assertEqual(status, 200, origin)

    def test_non_json_content_type_is_415(self):
        status, _, body = _request(
            self.port, "POST", "/api/stop-all", body="{}",
            headers={"Content-Type": "text/plain"},
        )
        self.assertEqual(status, 415)
        self.assertIn(b"Unsupported Media Type", body)

    def test_missing_content_type_still_accepts_legacy_body(self):
        status, _, _ = _request(self.port, "POST", "/api/stop-all", body="{}")
        self.assertEqual(status, 200)

    def test_options_returns_405(self):
        status, headers, _ = _request(self.port, "OPTIONS", "/api/settings")
        self.assertEqual(status, 405)
        self.assertIn("get", headers.get("allow", "").lower())

    def test_negative_content_length_returns_400(self):
        response = _raw_request(
            self.port,
            b"POST /api/stop-all HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            b"Content-Length: -1\r\nConnection: close\r\n\r\n",
        )
        self.assertIn(b" 400 ", response.split(b"\r\n", 1)[0])

    def test_oversized_content_length_returns_413(self):
        response = _raw_request(
            self.port,
            b"POST /api/stop-all HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            b"Content-Length: 2097152\r\nConnection: close\r\n\r\n",
        )
        self.assertIn(b" 413 ", response.split(b"\r\n", 1)[0])

    def test_chunked_body_returns_411(self):
        response = _raw_request(
            self.port,
            b"POST /api/stop-all HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            b"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n",
        )
        self.assertIn(b" 411 ", response.split(b"\r\n", 1)[0])

    def test_stats_export_cannot_inject_headers(self):
        status, headers, _ = _request(
            self.port,
            "GET",
            "/api/stats/export?kind=%0D%0ASet-Cookie:%20evil%3D1",
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            headers.get("content-disposition"),
            'attachment; filename="stats-summary.csv"',
        )
        self.assertNotIn("set-cookie", headers)
        status, headers, _ = _request(self.port, "GET", "/api/stats/export?kind=sessions")
        self.assertEqual(status, 200)
        self.assertEqual(
            headers.get("content-disposition"),
            'attachment; filename="stats-sessions.csv"',
        )

    def test_stats_export_samples_still_works(self):
        status, headers, _ = _request(self.port, "GET", "/api/stats/export?kind=samples")
        self.assertEqual(status, 200)
        self.assertEqual(
            headers.get("content-disposition"),
            'attachment; filename="stats-samples.csv"',
        )


class SettingsPutTests(_ServerTestCase):
    def setUp(self):
        super().setUp()
        self._old_settings = dict(server_mod.STATE.settings)
        self.save_patcher = patch.object(server_mod.STATE, "save")
        self.save = self.save_patcher.start()

    def tearDown(self):
        self.save_patcher.stop()
        server_mod.STATE.settings.clear()
        server_mod.STATE.settings.update(self._old_settings)
        super().tearDown()

    def _put(self, payload):
        return _request(
            self.port, "PUT", "/api/settings", body=json.dumps(payload),
            headers={"Content-Type": "application/json"},
        )

    def test_bad_number_returns_400_without_poisoning_settings(self):
        before = dict(server_mod.STATE.settings)
        status, _, body = self._put({"poll_interval": "abc"})
        self.assertEqual(status, 400)
        self.assertIn(b"poll_interval", body)
        self.assertEqual(server_mod.STATE.settings, before)
        self.save.assert_not_called()

    def test_bad_value_aborts_every_other_update(self):
        before = dict(server_mod.STATE.settings)
        status, _, _ = self._put(
            {"theme": "light", "max_concurrent": "abc", "poll_interval": 120}
        )
        self.assertEqual(status, 400)
        self.assertEqual(server_mod.STATE.settings, before)

    def test_max_concurrent_is_clamped_to_at_least_one(self):
        status, _, body = self._put({"max_concurrent": 0, "poll_interval": 120})
        self.assertEqual(status, 200)
        response = json.loads(body)
        self.assertEqual(response["settings"]["max_concurrent"], 1)
        self.assertEqual(server_mod.STATE.settings["poll_interval"], 120)
        self.save.assert_called_once()

    def test_valid_numbers_are_coerced(self):
        status, _, body = self._put(
            {"check_concurrency": "5", "min_free_gb": "1.5", "poll_interval": 70}
        )
        self.assertEqual(status, 200)
        settings = json.loads(body)["settings"]
        self.assertEqual(settings["check_concurrency"], 5)
        self.assertEqual(settings["min_free_gb"], 1.5)
        self.assertEqual(settings["poll_interval"], 70)

    def test_put_honours_origin_check(self):
        status, _, _ = _request(
            self.port, "PUT", "/api/settings", body='{"poll_interval": 70}',
            headers={
                "Content-Type": "application/json",
                "Origin": "https://evil.example",
            },
        )
        self.assertEqual(status, 403)


class SidecarCleanupTests(_ServerTestCase):
    def test_delete_removes_metadata_and_thumbnail(self):
        video = self.folder / "TK_creator_delete.mp4"
        video.write_bytes(b"mp4")
        sidecar = video.with_suffix(".json")
        sidecar.write_text("{}", encoding="utf-8")
        thumb = video.with_suffix(".jpg")
        thumb.write_bytes(b"jpg")

        status, _, _ = _request(
            self.port, "POST", "/api/recordings/delete",
            body=json.dumps({"path": str(video)}),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        self.assertFalse(video.exists())
        self.assertFalse(sidecar.exists())
        self.assertFalse(thumb.exists())

    def test_retention_removes_metadata_and_thumbnail(self):
        old_settings = dict(server_mod.STATE.settings)
        with patch.object(server_mod.STATE, "save"):
            try:
                video = self.folder / "TK_creator_old.mp4"
                video.write_bytes(b"mp4")
                sidecar = video.with_suffix(".json")
                sidecar.write_text("{}", encoding="utf-8")
                thumb = video.with_suffix(".jpg")
                thumb.write_bytes(b"jpg")
                old = time.time() - 10 * 86400
                for item in (video, sidecar, thumb):
                    os.utime(item, (old, old))
                server_mod.STATE.settings["retention_days"] = 1
                self.assertEqual(server_mod.STATE.cleanup_retention(), 1)
                self.assertFalse(video.exists())
                self.assertFalse(sidecar.exists())
                self.assertFalse(thumb.exists())
            finally:
                server_mod.STATE.settings.clear()
                server_mod.STATE.settings.update(old_settings)


class ErrorLeakTests(_ServerTestCase):
    def test_patch_failure_is_generic(self):
        with patch.object(
            server_mod, "update_cookie_profile",
            side_effect=RuntimeError("secret /home/alice/cookies.json"),
        ):
            status, _, body = _request(
                self.port, "PATCH", "/api/cookie-profiles/0", body='{"name": "x"}',
                headers={"Content-Type": "application/json"},
            )
        self.assertEqual(status, 500)
        self.assertNotIn(b"secret", body)
        self.assertNotIn(b"alice", body)
        self.assertIn(b"Internal server error", body)

    def test_delete_failure_is_generic(self):
        with patch.object(
            server_mod, "delete_cookie_profile",
            side_effect=RuntimeError("secret /home/alice/cookies.json"),
        ):
            status, _, body = _request(self.port, "DELETE", "/api/cookie-profiles/0")
        self.assertEqual(status, 500)
        self.assertNotIn(b"secret", body)
        self.assertIn(b"Internal server error", body)


class EventSubscriberTests(unittest.TestCase):
    def test_failed_chunk_start_still_unsubscribes(self):
        q = object()
        handler = server_mod.Handler.__new__(server_mod.Handler)
        with patch.object(state_mod.STATE, "subscribe", return_value=q), \
                patch.object(state_mod.STATE, "unsubscribe") as unsubscribe, \
                patch.object(server_mod.Handler, "_chunk_start", side_effect=RuntimeError("boom")), \
                patch.object(server_mod.Handler, "_chunk_end"):
            with self.assertRaises(RuntimeError):
                handler._events()
            unsubscribe.assert_called_once_with(q)


class CookieProfileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name) / "cookies.json"
        self.base.write_text(
            json.dumps({"name": "base", "cookies": {"sessionid": "base"}}),
            encoding="utf-8",
        )
        self.patcher = patch.object(state_mod, "COOKIES_PATH", self.base)
        self.patcher.start()
        state_mod.invalidate_cookie_cache()

    def tearDown(self):
        state_mod.invalidate_cookie_cache()
        self.patcher.stop()
        self.tmp.cleanup()

    def test_three_adds_in_one_second_do_not_overwrite_each_other(self):
        for index in range(3):
            profiles = state_mod.add_cookie_profile(
                "same-name", {"sessionid": f"session-{index}"}
            )
            self.assertIsNotNone(profiles)
        self.assertEqual(len(profiles), 4)
        profiles = state_mod.read_cookie_profiles()
        cookies = {p["cookies"]["sessionid"] for p in profiles}
        self.assertEqual(cookies, {"base", "session-0", "session-1", "session-2"})
        sources = [p["source"] for p in profiles]
        self.assertEqual(len(set(sources)), 4)

    def test_concurrent_adds_create_unique_files(self):
        errors = []

        def worker(index):
            try:
                state_mod.add_cookie_profile("parallel", {"sessionid": f"p-{index}"})
            except Exception as exc:  # pragma: no cover - failure path
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        profiles = state_mod.read_cookie_profiles()
        self.assertEqual(len(profiles), 9)
        self.assertEqual(len({p["source"] for p in profiles}), 9)

    def test_cache_signature_and_data_are_swapped_together(self):
        self.assertIsInstance(state_mod._COOKIE_CACHE_LOCK, type(threading.Lock()))
        errors = []

        def worker():
            try:
                for _ in range(60):
                    state_mod.invalidate_cookie_cache()
                    sources = state_mod._read_cookie_sources()
                    self.assertTrue(all(isinstance(item[0], Path) for item in sources))
            except Exception as exc:  # pragma: no cover - failure path
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        state_mod.invalidate_cookie_cache()
        sources = state_mod._read_cookie_sources()
        self.assertEqual(sources[0][1]["cookies"]["sessionid"], "base")


class _RecordingExecutor:
    """Wraps a real pool so the test can inspect shutdown() arguments."""

    instances = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.shutdown_kwargs = None
        self._real = ThreadPoolExecutor(**kwargs)
        _RecordingExecutor.instances.append(self)

    def submit(self, *args, **kwargs):
        return self._real.submit(*args, **kwargs)

    def shutdown(self, **kwargs):
        self.shutdown_kwargs = kwargs
        return self._real.shutdown(**kwargs)


class CheckAllTests(unittest.TestCase):
    def test_gate_waits_for_started_checks(self):
        tmp = tempfile.TemporaryDirectory()
        folder = Path(tmp.name)
        with patch.object(state_mod, "STATE_DB_PATH", folder / "state.sqlite3"), \
                patch.object(state_mod, "STATE_PATH", folder / "state.json"):
            app = state_mod.AppState()
            _RecordingExecutor.instances = []
            try:
                app.add_account("creator")
                with patch.object(app, "check_account", return_value=None), \
                        patch.object(state_mod, "ThreadPoolExecutor", _RecordingExecutor):
                    app._check_all_cycle(automatic=False)
                self.assertEqual(len(_RecordingExecutor.instances), 1)
                kwargs = _RecordingExecutor.instances[0].shutdown_kwargs
                self.assertIs(kwargs.get("wait"), True)
                self.assertIs(kwargs.get("cancel_futures"), True)
                self.assertFalse(app._check_all_running)
            finally:
                app.jobs.clear()
                app.shutdown()
                tmp.cleanup()


class _FakeResponse:
    def __init__(self, chunks):
        self.chunks = chunks

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def raise_for_status(self):
        return None

    def iter_content(self, chunk_size):
        return iter(self.chunks)


class MediaSessionTests(unittest.TestCase):
    def setUp(self):
        stream_mod.close_sessions()

    def tearDown(self):
        stream_mod.close_sessions()

    def test_one_session_per_thread_and_config(self):
        sessions = {}

        def worker():
            sessions[threading.get_ident()] = stream_mod._session(
                {"sessionid": "abc"}, device_id="device"
            )

        threads = [threading.Thread(target=worker) for _ in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(sessions), 3)
        self.assertEqual(len({id(session) for session in sessions.values()}), 3)
        main = stream_mod._session({"sessionid": "abc"}, device_id="device")
        self.assertIs(main, stream_mod._session({"sessionid": "abc"}, device_id="device"))
        self.assertNotIn(id(main), {id(s) for s in sessions.values()})

    def test_session_cache_is_bounded_and_closes_evicted_sessions(self):
        with patch.object(stream_mod.requests.Session, "close", autospec=True) as close:
            stream_mod._session({"sessionid": "base"})
            for index in range(stream_mod._MAX_MEDIA_SESSIONS + 6):
                stream_mod._session({"sessionid": f"s-{index}"}, device_id=str(index))
            self.assertLessEqual(
                len(stream_mod._MEDIA_SESSIONS), stream_mod._MAX_MEDIA_SESSIONS
            )
            self.assertGreaterEqual(close.call_count, 1)

    def test_close_sessions_clears_cache(self):
        stream_mod._session({"sessionid": "one"})
        stream_mod._session({"sessionid": "two"}, device_id="other")
        self.assertGreater(len(stream_mod._MEDIA_SESSIONS), 0)
        with patch.object(stream_mod.requests.Session, "close", autospec=True) as close:
            stream_mod.close_sessions()
        self.assertEqual(len(stream_mod._MEDIA_SESSIONS), 0)
        self.assertEqual(close.call_count, 2)

    def test_cookie_jar_that_cannot_scope_is_not_given_domainless_cookies(self):
        class MinimalJar:
            def __init__(self):
                self.updated = []

            def set(self, name, value, **kwargs):
                raise TypeError("no domain support")

            def update(self, mapping):
                self.updated.append(dict(mapping))

        jar = MinimalJar()
        session = MagicMock()
        session.cookies = jar
        with patch.object(stream_mod.requests, "Session", return_value=session), \
                patch.object(stream_mod.logger, "debug") as debug:
            stream_mod._session({"sessionid": "SECRET"})
        self.assertEqual(jar.updated, [], "domain-less cookie fallback returned")
        debug.assert_called_once()
        self.assertIn("sessionid", str(debug.call_args))

    def test_cookies_are_scoped_to_tiktok_domain(self):
        session = stream_mod._session({"sessionid": "SECRET"})
        cookies = list(session.cookies)
        self.assertEqual(len(cookies), 1)
        self.assertEqual(cookies[0].domain, ".tiktok.com")
        self.assertEqual(cookies[0].path, "/")

    def test_streaming_body_is_still_forwarded(self):
        session = MagicMock()
        session.get.return_value = _FakeResponse([b"ab", b"cd"])
        chunks = []
        with patch.object(stream_mod, "_session", return_value=session), \
                patch.object(stream_mod, "_allowed", return_value=True):
            stream_mod.pipe_asset(
                "https://cdn.tiktok.com/asset.ts", chunks.append
            )
        self.assertEqual(b"".join(chunks), b"abcd")
        self.assertIs(session.get.call_args.kwargs.get("stream"), True)


if __name__ == "__main__":
    unittest.main()
