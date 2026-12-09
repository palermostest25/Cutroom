@echo off
cd /d "%~dp0"

where ffmpeg >nul 2>nul
if errorlevel 1 (
  echo FFmpeg is required. Install it with: winget install Gyan.FFmpeg
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo Setting up Cutroom virtual environment...
  py -3 -m venv .venv
  .venv\Scripts\python.exe -m pip install -q --upgrade pip
  .venv\Scripts\python.exe -m pip install -q -r requirements.txt
)

echo Launching Cutroom...
.venv\Scripts\python.exe desktop.py
