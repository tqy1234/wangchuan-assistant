@echo off
cd /d "%~dp0"
py -3.12 start.py %*
if errorlevel 1 (
  echo.
  echo Startup did not complete. Install Python 3.12 and Node.js 22 or 24 LTS, then retry.
  pause
)
