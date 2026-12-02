"""Focused regression tests for latent webapp state bugs found by code review."""
import atexit
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

# Redirect live app-data paths before importing gui.webapp.state (module STATE).
if not os.environ.get("TIKTOK_RECORDER_DATA_DIR"):
    _TEST_DATA_DIR = tempfile.mkdtemp(prefix="agent7-tests-hunt-state-")
    os.environ["TIKTOK_RECORDER_DATA_DIR"] = _TEST_DATA_DIR
    atexit.register(shutil.rmtree, _TEST_DATA_DIR, ignore_errors=True)

from tests._path import *  # noqa: F401,F403
from gui.webapp import state as state_mod


class RetentionSidecarValidationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        folder = Path(self.tmp.name)
        self.patchers = [
            patch.object(state_mod, "STATE_DB_PATH", folder / "gui_state.sqlite3"),
            patch.object(state_mod, "STATE_PATH", folder / "gui_state.json"),
            patch.object(state_mod, "COOKIES_PATH", folder / "cookies.json"),
        ]
        for patcher in self.patchers:
            patcher.start()
        self.app = state_mod.AppState()
        self.folder = folder
        self.app.settings["output_dir"] = str(folder)
        self.app.settings["retention_days"] = 1

    def tearDown(self):
        self.app.shutdown()
        for patcher in reversed(self.patchers):
            patcher.stop()
        self.tmp.cleanup()

    def test_unrelated_sidecar_recorded_at_cannot_delete_a_fresh_video(self):
        """Retention must only trust a sidecar that actually describes the video.

        A user's unrelated ``old.json`` next to ``old.mp4`` must not be able to
        supply an ancient ``recorded_at`` that makes cleanup delete a freshly
        recorded MP4 (whose mtime is current).
        """
        video = self.folder / "old.mp4"
        video.write_bytes(b"mp4")
        now = time.time()
        os.utime(video, (now, now))

        sidecar = self.folder / "old.json"
        sidecar.write_text(
            json.dumps({"file": "personal-notes", "recorded_at": now - 30 * 86400}),
            encoding="utf-8",
        )

        self.assertEqual(self.app.cleanup_retention(), 0)
        self.assertTrue(video.exists(), "a fresh video must never be deleted "
                        "because of an unrelated sidecar")
        self.assertTrue(sidecar.exists())


if __name__ == "__main__":
    unittest.main()
