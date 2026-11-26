"""Tests for stats enrichment, CSV export and rate-limit saver behaviour."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests._path import *  # noqa: F401,F403
from gui.webapp import state as state_mod
from gui.webapp.server import serve_background
from utils.request_metrics import bump, reset, snapshot
from utils import request_metrics


class MetricsTests(unittest.TestCase):
    def test_counters_increment_and_reset(self):
        reset()
        bump("room_info", 3)
        self.assertEqual(snapshot()["room_info"], 3)
        reset()
        self.assertNotIn("room_info", snapshot())


class StatsEnrichmentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patcher = patch.object(
            state_mod, "STATE_PATH", Path(self.tmp.name) / "gui_state.json"
        )
        self.patcher.start()
        self.app = state_mod.AppState()

    def tearDown(self):
        self.app.shutdown()
        self.patcher.stop()
        self.tmp.cleanup()

    def test_peak_viewers_and_session_log(self):
        self.app.add_account("creator")
        self.app.stats["creator"]["samples"] = [[1, 100], [2, 350], [3, 200]]
        self.app.stats["creator"]["sessions"] = 2
        self.app.stats["creator"]["seconds"] = 120
        self.app.sessions_log.append(
            {
                "username": "creator",
                "start": 1,
                "end": 2,
                "seconds": 60,
                "status": "done",
                "output": "x.mp4",
            }
        )
        public = self.app.stats_public()
        self.assertEqual(public["per_account"]["creator"]["peak_viewers"], 350)
        self.assertEqual(public["per_account"]["creator"]["last_viewers"], 200)
        self.assertEqual(public["peak_viewers"], 350)
        self.assertEqual(len(public["sessions_log"]), 1)

    def test_batch_gate_skips_offline_accounts(self):
        self.app.add_account("aaa")
        self.app.add_account("bbb")
        self.app.accounts["aaa"]["room_id"] = "111"
        self.app.accounts["bbb"]["room_id"] = "222"
        self.app.settings["rate_saver"] = True
        with patch(
            "core.tiktok_api.TikTokAPI.check_alive_batch", return_value={"111"}
        ):
            result = self.app._batch_gate(["aaa", "bbb"], cycle=1)
        self.assertEqual(result, ["aaa"])
        self.assertFalse(self.app.accounts["bbb"]["live"])

    def test_periodic_full_sweep_disables_gate(self):
        self.app.add_account("aaa")
        self.app.accounts["aaa"]["room_id"] = "111"
        with patch("core.tiktok_api.TikTokAPI.check_alive_batch") as gate:
            result = self.app._batch_gate(["aaa"], cycle=10)
        self.assertEqual(result, ["aaa"])
        gate.assert_not_called()


class StatsExportTests(unittest.TestCase):
    def test_summary_csv_contains_expected_columns(self):
        import http.client

        httpd, port = serve_background("127.0.0.1", 0)
        payload = {
            "total_seconds": 120,
            "total_sessions": 2,
            "peak_viewers": 350,
            "per_account": {
                "creator": {
                    "samples": [[1, 100]],
                    "seconds": 120,
                    "sessions": 2,
                    "peak_viewers": 350,
                    "last_viewers": 100,
                    "sample_count": 1,
                }
            },
            "sessions_log": [],
        }
        try:
            with patch(
                "gui.webapp.server.STATE.stats_public", return_value=payload
            ):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("GET", "/api/stats/export?kind=summary")
                res = conn.getresponse()
                body = res.read().decode("utf-8-sig")
                conn.close()
            self.assertEqual(res.status, 200)
            self.assertIn("username,sessions,seconds,peak_viewers", body)
            self.assertIn("creator,2,120,350", body)
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    unittest.main()
