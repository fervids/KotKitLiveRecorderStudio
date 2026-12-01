# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec: Windows one-folder (onedir), windowed build.

Build with:  python -m PyInstaller --noconfirm --clean build.spec
SPECPATH is injected by PyInstaller and points at the directory of this spec.
"""

import os
import sys
import tempfile

from PyInstaller.utils.hooks import collect_all


spec_dir = os.path.abspath(SPECPATH)
src_dir = os.path.join(spec_dir, "src")

# server.py resolves WEB_DIR as Path(__file__).parent / "web", so the web
# assets must land at exactly gui/webapp/web under the bundle root.
datas = []
web_dir = os.path.join(src_dir, "gui", "webapp", "web")
if os.path.isdir(web_dir):
    datas.append((web_dir, os.path.join("gui", "webapp", "web")))
# The logo is the exe icon, the native window icon and the web favicon; the
# PNG is shipped so the README renders correctly from the release folder too.
assets_dir = os.path.join(spec_dir, "assets")
for asset in ("app.ico", "live-recorder-studio-logo.svg", "live-recorder-studio-logo.png"):
    asset_path = os.path.join(assets_dir, asset)
    if os.path.isfile(asset_path):
        datas.append((asset_path, "assets"))

binaries = []
hiddenimports = ["upload.telegram", "webview.platforms.winforms"]

# These packages ship native DLLs, lazily imported submodules and (for certifi)
# the CA bundle. collect_all keeps all of them in the frozen application.
for package in ("curl_cffi", "telethon", "certifi", "webview"):
    package_datas, package_binaries, package_imports = collect_all(package)
    datas.extend(package_datas)
    binaries.extend(package_binaries)
    hiddenimports.extend(package_imports)

# Bundle ffmpeg/ffprobe when a build machine provides them. Set
# TIKTOK_BUILD_FFMPEG_DIR to the directory containing the two .exe files.
# Set SKIP_FFMPEG=1 to build without bundled binaries. If ffmpeg.exe is absent
# the build still succeeds, but recording conversion requires an external
# ffmpeg (on PATH or configured in Settings).
skip_ffmpeg = os.environ.get("SKIP_FFMPEG", "").strip().lower() in {
    "1", "true", "yes", "on",
}
if skip_ffmpeg:
    ffmpeg_dir = ""
else:
    ffmpeg_dir = os.environ.get("TIKTOK_BUILD_FFMPEG_DIR", "").strip() or os.path.join(
        os.environ.get("LOCALAPPDATA", ""),
        "Microsoft",
        "WinGet",
        "Packages",
        "Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe",
        "ffmpeg-9.1-full_build",
        "bin",
    )
for executable in ("ffmpeg.exe", "ffprobe.exe"):
    executable_path = os.path.join(ffmpeg_dir, executable) if ffmpeg_dir else ""
    if executable_path and os.path.isfile(executable_path):
        # Destination "." lands in _internal for onedir builds on PyInstaller 6.
        binaries.append((executable_path, "."))

# TLR_DEBUG_CONSOLE=1 builds with a console so frozen runtime errors are
# visible. Keep it off for release builds (the app is windowed).
debug_console = os.environ.get("TLR_DEBUG_CONSOLE", "").strip().lower() in {
    "1", "true", "yes", "on",
}

# TLR_TEST_BUILD=1 marks the output as a test build. scripts/build.bat sets it
# automatically when the current git branch is "testing" (those are exactly
# the builds CI ships as download artifacts, never to Releases). The marker
# file travels with the bundle next to gui/webapp/, where
# server.py::test_build() looks for it (same filename — keep in sync).
# Running from a source checkout cannot embed it, so dev test runs set the
# variable at runtime instead.
TEST_BUILD_MARKER = "test_build"
test_build = os.environ.get("TLR_TEST_BUILD", "").strip().lower() in {
    "1", "true", "yes", "on",
}
if test_build:
    marker = os.path.join(
        tempfile.mkdtemp(prefix="tlr-test-build-"), TEST_BUILD_MARKER
    )
    with open(marker, "w", encoding="utf-8") as fh:
        fh.write("test build")
    datas.append((marker, os.path.join("gui", "webapp")))

# curl_cffi ships an abi3t extension (_wrapper.pyd) that imports python3t.dll
# from CPython's abi3t-compat directory. PyInstaller bundles python315.dll but
# not that compatibility shim, so copy it (and python3.dll when present) into
# the contents directory; otherwise curl_cffi fails to import at runtime.
for compat_name in ("python3t.dll", "python3.dll"):
    for compat_dir in (sys.base_prefix, os.path.join(sys.base_prefix, "abi3t-compat")):
        compat_dll = os.path.join(compat_dir, compat_name)
        if os.path.isfile(compat_dll):
            binaries.append((compat_dll, "."))

version_file = os.path.join(spec_dir, "version_info.txt")
version = version_file if os.path.isfile(version_file) else None

icon_file = os.path.join(spec_dir, "assets", "app.ico")
icon = icon_file if os.path.isfile(icon_file) else None


# Use scripts/app_main.py as the entry point: the root gui.py would shadow the
# src/gui package during analysis (both are named "gui").
a = Analysis(
    [os.path.join(spec_dir, "scripts", "app_main.py")],
    pathex=[src_dir],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tests", "pytest", "unittest", "tkinter", "matplotlib"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="TikTokLiveRecorder",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=debug_console,  # windowed build: no console window (unless debugging)
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version=version,
    icon=icon,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="TikTokLiveRecorder",
)
