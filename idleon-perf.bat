@echo off
rem Start Legends of Idleon with idleon-perf's patches. Extra arguments are passed through,
rem e.g.  idleon-perf.bat --webgl
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (py -3 -m idleon_perf %*) else (python -m idleon_perf %*)
pause
