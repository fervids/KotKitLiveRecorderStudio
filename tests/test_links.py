"""Tests for pasted TikTok links (profile, /live with query, and short links)."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests._path import *  # noqa: F401,F403
from core.tiktok_api import TikTokAPI
from gui.live_info import LiveInfoFetcher
from gui.webapp import state as state_mod

LIVE_LINK = (
    "https://www.tiktok.com/@the.whimsy.house/live"
    "?enter_from=message&enter_from_merge=chat"
)
PROFILE_LINK = "https://www.tiktok.com/@the.whimsy.house"


class FakeResponse:
    status_code = 200
    text = ""
    headers = {}

    def __init__(self, status=200, text="", headers=None):
        self.status_code = status
        self.text = text
        self.headers = headers or {}


class ParseInputTests(unittest.TestCase):
    def test_both_user_links_resolve_to_same_username(self):
        self.assertEqual(
            LiveInfoFetcher.normalise_username(LIVE_LINK), "the.whimsy.house"
        )
        self.assertEqual(
            LiveInfoFetcher.normalise_username(PROFILE_LINK), "the.whimsy.house"
        )

    def test_plain_username_and_at_sign(self):
        self.assertEqual(LiveInfoFetcher.parse_input("@the.whimsy.house")["username"],
                         "the.whimsy.house")
        self.assertEqual(LiveInfoFetcher.parse_input("the.whimsy.house")["username"],
                         "the.whimsy.house")

    def test_trailing_slash_and_query(self):
        parsed = LiveInfoFetcher.parse_input(PROFILE_LINK + "/?lang=en")
        self.assertEqual(parsed["username"], "the.whimsy.house")

    def test_short_link_is_kept_as_url(self):
        parsed = LiveInfoFetcher.parse_input("https://vm.tiktok.com/ZSabc123/")
        self.assertEqual(parsed["username"], "")
        self.assertTrue(parsed["url"].startswith("https://vm.tiktok.com/"))


class UrlResolutionTests(unittest.TestCase):
    def _api(self, response):
        api = TikTokAPI(proxy=None, cookies=None, use_tikrec=False)
        api.http_client = type("Client", (), {"get": lambda self, url, **kw: response})()
        return api

    def test_profile_url_resolves_user(self):
        api = self._api(FakeResponse(text="<html>TikTok</html>"))
        with patch.object(api, "get_room_id_from_user", return_value="123") as room:
            user, room_id = api.get_room_and_user_from_url(PROFILE_LINK)
        self.assertEqual(user, "the.whimsy.house")
        self.assertEqual(room_id, "123")
        room.assert_called_once_with("the.whimsy.house")

    def test_live_url_with_query_resolves_user(self):
        api = self._api(FakeResponse(text=""))
        with patch.object(api, "get_room_id_from_user", return_value="456"):
            user, room_id = api.get_room_and_user_from_url(LIVE_LINK)
        self.assertEqual(user, "the.whimsy.house")
        self.assertEqual(room_id, "456")

    def test_short_link_redirect_is_followed(self):
        first = FakeResponse(
            status=302,
            headers={"Location": PROFILE_LINK},
        )
        api = TikTokAPI(proxy=None, cookies=None, use_tikrec=False)

        class Client:
            def get(self, url, **kw):
                return first if "vm.tiktok.com" in url else FakeResponse(text="")

        api.http_client = Client()
        with patch.object(api, "get_room_id_from_user", return_value="789"):
            user, room_id = api.get_room_and_user_from_url(
                "https://vm.tiktok.com/ZSabc123/"
            )
        self.assertEqual((user, room_id), ("the.whimsy.house", "789"))


class AddAccountTests(unittest.TestCase):
    def test_both_links_add_the_same_account(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(state_mod, "STATE_DB_PATH", Path(folder) / "state.sqlite3"):
                with patch.object(state_mod, "STATE_PATH", Path(folder) / "state.json"):
                    app = state_mod.AppState()
                    try:
                        first = app.add_account(LIVE_LINK)
                        second = app.add_account(PROFILE_LINK)
                        self.assertEqual(first["username"], "the.whimsy.house")
                        self.assertEqual(second["username"], "the.whimsy.house")
                        self.assertEqual(len(app.accounts), 1)
                    finally:
                        app.shutdown()


if __name__ == "__main__":
    unittest.main()
