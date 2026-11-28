"""HTTP API tests for the in-app video editor (no ffmpeg, no real jobs)."""
import http.client
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests._path import *  # noqa: F401,F403
from gui.webapp import server as server_mod
from gui.webapp.state import STATE


class _FakeJob:
    """Minimal stand-in for video_editor.TrimJob.public()."""

    def __init__(self, job_id="job-42", status="running", output_name="clip.mp4",
                 message="queued", broken=False):
        self.id = job_id
        self.status = status
        self.output_name = output_name
        self.message = message
        self.broken = broken

    def public(self):
        if self.broken:
            raise RuntimeError("secret /home/alice/private/output.mp4")
        return {
            "id": self.id,
            "source": "TK_creator_stream.mp4",
            "output_path": "output.mp4",
            "output_name": self.output_name,
            "start": 1.0,
            "end": 5.0,
            "mode": "precise",
            "status": self.status,
            "progress": 0,
            "message": self.message,
            "duration": 60.0,
            "error": None,
            "created_at": 1,
            "finished_at": None,
        }


class _FakeJobs:
    def __init__(self, job=None, error=None):
        self.job = job or _FakeJob()
        self.error = error
        self.start_calls = []
        self.get_calls = []

    def start(self, source, output_path, start, end, **kwargs):
        self.start_calls.append({
            "source": source,
            "output_path": output_path,
            "start": start,
            "end": end,
            **kwargs,
        })
        if self.error:
            raise self.error
        # The API submits trims to a global bounded pool and waits for the
        # completion callback before releasing the worker. Finish the fake job
        # here so tests never leave a worker blocked on a 2-hour deadline.
        on_complete = kwargs.get("on_complete")
        if on_complete is not None:
            on_complete(
                _FakeJob(
                    status="done",
                    output_name=self.job.output_name,
                    message="finished",
                )
            )
        return self.job

    def get(self, job_id):
        self.get_calls.append(job_id)
        return self.job if job_id == self.job.id else None


class VideoEditorAPITests(unittest.TestCase):
    """Integration tests through the real loopback HTTP server."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.source = self.folder / "TK_creator_stream.mp4"
        self.source.write_bytes(b"mp4")
        self.outside_tmp = tempfile.TemporaryDirectory()
        self.outside = Path(self.outside_tmp.name) / "outside.mp4"
        self.outside.write_bytes(b"mp4")

        self._old_settings = dict(STATE.settings)
        STATE.settings["output_dir"] = str(self.folder)
        STATE.settings["ffmpeg_path"] = "ffmpeg-test"
        STATE.settings["encoder"] = "h264_nvenc"

        self.jobs = _FakeJobs()
        self.jobs_patcher = patch.object(server_mod, "JOBS", self.jobs)
        self.jobs_patcher.start()
        self.probe_patcher = patch.object(server_mod, "probe_video", return_value=60.0)
        self.probe_patcher.start()

        self.httpd, self.port = server_mod.serve_background("127.0.0.1", 0)

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.probe_patcher.stop()
        self.jobs_patcher.stop()
        STATE.settings.clear()
        STATE.settings.update(self._old_settings)
        self.outside_tmp.cleanup()
        self.tmp.cleanup()

    def _request(self, method, target, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(method, target, body=body, headers=headers or {})
        res = conn.getresponse()
        payload = res.read()
        status = res.status
        conn.close()
        return status, json.loads(payload) if payload else {}

    def _post(self, payload, headers=None):
        hdrs = {"Content-Type": "application/json"}
        hdrs.update(headers or {})
        return self._request(
            "POST", "/api/video/trim", json.dumps(payload), hdrs
        )

    def _valid(self, **overrides):
        payload = {"path": str(self.source), "start": 1.0, "end": 5.0}
        payload.update(overrides)
        return payload

    # -------------------------------------------------------------- happy path
    def test_trim_returns_job_path_name_and_forwards_arguments(self):
        status, data = self._post(self._valid(name="My Clip", mode="fast"))
        self.assertIn(status, (200, 202))
        self.assertEqual(data["job"]["id"], "job-42")
        self.assertEqual(data["name"], "My Clip.mp4")
        self.assertEqual(data["path"], str(self.folder / "My Clip.mp4"))
        self.assertEqual(self.source.read_bytes(), b"mp4")

        self.assertEqual(len(self.jobs.start_calls), 1)
        call = self.jobs.start_calls[0]
        self.assertEqual(call["source"], self.source)
        self.assertEqual(call["output_path"], self.folder / "My Clip.mp4")
        self.assertEqual(call["start"], 1.0)
        self.assertEqual(call["end"], 5.0)
        self.assertEqual(call["output_name"], "My Clip.mp4")
        self.assertEqual(call["ffmpeg_path"], "ffmpeg-test")
        self.assertEqual(call["encoder"], "h264_nvenc")
        self.assertEqual(call["mode"], "fast")
        self.assertTrue(callable(call["on_complete"]))

    def test_default_name_is_source_stem_plus_trim(self):
        status, data = self._post(self._valid())
        self.assertIn(status, (200, 202))
        self.assertEqual(data["name"], "TK_creator_stream_trim.mp4")
        self.assertEqual(
            data["path"], str(self.folder / "TK_creator_stream_trim.mp4")
        )
        self.assertEqual(
            self.jobs.start_calls[0]["output_name"], "TK_creator_stream_trim.mp4"
        )

    def test_collision_appends_numeric_suffix(self):
        (self.folder / "TK_creator_stream_trim.mp4").write_bytes(b"old")
        (self.folder / "TK_creator_stream_trim-2.mp4").write_bytes(b"old")
        status, data = self._post(self._valid())
        self.assertIn(status, (200, 202))
        self.assertEqual(data["name"], "TK_creator_stream_trim-3.mp4")
        self.assertEqual(
            self.jobs.start_calls[0]["output_path"],
            self.folder / "TK_creator_stream_trim-3.mp4",
        )
        self.assertEqual((self.folder / "TK_creator_stream_trim.mp4").read_bytes(), b"old")

    def test_other_extension_is_replaced_with_mp4(self):
        status, data = self._post(self._valid(name="highlight.mov"))
        self.assertIn(status, (200, 202))
        self.assertEqual(data["name"], "highlight.mp4")
        self.assertEqual(
            self.jobs.start_calls[0]["output_path"], self.folder / "highlight.mp4"
        )

    def test_dots_inside_name_are_preserved(self):
        name = "TK_creator_2026.01.01_00-00-00_flv_trim"
        status, data = self._post(self._valid(name=name))
        self.assertIn(status, (200, 202))
        self.assertEqual(data["name"], f"{name}.mp4")
        self.assertEqual(
            self.jobs.start_calls[0]["output_path"], self.folder / f"{name}.mp4"
        )

    # --------------------------------------------------------------- validation
    def test_invalid_requests_are_rejected(self):
        (self.folder / "notes.txt").write_bytes(b"no video")
        cases = [
            ("missing path", {"start": 1.0, "end": 5.0}),
            ("non-string path", self._valid(path=123)),
            ("non-mp4", self._valid(path=str(self.folder / "notes.txt"))),
            ("unknown file", self._valid(path=str(self.folder / "missing.mp4"))),
            ("outside output folder", self._valid(path=str(self.outside))),
            ("missing start", {"path": str(self.source), "end": 5.0}),
            ("string start", self._valid(start="1")),
            ("bool start", self._valid(start=True)),
            ("bool end", self._valid(end=True)),
            ("negative start", self._valid(start=-1)),
            ("start after end", self._valid(start=5.0, end=1.0)),
            ("equal start and end", self._valid(start=2.0, end=2.0)),
            ("clip too short", self._valid(start=1.0, end=1.05)),
            ("NaN start", self._valid(start=float("nan"))),
            ("infinite end", self._valid(end=float("inf"))),
            ("bad mode", self._valid(mode="ultra")),
            ("non-string mode", self._valid(mode=5)),
            ("unsafe name", self._valid(name="../evil")),
            ("path separator in name", self._valid(name="sub/clip")),
            ("leading dot in name", self._valid(name=".hidden")),
            ("name too long", self._valid(name="a" * 81)),
            ("empty name", self._valid(name="   ")),
            ("non-string name", self._valid(name=5)),
            ("name equal to source", self._valid(name=self.source.name)),
        ]
        for label, payload in cases:
            with self.subTest(case=label):
                status, body = self._post(payload)
                self.assertIn(status, (400, 404), label)
                self.assertTrue(body.get("error"), label)

        self.assertEqual(self.jobs.start_calls, [])

    def test_end_is_clamped_to_probe_duration(self):
        with patch.object(server_mod, "probe_video", return_value=6.0):
            status, _ = self._post(self._valid(start=1.0, end=6.5))
        self.assertIn(status, (200, 202))
        self.assertEqual(self.jobs.start_calls[0]["end"], 6.0)

    def test_duration_can_be_read_from_probe_dict(self):
        with patch.object(server_mod, "probe_video", return_value={"duration": 5.0}):
            status, _ = self._post(self._valid(start=1.0, end=5.5))
        self.assertIn(status, (200, 202))
        self.assertEqual(self.jobs.start_calls[0]["end"], 5.0)

    def test_end_beyond_duration_is_rejected(self):
        with patch.object(server_mod, "probe_video", return_value=6.0):
            status, body = self._post(self._valid(start=1.0, end=10.0))
        self.assertEqual(status, 400)
        self.assertIn("end", body["error"])
        self.assertEqual(self.jobs.start_calls, [])

    def test_start_at_duration_is_rejected(self):
        with patch.object(server_mod, "probe_video", return_value=6.0):
            status, body = self._post(self._valid(start=6.0, end=7.0))
        self.assertEqual(status, 400)
        self.assertIn("start", body["error"])
        self.assertEqual(self.jobs.start_calls, [])

    def test_clamp_that_leaves_too_short_clip_is_rejected(self):
        with patch.object(server_mod, "probe_video", return_value=6.0):
            status, _ = self._post(self._valid(start=5.95, end=6.5))
        self.assertEqual(status, 400)
        self.assertEqual(self.jobs.start_calls, [])

    def test_probe_failure_does_not_block_trim(self):
        with patch.object(
            server_mod, "probe_video", side_effect=RuntimeError("no ffprobe")
        ):
            status, _ = self._post(self._valid())
        self.assertIn(status, (200, 202))
        self.assertEqual(self.jobs.start_calls[0]["end"], 5.0)

    def test_trim_error_is_a_client_error(self):
        self.jobs.error = server_mod.TrimError("clip is too short")
        status, body = self._post(self._valid())
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "clip is too short")

    # ------------------------------------------------------------ job polling
    def test_get_job_returns_live_public_dict(self):
        status, data = self._request("GET", "/api/video/job?id=job-42")
        self.assertEqual(status, 200)
        self.assertEqual(data["job"]["id"], "job-42")
        self.assertEqual(data["job"]["status"], "running")
        self.assertEqual(self.jobs.get_calls, ["job-42"])

    def test_get_job_requires_known_id(self):
        for target in ("/api/video/job", "/api/video/job?id=unknown"):
            with self.subTest(target=target):
                status, body = self._request("GET", target)
                self.assertEqual(status, 404)
                self.assertEqual(body["error"], "Job not found")

    # ------------------------------------------------------------ guards, logs
    def test_origin_and_content_type_guards_apply_to_trim(self):
        status, body = self._post(
            self._valid(), headers={"Origin": "https://evil.example"}
        )
        self.assertEqual(status, 403)
        self.assertTrue(body.get("error"))

        status, body = self._request(
            "POST", "/api/video/trim", json.dumps(self._valid()),
            {"Content-Type": "text/plain"},
        )
        self.assertEqual(status, 415)
        self.assertTrue(body.get("error"))
        self.assertEqual(self.jobs.start_calls, [])

    def test_completion_callback_logs_and_refreshes_recordings(self):
        # Subscribe first: the fake job completes synchronously inside start().
        queue = STATE.subscribe()
        try:
            status, _ = self._post(self._valid())
            self.assertIn(status, (200, 202))
            self.assertTrue(callable(self.jobs.start_calls[0]["on_complete"]))
            messages = []
            while not queue.empty():
                messages.append(queue.get_nowait())
        finally:
            STATE.unsubscribe(queue)
        self.assertTrue(any(m.get("type") == "recordings" for m in messages))
        self.assertTrue(any(
            entry["level"] == "success" and "clip.mp4" in entry["message"]
            for entry in list(STATE.logs)[-3:]
        ))

        callback = self.jobs.start_calls[0]["on_complete"]
        queue = STATE.subscribe()
        try:
            callback(
                _FakeJob(status="error", output_name="clip.mp4", message="ffmpeg failed")
            )
            messages = []
            while not queue.empty():
                messages.append(queue.get_nowait())
        finally:
            STATE.unsubscribe(queue)
        self.assertTrue(any(m.get("type") == "recordings" for m in messages))
        self.assertTrue(any(
            entry["level"] == "error" and "clip.mp4" in entry["message"]
            for entry in list(STATE.logs)[-3:]
        ))

    def test_job_public_failure_does_not_leak_paths(self):
        self.jobs.job.broken = True
        status, body = self._request("GET", "/api/video/job?id=job-42")
        self.assertEqual(status, 500)
        self.assertEqual(body["error"], "Internal server error")
        self.assertNotIn(b"alice", json.dumps(body).encode())


if __name__ == "__main__":
    unittest.main()
