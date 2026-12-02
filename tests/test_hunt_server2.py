"""Extended regressions for the webapp API and launcher (agent 7, part 2).

Same harness style as test_hunt_server.py — a real loopback server, mocks
only at module boundaries — plus launcher lifecycle checks with a fake
``webview`` module. No network access and no browser.
"""
import atexit
import http.client
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

# Redirect live app-data paths before importing gui.webapp.state (module STATE).
if not os.environ.get("TIKTOK_RECORDER_DATA_DIR"):
    _TEST_DATA_DIR = tempfile.mkdtemp(prefix="agent7-tests-hunt-server2-")
    os.environ["TIKTOK_RECORDER_DATA_DIR"] = _TEST_DATA_DIR
    atexit.register(shutil.rmtree, _TEST_DATA_DIR, ignore_errors=True)

from tests._path import *  # noqa: F401,F403
from gui.webapp import launcher as launcher_mod
from gui.webapp import server as server_mod
from gui.webapp import state as state_mod


def _request(port, method, target, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(
        method, target, body=body,
        headers={"Content-Type": "application/json"} if body else {},
    )
    res = conn.getresponse()
    payload = res.read()
    conn.close()
    return res.status, json.loads(payload or b"{}")


def _makeIndexMockedCookieHelper(logged_in=True):
    helper = MagicMock()
    helper.active = True
    helper.read.return_value = {
        "logged_in": logged_in,
        "cookies": {"sessionid": "new", "ttcsid": "x"},
        "count": 2,
    }
    return helper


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


def _writeBaseProfiles(cookies_path: Path, count: int = 1):
    """Seed the base cookie file with `count` distinct profiles."""
    entries = [
        {
            "name": f"base-{i}",
            "cookies": {"sessionid": f"old-{i}"},
        }
        for i in range(max(0, count))
    ]
    data = entries[0] if len(entries) == 1 else entries
    cookies_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


class CookieImportFinishZeroBasedTests(_ServerTestCase):
    """/api/cookie-import/finish must report the profile it just created.

    Profiles are 0-based everywhere else in the API (GET/PATCH/DELETE,
    the reveal route and AppState._cookie_profile), so the response index
    and the value handed to assign_cookie_profile_to_all must be the new
    profile's real position in cookie_profiles_public().
    """

    def _finish(self, existing: int = 1):
        cookies_path = self.folder / "cookies.json"
        _writeBaseProfiles(cookies_path, existing)
        state_mod.invalidate_cookie_cache()
        assign = MagicMock(return_value=0)
        with patch.object(state_mod, "COOKIES_PATH", cookies_path), \
                patch.object(server_mod, "_COOKIE_IMPORT", _makeIndexMockedCookieHelper()), \
                patch.object(server_mod.STATE, "assign_cookie_profile_to_all", assign), \
                patch.object(server_mod.STATE, "save"):
            state_mod.invalidate_cookie_cache()
            return _request(
                self.port, "POST", "/api/cookie-import/finish",
                json.dumps({"name": "Imported"}),
            )

    def test_finish_reports_zero_based_index_of_new_profile(self):
        status, data = self._finish(existing=2)
        self.assertEqual(status, 200)
        self.assertEqual(len(data["profiles"]), 3)
        new_profile = next(p for p in data["profiles"] if p["name"] == "Imported")
        self.assertEqual(data["index"], new_profile["index"])
        self.assertEqual(data["index"], 2)  # appended at the end, 0-based

    def test_finish_assigns_the_new_profile_index(self):
        status, data = self._finish(existing=1)
        self.assertEqual(status, 200)
        new_profile = next(p for p in data["profiles"] if p["name"] == "Imported")
        self.assertEqual(data["index"], new_profile["index"])
        self.assertEqual(data["index"], 1)  # exactly two profiles exist now


class AccountPatchAutoRecordCoercionTests(_ServerTestCase):
    """PATCH must apply the same string boolean contract PUT /api/settings uses.

    ``bool("false")`` is True in Python, so a raw coercion would silently
    enable auto-record on a string payload.
    """

    def setUp(self):
        super().setUp()
        self.username = "huntAutoRecord2"
        self.assertIsNotNone(server_mod.STATE.add_account(self.username))
        self.addCleanup(lambda: server_mod.STATE.remove_account(self.username))

    def _patch(self, value):
        with patch.object(server_mod.STATE, "save"), \
                patch.object(server_mod.STATE, "broadcast"):
            return _request(
                self.port, "PATCH", f"/api/accounts/{self.username}",
                json.dumps({"auto_record": value}),
            )

    def _assertCoerced(self, payload, expected):
        # Accounts are keyed by lowercased username.
        with server_mod.STATE.lock:
            server_mod.STATE.accounts[self.username.lower()]["auto_record"] = False
        status, data = self._patch(payload)
        self.assertEqual(status, 200)
        self.assertEqual(data["account"]["auto_record"], expected)
        self.assertEqual(
            server_mod.STATE.public_account(self.username)["auto_record"], expected
        )

    def test_string_false_does_not_enable(self):
        self._assertCoerced("false", False)

    def test_string_true_enables(self):
        self._assertCoerced("true", True)

    def test_bool_payload_passes_through(self):
        self._assertCoerced(True, True)
        self._assertCoerced(False, False)

    def test_common_truthy_spellings(self):
        for payload in ("yes", "on", "1"):
            self._assertCoerced(payload, True)
        for payload in ("no", "off", "0"):
            self._assertCoerced(payload, False)


class AccountPatchRouteContractTests(_ServerTestCase):
    """PATCH on an unknown account must not pretend to succeed."""

    def test_patch_unknown_account_is_404(self):
        server_mod.STATE.add_account("realOne")
        self.addCleanup(lambda: server_mod.STATE.remove_account("realOne"))
        status, data = _request(
            self.port, "PATCH", "/api/accounts/ghost-9",
            json.dumps({"notes": "nobody home"}),
        )
        self.assertEqual(status, 404)
        self.assertIn("error", data)

    def test_patch_empty_name_is_404(self):
        status, data = _request(
            self.port, "PATCH", "/api/accounts/", json.dumps({"notes": "x"}),
        )
        self.assertEqual(status, 404)

    def test_patch_existing_account_still_updates(self):
        server_mod.STATE.add_account("patchMe")
        self.addCleanup(lambda: server_mod.STATE.remove_account("patchMe"))
        status, data = _request(
            self.port, "PATCH", "/api/accounts/patchMe",
            json.dumps({"notes": "hello"}),
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["account"]["notes"], "hello")


class AccountsReorderValidationTests(_ServerTestCase):
    """The reorder route rejects payloads that are not a username list.

    Without the check, a JSON string is iterated character by character:
    unknown one-letter "usernames" are silently dropped and the remaining
    accounts keep only their insertion order — a malformed payload quietly
    destroys the user's custom sort order.
    """

    TEST_ACCOUNTS = ("beta", "alpha", "gamma")

    def setUp(self):
        super().setUp()
        # Baseline is captured before the test accounts are appended: account
        # lists are shared with the rest of the suite (and possibly the real
        # user DB), so assertions must be relative to this snapshot.
        self._baseline = list(server_mod.STATE.order)
        for name in self.TEST_ACCOUNTS:
            self.assertIsNotNone(server_mod.STATE.add_account(name))
            self.addCleanup(lambda n=name: server_mod.STATE.remove_account(n))

    def _assert_order_kept(self, status, head):
        self.assertEqual(status, 400)
        order = server_mod.STATE.order
        # After the rejected payload the original order is untouched: the
        # three test accounts were appended after the accounts that already
        # existed, baseline order preserved at the front.
        self.assertEqual(order, self._baseline + head)
        self.assertEqual(head, list(self.TEST_ACCOUNTS))

    def test_string_order_is_rejected(self):
        status, _ = _request(
            self.port, "POST", "/api/accounts/reorder", json.dumps({"order": "ag"}),
        )
        self._assert_order_kept(status, list(self.TEST_ACCOUNTS))

    def test_non_string_members_are_rejected(self):
        status, _ = _request(
            self.port, "POST", "/api/accounts/reorder",
            json.dumps({"order": ["alpha", 7]}),
        )
        self._assert_order_kept(status, list(self.TEST_ACCOUNTS))

    def test_missing_order_field_is_rejected(self):
        status, _ = _request(
            self.port, "POST", "/api/accounts/reorder", json.dumps({}),
        )
        self._assert_order_kept(status, list(self.TEST_ACCOUNTS))

    def test_list_order_still_reorders(self):
        pre_accounts = list(server_mod.STATE.accounts)  # insertion order at setup
        status, _ = _request(
            self.port, "POST", "/api/accounts/reorder",
            json.dumps({"order": ["gamma", "alpha"]}),
        )
        self.assertEqual(status, 200)
        # Requested names come first, in request order; every other account
        # is preserved afterwards in the accounts-dict iteration order, per
        # AppState.reorder(). This holds in any pre-existing account state.
        self.assertEqual(
            server_mod.STATE.order,
            ["gamma", "alpha"]
            + [name for name in pre_accounts if name not in ("gamma", "alpha")],
        )


class _EventList(list):
    def __iadd__(self, handler):
        self.append(handler)
        return self


class LauncherFreshWindowTests(unittest.TestCase):
    def setUp(self):
        self._old_quitting = launcher_mod._quitting
        self._old_window = launcher_mod._main_window

    def tearDown(self):
        launcher_mod._quitting = self._old_quitting
        launcher_mod._main_window = self._old_window

    def _openWindow(self):
        events = _EventList()
        window = MagicMock()
        window.events = types.SimpleNamespace(closing=events)
        fake_webview = types.SimpleNamespace(
            create_window=MagicMock(return_value=window),
            start=MagicMock(),
        )
        with patch.dict(sys.modules, {"webview": fake_webview}), \
                patch.object(launcher_mod, "_start_background_tray"), \
                patch.object(launcher_mod, "_notify_background"):
            return launcher_mod._open_native_window("http://127.0.0.1:1/"), events, window

    def test_fresh_native_window_resets_module_quitting_flag(self):
        # Simulate a previous tray "Quit" living in this process.
        launcher_mod._quitting = True
        launcher_mod._main_window = object()
        opened, _events, _window = self._openWindow()
        self.assertTrue(opened)
        # The new window owns a lifecycle that is not a quit.
        self.assertFalse(launcher_mod._quitting)

    def test_fresh_window_closing_hides_to_tray(self):
        launcher_mod._quitting = True
        launcher_mod._main_window = object()
        _opened, events, _window = self._openWindow()
        self.assertTrue(events)
        # Closing a newly opened window should hide it to the tray (allow
        # the close event, i.e. do NOT force-quit), not quit the app.
        self.assertFalse(events[0]())


if __name__ == "__main__":
    unittest.main()
