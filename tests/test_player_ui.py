"""Regression checks for the recording player UI assets.

The play/pause icons used to show both at once because the generic SVG rule
out-ranked the toggle rules. The player now also ships a zoom toolbar.
"""
import unittest
from pathlib import Path

from tests._path import ROOT  # noqa: F401

WEB = Path(ROOT) / "src" / "gui" / "webapp" / "web"


def _read(name):
    return (WEB / name).read_text(encoding="utf-8")


class PlayerUiTests(unittest.TestCase):
    def test_play_pause_toggle_out_ranks_generic_svg_rule(self):
        css = _read("styles.css")
        generic = css.index(".player-buttons .mini-btn svg")
        toggles = [
            css.index(".player-buttons .play-btn .ico-pause"),
            css.index('.player-buttons .play-btn[data-playing="true"] .ico-play'),
            css.index('.player-buttons .play-btn[data-playing="true"] .ico-pause'),
        ]
        self.assertLess(generic, min(toggles))
        self.assertIn(".ico-pause { display: none; }", css)
        self.assertIn(".ico-pause { display: block; }", css)

    def test_zoom_controls_are_present_and_wired(self):
        html = _read("index.html")
        js = _read("app.js")
        for element_id in (
            "playerStage", "zoomBadge", "zoomOut", "zoomReset", "zoomIn", "zoomFill",
        ):
            self.assertIn(f'id="{element_id}"', html)
        for hook in (
            "function applyZoom(", "function setZoom(", "function zoomToFill(",
            "initPlayerZoom()", 'addEventListener("wheel"',
            'addEventListener("pointermove"', 'e.key === "+"',
        ):
            self.assertIn(hook, js)


if __name__ == "__main__":
    unittest.main()
