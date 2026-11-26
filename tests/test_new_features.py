"""Tests for faststart detection, cookie profile CRUD and webhooks."""
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests._path import *  # noqa: F401,F403
from gui.webapp import state as state_mod
from utils.notifier import send_webhook
from utils.encoder import encoder_args


class FaststartTests(unittest.TestCase):
    @staticmethod
    def _box(typ: bytes, payload: bytes = b"") -> bytes:
        return struct.pack(">I", 8 + len(payload)) + typ + payload

    def test_detects_moov_position(self):
        with tempfile.TemporaryDirectory() as folder:
            slow = Path(folder) / "slow.mp4"
            slow.write_bytes(
                self._box(b"ftyp")
                + self._box(b"mdat", b"x" * 16)
                + self._box(b"moov", b"y" * 8)
            )
            fast = Path(folder) / "fast.mp4"
            fast.write_bytes(
                self._box(b"ftyp")
                + self._box(b"moov", b"y" * 8)
                + self._box(b"mdat", b"x" * 16)
            )
            self.assertFalse(state_mod.AppState._is_faststart(slow))
            self.assertTrue(state_mod.AppState._is_faststart(fast))


class CookieProfileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name) / "cookies.json"
        self.base.write_text(json.dumps({"sessionid": "base"}), encoding="utf-8")
        self.patcher = patch.object(state_mod, "COOKIES_PATH", self.base)
        self.patcher.start()
        state_mod.invalidate_cookie_cache()

    def tearDown(self):
        state_mod.invalidate_cookie_cache()
        self.patcher.stop()
        self.tmp.cleanup()

    def test_add_update_delete_and_no_secret_leak(self):
        profiles = state_mod.add_cookie_profile("account-2", {"sessionid": "secret-value"})
        self.assertEqual(len(profiles), 2)
        self.assertEqual(profiles[1]["name"], "account-2")
        self.assertTrue(profiles[1]["has_session"])
        self.assertNotIn("secret-value", json.dumps(profiles))

        profiles = state_mod.update_cookie_profile(1, {"name": "renamed"})
        self.assertEqual(profiles[1]["name"], "renamed")
        self.assertEqual(
            state_mod.read_cookie_profiles()[1]["cookies"]["sessionid"], "secret-value"
        )

        profiles = state_mod.delete_cookie_profile(1)
        self.assertEqual(len(profiles), 1)

    def test_cache_is_invalidated_after_write(self):
        state_mod.add_cookie_profile("fresh", {"sessionid": "new"})
        self.assertEqual(len(state_mod.read_cookie_profiles()), 2)


class EncoderTests(unittest.TestCase):
    def test_nvenc_uses_quality_mode_without_bitrate(self):
        args = encoder_args("h264_nvenc")
        self.assertEqual(args[:2], ["-c:v", "h264_nvenc"])
        self.assertIn("-cq", args)

    def test_bitrate_overrides_quality_mode(self):
        args = encoder_args("h264_nvenc", bitrate="2M")
        self.assertIn("2M", args)
        self.assertNotIn("-cq", args)


class WebhookTests(unittest.TestCase):
    def test_webhook_posts_discord_style_json(self):
        with patch("utils.notifier.requests.post") as post:
            post.return_value.status_code = 204
            ok = send_webhook("https://example.test/hook", "Live", "@user is live", "live")
        self.assertTrue(ok)
        args, kwargs = post.call_args
        self.assertEqual(args[0], "https://example.test/hook")
        self.assertIn("Live", kwargs["json"]["content"])
        self.assertIn("@user is live", kwargs["json"]["content"])

    def test_empty_url_is_a_noop(self):
        with patch("utils.notifier.requests.post") as post:
            self.assertFalse(send_webhook("", "Title", "Body"))
        post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
