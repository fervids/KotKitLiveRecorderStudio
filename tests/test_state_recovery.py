"""State backup + crash recovery: accounts must survive a lost database.

The clean-shutdown snapshot (``gui_state.sqlite3.bak``) lets the next start
restore accounts when the live database was lost or quarantined — the
"accounts disappeared after closing the app" failure mode.
"""
import atexit
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

if not os.environ.get("TIKTOK_RECORDER_DATA_DIR"):
    _DIR = tempfile.mkdtemp(prefix="agent7-tests-recovery-")
    os.environ["TIKTOK_RECORDER_DATA_DIR"] = _DIR
    atexit.register(shutil.rmtree, _DIR, ignore_errors=True)

from tests._path import *  # noqa: F401,F403
from gui.webapp import state as state_mod
from gui.webapp.stream import is_shutting_down, reset_shutdown


class StateBackupAndRecoveryTests(unittest.TestCase):
    def setUp(self):
        self._reset_shutdown()
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        folder = Path(self.tmp.name)
        self.db_path = folder / "gui_state.sqlite3"
        self.patchers = [
            patch.object(state_mod, "STATE_DB_PATH", self.db_path),
            patch.object(
                state_mod, "STATE_PATH", folder / "gui_state.json"),
            patch.object(
                state_mod, "COOKIES_PATH", folder / "cookies.json"),
        ]
        for patcher in self.patchers:
            patcher.start()
        self.addCleanup(self._teardown)

    def _teardown(self):
        self._reset_shutdown()
        for patcher in reversed(self.patchers):
            patcher.stop()
        self.tmp.cleanup()

    @staticmethod
    def _reset_shutdown():
        from gui.webapp.stream import _SHUTDOWN
        if _SHUTDOWN.is_set():
            reset_shutdown()

    def _fresh_app(self):
        return state_mod.AppState()

    def test_shutdown_writes_backup_snapshot(self):
        app = self._fresh_app()
        app.add_account("creator")
        app.accounts["creator"]["room_id"] = "777"
        app.shutdown()
        backup = self.db_path.with_name(self.db_path.name + ".bak")
        self.assertTrue(backup.is_file(), "clean shutdown must leave a .bak")
        # The snapshot is a consistent database copy, not hand-waved JSON.
        snapshot = state_mod.StateStorage(backup)
        try:
            payload = snapshot.load()
        finally:
            snapshot.close()
        self.assertEqual(
            [a["username"] for a in payload["accounts"]], ["creator"])
        self.assertEqual(payload["accounts"][0]["room_id"], "777")

    def test_accounts_recovered_when_live_db_is_lost(self):
        app = self._fresh_app()
        app.add_account("creator")
        app.accounts["creator"]["auto_record"] = True
        app.save()
        app.shutdown()

        # Simulate the reported bug: the database the app would read is gone
        # (failed final write, quarantine, disk hiccup on close) — including
        # any sidecar files so no stale WAL can silently refill it.
        backup_path = self.db_path.with_name(self.db_path.name + ".bak")
        for suffix in ("", "-wal", "-shm"):
            self.db_path.with_name(self.db_path.name + suffix).unlink(
                missing_ok=True)
        self.assertFalse(self.db_path.exists())
        self.assertTrue(backup_path.is_file(), "recovery source must exist")

        recovered = self._fresh_app()
        try:
            self.assertIn("creator", recovered.accounts)
            self.assertTrue(recovered.accounts["creator"]["auto_record"])
            self.assertTrue(recovered._recovered_from_backup)
            status = recovered.storage_status()
            self.assertTrue(status["recovered_from_backup"])
            self.assertIsNone(status["load_error"])
            self.assertTrue(any(
                "Recovered 1 account(s)" in e["message"]
                for e in recovered.logs
            ))
        finally:
            recovered.shutdown()

    def test_no_recovery_when_there_is_no_backup(self):
        app = self._fresh_app()  # no accounts, no .bak anywhere
        app.shutdown()
        app2 = self._fresh_app()
        try:
            self.assertFalse(app2._recovered_from_backup)
            self.assertIsNone(app2.storage_status()["load_error"] or None)
            self.assertFalse(app2.accounts)
        finally:
            app2.shutdown()

    def test_empty_backup_is_not_a_recovery_source(self):
        app = self._fresh_app()
        app.shutdown()
        # Overwrite the snapshot with an empty database: no accounts, no
        # settings, no order. It must be ignored, not "restored".
        blank = state_mod.StateStorage(
            self.db_path.with_name(self.db_path.name + ".bak"))
        try:
            blank.save(state_mod.default_payload(), allow_empty=True)
        finally:
            blank.close()
        self.db_path.unlink()
        app2 = self._fresh_app()
        try:
            self.assertFalse(app2._recovered_from_backup)
            self.assertFalse(app2.accounts)
        finally:
            app2.shutdown()

    def test_shutdown_signals_preview_pipes_at_process_teardown(self):
        from gui.webapp import launcher, stream as stream_mod

        fake_state = MagicMock()
        httpd = MagicMock()
        with patch.object(state_mod, "STATE", fake_state), \
             patch.object(stream_mod, "signal_shutdown") as signal:
            launcher._shutdown(httpd, None, None)
        fake_state.shutdown.assert_called_once()
        signal.assert_called_once()
        # In-process flag state must not leak into unrelated tests.
        self.assertFalse(is_shutting_down())

    def test_storage_status_without_load_error(self):
        app = self._fresh_app()
        app.add_account("creator")
        status = app.storage_status()
        self.assertIsNone(status["load_error"])
        self.assertFalse(status["recovered_from_backup"])
        self.assertTrue(status["accounts_on_disk"])
        app.shutdown()


if __name__ == "__main__":
    unittest.main()
