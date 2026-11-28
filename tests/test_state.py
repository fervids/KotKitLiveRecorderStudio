"""Tests for state persistence and schema hygiene."""
import atexit
import os
import shutil
import tempfile

# Must be set before importing gui.webapp.state (module-level STATE).
if not os.environ.get("TIKTOK_RECORDER_DATA_DIR"):
    _TEST_DATA_DIR = tempfile.mkdtemp(prefix="agent7-tests-state-")
    os.environ["TIKTOK_RECORDER_DATA_DIR"] = _TEST_DATA_DIR
    atexit.register(shutil.rmtree, _TEST_DATA_DIR, ignore_errors=True)

import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests._path import *  # noqa: F401,F403
from gui.webapp import state as state_mod


class StatePersistenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        folder = Path(self.tmp.name)
        self.db_path = folder / "gui_state.sqlite3"
        self.json_path = folder / "gui_state.json"
        self.db_patcher = patch.object(state_mod, "STATE_DB_PATH", self.db_path)
        self.json_patcher = patch.object(state_mod, "STATE_PATH", self.json_path)
        self.db_patcher.start()
        self.json_patcher.start()
        self.app = state_mod.AppState()

    def tearDown(self):
        self.app.shutdown()
        self.json_patcher.stop()
        self.db_patcher.stop()
        self.tmp.cleanup()

    def _payload(self):
        storage = state_mod.StateStorage(self.db_path)
        try:
            return storage.load()
        finally:
            storage.close()

    def test_save_writes_single_schema_version_and_room_id(self):
        self.app.add_account("creator")
        self.app.accounts["creator"]["room_id"] = "12345"
        self.app.save()

        raw = self._payload()
        self.assertEqual(raw["schema_version"], 1)
        acc = raw["accounts"][0]
        self.assertEqual(acc["room_id"], "12345")
        # The embedded store keeps one record per field, not two copies as the
        # old JSON writer did for tags/notes/priority.
        for key in ("tags", "notes", "priority"):
            self.assertEqual(list(acc).count(key), 1, key)
        # No JSON state file is written by the app any more.
        self.assertFalse(self.json_path.exists())

    def test_load_restores_room_id(self):
        payload = {
            "schema_version": 1,
            "accounts": [
                {"username": "creator", "room_id": "777", "auto_record": True}
            ],
            "order": ["creator"],
        }
        self.json_path.write_text(json.dumps(payload), encoding="utf-8")
        loaded = state_mod.AppState()
        try:
            self.assertEqual(loaded.accounts["creator"]["room_id"], "777")
            self.assertTrue(loaded.accounts["creator"]["auto_record"])
            # Legacy JSON was migrated into the embedded database.
            migrated = self._payload()
            self.assertEqual(migrated["accounts"][0]["room_id"], "777")
        finally:
            loaded.shutdown()

    def test_new_settings_have_safe_defaults(self):
        self.assertIn("use_tikrec", self.app.settings)
        self.assertIn("check_concurrency", self.app.settings)
        self.assertEqual(self.app.settings["check_concurrency"], 3)

    def test_export_json_is_a_valid_snapshot(self):
        self.app.add_account("creator")
        self.app.settings["theme"] = "light"
        raw = json.loads(self.app.export_json())
        self.assertEqual(raw["settings"]["theme"], "light")
        self.assertEqual(raw["accounts"][0]["username"], "creator")


class LegacyMigrationTests(unittest.TestCase):
    """Malformed legacy sources must never brick startup or poison the DB."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "gui_state.sqlite3"
        self.json_path = Path(self.tmp.name) / "gui_state.json"
        self.patchers = [
            patch.object(state_mod, "STATE_DB_PATH", self.db_path),
            patch.object(state_mod, "STATE_PATH", self.json_path),
            patch.object(state_mod, "COOKIES_PATH", Path(self.tmp.name) / "cookies.json"),
        ]
        for patcher in self.patchers:
            patcher.start()

    def tearDown(self):
        for patcher in reversed(self.patchers):
            patcher.stop()
        self.tmp.cleanup()

    def _write_json(self, value):
        self.json_path.write_text(json.dumps(value), encoding="utf-8")

    def test_malformed_legacy_variants_start_safely(self):
        cases = [
            [],
            "just-a-string",
            {"accounts": [{"username": "u", "priority": "high"}], "order": ["u"]},
            {"settings": {"poll_interval": "abc"}, "accounts": []},
            {"accounts": [42, {"username": "ok", "priority": "7"}]},
            {"settings": [], "stats": 5, "sessions_log": "bad", "accounts": {}},
        ]
        for index, bad in enumerate(cases):
            with self.subTest(case=index):
                db = Path(self.tmp.name) / f"case-{index}.sqlite3"
                self._write_json(bad)
                with patch.object(state_mod, "STATE_DB_PATH", db):
                    app = state_mod.AppState()
                    try:
                        self.assertGreaterEqual(app.settings["poll_interval"], 65)
                        for account in app.accounts.values():
                            self.assertIsInstance(account["priority"], int)
                            self.assertTrue(state_mod.sanitize_username(account["username"]))
                        storage = state_mod.StateStorage(db)
                        persisted = storage.load()
                        storage.close()
                        self.assertNotIn("high", json.dumps(persisted))
                        self.assertTrue(all(
                            isinstance(a, dict) for a in persisted["accounts"]
                        ))
                    finally:
                        app.shutdown()

    def test_bad_json_cannot_repoison_after_migration_marker(self):
        self._write_json({"accounts": [{"username": "bad", "priority": "high"}]})
        first = state_mod.AppState()
        first.shutdown()
        # A later *valid* JSON file must not be imported over the marked DB.
        self._write_json({"accounts": [{"username": "good"}]})
        second = state_mod.AppState()
        try:
            self.assertNotIn("good", second.accounts)
            self.assertNotIn("high", json.dumps(self._payload(second)))
        finally:
            second.shutdown()

    @staticmethod
    def _payload(app):
        return app.storage.load()


class StateSafetyTests(unittest.TestCase):
    """Regressions for lock, retention, backup and event safety."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        folder = Path(self.tmp.name)
        self.db_path = folder / "gui_state.sqlite3"
        self.json_path = folder / "gui_state.json"
        self.cookie_path = folder / "cookies.json"
        self.patchers = [
            patch.object(state_mod, "STATE_DB_PATH", self.db_path),
            patch.object(state_mod, "STATE_PATH", self.json_path),
            patch.object(state_mod, "COOKIES_PATH", self.cookie_path),
        ]
        for patcher in self.patchers:
            patcher.start()
        self.app = state_mod.AppState()

    def tearDown(self):
        self.app.shutdown()
        for patcher in reversed(self.patchers):
            patcher.stop()
        self.tmp.cleanup()

    def test_save_failure_is_logged_not_silent(self):
        with patch.object(self.app.storage, "save", side_effect=OSError("disk full")):
            with self.assertLogs("gui.webapp.state", level="ERROR") as logs:
                self.app.save()
        self.assertTrue(any("Could not persist application state" in m for m in logs.output))

    def test_save_holds_lock_across_snapshot_and_write(self):
        calls = []
        entered = threading.Event()
        release = threading.Event()

        def first(payload, **_kwargs):
            calls.append(payload["settings"].get("theme"))
            entered.set()
            if not release.wait(3):
                raise TimeoutError("release timed out")

        def second(payload, **_kwargs):
            calls.append(payload["settings"].get("theme"))

        pending = [first, second]

        def dispatch(payload, **kwargs):
            return pending.pop(0)(payload, **kwargs)

        self.app.settings["theme"] = "dark"
        with patch.object(self.app.storage, "save", side_effect=dispatch):
            t1 = threading.Thread(target=self.app.save)
            t1.start()
            self.assertTrue(entered.wait(3))
            # While t1 holds the lock and is inside storage.save(), change the
            # live settings. t2's payload must be built only after t1 finishes.
            self.app.settings["theme"] = "light"
            t2 = threading.Thread(target=self.app.save)
            t2.start()
            time.sleep(0.05)
            release.set()
            t1.join(3)
            t2.join(3)
        self.assertFalse(t1.is_alive())
        self.assertFalse(t2.is_alive())
        self.assertEqual(calls, ["dark", "light"])

    def test_watcher_is_not_started_until_start_is_called(self):
        self.assertIsNone(self.app._watcher)
        self.assertTrue(self.app.start())
        self.assertIsNotNone(self.app._watcher)
        self.assertFalse(self.app.start())

    def test_retention_skips_active_recording_and_unrelated_sidecars(self):
        folder = Path(tempfile.mkdtemp(prefix="agent7-retention-"))
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        video = folder / "old.mp4"
        video.write_bytes(b"mp4")
        old = time.time() - 10 * 86400
        os.utime(video, (old, old))
        unrelated = folder / "old.json"
        unrelated.write_text("personal notes", encoding="utf-8")
        thumb = folder / "old.jpg"
        thumb.write_bytes(b"jpg")
        self.app.settings["output_dir"] = str(folder)
        self.app.settings["retention_days"] = 1

        job = SimpleNamespace(
            is_running=lambda: True,
            stats=SimpleNamespace(output_file=str(video)),
        )
        self.app.jobs["creator"] = job
        self.assertIn(str(video), self.app.active_recording_paths())
        self.assertEqual(self.app.cleanup_retention(), 0)
        self.assertTrue(video.exists())

        job.is_running = lambda: False
        self.assertEqual(self.app.cleanup_retention(), 1)
        self.assertFalse(video.exists())
        # The sidecar is not ours and must survive.
        self.assertTrue(unrelated.exists())
        self.assertTrue(thumb.exists())

    def test_retention_prefers_sidecar_recorded_at(self):
        folder = Path(tempfile.mkdtemp(prefix="agent7-retention-age-"))
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        self.app.settings["output_dir"] = str(folder)
        self.app.settings["retention_days"] = 1
        recent_mtime = time.time()

        old = folder / "TK_old.mp4"
        old.write_bytes(b"mp4")
        os.utime(old, (recent_mtime, recent_mtime))
        old.with_suffix(".json").write_text(json.dumps({
            "file": "TK_old.mp4", "recorded_at": time.time() - 10 * 86400,
        }), encoding="utf-8")

        fresh = folder / "TK_fresh.mp4"
        fresh.write_bytes(b"mp4")
        old_time = time.time() - 10 * 86400
        os.utime(fresh, (old_time, old_time))
        fresh.with_suffix(".json").write_text(json.dumps({
            "file": "TK_fresh.mp4", "recorded_at": time.time(),
        }), encoding="utf-8")

        self.assertEqual(self.app.cleanup_retention(), 1)
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())

    def test_atomic_backup_is_validated_and_replaces_safely(self):
        self.app.add_account("creator")
        target = Path(self.tmp.name) / "backup.json"
        meta = self.app.atomic_backup(target)
        self.assertEqual(
            json.loads(target.read_text(encoding="utf-8"))["accounts"][0]["username"],
            "creator",
        )
        self.assertEqual(meta["path"], str(target.resolve()))
        self.assertEqual(list(Path(self.tmp.name).glob("backup.json.tmp-*")), [])
        original = target.read_text(encoding="utf-8")
        with patch.object(self.app, "export_json", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.app.atomic_backup(target)
        self.assertEqual(target.read_text(encoding="utf-8"), original)

    def test_cookie_crud_is_locked_and_atomic(self):
        cookies = Path(self.tmp.name) / "cookies.json"
        with patch.object(state_mod, "COOKIES_PATH", cookies):
            state_mod.invalidate_cookie_cache()
            self.assertIsNotNone(
                state_mod.add_cookie_profile("alice", {"sessionid": "abc"})
            )
            profiles = state_mod.read_cookie_profiles()
            self.assertEqual(len(profiles), 1)
            index = profiles[0]["index"]
            self.assertEqual(
                state_mod.cookie_profile_secrets(index)["cookies"], {"sessionid": "abc"}
            )
            state_mod.update_cookie_profile(index, {"name": "alice2"})
            self.assertEqual(state_mod.read_cookie_profiles()[0]["name"], "alice2")
            self.assertIsNone(state_mod.cookie_profile_secrets(99))
            state_mod.delete_cookie_profile(index)
            self.assertEqual(state_mod.read_cookie_profiles(), [])
        self.assertEqual(list(Path(self.tmp.name).glob("cookies-*.tmp-*")), [])

    def test_log_event_message_is_truncated(self):
        queue = self.app.subscribe()
        self.addCleanup(self.app.unsubscribe, queue)
        self.app.log("info", "x" * 1000)
        message = queue.get_nowait()
        self.assertEqual(message["type"], "log")
        self.assertLessEqual(len(message["log"]["message"]), 500)

    def test_account_events_omit_signed_stream_urls(self):
        self.app.add_account("creator")
        self.app.accounts["creator"]["streams"] = [{"url": "https://cdn/signed"}]
        queue = self.app.subscribe()
        self.addCleanup(self.app.unsubscribe, queue)
        # Public HTTP payloads keep streams for the player.
        self.assertEqual(len(self.app.public_account("creator")["streams"]), 1)
        self.app.set_auto_record("creator", True)
        while True:
            event = queue.get(timeout=3)
            if event["type"] == "accounts":
                break
        self.assertEqual(event["accounts"][0]["streams"], [])

    def test_output_folder_tolerates_invalid_setting(self):
        self.app.settings["output_dir"] = 12345
        folder = self.app.output_folder()
        self.assertIsInstance(folder, Path)
        expected = Path(state_mod.DEFAULT_SETTINGS["output_dir"]).expanduser().resolve()
        self.assertEqual(folder, expected)

    def test_sanitize_username_rejects_unsafe_values(self):
        self.assertEqual(state_mod.sanitize_username(" @Creator.01 "), "Creator.01")
        for bad in ("", "..", "../etc/passwd", "a/b", None, 5, "x" * 100):
            self.assertEqual(state_mod.sanitize_username(bad), "")


if __name__ == "__main__":
    unittest.main()
