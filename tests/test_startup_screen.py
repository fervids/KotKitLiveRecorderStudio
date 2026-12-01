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
        self.assertIn("/api/ui/heartbeat", html)
        self.assertIn("location.replace(studio)", html)
        self.assertIn("__API_BASE__", html)
        self.assertIn("new Image()", html)
        # Never sit on the boot screen forever.
        self.assertIn("}, 8000);", html)
        self.assertIn("retry", html)

    def test_boot_url_is_local_and_bakes_in_the_api_base(self):
        boot, boot_file = launcher_mod._boot_url(self.base)
        self.addCleanup(boot_file.unlink, missing_ok=True)
        self.assertTrue(boot.startswith("file:///"))
        # Must live in the stable app-data runtime folder, never %TEMP%, which
        # Windows SilentCleanup deletes and which caused ERR_FILE_NOT_FOUND.
        runtime = launcher_mod._runtime_dir()
        self.assertEqual(boot_file.parent, runtime)
        self.assertEqual(runtime.parent, launcher_mod.ensure_app_data_dir())
        html = boot_file.read_text(encoding="utf-8")
        self.assertIn(self.base.rstrip("/"), html)
        self.assertNotIn("__API_BASE__", html)
        self.assertNotIn("__FAVICON__", html)
        # The baked URL must not disturb the placeholder detection: the page
        # has to navigate to the API base, never to file:/// (a directory listing).
        self.assertIn('const api = configured.charAt(0) === "h"', html)
        self.assertIn('const studio = api ? api + "/" : "/"', html)
        self.assertTrue(Path(boot_file).read_text(encoding="utf-8").startswith("<!DOCTYPE html>"))

    def test_server_lifetime_is_driven_by_page_heartbeat(self):
        launcher = Path(launcher_mod.__file__).read_text(encoding="utf-8")
        self.assertIn("def _wait_for_ui_exit(", launcher)
        self.assertIn("if ui_alive():", launcher)
        self.assertNotIn("proc.wait()", launcher)
        server = (Path(ROOT) / "src" / "gui" / "webapp" / "server.py").read_text(encoding="utf-8")
        self.assertIn("def touch_ui()", server)
        self.assertIn("def ui_alive(", server)
        self.assertIn('path == "/api/ui/heartbeat"', server)
        js = (Path(ROOT) / "src" / "gui" / "webapp" / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("function startUiHeartbeat()", js)
        self.assertIn('api("/api/ui/heartbeat")', js)
        self.assertIn("setInterval(beat, 2000)", js)

    def test_browser_profiles_are_outside_temp(self):
        source = Path(launcher_mod.__file__).read_text(encoding="utf-8")
        self.assertIn("storage_path=str(_runtime_dir() / \"webview2\")", source)
        self.assertIn('f"ui-{os.getpid()}-{int(time.time())}"', source)
        self.assertNotIn("mkdtemp", source)
        cookie = (Path(ROOT) / "src" / "gui" / "webapp" / "cookie_import.py").read_text(encoding="utf-8")
        self.assertIn('f"cookie-import-{os.getpid()}-{int(time.time())}"', cookie)
        self.assertNotIn("mkdtemp", cookie)

    def test_launcher_opens_boot_page_not_bare_http_url(self):
        source = Path(launcher_mod.__file__).read_text(encoding="utf-8")
        self.assertIn("start_url, boot_file = _boot_url(url)", source)
        self.assertNotIn('start_url = url + "loading"', source)

    def test_launcher_waits_until_server_answers(self):
        self.assertTrue(launcher_mod._wait_for_server(self.base, timeout=5))

    def test_launcher_times_out_for_dead_server(self):
        self.assertFalse(launcher_mod._wait_for_server(
            "http://127.0.0.1:9/", timeout=0.4
        ))


if __name__ == "__main__":
    unittest.main()
