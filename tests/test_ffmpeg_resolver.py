"""Regression tests for the shared ffmpeg binary resolver.

The WinError 2 conversion failures came from call sites running a configured
string blindly.  These tests pin the resolver's contract: explicit paths stay
verbatim, PATH names work as before, and a missing default ffmpeg falls back to
a discovered binary instead of failing immediately.
"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests._path import *  # noqa: F401,F403

from utils import ffmpeg as ff


class ResolveFfmpegTests(unittest.TestCase):
    def test_explicit_windows_path_is_preserved_verbatim(self):
        self.assertEqual(
            ff.resolve_ffmpeg(r"C:\tools\ffmpeg.exe"), r"C:\tools\ffmpeg.exe"
        )
        self.assertEqual(
            ff.resolve_ffmpeg("C:/bin/ffmpeg.exe"), "C:/bin/ffmpeg.exe"
        )

    def test_relative_path_is_preserved_verbatim(self):
        self.assertEqual(ff.resolve_ffmpeg(r"bin\ffmpeg.exe"), r"bin\ffmpeg.exe")
        self.assertEqual(ff.resolve_ffmpeg("bin/ffmpeg.exe"), "bin/ffmpeg.exe")

    def test_bare_name_uses_path(self):
        with patch.object(ff.shutil, "which", return_value=r"C:\bin\ffmpeg.exe"):
            self.assertEqual(ff.resolve_ffmpeg("ffmpeg"), r"C:\bin\ffmpeg.exe")
            self.assertEqual(ff.resolve_ffmpeg("ffmpeg-test"), r"C:\bin\ffmpeg.exe")

    def test_custom_bare_name_not_on_path_is_unchanged(self):
        with patch.object(ff.shutil, "which", return_value=None), \
             patch.object(ff, "_candidates", side_effect=lambda: iter(())):
            self.assertEqual(ff.resolve_ffmpeg("ffmpeg-test"), "ffmpeg-test")

    def test_missing_default_discovers_bundled_binary(self):
        bundled = Path(tempfile.gettempdir()) / "bundled-ffmpeg.exe"
        with patch.object(ff.shutil, "which", return_value=None), \
             patch.object(ff, "_candidates", return_value=iter((str(bundled),))):
            self.assertEqual(ff.resolve_ffmpeg(), str(bundled))

    def test_winget_nested_package_layout_is_discovered(self):
        # Real-world layout: LOCALAPPDATA/Microsoft/WinGet/Packages/
        #   Gyan.FFmpeg_<source>/<version>/bin/ffmpeg.exe  (package id does not
        #   start with "ffmpeg", so a "ffmpeg*/**" glob alone misses it).
        with tempfile.TemporaryDirectory() as folder:
            packages = Path(folder) / "Microsoft" / "WinGet" / "Packages"
            binary = packages / "Gyan.FFmpeg_Source" / "9.1-full" / "bin" / "ffmpeg.exe"
            binary.parent.mkdir(parents=True)
            binary.write_bytes(b"")
            with patch.object(ff.shutil, "which", return_value=None), \
                 patch.object(ff, "_env_path", side_effect=lambda var, *parts: Path(folder) if var == "LOCALAPPDATA" else None), \
                 patch.object(ff, "_roots", return_value=[]):
                self.assertEqual(ff.resolve_ffmpeg("ffmpeg"), str(binary))
                self.assertTrue(ff.is_ffmpeg_available("ffmpeg"))

    def test_bare_ffmpeg_exe_gets_discovery_fallback(self):
        bundled = Path(tempfile.gettempdir()) / "bundled-ffmpeg.exe"
        with patch.object(ff.shutil, "which", return_value=None), \
             patch.object(ff, "_candidates", side_effect=lambda: iter((str(bundled),))):
            self.assertEqual(ff.resolve_ffmpeg("ffmpeg.exe"), str(bundled))
            self.assertEqual(ff.resolve_ffmpeg("FFMPEG.EXE"), str(bundled))

    def test_bare_ffmpeg_exe_without_candidate_keeps_configured_spelling(self):
        with patch.object(ff.shutil, "which", return_value=None), \
             patch.object(ff, "_candidates", side_effect=lambda: iter(())):
            self.assertEqual(ff.resolve_ffmpeg("ffmpeg.exe"), "ffmpeg.exe")
            self.assertEqual(ff.resolve_ffmpeg("FFMPEG.EXE"), "FFMPEG.EXE")

    def test_nothing_found_falls_back_to_bare_name(self):
        with patch.object(ff.shutil, "which", return_value=None), \
             patch.object(ff, "_candidates", side_effect=lambda: iter(())):
            self.assertEqual(ff.resolve_ffmpeg("ffmpeg"), "ffmpeg")

    def test_empty_config_is_same_as_default(self):
        with patch.object(ff.shutil, "which", return_value=None), \
             patch.object(ff, "_candidates", side_effect=lambda: iter(())):
            self.assertEqual(ff.resolve_ffmpeg(""), "ffmpeg")
            self.assertEqual(ff.resolve_ffmpeg(None), "ffmpeg")


class ResolveFfprobeTests(unittest.TestCase):
    def test_explicit_ffmpeg_yields_sibling_probe_even_when_absent(self):
        self.assertEqual(
            ff.resolve_ffprobe("C:/bin/ffmpeg.exe"), "C:/bin/ffprobe.exe"
        )
        self.assertEqual(
            ff.resolve_ffprobe(r"C:\bin\ffmpeg.exe"), r"C:\bin\ffprobe.exe"
        )

    def test_explicit_probe_path_is_returned_as_is(self):
        self.assertEqual(
            ff.resolve_ffprobe("C:/bin/ffprobe.exe"), "C:/bin/ffprobe.exe"
        )

    def test_default_uses_probe_from_path(self):
        with patch.object(ff.shutil, "which", side_effect=lambda name: "/usr/bin/ffprobe" if name == "ffprobe" else None), \
             patch.object(ff, "_candidates", side_effect=lambda: iter(())):
            self.assertEqual(ff.resolve_ffprobe("ffmpeg"), "/usr/bin/ffprobe")

    def test_discovered_binary_with_sibling_probe_uses_sibling(self):
        with tempfile.TemporaryDirectory() as folder:
            ffmpeg = Path(folder) / "ffmpeg.exe"
            probe = Path(folder) / "ffprobe.exe"
            probe.write_bytes(b"")
            with patch.object(ff.shutil, "which", return_value=None), \
                 patch.object(ff, "_candidates", return_value=iter((str(ffmpeg),))):
                self.assertEqual(ff.resolve_ffprobe("ffmpeg"), str(probe))


class AvailabilityTests(unittest.TestCase):
    def test_explicit_existing_file_is_available(self):
        with tempfile.TemporaryDirectory() as folder:
            binary = Path(folder) / "ffmpeg.exe"
            binary.write_bytes(b"")
            self.assertTrue(ff.is_ffmpeg_available(str(binary)))

    def test_explicit_missing_file_is_unavailable(self):
        self.assertFalse(ff.is_ffmpeg_available("C:/does-not-exist/ffmpeg.exe"))

    def test_bare_name_uses_which(self):
        with patch.object(ff.shutil, "which", return_value="/usr/bin/ffmpeg"):
            self.assertTrue(ff.is_ffmpeg_available("ffmpeg"))
        with patch.object(ff.shutil, "which", return_value=None), \
             patch.object(ff, "_candidates", side_effect=lambda: iter(())):
            self.assertFalse(ff.is_ffmpeg_available("ffmpeg"))

    def test_bare_ffmpeg_exe_marks_available_via_discovery(self):
        with tempfile.TemporaryDirectory() as folder:
            binary = Path(folder) / "ffmpeg.exe"
            binary.write_bytes(b"")
            with patch.object(ff.shutil, "which", return_value=None), \
                 patch.object(ff, "_candidates", return_value=iter((str(binary),))):
                self.assertTrue(ff.is_ffmpeg_available("ffmpeg.exe"))

    def test_discovered_binary_marks_available_even_without_path(self):
        with tempfile.TemporaryDirectory() as folder:
            binary = Path(folder) / "ffmpeg.exe"
            binary.write_bytes(b"")
            with patch.object(ff.shutil, "which", return_value=None), \
                 patch.object(ff, "_candidates", return_value=iter((str(binary),))):
                self.assertTrue(ff.is_ffmpeg_available("ffmpeg"))


class MessageTests(unittest.TestCase):
    def test_missing_message_is_actionable(self):
        message = ff.MISSING_FFMPEG_MESSAGE.lower()
        self.assertIn("path", message)
        self.assertIn("settings", message)
        self.assertIn("ffmpeg.org", message)
        self.assertIn(".flv", message)


if __name__ == "__main__":
    unittest.main()
