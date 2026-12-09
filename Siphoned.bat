@echo off
rem Siphoned: double-click to start the dashboard and the local-only Albion Data Client
rem in the background. This window closes by itself; stop Siphoned from the dashboard.
rem Options: Siphoned.bat --help
setlocal
cd /d "%~dp0"
title Siphoned
set "PYTHONUTF8=1"
py -3 --version >nul 2>&1
if not errorlevel 1 (
    py -3 -m siphoned --background %*
    goto :done
)
python -c "import sys" >nul 2>&1
if not errorlevel 1 (
    python -m siphoned --background %*
    goto :done
)
echo Siphoned needs Python 3.10 or newer.
echo Install it from https://www.python.org/downloads/ (tick "Add python.exe to PATH"),
echo then double-click Siphoned.bat again.
pause
exit /b 1
:done
if errorlevel 1 pause
