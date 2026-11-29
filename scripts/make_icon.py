"""Regenerate the app icon and PNG logo from assets/live-recorder-studio-logo.svg.

SVG rasterization uses a locally installed Chromium/Edge browser (headless
screenshot); Pillow converts the result into a multi-size Windows .ico.
Run:  python scripts/make_icon.py
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SVG = ROOT / "assets" / "live-recorder-studio-logo.svg"
PNG = ROOT / "assets" / "live-recorder-studio-logo.png"
ICO = ROOT / "assets" / "app.ico"
SIZES = (256, 128, 64, 48, 32, 16)


def _browser() -> str:
    candidates = [
        shutil.which("msedge"),
        shutil.which("chrome"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    raise SystemExit("Edge or Chrome is required to rasterize the SVG logo")


def main() -> None:
    browser = _browser()
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        page = folder / "logo.html"
        page.write_text(
            "<!doctype html><meta charset='utf-8'>"
            "<style>html,body{margin:0;padding:0;background:transparent}"
            "img{display:block;width:512px;height:512px}</style>"
            f"<img src='{SVG.as_uri()}' alt='logo'>",
            encoding="utf-8",
        )
        shot = folder / "logo.png"
        subprocess.run(
            [
                browser,
                "--headless=new",
                "--disable-gpu",
                "--hide-scrollbars",
                "--default-background-color=00000000",
                "--window-size=512,512",
                f"--screenshot={shot}",
                page.as_uri(),
            ],
            check=True,
            timeout=60,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        image = Image.open(shot).convert("RGBA")
        if image.size != (512, 512):
            image = image.resize((512, 512), Image.LANCZOS)

    PNG.parent.mkdir(parents=True, exist_ok=True)
    image.save(PNG)
    frames = [image.resize((size, size), Image.LANCZOS) for size in SIZES]
    frames[0].save(
        ICO,
        format="ICO",
        sizes=[(size, size) for size in SIZES],
        append_images=frames[1:],
    )
    print(f"Wrote {PNG} and {ICO}")


if __name__ == "__main__":
    main()
