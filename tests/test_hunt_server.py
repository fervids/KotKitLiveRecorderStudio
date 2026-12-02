"""Focused regressions for latent bugs in the webapp API and launcher.

These tests use a real loopback server (the same pattern as test_fix_webapp.py)
and mocks only at the module boundaries - no network access, no browser.
"""
import http.client
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from tests._path import *  # noqa: F401,F403
from gui.webapp import launcher as launcher_mod
from gui.webapp import server as server_mod
from gui.webapp import state as state_mod


def _request(port, method, target, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(method, target, body=body, headers=headers or {})
    res = conn.getresponse()
    payload = res.read()
    conn.close()
    return res.status, json.loads(payload or b"{}")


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


class CookieImportAssignmentTests(_ServerTestCase):
    """The guided import must assign the profile it actually just created."""

    def test_finish_assigns_the_new_profile_index(self):
        cookies_path = self.folder / "cookies.json"
        cookies_path.write_text(
            json.dumps({"name": "base", "cookies": {"sessionid": "old"}}),
            encoding="utf-8",
        )
        state_mod.invalidate_cookie_cache()

        helper = MagicMock()
        helper.active = True
        helper.read.return_value = {
            "logged_in": True,
            "cookies": {"sessionid": "new", "ttcsid": "x"},
            "count": 2,
        }
        assign = MagicMock(return_value=0)

        with patch.object(state_mod, "COOKIES_PATH", cookies_path), \
                patch.object(server_mod, "_COOKIE_IMPORT", helper), \
                patch.object(server_mod.STATE, "assign_cookie_profile_to_all", assign), \
                patch.object(server_mod.STATE, "save"):
            state_mod.invalidate_cookie_cache()
            status, data = _request(
                self.port, "POST", "/api/cookie-import/finish",
                json.dumps({"name": "Imported"}),
                {"Content-Type": "application/json"},
            )
        self.assertEqual(status, 200)
        new_profile = next(p for p in data["profiles"] if p["name"] == "Imported")
        # Profiles are 0-based everywhere else in the API (GET/PATCH/DELETE,
        # the reveal route and AppState._cookie_profile).
        self.assertEqual(data["index"], new_profile["index"])
        assign.assert_called_once_with(new_profile["index"])


class AccountPatchTests(_ServerTestCase):
    """PATCH accepts the same string booleans that PUT /api/settings accepts."""

    def test_auto_record_string_false_does_not_enable(self):
        username = "huntAutoRecord"
        self.assertIsNotNone(server_mod.STATE.add_account(username))
        self.addCleanup(lambda: server_mod.STATE.remove_account(username))
        with patch.object(server_mod.STATE, "save"), \
                patch.object(server_mod.STATE, "broadcast"):
            status, _ = _request(
                self.port, "PATCH", f"/api/accounts/{username}",
                json.dumps({"auto_record": "false"}),
                {"Content-Type": "application/json"},
            )
        self.assertEqual(status, 200)
        self.assertFalse(server_mod.STATE.public_account(username)["auto_record"])


class _EventList(list):
    def __iadd__(self, handler):
        self.append(handler)
        return self


class LauncherLifecycleTests(unittest.TestCase):
    """A fresh window must not inherit a previous session's quit flag."""

    def test_fresh_native_window_does_not_inherit_quitting_flag(self):
        events = _EventList()
        window = MagicMock()
        window.events = types.SimpleNamespace(closing=events)
        fake_webview = types.SimpleNamespace(
            create_window=MagicMock(return_value=window),
            start=MagicMock(),
        )
        old_quitting = launcher_mod._quitting
        old_window = launcher_mod._main_window
        try:
            with patch.dict(sys.modules, {"webview": fake_webview}), \
                    patch.object(launcher_mod, "_start_background_tray"), \
                    patch.object(launcher_mod, "_notify_background"):
                # Simulate a previous tray-quit in this process.
                launcher_mod._quitting = True
                launcher_mod._main_window = object()
                self.assertTrue(
                    launcher_mod._open_native_window("http://127.0.0.1:1/")
                )
                handlers = list(events)
                self.assertTrue(handlers)
                # Closing a newly opened window should hide it to the tray.
                self.assertFalse(handlers[0]())
        finally:
            launcher_mod._quitting = old_quitting
            launcher_mod._main_window = old_window


if __name__ == "__main__":
    unittest.main()
