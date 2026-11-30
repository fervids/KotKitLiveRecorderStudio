"""Tests for the GitHub Releases update checker and one-click updater."""
import http.client
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from tests._path import *  # noqa: F401,F403
from gui.webapp import server as server_mod
from gui.webapp import updater as updater_mod
from gui.webapp.updater import UpdateManager, is_newer_version, parse_version

RELEASE_URL = (
    "https://github.com/fervids/TikTokLiveRecorderStudio/releases/download/"
    "v7.7.2/TikTokLiveRecorder-v7.7.2-win64.zip"
)


def _release_payload(with_asset=True):
    payload = {
        "tag_name": "v7.7.2",
        "html_url": "https://github.com/fervids/TikTokLiveRecorderStudio/releases/tag/v7.7.2",
        "published_at": "2026-11-30T00:00:00Z",
        "body": "Release notes",
        "assets": [],
    }
    if with_asset:
        payload["assets"].append({
            "name": "TikTokLiveRecorder-v7.7.2-win64.zip",
            "size": 4096,
            "browser_download_url": RELEASE_URL,
        })
    return payload


class _Response:
    def __init__(self, payload, url=updater_mod.API_URL, error=None):
        self._payload = payload
        self.url = url
        self._error = error

    def raise_for_status(self):
        if self._error:
            raise self._error

    def json(self):
        return self._payload


class VersionTests(unittest.TestCase):
    def test_parse_version(self):
        self.assertEqual(parse_version("v7.7.2"), (7, 7, 2))
        self.assertEqual(parse_version("7.7.1"), (7, 7, 1))
        self.assertIsNone(parse_version("latest"))
        self.assertIsNone(parse_version("v7.7"))

    def test_is_newer(self):
        self.assertTrue(is_newer_version("v7.7.2", "7.7.1"))
        self.assertTrue(is_newer_version("8.0.0", "v7.9.9"))
        self.assertFalse(is_newer_version("v7.7.1", "7.7.1"))
        self.assertFalse(is_newer_version("v7.6.0", "7.7.1"))
        self.assertFalse(is_newer_version("bad", "7.7.1"))


class CheckerTests(unittest.TestCase):
    def setUp(self):
        self.manager = UpdateManager()
        self.patches = [
            patch.object(UpdateManager, "_save_last_check"),
            patch.object(UpdateManager, "_broadcast"),
        ]
        for item in self.patches:
            item.start()
        self.addCleanup(self._stop_patches)

    def _stop_patches(self):
        for item in reversed(self.patches):
            item.stop()

    def test_available_release(self):
        response = _Response(_release_payload())
        with patch.object(updater_mod.requests, "get", return_value=response):
            status = self.manager.check("7.7.1", force=True)
        self.assertEqual(status["state"], "available")
        self.assertTrue(status["available"])
        self.assertEqual(status["latest"], "7.7.2")
        self.assertEqual(status["asset"], "TikTokLiveRecorder-v7.7.2-win64.zip")
        self.assertEqual(self.manager._private_url, RELEASE_URL)
        self.assertNotIn("download_url", status)

    def test_up_to_date(self):
        payload = _release_payload()
        payload["tag_name"] = "v7.7.1"
        with patch.object(updater_mod.requests, "get", return_value=_Response(payload)):
            status = self.manager.check("7.7.1", force=True)
        self.assertEqual(status["state"], "up_to_date")
        self.assertFalse(status["available"])

    def test_release_without_windows_asset(self):
        with patch.object(
            updater_mod.requests, "get", return_value=_Response(_release_payload(False))
        ):
            status = self.manager.check("7.7.1", force=True)
        self.assertEqual(status["state"], "unavailable")
        self.assertTrue(status["available"])
        self.assertEqual(status["asset"], "")

    def test_invalid_tag_is_reported_as_error(self):
        payload = _release_payload()
        payload["tag_name"] = "nightly"
        with patch.object(updater_mod.requests, "get", return_value=_Response(payload)):
            status = self.manager.check("7.7.1", force=True)
        self.assertEqual(status["state"], "error")

    def test_check_is_throttled(self):
        response = _Response(_release_payload())
        with patch.object(updater_mod.requests, "get", return_value=response) as get:
            self.manager.check("7.7.1", force=True)
            self.manager.check("7.7.1", force=False)
        get.assert_called_once()


class StageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.staging = Path(self.tmp.name) / "staging"
        self.addCleanup(self.tmp.cleanup)
        self._patch = patch.object(updater_mod, "STAGING_DIR", self.staging)
        self._patch.start()
        self.addCleanup(self._patch.stop)

    def _archive(self, name, entries):
        path = Path(self.tmp.name) / name
        with zipfile.ZipFile(path, "w") as bundle:
            for key, value in entries.items():
                bundle.writestr(key, value)
        return path

    def test_stages_versioned_package(self):
        root = "TikTokLiveRecorder-v7.7.2-win64"
        archive = self._archive("release.zip", {
            f"{root}/TikTokLiveRecorder.exe": b"exe",
            f"{root}/_internal/engine.dll": b"dll",
        })
        package = UpdateManager._stage(archive)
        self.assertEqual(package, self.staging / root)
        self.assertTrue((package / "TikTokLiveRecorder.exe").is_file())
        self.assertTrue((package / "_internal" / "engine.dll").is_file())

    def test_stages_flat_archive(self):
        archive = self._archive("release.zip", {
            "TikTokLiveRecorder.exe": b"exe",
            "_internal/engine.dll": b"dll",
        })
        self.assertEqual(UpdateManager._stage(archive), self.staging)

    def test_rejects_path_traversal(self):
        archive = self._archive("evil.zip", {"../outside.exe": b"bad"})
        with self.assertRaises(ValueError):
            UpdateManager._stage(archive)

    def test_rejects_archive_without_executable(self):
        archive = self._archive("empty.zip", {"readme.txt": b"hi"})
        with self.assertRaises(ValueError):
            UpdateManager._stage(archive)

    def test_batch_helper_waits_copies_and_relaunches(self):
        target = Path(self.tmp.name) / "app"
        package = self.staging / "TikTokLiveRecorder-v7.7.2-win64"
        script = UpdateManager._batch_script(target, package, target / "app.exe", 4242)
        self.assertIn("tasklist", script)
        self.assertIn("robocopy", script)
        self.assertIn("start", script)
        self.assertIn("4242", script)
        self.assertIn(str(target), script)


def _request(port, method, target, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(method, target, body=body, headers=headers or {})
    res = conn.getresponse()
    payload = res.read()
    conn.close()
    return res.status, json.loads(payload or b"{}")


class UpdateApiTests(unittest.TestCase):
    def setUp(self):
        self.fake = MagicMock()
        self.fake.status.return_value = {"state": "idle", "available": False}
        self.fake.start_check.return_value = {"state": "checking"}
        self.fake.start_install.return_value = {"state": "downloading"}
        self._patch = patch.object(server_mod, "UPDATER", self.fake)
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self.httpd, self.port = server_mod.serve_background("127.0.0.1", 0)
        # Cleanups run in reverse: shut down the serve loop before closing the socket.
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def test_status_endpoint(self):
        code, data = _request(self.port, "GET", "/api/update/status")
        self.assertEqual(code, 200)
        self.assertEqual(data["update"]["state"], "idle")

    def test_bootstrap_contains_update_status(self):
        code, data = _request(self.port, "GET", "/api/bootstrap")
        self.assertEqual(code, 200)
        self.assertIn("update", data)

    def test_check_endpoint(self):
        code, data = _request(
            self.port, "POST", "/api/update/check", body="{}",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(code, 200)
        self.assertEqual(data["update"]["state"], "checking")
        self.fake.start_check.assert_called_once_with(server_mod.VERSION, force=True)

    def test_install_endpoint(self):
        code, data = _request(
            self.port, "POST", "/api/update/install", body="{}",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(code, 200)
        self.assertEqual(data["update"]["state"], "downloading")
        self.fake.start_install.assert_called_once_with(server_mod.VERSION)


class UpdateUiTests(unittest.TestCase):
    def setUp(self):
        web = Path(server_mod.WEB_DIR)
        self.index = (web / "index.html").read_text(encoding="utf-8")
        self.script = (web / "app.js").read_text(encoding="utf-8")
        self.css = (web / "styles.css").read_text(encoding="utf-8")

    def test_banner_hooks_exist(self):
        for marker in (
            'id="updateBanner"', 'id="updateTitle"', 'id="updateDetail"',
            'id="updateInstallBtn"', 'id="updateDismissBtn"',
        ):
            self.assertIn(marker, self.index)

    def test_settings_toggle_exists(self):
        self.assertIn('id="setUpdateCheck"', self.index)
        self.assertIn('id="checkUpdateBtn"', self.index)
        self.assertIn("update_check_enabled:", self.script)

    def test_script_handles_update_events(self):
        for marker in (
            "function applyUpdateStatus", 'case "update_status"',
            'case "update_available"', 'case "update_ready"',
            "/api/update/install", "/api/update/check",
        ):
            self.assertIn(marker, self.script)

    def test_banner_styles_exist(self):
        self.assertIn(".update-banner", self.css)
        self.assertIn(".update-banner[hidden]", self.css)


if __name__ == "__main__":
    unittest.main()
