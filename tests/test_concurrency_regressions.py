"""Deterministic regressions for the wave-2 concurrency fixes.

Everything here is isolated: temporary app-data/cookie/output directories,
fake jobs and blocking work functions.  No live DB, cookies, recordings,
ffmpeg binary or network call is used.  The module redirects the app-data
directory *before* importing the app so even the import-time singleton lands
in a temp folder.
"""
import atexit
import http.client
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

# Must be set before gui.webapp.state/server are imported.
_DATA_DIR = tempfile.mkdtemp(prefix="tikrec-concurrency-")
os.environ["TIKTOK_RECORDER_DATA_DIR"] = _DATA_DIR
os.environ["TIKTOK_RECORDER_LOG_FILE"] = "0"
atexit.register(shutil.rmtree, _DATA_DIR, ignore_errors=True)

from tests._path import *  # noqa: E402,F401,F403  (adds src/ to sys.path)

import gui.webapp.server as server_mod  # noqa: E402
import gui.webapp.state as state_mod  # noqa: E402
from gui.recorder_service import RecordingStats  # noqa: E402
from gui.webapp.storage import StateStorage  # noqa: E402

_REPO = Path(__file__).resolve().parents[1]


class _TempAppMixin:
    """Build a fresh AppState whose DB/cookies/output live in a temp dir."""

    def _new_app(self):
        tmp = tempfile.TemporaryDirectory(
            prefix="tikrec-state-", ignore_cleanup_errors=True
        )
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        db = folder / "gui_state.sqlite3"
        cookie_file = folder / "cookies.json"
        cookie_file.write_text(
            json.dumps({"name": "base", "cookies": {}}), encoding="utf-8"
        )
        with patch.multiple(
            state_mod,
            STATE_DB_PATH=db,
            STATE_PATH=folder / "gui_state.json",
            COOKIES_PATH=cookie_file,
        ):
            app = state_mod.AppState()
        # Register shutdown before cleanup (cleanups run in reverse order).
        self.addCleanup(app.shutdown)
        app.settings["output_dir"] = str(folder)
        return app, folder, db

    @staticmethod
    def _wait_for(predicate, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.01)
        return predicate()


class StaleSnapshotTests(_TempAppMixin, unittest.TestCase):
    def test_two_threads_mutating_different_settings_keep_both(self):
        """A save must snapshot AND write under the state lock."""
        app, folder, db = self._new_app()
        original_save = app.storage.save
        a_in_save = threading.Event()
        b_called = threading.Event()
        b_saved = threading.Event()
        errors = []

        def gated_save(payload):
            if payload.get("settings", {}).get("theme") == "light":
                a_in_save.set()
                # Thread B must get a chance to finish while A is inside save.
                # With the lock fix B blocks on app.lock, so this only delays A
                # briefly; without it B overwrites the DB first and A then
                # writes its stale snapshot on top.
                b_saved.wait(0.2)
            return original_save(payload)

        def thread_a():
            try:
                app.settings["theme"] = "light"
                app.save()
            except Exception as exc:  # surfaced below
                errors.append(exc)

        def thread_b():
            b_called.set()
            try:
                app.settings["max_concurrent"] = 2
                app.save()
            except Exception as exc:  # surfaced below
                errors.append(exc)
            finally:
                b_saved.set()

        with patch.object(app.storage, "save", side_effect=gated_save):
            ta = threading.Thread(target=thread_a, name="save-a")
            tb = threading.Thread(target=thread_b, name="save-b")
            ta.start()
            self.assertTrue(a_in_save.wait(3), "first save never started")
            tb.start()
            self.assertTrue(b_called.wait(3), "second thread never ran")
            ta.join(3)
            tb.join(3)

        self.assertEqual(errors, [])
        self.assertFalse(ta.is_alive())
        self.assertFalse(tb.is_alive())
        storage = StateStorage(db)
        try:
            raw = storage.load()
        finally:
            storage.close()
        self.assertEqual(raw["settings"].get("theme"), "light")
        self.assertEqual(raw["settings"].get("max_concurrent"), 2)


class AccountLifecycleTests(_TempAppMixin, unittest.TestCase):
    def test_remove_account_interleaved_with_start_leaves_no_orphan(self):
        """Stop + unregister must be one critical section."""
        app, folder, _db = self._new_app()
        self.addCleanup(app.jobs.clear)
        app.add_account("creator")
        app.settings["min_free_gb"] = 0
        stop_entered = threading.Event()
        release_stop = threading.Event()
        starter_done = threading.Event()
        instances = []

        class FakeJob:
            def __init__(self, **kwargs):
                self.username = kwargs.get("username", "")
                self._running = True
                self.stats = RecordingStats(
                    username=self.username, status="recording"
                )
                instances.append(self)

            def is_running(self):
                return self._running

            def start(self):
                return None

            def request_stop(self):
                self._running = False

            def stop(self):
                stop_entered.set()
                release_stop.wait(3)
                self._running = False

        errors = []

        def remover():
            try:
                app.remove_account("creator")
            except Exception as exc:  # surfaced below
                errors.append(exc)

        def starter():
            try:
                app.start_recording("creator")
            except Exception as exc:  # surfaced below
                errors.append(exc)
            finally:
                starter_done.set()

        with patch.object(state_mod, "RecordingJob", FakeJob), \
                patch.object(app, "_api_extras", return_value={}), \
                patch.object(app, "_notify"), \
                patch.object(state_mod.shutil, "disk_usage",
                             return_value=SimpleNamespace(free=10 ** 12)):
            app.start_recording("creator")  # seed the job that will be removed
            self.assertEqual(len(instances), 1)

            ta = threading.Thread(target=remover, name="remover")
            tb = threading.Thread(target=starter, name="starter")
            ta.start()
            self.assertTrue(stop_entered.wait(3), "stop() was never called")
            tb.start()
            # Let the starter reach save/insert while the remover is paused.
            starter_done.wait(0.2)
            release_stop.set()
            ta.join(3)
            tb.join(3)

        self.assertEqual(errors, [])
        self.assertFalse(ta.is_alive())
        self.assertFalse(tb.is_alive())
        self.assertFalse(
            any(job.is_running() for job in instances),
            "a recording was left running after its account was removed",
        )
        self.assertFalse(app.jobs)


class CookieProfileConcurrencyTests(_TempAppMixin, unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(
            prefix="tikrec-cookies-", ignore_cleanup_errors=True
        )
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.cookie_file = self.folder / "cookies.json"
        self.cookie_file.write_text(
            json.dumps({"name": "base", "cookies": {"sessionid": "base"}}),
            encoding="utf-8",
        )
        self.patcher = patch.object(state_mod, "COOKIES_PATH", self.cookie_file)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        state_mod.invalidate_cookie_cache()
        self.addCleanup(state_mod.invalidate_cookie_cache)

        state_mod.add_cookie_profile("Alpha", {"sessionid": "alpha"})
        state_mod.add_cookie_profile("Beta", {"sessionid": "beta"})
        profiles = state_mod.read_cookie_profiles()
        alpha = next(p for p in profiles if p["name"] == "Alpha")
        beta = next(p for p in profiles if p["name"] == "Beta")
        self.alpha_path = Path(alpha["source"])
        self.beta_path = Path(beta["source"])
        self.beta_index = beta["index"]

    def test_delete_and_update_do_not_write_the_deleted_file(self):
        """All cookie CRUD shares one lock and re-verifies the resolved path."""
        unlinked = threading.Event()
        release_delete = threading.Event()
        update_called = threading.Event()
        errors = []
        real_invalidate = state_mod.invalidate_cookie_cache

        def gated_invalidate():
            if threading.current_thread().name == "cookie-deleter":
                unlinked.set()
                release_delete.wait(3)
            return real_invalidate()

        def deleter():
            try:
                state_mod.delete_cookie_profile(self.beta_index)
            except Exception as exc:  # surfaced below
                errors.append(exc)

        def updater():
            update_called.set()
            try:
                state_mod.update_cookie_profile(
                    self.beta_index, {"cookies": {"sessionid": "hijacked"}}
                )
            except Exception as exc:  # surfaced below
                errors.append(exc)

        with patch.object(state_mod, "invalidate_cookie_cache",
                          side_effect=gated_invalidate):
            td = threading.Thread(target=deleter, name="cookie-deleter")
            tu = threading.Thread(target=updater, name="cookie-updater")
            td.start()
            self.assertTrue(unlinked.wait(3), "delete never unlinked the file")
            tu.start()
            self.assertTrue(update_called.wait(3), "update never ran")
            release_delete.set()
            td.join(3)
            tu.join(3)

        self.assertEqual(errors, [])
        self.assertFalse(td.is_alive())
        self.assertFalse(tu.is_alive())
        # The deleted profile must stay deleted: no stale-index resurrection.
        self.assertFalse(self.beta_path.exists())
        # The surviving profiles were never touched.
        for path, expected in (
            (self.cookie_file, "base"),
            (self.alpha_path, "alpha"),
        ):
            with self.subTest(path=path.name):
                self.assertTrue(path.is_file())
                data = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(data["cookies"]["sessionid"], expected)
        for path in self.folder.glob("cookies-*.json"):
            with self.subTest(valid_json=path.name):
                json.loads(path.read_text(encoding="utf-8"))


class HeavyJobPoolTests(unittest.TestCase):
    def _finished(self, tokens, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            snapshots = [server_mod._heavy_snapshot(t) for t in tokens]
            if all(
                s.get("finished") is not None
                and s.get("status") in ("done", "error")
                for s in snapshots
            ):
                return snapshots
            time.sleep(0.01)
        return [server_mod._heavy_snapshot(t) for t in tokens]

    def test_submissions_never_exceed_the_worker_cap(self):
        release = threading.Event()
        at_cap = threading.Event()
        guard = threading.Lock()
        seen = {"active": 0, "peak": 0}

        def work():
            with guard:
                seen["active"] += 1
                seen["peak"] = max(seen["peak"], seen["active"])
                if seen["active"] >= server_mod.HEAVY_WORKERS:
                    at_cap.set()
            try:
                release.wait(3)
            finally:
                with guard:
                    seen["active"] -= 1
            return {"status": "done"}

        tokens = []
        try:
            for index in range(server_mod.HEAVY_WORKERS + 5):
                _snapshot, token, _created = server_mod._heavy_submit(
                    f"cap-{uuid.uuid4().hex}", work
                )
                tokens.append(token)
            self.assertTrue(at_cap.wait(3), "workers never reached the cap")
            self.assertLessEqual(seen["peak"], server_mod.HEAVY_WORKERS)
        finally:
            release.set()
        snapshots = self._finished(tokens)
        self.assertTrue(
            all(s.get("status") == "done" for s in snapshots), snapshots
        )

    def test_duplicate_key_submissions_coalesce(self):
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def work():
            calls.append(1)
            entered.set()
            release.wait(3)
            return {"status": "done"}

        key = f"dup-{uuid.uuid4().hex}"
        first, token_a, created_a = server_mod._heavy_submit(key, work)
        try:
            self.assertTrue(entered.wait(3), "first job never started")
            second, token_b, created_b = server_mod._heavy_submit(key, work)
            self.assertTrue(created_a)
            self.assertFalse(created_b)
            self.assertEqual(token_a, token_b)
            self.assertEqual(second.get("token"), token_a)
            self.assertEqual(len(calls), 1)
        finally:
            release.set()
        snapshots = self._finished([token_a])
        self.assertEqual(snapshots[0].get("status"), "done")
        self.assertEqual(len(calls), 1)


class SSELimitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(
            prefix="tikrec-sse-", ignore_cleanup_errors=True
        )
        self.addCleanup(self.tmp.cleanup)
        self._old_output = server_mod.STATE.settings["output_dir"]
        server_mod.STATE.settings["output_dir"] = self.tmp.name
        self.addCleanup(
            server_mod.STATE.settings.__setitem__, "output_dir", self._old_output
        )
        self.hb_patcher = patch.object(server_mod, "SSE_HEARTBEAT_S", 0.2)
        self.hb_patcher.start()
        self.addCleanup(self.hb_patcher.stop)
        # The subscriber counter is process-global; a previous test module's
        # handler thread may still be tearing down under a loaded suite.
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with server_mod._SSE_LOCK:
                if server_mod._SSE_CONNECTIONS == 0:
                    break
            time.sleep(0.02)
        else:
            with server_mod._SSE_LOCK:
                server_mod._SSE_CONNECTIONS = 0
        self.httpd, self.port = server_mod.serve_background("127.0.0.1", 0)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.connections = []
        self.addCleanup(self._close_connections)

    def _close_connections(self):
        for conn in self.connections:
            try:
                conn.close()
            except Exception:
                pass
        self.connections.clear()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with server_mod._SSE_LOCK:
                if server_mod._SSE_CONNECTIONS == 0:
                    return
            time.sleep(0.02)

    def _sse_connection_count(self):
        with server_mod._SSE_LOCK:
            return server_mod._SSE_CONNECTIONS

    def test_connection_cap_returns_429(self):
        self.assertEqual(self._sse_connection_count(), 0)
        for _ in range(server_mod.SSE_MAX_CONNECTIONS):
            conn = http.client.HTTPConnection(
                "127.0.0.1", self.port, timeout=5
            )
            conn.request("GET", "/api/events")
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            self.connections.append(conn)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and (
            self._sse_connection_count() < server_mod.SSE_MAX_CONNECTIONS
        ):
            time.sleep(0.02)
        self.assertEqual(
            self._sse_connection_count(), server_mod.SSE_MAX_CONNECTIONS
        )

        extra = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            extra.request("GET", "/api/events")
            response = extra.getresponse()
            body = response.read()
            self.assertEqual(response.status, 429)
            self.assertIn(b"Too many", body)
        finally:
            extra.close()

    def test_full_subscriber_queue_emits_overflow_and_unsubscribes(self):
        handler = server_mod.Handler.__new__(server_mod.Handler)
        sub_queue = queue.Queue(maxsize=4)
        for index in range(4):
            sub_queue.put_nowait({"type": "log", "index": index})
        chunks = []
        unsubscribed = []

        with patch.object(server_mod.STATE, "subscribe", return_value=sub_queue), \
                patch.object(server_mod.STATE, "unsubscribe",
                             side_effect=unsubscribed.append), \
                patch.object(handler, "_chunk_start"), \
                patch.object(handler, "_chunk",
                             side_effect=lambda data: chunks.append(data)), \
                patch.object(handler, "_chunk_end"):
            handler._events()

        self.assertTrue(
            any(b"event: overflow" in chunk for chunk in chunks), chunks
        )
        self.assertEqual(unsubscribed, [sub_queue])
        self.assertEqual(self._sse_connection_count(), 0)


class RetentionVsActiveRecordingTests(_TempAppMixin, unittest.TestCase):
    def test_active_recording_and_its_sidecars_are_kept(self):
        app, folder, _db = self._new_app()
        app.settings["retention_days"] = 1
        old = time.time() - 10 * 86400

        active = folder / "TK_active.mp4"
        active.write_bytes(b"mp4")
        active_json = active.with_suffix(".json")
        active_jpg = active.with_suffix(".jpg")
        active_json.write_text(
            json.dumps({"file": active.name, "recorded_at": old}),
            encoding="utf-8",
        )
        active_jpg.write_bytes(b"jpeg")

        expired = folder / "TK_expired.mp4"
        expired.write_bytes(b"mp4")
        expired.with_suffix(".json").write_text(
            json.dumps({"file": expired.name, "recorded_at": old}),
            encoding="utf-8",
        )
        expired.with_suffix(".jpg").write_bytes(b"jpeg")

        # A same-stem sidecar that does not describe the video must survive.
        foreign = folder / "TK_foreign.mp4"
        foreign.write_bytes(b"mp4")
        foreign.with_suffix(".json").write_text(
            json.dumps({"file": "someone_else.mp4", "recorded_at": old}),
            encoding="utf-8",
        )
        foreign.with_suffix(".jpg").write_bytes(b"jpeg")

        for path in (active, expired, foreign):
            os.utime(path, (old, old))

        fake_job = SimpleNamespace(
            is_running=lambda: True,
            stats=SimpleNamespace(output_file=str(active)),
        )
        app.jobs["creator"] = fake_job
        try:
            deleted = app.cleanup_retention()
        finally:
            app.jobs.clear()  # fake job has no stop()/thread for shutdown()

        # The expired recording and the foreign one are removed; the active
        # recording is protected along with both of its sidecars.
        self.assertEqual(deleted, 2)
        self.assertTrue(active.exists())
        self.assertTrue(active_json.exists())
        self.assertTrue(active_jpg.exists())
        self.assertFalse(expired.exists())
        self.assertFalse(expired.with_suffix(".json").exists())
        self.assertFalse(expired.with_suffix(".jpg").exists())
        # Unrelated same-stem sidecars are not collateral damage.
        self.assertFalse(foreign.exists())
        self.assertTrue(foreign.with_suffix(".json").exists())
        self.assertTrue(foreign.with_suffix(".jpg").exists())


class ImportIsolationTests(unittest.TestCase):
    def test_import_does_not_start_watcher_or_touch_repo_db(self):
        legacy_db = state_mod.ROOT / "gui_state.sqlite3"

        def snapshot(path):
            try:
                st = path.stat()
            except OSError:
                return None
            return (st.st_mtime_ns, st.st_size, st.st_ino)

        before = snapshot(legacy_db)
        data_dir = tempfile.mkdtemp(prefix="tikrec-import-")
        self.addCleanup(shutil.rmtree, data_dir, ignore_errors=True)
        script = """
import json, sys, threading
from pathlib import Path
data_dir, root = sys.argv[1], sys.argv[2]
import gui.webapp.paths as paths
import gui.webapp.state as st
import gui.webapp.server as srv
watchers = [t.name for t in threading.enumerate() if t.name == 'watcher']
print(json.dumps({
    'watchers': watchers,
    'app_watcher': st.STATE._watcher is not None,
    'db': str(Path(st.STATE_DB_PATH).resolve()),
    'legacy': str(Path(root, 'gui_state.sqlite3').resolve()),
    'server_loaded': hasattr(srv, 'Handler'),
}))
"""
        env = os.environ.copy()
        env["TIKTOK_RECORDER_DATA_DIR"] = data_dir
        env["TIKTOK_RECORDER_LOG_FILE"] = "0"
        env["PYTHONPATH"] = os.pathsep.join(
            [str(_REPO / "src"), str(_REPO), env.get("PYTHONPATH", "")]
        )
        result = subprocess.run(
            [sys.executable, "-c", script, data_dir, str(_REPO)],
            cwd=data_dir, env=env, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(
            result.returncode, 0,
            f"subprocess failed: {result.stdout}\n{result.stderr}",
        )
        payload = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(payload["watchers"], [])
        self.assertFalse(payload["app_watcher"])
        self.assertTrue(payload["server_loaded"])
        self.assertEqual(
            Path(payload["db"]), (Path(data_dir) / "gui_state.sqlite3").resolve()
        )
        self.assertTrue((Path(data_dir) / "gui_state.sqlite3").exists())
        self.assertEqual(snapshot(legacy_db), before)


if __name__ == "__main__":
    unittest.main()
