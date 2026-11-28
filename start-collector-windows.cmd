@echo off
cd /d "%~dp0"
py -3.12 start_collector.py %*
if errorlevel 1 (
  echo.
  echo Collector did not start. See README.md. Python 3.12 is required for source mode.
  echo A Windows release EXE does not require a separate Python installation.
  pause
)
