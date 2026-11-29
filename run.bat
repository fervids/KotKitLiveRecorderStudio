@echo off
setlocal
cd /d "%~dp0"

rem --- find a real Python 3.11+ (ignore the Microsoft Store stub) ---
set "PY="
python -c "import sys" >nul 2>nul
if not errorlevel 1 set "PY=python"
if not defined PY (
  py -3 -c "import sys" >nul 2>nul
  if not errorlevel 1 set "PY=py -3"
)
if not defined PY (
  echo.
  echo Python 3.11 or newer is required.
  echo Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
  echo.
  pause
  exit /b 1
)

%PY% -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
if errorlevel 1 (
  echo.
  echo Python 3.11 or newer is required.
  echo.
  pause
  exit /b 1
)

rem --- create or validate the local environment (all hard deps must import) ---
set "NEEDS_SETUP="
if not exist ".venv\Scripts\python.exe" (
  set "NEEDS_SETUP=1"
) else (
  ".venv\Scripts\python.exe" -c "import sys, requests, curl_cffi, telethon, distro, ffmpeg; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
  if errorlevel 1 (
    echo Existing local environment is incomplete; recreating it...
    rmdir /s /q .venv
    set "NEEDS_SETUP=1"
  )
)
if defined NEEDS_SETUP (
  echo Setting up the local environment...
  %PY% -m venv .venv
  if errorlevel 1 goto :failed
  ".venv\Scripts\python.exe" -m pip install --upgrade pip --quiet
  if errorlevel 1 goto :failed
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt --quiet
  if errorlevel 1 goto :failed
)

if /I "%~1"=="--setup" exit /b 0

rem --- ffmpeg: honour PATH, the configured ffmpeg_path, and auto-discovery ---
set "FFMPEG_CFG="
for /f "usebackq delims=" %%F in (`".venv\Scripts\python.exe" -c "import os,sqlite3; roots=[p for p in [os.getcwd(), os.environ.get('TIKTOK_RECORDER_DATA_DIR',''), os.path.join(os.environ.get('LOCALAPPDATA',''),'TikTokLiveRecorder')] if p]; dbs=[os.path.join(r,'gui_state.sqlite3') for r in roots if os.path.isfile(os.path.join(r,'gui_state.sqlite3'))]; vals=[str(row[0]) for p in dbs[:1] for row in [sqlite3.connect(p).execute('select value from settings where key=?',('ffmpeg_path',)).fetchone()] if row and row[0]]; print(vals[0] if vals else '')" 2^>nul`) do set "FFMPEG_CFG=%%F"
set "FFMPEG_OK="
where ffmpeg >nul 2>nul
if not errorlevel 1 set "FFMPEG_OK=1"
rem A configured value is either a bare command name or a path (spaces allowed):
rem WHERE resolves bare names on PATH, IF EXIST checks paths verbatim.
set "FFMPEG_IS_PATH="
set "FFMPEG_STRIPPED=%FFMPEG_CFG:\=%"
if not "%FFMPEG_STRIPPED%"=="%FFMPEG_CFG%" set "FFMPEG_IS_PATH=1"
set "FFMPEG_STRIPPED=%FFMPEG_CFG:/=%"
if not "%FFMPEG_STRIPPED%"=="%FFMPEG_CFG%" set "FFMPEG_IS_PATH=1"
if defined FFMPEG_CFG (
  if defined FFMPEG_IS_PATH (
    if exist "%FFMPEG_CFG%" set "FFMPEG_OK=1"
  ) else (
    where "%FFMPEG_CFG%" >nul 2>nul
    if not errorlevel 1 set "FFMPEG_OK=1"
  )
)
if not defined FFMPEG_OK (
  rem The shared helper also finds bundled/standard installs with no PATH entry.
  ".venv\Scripts\python.exe" -c "import sys; sys.path.insert(0, r'src'); from utils.ffmpeg import is_ffmpeg_available; raise SystemExit(0 if is_ffmpeg_available(sys.argv[1]) else 1)" "%FFMPEG_CFG%" >nul 2>nul
  if not errorlevel 1 set "FFMPEG_OK=1"
)
if not defined FFMPEG_OK (
  echo.
  echo [!] ffmpeg was not found on PATH, at ffmpeg_path, or in a bundled location.
  echo     Preview works, but recordings will stay as raw .flv until ffmpeg is available.
  echo     Install FFmpeg from https://ffmpeg.org/download.html and add its bin folder to PATH,
  echo     or set ffmpeg_path in Settings to the full path of ffmpeg.exe, then restart.
  echo.
)

".venv\Scripts\python.exe" gui.py
set "APP_RC=%errorlevel%"
if not "%APP_RC%"=="0" (
  echo.
  echo [!] Application exited with code %APP_RC%.
  pause
)
exit /b %APP_RC%

:failed
echo.
echo Setup failed. Check your internet connection and try again.
echo.
pause
exit /b 1
