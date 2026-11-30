"""Regression tests: child processes must not flash a console window."""
import ast
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from tests._path import *  # noqa: F401,F403
from utils import no_window

WEBAPP_MODULES = (
    "src/gui/recorder_service.py",
    "src/gui/webapp/state.py",
    "src/gui/webapp/video_editor.py",
    "src/utils/encoder.py",
    "src/utils/video_management.py",
)


def _has_helper(call: ast.Call) -> bool:
    for keyword in call.keywords:
        if keyword.arg is not None:
            continue
        value = keyword.value
        if isinstance(value, ast.Call):
            value = value.func
        if isinstance(value, ast.Name) and value.id == "_no_window_kwargs":
            return True
    return False


class NoWindowHelperTests(unittest.TestCase):
    def test_posix_needs_no_flags(self):
        with patch.object(no_window.os, "name", "posix"):
            self.assertEqual(no_window.kwargs(), {})

    def test_windows_hides_console(self):
        with patch.object(no_window.os, "name", "nt"):
            opts = no_window.kwargs()
        self.assertIn("creationflags", opts)
        self.assertTrue(opts["creationflags"] & subprocess.CREATE_NO_WINDOW)
        info = opts["startupinfo"]
        self.assertTrue(info.dwFlags & subprocess.STARTF_USESHOWWINDOW)
        self.assertEqual(info.wShowWindow, subprocess.SW_HIDE)


class SubprocessCallSiteTests(unittest.TestCase):
    """Every ffmpeg/ffprobe launch in the GUI must merge the helper kwargs."""

    def test_all_child_processes_hide_their_console(self):
        root = Path(__file__).resolve().parent.parent
        missing = []
        total = 0
        for rel in WEBAPP_MODULES:
            tree = ast.parse((root / rel).read_text(encoding="utf-8"), filename=rel)
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                if (
                    not isinstance(func, ast.Attribute)
                    or func.attr not in ("run", "Popen")
                    or not isinstance(func.value, ast.Name)
                    or func.value.id != "subprocess"
                ):
                    continue
                total += 1
                if not _has_helper(node):
                    missing.append(f"{rel}:{node.lineno}")
        self.assertGreater(total, 0)
        self.assertEqual(missing, [], f"console may flash at: {', '.join(missing)}")


if __name__ == "__main__":
    unittest.main()
