@echo off
setlocal
cd /d "%~dp0"
set "PYTHON_EXE="
set "PYTHON_ARGS="
where py >nul 2>nul && (
  py -3.12 -V >nul 2>nul && set "PYTHON_EXE=py" && set "PYTHON_ARGS=-3.12"
  if not defined PYTHON_EXE py -3.13 -V >nul 2>nul && set "PYTHON_EXE=py" && set "PYTHON_ARGS=-3.13"
  if not defined PYTHON_EXE py -3.11 -V >nul 2>nul && set "PYTHON_EXE=py" && set "PYTHON_ARGS=-3.11"
)
if not defined PYTHON_EXE (
  for /f "delims=" %%I in ('where python 2^>nul') do (
    if not defined PYTHON_EXE (
      "%%I" -I -c "import sys; raise SystemExit(0 if (3,11)<=sys.version_info[:2]<(3,14) else 1)" >nul 2>nul && set "PYTHON_EXE=%%I"
    )
  )
)
if not defined PYTHON_EXE if exist ".venv\Scripts\python.exe" set "PYTHON_EXE=.venv\Scripts\python.exe"
if defined PYTHON_EXE (
  "%PYTHON_EXE%" %PYTHON_ARGS% start_collector.py %*
) else (
  cmd /c exit /b 1
)
if errorlevel 1 (
  echo.
  echo Collector did not start. See README.md. Python 3.11-3.13 is required for source mode.
  echo A Windows release EXE does not require a separate Python installation.
  pause
)
