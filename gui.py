"""Launcher for the modern web UI.

Runs the local Python API server and opens it in a native Edge/Chrome
app window (WebView2). No GUI dependencies beyond the standard library.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

from gui.webapp.launcher import launch  # noqa: E402

__all__ = ["launch"]

if __name__ == "__main__":
    launch()
