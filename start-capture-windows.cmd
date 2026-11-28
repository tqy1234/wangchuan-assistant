@echo off
setlocal
cd /d "%~dp0"
echo Open http://127.0.0.1:8765/#capture when the service is ready.
echo Keep this window open during capture. Stop capture in the web page before closing it.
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
  "%PYTHON_EXE%" %PYTHON_ARGS% start.py --no-build %*
) else (
  cmd /c exit /b 1
)
if errorlevel 1 (
  echo.
  echo Startup did not complete. Python 3.11-3.13 and a prebuilt frontend/dist are required.
  echo See README.md for MuMu and WANGCHUAN_ADB setup.
  pause
)
