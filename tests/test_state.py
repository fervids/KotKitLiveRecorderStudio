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
        self.path = Path(self.tmp.name) / "gui_state.json"
        self.patcher = patch.object(state_mod, "STATE_PATH", self.path)
        self.patcher.start()
        self.app = state_mod.AppState()

    def tearDown(self):
        self.app.shutdown()
        self.patcher.stop()
        self.tmp.cleanup()

    def test_save_writes_single_schema_version_and_room_id(self):
        self.app.add_account("creator")
        self.app.accounts["creator"]["room_id"] = "12345"
        self.app.save()

        text = self.path.read_text(encoding="utf-8")
        raw = json.loads(text)
        self.assertEqual(raw["schema_version"], 1)
        acc = raw["accounts"][0]
        self.assertEqual(acc["room_id"], "12345")
        # the old code wrote tags/notes/priority twice
        for key in ("tags", "notes", "priority"):
            self.assertEqual(text.count(f'"{key}"'), 1, key)

    def test_load_restores_room_id(self):
        payload = {
            "schema_version": 1,
            "accounts": [
                {"username": "creator", "room_id": "777", "auto_record": True}
            ],
            "order": ["creator"],
        }
        self.path.write_text(json.dumps(payload), encoding="utf-8")
        loaded = state_mod.AppState()
        try:
            self.assertEqual(loaded.accounts["creator"]["room_id"], "777")
            self.assertTrue(loaded.accounts["creator"]["auto_record"])
        finally:
            loaded.shutdown()

    def test_new_settings_have_safe_defaults(self):
        self.assertIn("use_tikrec", self.app.settings)
        self.assertIn("check_concurrency", self.app.settings)
        self.assertEqual(self.app.settings["check_concurrency"], 3)


if __name__ == "__main__":
    unittest.main()
