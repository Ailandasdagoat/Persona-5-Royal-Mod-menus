@echo off
setlocal
cd /d "%~dp0"

rem Self-elevate the launcher via UAC if this window is not running as Administrator.
fltmc >nul 2>&1
if not "%errorlevel%"=="0" (
    powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

python p5r_mod_menu.py
if %ERRORLEVEL% neq 0 (
    echo.
    echo Failed to start P5R Mod Menu. Ensure Python 3.10+ is on PATH.
    pause
)
