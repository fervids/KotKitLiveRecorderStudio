"""Tests for the cold-start loading screen and server readiness gate."""
import http.client
import json
import unittest
from pathlib import Path

from tests._path import *  # noqa: F401,F403
from gui.webapp import launcher as launcher_mod
from gui.webapp import server as server_mod


def _request(port, target):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", target)
    res = conn.getresponse()
    body = res.read()
    conn.close()
    return res.status, body


class StartupScreenTests(unittest.TestCase):
    def setUp(self):
        self.httpd, self.port = server_mod.serve_background("127.0.0.1", 0)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.base = f"http://127.0.0.1:{self.port}/"

    def test_loading_page_is_served(self):
        code, body = _request(self.port, "/loading")
        self.assertEqual(code, 200)
        html = body.decode("utf-8", "replace")
        self.assertIn("Starting Studio", html)
        self.assertIn("Local only", html)

    def test_loading_page_waits_for_health_then_redirects(self):
        html = (Path(server_mod.WEB_DIR) / "loading.html").read_text(encoding="utf-8")
        self.assertIn("/api/health", html)
        self.assertIn("location.replace(studioUrl())", html)
        self.assertIn('new URLSearchParams(location.search)', html)
        self.assertNotIn("http://", html.replace('http://www.w3.org', ''))

    def test_boot_url_is_local_and_carries_the_api_base(self):
        boot = launcher_mod._boot_url(self.base)
        self.assertTrue(boot.startswith("file:///"))
        self.assertIn("loading.html?api=", boot)
        self.assertIn("http%3A%2F%2F127.0.0.1%3A", boot)
        self.assertNotIn(self.base.rstrip("/") + "?", boot)

    def test_launcher_opens_boot_page_not_bare_http_url(self):
        source = Path(launcher_mod.__file__).read_text(encoding="utf-8")
        self.assertIn("start_url = _boot_url(url)", source)
        self.assertNotIn('start_url = url + "loading"', source)

    def test_launcher_waits_until_server_answers(self):
        self.assertTrue(launcher_mod._wait_for_server(self.base, timeout=5))

    def test_launcher_times_out_for_dead_server(self):
        self.assertFalse(launcher_mod._wait_for_server(
            "http://127.0.0.1:9/", timeout=0.4
        ))


if __name__ == "__main__":
    unittest.main()
