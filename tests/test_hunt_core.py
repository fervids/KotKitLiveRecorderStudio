"""Network-free regression probes for latent core bugs (bug-hunt session)."""
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from tests._path import *  # noqa: F401,F403  (adds src/ to sys.path)

import gui  # noqa: F401  (bind the package while src/ is first on sys.path)

from core.tiktok_api import RateLimitedError, TikTokAPI
from core.tiktok_recorder import TikTokRecorder
from utils.custom_exceptions import TikTokRecorderError
from utils.enums import Mode


class StopLoop(Exception):
    """Break out of the recorder's infinite monitoring loop."""


class FakeAPI:
    def __init__(self):
        self.closed = 0
        self.downloaded = []
        self.resolve_result = (True, {}, [{"url": "https://cdn/a.flv"}])

    def resolve_stream(self, room_id, user=None):
        return self.resolve_result

    def download_live_stream(self, url):
        self.downloaded.append(url)
        yield b"x" * 1000
        raise KeyboardInterrupt("user pressed Ctrl+C")

    def get_room_id_from_user(self, user):
        return "42"

    def close(self):
        self.closed += 1


def bare_recorder(**overrides):
    recorder = TikTokRecorder.__new__(TikTokRecorder)
    defaults = dict(
        use_tikrec=False,
        _profile=None,
        _pacing=None,
        _proxy=None,
        _cookies=None,
        _api_proxy=None,
        url=None,
        user="me",
        room_id="1",
        mode=Mode.MANUAL,
        automatic_interval=1,
        duration=None,
        output=None,
        bitrate=None,
        ffmpeg_path=None,
        use_telegram=False,
        sec_uid="sec",
    )
    defaults.update(overrides)
    for key, value in defaults.items():
        setattr(recorder, key, value)
    recorder.tiktok = overrides.get("tiktok") or FakeAPI()
    return recorder


class FakeResponse:
    def __init__(self, payload=None, text="", status=200):
        self._payload = payload
        self.text = text
        self.status_code = status
        self.headers = {}
        self.content = b"x"

    def json(self):
        return self._payload

    def close(self):
        pass


def make_api(use_tikrec=False):
    return TikTokAPI(proxy=None, cookies=None, use_tikrec=use_tikrec)


class RecorderStateTests(unittest.TestCase):
    def test_automatic_mode_survives_rate_limited_check(self):
        recorder = bare_recorder(mode=Mode.AUTOMATIC, automatic_interval=1)
        recorder.manual_mode = MagicMock(
            side_effect=[RateLimitedError("slow down", status=429), StopLoop()]
        )
        sleeps = []
        with patch("core.tiktok_recorder.time.sleep", side_effect=sleeps.append):
            with self.assertRaises(StopLoop):
                recorder.automatic_mode()
        self.assertEqual(recorder.manual_mode.call_count, 2)
        self.assertEqual(sleeps, [60])

    def test_keyboard_interrupt_stops_all_cdn_rotation(self):
        with tempfile.TemporaryDirectory() as folder:
            recorder = bare_recorder(mode=Mode.MANUAL, output=folder)
            api = FakeAPI()
            with patch("core.tiktok_recorder.VideoManagement.convert_flv_to_mp4"):
                recorder.start_recording(
                    "creator",
                    "42",
                    live_urls=[
                        {"url": "https://cdn/a.flv"},
                        {"url": "https://cdn/b.flv"},
                    ],
                    api=api,
                )
            self.assertEqual(api.downloaded, ["https://cdn/a.flv"])


class MalformedApiResponseTests(unittest.TestCase):
    def test_signed_room_lookup_null_user_falls_back_to_legacy(self):
        api = make_api(use_tikrec=True)
        with patch.object(api, "_get_room_id_from_tiktok_api", return_value=None), patch.object(
            api, "_tikrec_get_room_id_signed_url", return_value="https://signed"
        ), patch.object(
            api.http_client,
            "get",
            return_value=FakeResponse({"data": {"user": None}}, text="{}"),
        ), patch.object(api, "_legacy_room_id", return_value="legacy-id") as legacy:
            room_id = api.get_room_id_from_user("creator")
        self.assertEqual(room_id, "legacy-id")
        legacy.assert_called_once_with("creator")

    def test_signed_room_lookup_list_payload_falls_back_to_legacy(self):
        api = make_api(use_tikrec=True)
        with patch.object(api, "_get_room_id_from_tiktok_api", return_value=None), patch.object(
            api, "_tikrec_get_room_id_signed_url", return_value="https://signed"
        ), patch.object(
            api.http_client, "get", return_value=FakeResponse([], text="[]")
        ), patch.object(api, "_legacy_room_id", return_value="legacy-id") as legacy:
            room_id = api.get_room_id_from_user("creator")
        self.assertEqual(room_id, "legacy-id")
        legacy.assert_called_once_with("creator")

    def test_followers_null_user_list_is_not_crash(self):
        api = make_api()
        api._get_browser = MagicMock(
            return_value=FakeResponse({"userList": None, "hasMore": False})
        )
        with self.assertRaises(TikTokRecorderError) as ctx:
            api.get_followers_list("SEC")
        self.assertIn("empty", str(ctx.exception))

    def test_resolve_stream_with_list_data_is_offline(self):
        api = make_api()
        with patch.object(
            api, "_room_info_payload",
            return_value={"status_code": 0, "data": ["unexpected-list"]},
        ):
            live, _payload, streams = api.resolve_stream("123", user="creator")
        self.assertFalse(live)
        self.assertEqual(streams, [])


if __name__ == "__main__":
    unittest.main()
