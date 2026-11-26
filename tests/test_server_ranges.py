"""Integration tests for Range-enabled recording file serving."""
import http.client
import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import quote

from tests._path import *  # noqa: F401,F403
from gui.webapp import server as server_mod
from gui.webapp.state import STATE


class RecordingRangeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.file = self.folder / "TK_creator_2026.01.01_00-00-00_flv.mp4"
        self.file.write_bytes(bytes(range(256)) * 40)  # 10,240 bytes
        self._old_output_dir = STATE.settings["output_dir"]
        STATE.settings["output_dir"] = str(self.folder)
        self.httpd, self.port = server_mod.serve_background("127.0.0.1", 0)

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        STATE.settings["output_dir"] = self._old_output_dir
        self.tmp.cleanup()

    def _request(self, headers=None, method="GET"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        url = "/api/recordings/file?path=" + quote(str(self.file))
        conn.request(method, url, headers=headers or {})
        res = conn.getresponse()
        body = res.read()
        conn.close()
        return res, body

    def test_full_get_does_not_load_whole_file_into_memory(self):
        res, body = self._request()
        self.assertEqual(res.status, 200)
        self.assertEqual(len(body), self.file.stat().st_size)
        self.assertEqual(res.getheader("Accept-Ranges"), "bytes")

    def test_partial_range_returns_206(self):
        res, body = self._request({"Range": "bytes=0-1023"})
        self.assertEqual(res.status, 206)
        self.assertEqual(len(body), 1024)
        self.assertEqual(
            res.getheader("Content-Range"),
            f"bytes 0-1023/{self.file.stat().st_size}",
        )
        self.assertEqual(body[:4], self.file.read_bytes()[:4])

    def test_suffix_range(self):
        res, body = self._request({"Range": "bytes=-100"})
        self.assertEqual(res.status, 206)
        self.assertEqual(len(body), 100)
        self.assertEqual(body, self.file.read_bytes()[-100:])

    def test_invalid_range_returns_416(self):
        res, _ = self._request({"Range": "bytes=999999-"})
        self.assertEqual(res.status, 416)
        self.assertEqual(
            res.getheader("Content-Range"), f"bytes */{self.file.stat().st_size}"
        )

    def test_metadata_endpoint_returns_scrub_fields(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(
            "GET",
            "/api/recordings/metadata?path=" + quote(str(self.file)),
        )
        res = conn.getresponse()
        data = json.loads(res.read())
        conn.close()
        self.assertEqual(res.status, 200)
        for key in ("duration", "fps", "frames", "width", "height"):
            self.assertIn(key, data)

    def test_head_reports_size_without_body(self):
        res, body = self._request(method="HEAD")
        self.assertEqual(res.status, 200)
        self.assertEqual(int(res.getheader("Content-Length")), self.file.stat().st_size)
        self.assertEqual(body, b"")


if __name__ == "__main__":
    unittest.main()
