"""Regression tests for ffmpeg discovery in the GUI recorder's conversion path.

A recorded live stream must still convert when the app is launched without
ffmpeg on PATH. These tests replace subprocess and PATH lookups with in-process
doubles: no real ffmpeg binary or network access is needed.
"""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests._path import *  # noqa: F401,F403  (adds src/ to sys.path)
from gui.recorder_service import RecordingJob
from utils.ffmpeg import MISSING_FFMPEG_MESSAGE


class RecordingFfmpegResolutionTests(unittest.TestCase):
    def test_configured_explicit_path_is_used_verbatim(self):
        """An explicitly configured path is passed to ffmpeg unchanged."""
        configured = str(Path(tempfile.gettempdir()) / "custom-bin" / "ffmpeg.exe")
        seen = []

        def fake_run(cmd, **kwargs):
            seen.append(cmd)
            Path(cmd[-1]).write_bytes(b"MP4DATA")
            return SimpleNamespace(returncode=0, stderr=b"")

        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder) / "TK_creator_x_flv.mp4"
            src.write_bytes(b"FLVDATA")

            with patch("gui.recorder_service.subprocess.run", side_effect=fake_run):
                job = RecordingJob(username="creator", ffmpeg_path=configured)
                final, ok = job._convert(str(src))

            self.assertTrue(ok)
            self.assertTrue(seen)
            # Explicit paths are honoured verbatim even when they do not exist.
            self.assertEqual(seen[0][0], configured)
            self.assertTrue(final.endswith(".mp4"))

    def test_missing_binary_emits_actionable_error_and_keeps_raw_flv(self):
        """WinError 2 becomes a clear message, never a cryptic traceback."""
        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder) / "TK_creator_x_flv.mp4"
            src.write_bytes(b"FLVDATA")
            temp = Path(folder) / "TK_creator_x.tmp1.mp4"
            temp.write_bytes(b"PARTIAL")
            events = []

            job = RecordingJob(username="creator", ffmpeg_path="ffmpeg")
            job.on_event = lambda kind, payload: events.append(
                (kind, payload.get("message", ""))
            )

            with patch("shutil.which", return_value=None), \
                 patch("utils.ffmpeg._candidates", return_value=iter([])), \
                 patch("gui.recorder_service.subprocess.run",
                       side_effect=FileNotFoundError(2, "No such file or directory")):
                final, ok = job._convert(str(src))

            self.assertFalse(ok)
            # The error event carries the shared, actionable guidance.
            errors = [message for kind, message in events if kind == "error"]
            self.assertTrue(errors)
            self.assertTrue(any(MISSING_FFMPEG_MESSAGE in m for m in errors), errors)
            self.assertTrue(any("ffmpeg could not be launched" in m for m in errors), errors)
            # Raw capture survives under an honest .flv name; no partial MP4.
            self.assertEqual(Path(final), Path(folder) / "TK_creator_x.flv")
            self.assertEqual(Path(final).read_bytes(), b"FLVDATA")
            self.assertFalse(src.exists())
            self.assertFalse(temp.exists())
            self.assertFalse((Path(folder) / "TK_creator_x.mp4").exists())

    def test_bundled_candidate_is_used_when_path_is_missing(self):
        """Discovery substitutes a known-location binary for the bare name."""
        seen = []

        def fake_run(cmd, **kwargs):
            seen.append(cmd)
            Path(cmd[-1]).write_bytes(b"MP4DATA")
            return SimpleNamespace(returncode=0, stderr=b"")

        with tempfile.TemporaryDirectory() as folder:
            binary = Path(folder) / "ffmpeg.exe"
            binary.write_bytes(b"fake-binary")
            src = Path(folder) / "TK_creator_x_flv.mp4"
            src.write_bytes(b"FLVDATA")

            with patch("shutil.which", return_value=None), \
                 patch("utils.ffmpeg._candidates", return_value=iter([str(binary)])), \
                 patch("gui.recorder_service.subprocess.run", side_effect=fake_run):
                job = RecordingJob(username="creator", ffmpeg_path="ffmpeg")
                final, ok = job._convert(str(src))

            self.assertTrue(ok)
            self.assertTrue(seen)
            self.assertEqual(seen[0][0], str(binary))
            self.assertTrue(final.endswith(".mp4"))

    def test_decode_check_uses_resolved_binary_and_stays_best_effort(self):
        """Validation never fails a conversion just because it cannot run."""
        seen = []

        def fake_run(cmd, **kwargs):
            seen.append(cmd)
            return SimpleNamespace(returncode=0, stderr="")

        with tempfile.TemporaryDirectory() as folder:
            binary = Path(folder) / "ffmpeg.exe"
            binary.write_bytes(b"fake-binary")

            with patch("shutil.which", return_value=None), \
                 patch("utils.ffmpeg._candidates", return_value=iter([str(binary)])), \
                 patch("gui.recorder_service.subprocess.run", side_effect=fake_run):
                job = RecordingJob(username="creator", ffmpeg_path="ffmpeg")
                self.assertTrue(job._decode_ok("video.mp4"))

            self.assertTrue(seen)
            self.assertEqual(seen[0][0], str(binary))

            # A launch failure in the safety net is silently ignored.
            with patch("gui.recorder_service.subprocess.run",
                       side_effect=FileNotFoundError(2, "No such file or directory")):
                self.assertTrue(job._decode_ok("video.mp4"))


if __name__ == "__main__":
    unittest.main()
