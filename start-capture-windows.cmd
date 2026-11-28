@echo off
cd /d "%~dp0"
echo Open http://127.0.0.1:8765/#capture when the service is ready.
echo Keep this window open during capture. Stop capture in the web page before closing it.
py -3.12 start.py --no-build %*
if errorlevel 1 (
  echo.
  echo Startup did not complete. Python 3.12 and a prebuilt frontend/dist are required.
  echo See README.md for MuMu and WANGCHUAN_ADB setup.
  pause
)
