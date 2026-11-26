"""Tests for state persistence and schema hygiene."""
import json
import tempfile
import unittest
from pathlib import Path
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


if __name__ == "__main__":
    unittest.main()
