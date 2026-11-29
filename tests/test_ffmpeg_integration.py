"""Integration tests for ffmpeg resolution across conversion/trim/preview.

No real ffmpeg or ffprobe is launched: subprocess calls and resolver helpers
are stubbed so these tests stay fast, deterministic and network-free.
"""
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests._path import *  # noqa: F401,F403

# pytest prepends the project root, which also contains a gui.py launcher.
import gui  # noqa: F401,E402

from gui.webapp import state as state_mod
from gui.webapp import video_editor as ve
from utils import encoder as encoder_mod
from utils import ffmpeg as ff
from utils import video_management as vm

PROBE_JSON = json.dumps(
    {
        "streams": [
            {
                "codec_name": "h264",
                "codec_type": "video",
                "width": 640,
                "height": 360,
                "avg_frame_rate": "30/1",
                "duration": "2.0",
            }
        ],
        "format": {"duration": "2.0"},
    }
).encode("utf-8")


def _fake_run(cmds):
    """Build a subprocess.run stub that records commands and answers probes."""

    def run(cmd, **_kwargs):
        cmds.append(cmd)
        if "-show_entries" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=PROBE_JSON, stderr=b"")
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    return run


class _FakeProc:
    """Just enough Popen behaviour for ``_run_ffmpeg``'s read loop."""

    def __init__(self, cmd):
        self.cmd = cmd
        self.stdout = io.StringIO("")
        self.stderr = io.StringIO("")
        self.returncode = 0

    def wait(self, timeout=None):
        return 0

    def poll(self):
        return 0

    def kill(self):
        pass


class EncoderDiscoveryTests(unittest.TestCase):
    def setUp(self):
        encoder_mod.detect_encoder.cache_clear()

    def tearDown(self):
        encoder_mod.detect_encoder.cache_clear()

    def test_probe_uses_discovered_binary_when_default_is_not_on_path(self):
        discovered = "C:/discovered/ffmpeg.exe"
        calls = []

        def run(cmd, **_kwargs):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

        with patch.object(ff.shutil, "which", return_value=None), \
             patch.object(ff, "_candidates", return_value=iter((discovered,))), \
             patch.object(encoder_mod.subprocess, "run", side_effect=run):
            chosen = encoder_mod.detect_encoder("ffmpeg")

        self.assertEqual(chosen, "h264_nvenc")
        self.assertTrue(calls)
        self.assertEqual(calls[0][0], discovered)

        # The lru_cache is still keyed by the original argument.
        with patch.object(encoder_mod.subprocess, "run",
                          side_effect=AssertionError("probe must be cached")):
            self.assertEqual(encoder_mod.detect_encoder("ffmpeg"), "h264_nvenc")

    def test_explicit_encoder_choice_is_returned_verbatim(self):
        with patch.object(encoder_mod, "detect_encoder",
                          side_effect=AssertionError("must not probe")):
            self.assertEqual(
                encoder_mod.resolve_encoder("h264_nvenc", "ffmpeg"),
                "h264_nvenc",
            )


class ExplicitPathTrimTests(unittest.TestCase):
    def test_explicit_ffmpeg_is_used_by_every_trim_subprocess(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.mp4"
            source.write_bytes(b"source-data")
            output = Path(folder) / "clip.mp4"
            popen_cmds, run_cmds = [], []

            def popen(cmd, **_kwargs):
                popen_cmds.append(cmd)
                Path(cmd[-1]).write_bytes(b"x" * 64)
                return _FakeProc(cmd)

            fake_subprocess = SimpleNamespace(
                Popen=popen,
                run=_fake_run(run_cmds),
                PIPE=subprocess.PIPE,
                DEVNULL=subprocess.DEVNULL,
                TimeoutExpired=subprocess.TimeoutExpired,
            )
            with patch.object(ve, "subprocess", fake_subprocess), \
                 patch.object(ve, "resolve_encoder", return_value="libx264") as resolve:
                result = ve.trim_clip(
                    source, output, 0.0, 2.0,
                    ffmpeg_path="C:/bin/ffmpeg.exe", mode="precise",
                )

            self.assertEqual(result["path"], str(output))
            self.assertTrue(output.is_file())
            resolve.assert_called_once_with("auto", "C:/bin/ffmpeg.exe")
            self.assertEqual(popen_cmds[0][0], "C:/bin/ffmpeg.exe")
            thumb = [c for c in run_cmds if "-frames:v" in c]
            probe = [c for c in run_cmds if "-show_entries" in c]
            self.assertEqual(len(thumb), 1)
            self.assertEqual(thumb[0][0], "C:/bin/ffmpeg.exe")
            self.assertEqual(len(probe), 1)
            self.assertEqual(probe[0][0], "C:/bin/ffprobe.exe")


class HealthDiscoveryTests(unittest.TestCase):
    @staticmethod
    def _state(configured="ffmpeg"):
        return SimpleNamespace(
            settings={"ffmpeg_path": configured, "encoder": "auto"},
            jobs={},
            accounts={},
            output_folder=lambda: Path(tempfile.gettempdir()),
        )

    def test_health_reports_availability_from_resolved_binary(self):
        discovered = "C:/discovered/ffmpeg.exe"
        with patch.object(state_mod, "resolve_ffmpeg",
                          return_value=discovered) as resolve_path, \
             patch.object(state_mod, "is_ffmpeg_available",
                          return_value=True) as available, \
             patch.object(state_mod, "resolve_encoder",
                          return_value="libx264") as resolve_encoder:
            result = state_mod.AppState.health_public(
                self._state("ffmpeg-discovery-test")
            )

        self.assertTrue(result["ffmpeg_available"])
        self.assertEqual(result["encoder"], "libx264")
        resolve_path.assert_called_once_with("ffmpeg-discovery-test")
        available.assert_called_once_with(discovered)
        resolve_encoder.assert_called_once_with("auto", discovered)

    def test_health_marks_discovered_binary_available_without_path(self):
        with tempfile.TemporaryDirectory() as folder:
            binary = Path(folder) / "ffmpeg.exe"
            binary.write_bytes(b"")
            with patch.object(ff.shutil, "which", return_value=None), \
                 patch.object(ff, "_candidates", return_value=iter((str(binary),))), \
                 patch.object(state_mod, "resolve_encoder", return_value="libx264"):
                result = state_mod.AppState.health_public(self._state())
        self.assertTrue(result["ffmpeg_available"])


class ProbeResolutionTests(unittest.TestCase):
    def test_probe_video_uses_resolved_ffprobe(self):
        discovered = "C:/discovered/ffmpeg.exe"
        resolved_probe = "C:/discovered/ffprobe.exe"
        cmds = []
        with patch.object(ve, "resolve_ffmpeg", return_value=discovered), \
             patch.object(ve, "resolve_ffprobe",
                          return_value=resolved_probe) as resolver, \
             patch.object(ve.subprocess, "run", side_effect=_fake_run(cmds)):
            info = ve.probe_video("unused.mp4", "ffmpeg")

        self.assertEqual(info["duration"], 2.0)
        resolver.assert_called_once_with(discovered)
        self.assertTrue(cmds)
        self.assertEqual(cmds[0][0], resolved_probe)


class ConversionResolutionTests(unittest.TestCase):
    def test_explicit_path_is_kept_and_bare_default_is_resolved(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "capture_flv.mp4"
            source.write_bytes(b"flv-data")
            output = Path(folder) / "capture.mp4"
            cmds = []

            def run(cmd, **_kwargs):
                cmds.append(cmd)
                output.write_bytes(b"x" * 16)
                return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

            with patch.object(vm.subprocess, "run", side_effect=run):
                vm.VideoManagement.convert_flv_to_mp4(
                    source, ffmpeg_path="C:/bin/ffmpeg.exe"
                )
                self.assertEqual(cmds[0][0], "C:/bin/ffmpeg.exe")

                source.write_bytes(b"flv-data")
                output.unlink()
                with patch.object(vm, "resolve_ffmpeg",
                                  return_value="C:/discovered/ffmpeg.exe"):
                    vm.VideoManagement.convert_flv_to_mp4(source)
                self.assertEqual(cmds[1][0], "C:/discovered/ffmpeg.exe")


if __name__ == "__main__":
    unittest.main()
