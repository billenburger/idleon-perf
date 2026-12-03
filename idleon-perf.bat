@echo off
rem Start Legends of Idleon with idleon-perf's patches. Extra arguments are passed through,
rem e.g.  idleon-perf.bat --check
title idleon-perf
cd /d "%~dp0"

set "PY="
py -3 --version >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if not defined PY (
  python --version >nul 2>nul
  if not errorlevel 1 set "PY=python"
)
if not defined PY (
  echo Python isn't installed, or Windows can't find it.
  echo.
  echo Install Python 3.10 or newer from https://www.python.org/downloads/
  echo and tick "Add python.exe to PATH" on the installer's first screen.
  echo Then run idleon-perf.bat again.
  echo.
  pause
  exit /b 1
)

%PY% -m idleon_perf %*
echo.
pause
