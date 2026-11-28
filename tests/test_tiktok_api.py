"""Tests for the consolidated live-resolution path in core.tiktok_api."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from tests._path import *  # noqa: F401,F403  (adds src/ to sys.path)
from core import tiktok_api as api_mod
from core.tiktok_api import TikTokAPI
from utils import request_metrics


class FakeResponse:
    def __init__(self, payload=None, text=""):
        self._payload = payload
        self.text = text

    def json(self):
        return self._payload


class FakeClient:
    """Records requested URLs so tests can assert request counts."""

    def __init__(self, payload, alive=True):
        self.calls = []
        self.payload = payload
        self.alive = alive

    def get(self, url, **kwargs):
        self.calls.append(url)
        if "check_alive" in url:
            return FakeResponse({"data": [{"alive": self.alive}]})
        if "room/info" in url:
            return FakeResponse(self.payload)
        return FakeResponse({})


def live_payload():
    return {
        "status_code": 0,
        "data": {
            "status": 2,
            "owner": {"display_id": "creator", "nickname": "Creator"},
            "stats": {"user_count": 1234},
            "stream_url": {
                "flv_pull_url": {"FULL_HD1": "https://cdn.example/flv"},
                "hls_pull_url": "https://cdn.example/hls.m3u8",
            },
        },
    }


class ParseRoomStreamsTests(unittest.TestCase):
    def test_flv_is_ordered_before_hls(self):
        streams = TikTokAPI.parse_room_streams(live_payload())
        self.assertEqual(
            [s["url"] for s in streams],
            ["https://cdn.example/flv", "https://cdn.example/hls.m3u8"],
        )
        self.assertEqual(streams[0]["format"], "flv")

    def test_sdk_streams_beat_legacy_urls(self):
        payload = live_payload()
        payload["data"]["stream_url"]["live_core_sdk_data"] = {
            "pull_data": {
                "stream_data": json.dumps(
                    {"data": {"origin": {"main": {"flv": "https://cdn/orig.flv"}}}}
                ),
                "options": {
                    "qualities": [
                        {"sdk_key": "origin", "level": 3, "name": "Original"}
                    ]
                },
            }
        }
        streams = TikTokAPI.parse_room_streams(payload)
        self.assertEqual(streams[0]["url"], "https://cdn/orig.flv")
        self.assertEqual(streams[0]["label"], "Original")

    def test_bad_payload_returns_empty(self):
        self.assertEqual(TikTokAPI.parse_room_streams({}), [])
        self.assertEqual(TikTokAPI.parse_room_streams(None), [])


class ResolveStreamTests(unittest.TestCase):
    def _api(self, payload, alive=True):
        api = TikTokAPI(proxy=None, cookies=None, use_tikrec=True)
        client = FakeClient(payload, alive=alive)
        api.http_client = client
        return api, client

    def test_live_uses_one_request(self):
        api, client = self._api(live_payload())
        live, payload, streams = api.resolve_stream("123", user="creator")
        self.assertTrue(live)
        self.assertEqual(len(streams), 2)
        self.assertEqual(len(client.calls), 1)
        self.assertTrue(any("room/info" in u for u in client.calls))
        self.assertFalse(any("check_alive" in u for u in client.calls))

    def test_offline_status_is_rejected(self):
        payload = live_payload()
        payload["data"]["status"] = 4
        api, client = self._api(payload)
        live, _, streams = api.resolve_stream("123", user="creator")
        self.assertFalse(live)
        self.assertEqual(streams, [])
        self.assertEqual(len(client.calls), 1)

    def test_ended_room_with_stale_urls_is_rejected(self):
        payload = live_payload()
        payload["data"]["status"] = 4
        api, client = self._api(payload)
        live, _, streams = api.resolve_stream("123", user="creator")
        self.assertFalse(live)
        self.assertEqual(streams, [])

    def test_no_streams_is_not_live(self):
        payload = live_payload()
        payload["data"]["stream_url"] = {}
        api, client = self._api(payload)
        live, _, streams = api.resolve_stream("123", user="creator")
        self.assertFalse(live)
        self.assertEqual(streams, [])

    def test_is_room_alive_uses_resolver(self):
        api, client = self._api(live_payload())
        self.assertTrue(api.is_room_alive("123"))
        self.assertEqual(len(client.calls), 1)


class TikrecOptionalTests(unittest.TestCase):
    def test_disabled_signer_never_calls_tikrec(self):
        api = TikTokAPI(proxy=None, cookies=None, use_tikrec=False)
        with patch.object(api, "_get_room_id_from_tiktok_api", return_value=None), patch.object(
            api, "_legacy_room_id", return_value="999"
        ) as legacy, patch.object(api, "_tikrec_get_room_id_signed_url") as signer:
            room = api.get_room_id_from_user("creator")
        self.assertEqual(room, "999")
        signer.assert_not_called()
        legacy.assert_called_once_with("creator")

    def test_enabled_signer_is_used(self):
        api = TikTokAPI(proxy=None, cookies=None, use_tikrec=True)
        with patch.object(api, "_get_room_id_from_tiktok_api", return_value=None), patch.object(
            api, "_tikrec_get_room_id_signed_url", return_value="https://signed"
        ) as signer, patch.object(
            api.http_client,
            "get",
            return_value=FakeResponse(
                {"data": {"user": {"roomId": "42"}}},
                text='{"data":{"user":{"roomId":"42"}}}',
            ),
        ):
            room = api.get_room_id_from_user("creator")
        self.assertEqual(room, "42")
        signer.assert_called_once_with("creator")


class _StubStream:
    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size):
        return iter([b"chunk"])

    def close(self):
        pass


class CapturingHttpClient:
    """Offline HttpClient double that records constructor kwargs and GETs."""

    instances = []

    def __init__(self, *args, **kwargs):
        self.kwargs = kwargs
        self.req = SimpleNamespace()
        self.req_stream = self
        self.req_third_party = SimpleNamespace()
        self.headers = {}
        self.profile = None
        self.pacer = None
        self.calls = []
        self.__class__.instances.append(self)

    def get(self, url, **kwargs):
        self.calls.append(kwargs)
        return _StubStream()

    def close(self):
        pass


class ConfigurableTimeoutTests(unittest.TestCase):
    def setUp(self):
        CapturingHttpClient.instances.clear()
        request_metrics.reset()
        self.addCleanup(request_metrics.reset)

    def _api(self, timeout):
        with patch.object(api_mod, "HttpClient", CapturingHttpClient):
            api = TikTokAPI(
                proxy=None, cookies=None, use_tikrec=False, default_timeout=timeout
            )
        return api, CapturingHttpClient.instances[-1]

    def test_configured_timeout_reaches_http_client(self):
        api, client = self._api((2.0, 7.0))
        self.assertEqual(client.kwargs["default_timeout"], (2.0, 7.0))
        self.assertEqual(api.default_timeout, (2.0, 7.0))

    def test_download_keeps_generous_streaming_timeout_floors(self):
        api, client = self._api((2.0, 7.0))
        self.assertEqual(api.stream_timeout, (10.0, 30.0))
        self.assertEqual(list(api.download_live_stream("https://cdn.example/flv")), [b"chunk"])
        self.assertEqual(client.calls[0]["timeout"], (10.0, 30.0))

    def test_larger_configured_timeout_is_used_for_streaming(self):
        api, client = self._api(45)
        self.assertEqual(api.default_timeout, (45.0, 45.0))
        self.assertEqual(api.stream_timeout, (45.0, 45.0))
        list(api.download_live_stream("https://cdn.example/flv"))
        self.assertEqual(client.calls[0]["timeout"], (45.0, 45.0))

    def test_invalid_timeout_falls_back_to_safe_defaults(self):
        api, client = self._api((0, -5))
        self.assertEqual(client.kwargs["default_timeout"], (10.0, 30.0))
        self.assertEqual(api.stream_timeout, (10.0, 30.0))


if __name__ == "__main__":
    unittest.main()
