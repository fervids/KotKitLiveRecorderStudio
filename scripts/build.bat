@echo off
setlocal
cd /d "%~dp0.."

rem --- find the build Python: prefer the local venv, fall back to py -3 ---
set "PY="
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
if not defined PY (
  python -c "import sys" >nul 2>nul
  if not errorlevel 1 set "PY=python"
)
if not defined PY (
  py -3 -c "import sys" >nul 2>nul
  if not errorlevel 1 set "PY=py -3"
)
if not defined PY (
  echo.
  echo [!] Python 3.11+ was not found. Create a local .venv or install Python
  echo     from https://www.python.org/downloads/ and make sure "py -3" works.
  goto :fail
)

%PY% -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
if errorlevel 1 (
  echo.
  echo [!] Python 3.11 or newer is required for this build.
  goto :fail
)

rem --- read the version from pyproject.toml so tags/releases stay in sync ---
set "APP_VERSION="
set "VERSION_FILE=%TEMP%\tiktok-recorder-build-version.txt"
if exist "%VERSION_FILE%" del /q "%VERSION_FILE%" >nul 2>nul
%PY% -c "import tomllib,pathlib;pathlib.Path(r'%VERSION_FILE%').write_text(tomllib.load(open('pyproject.toml','rb'))['project']['version'])" >nul 2>nul
if exist "%VERSION_FILE%" set /p APP_VERSION=<"%VERSION_FILE%"
if exist "%VERSION_FILE%" del /q "%VERSION_FILE%" >nul 2>nul
if not defined APP_VERSION set "APP_VERSION=7.7.2"

rem --- PyInstaller is an optional dependency, not a runtime requirement ---
%PY% -c "import PyInstaller" >nul 2>nul
if errorlevel 1 (
  echo.
  echo [!] PyInstaller is not installed for %PY%.
  echo     Install it with:  %PY% -m pip install pyinstaller
  echo     or with all build extras:  %PY% -m pip install -e ".[build]"
  goto :fail
)

rem --- preflight: run the unit tests unless SKIP_TESTS=1 ---
if /I "%SKIP_TESTS%"=="1" (
  echo [i] SKIP_TESTS=1 - skipping the unit-test preflight.
) else (
  echo [1/3] Running unit tests...
  %PY% -m unittest discover -s tests -t .
  if errorlevel 1 (
    echo [!] Unit tests failed; build aborted.
    goto :fail
  )
)

echo [2/3] Building the windowed one-folder app with PyInstaller...
%PY% -m PyInstaller --noconfirm --clean build.spec
if errorlevel 1 (
  echo [!] PyInstaller failed; see the output above for details.
  goto :fail
)
if not exist "dist\TikTokLiveRecorder\TikTokLiveRecorder.exe" (
  echo [!] PyInstaller did not produce dist\TikTokLiveRecorder\TikTokLiveRecorder.exe.
  goto :fail
)

rem --- stage the release folder ---
echo [3/3] Staging the release folder...
set "STAGE=dist\TikTokLiveRecorder-v%APP_VERSION%-win64"
if exist "%STAGE%" rmdir /s /q "%STAGE%"
if errorlevel 1 goto :fail
mkdir "%STAGE%"
if errorlevel 1 goto :fail
xcopy /e /i /y /q "dist\TikTokLiveRecorder\*" "%STAGE%\"
if errorlevel 1 goto :fail
copy /y README.md "%STAGE%\README.md" >nul
if errorlevel 1 goto :fail
copy /y LICENSE "%STAGE%\LICENSE" >nul
if errorlevel 1 goto :fail
copy /y "assets\live-recorder-studio-logo.png" "%STAGE%\live-recorder-studio-logo.png" >nul
if errorlevel 1 goto :fail
copy /y "assets\live-recorder-studio-logo.svg" "%STAGE%\live-recorder-studio-logo.svg" >nul
if errorlevel 1 goto :fail

rem FFmpeg is optional in the bundle; copy its license when the binaries and
rem their license file are available next to the configured bin directory.
if /I "%SKIP_FFMPEG%"=="1" goto :stage_done
set "FFMPEG_DIR=C:\Users\sales\AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe\ffmpeg-9.1-full_build\bin"
if not defined TIKTOK_BUILD_FFMPEG_DIR goto :ffmpeg_dir_ready
set "FFMPEG_DIR=%TIKTOK_BUILD_FFMPEG_DIR%"
:ffmpeg_dir_ready
for %%D in ("%FFMPEG_DIR%\..") do set "FFMPEG_PARENT=%%~fD"
if not defined FFMPEG_PARENT goto :stage_done
if not exist "%FFMPEG_PARENT%\LICENSE" goto :stage_done
copy /y "%FFMPEG_PARENT%\LICENSE" "%STAGE%\FFMPEG-LICENSE.txt" >nul

:stage_done
if exist "%STAGE%.zip" del /q "%STAGE%.zip"
if errorlevel 1 goto :fail
powershell -NoProfile -ExecutionPolicy Bypass -Command "Compress-Archive -Path '%STAGE%\*' -DestinationPath '%STAGE%.zip' -Force"
if errorlevel 1 (
  echo [!] Failed to create %STAGE%.zip.
  goto :fail
)

echo.
echo [OK] Build complete.
echo      Folder: %STAGE%\
echo      Archive: %STAGE%.zip
echo If ffmpeg.exe was not bundled, recording conversion needs an external
echo ffmpeg on PATH or configured in Settings; preview still works.
exit /b 0

:fail
set "RC=%errorlevel%"
if "%RC%"=="0" set "RC=1"
echo.
echo [FAILED] Build failed with error code %RC%.
call :pause_if_interactive
exit /b %RC%

:pause_if_interactive
rem Do not hang scripted/CI runs (cmd /c ...); pause only in a plain shell.
echo %CMDCMDLINE% | find /i "/c" >nul
if errorlevel 1 pause
exit /b 0
