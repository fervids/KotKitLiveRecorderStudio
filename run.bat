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

rem --- first run: create a local environment and install dependencies ---
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -c "import sys" >nul 2>nul
  if errorlevel 1 rmdir /s /q .venv
)
if not exist ".venv\Scripts\python.exe" (
  echo First run: setting up the local environment...
  %PY% -m venv .venv
  if errorlevel 1 goto :failed
  ".venv\Scripts\python.exe" -m pip install --upgrade pip --quiet
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt --quiet
  if errorlevel 1 goto :failed
)

if /I "%~1"=="--setup" exit /b 0

where ffmpeg >nul 2>nul
if errorlevel 1 (
  echo.
  echo [!] ffmpeg was not found on PATH.
  echo     Preview works, but recordings will not be converted to MP4.
  echo     Install it from https://ffmpeg.org/download.html
  echo.
)

".venv\Scripts\python.exe" gui.py
if errorlevel 1 pause
exit /b 0

:failed
echo.
echo Setup failed. Check your internet connection and try again.
echo.
pause
exit /b 1
