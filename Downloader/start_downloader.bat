@echo off
setlocal
cd /d "%~dp0"

echo ========================================================
echo   Universal Video Downloader - Launcher
echo ========================================================
echo.

set "PYTHON_CMD="
where py >nul 2>nul && set "PYTHON_CMD=py -3"
if not defined PYTHON_CMD (
    where python >nul 2>nul && set "PYTHON_CMD=python"
)

if not defined PYTHON_CMD (
    echo [ERROR] Python 3 was not found on this PC.
    echo Please install Python from https://www.python.org/downloads/
    echo Make sure to check "Add Python to PATH" during install.
    pause
    exit /b 1
)

echo Checking yt-dlp...
%PYTHON_CMD% -c "import yt_dlp" >nul 2>nul
if errorlevel 1 (
    echo Installing yt-dlp...
    %PYTHON_CMD% -m pip install --upgrade yt-dlp
    if errorlevel 1 (
        echo [WARNING] Could not install yt-dlp automatically.
        echo Direct links will still work, or run: pip install yt-dlp
    )
)

where ffmpeg >nul 2>nul
if errorlevel 1 (
    echo.
    echo [NOTE] ffmpeg was not found in PATH.
    echo For converting to MP3, MP2, WAV, MKV, GIF, etc., install ffmpeg:
    echo   winget install Gyan.FFmpeg
    echo Then restart this launcher.
    echo.
)

echo Starting local server on http://127.0.0.1:8765 ...
start "" "http://127.0.0.1:8765"
%PYTHON_CMD% "%~dp0downloader_server.py"
pause
