@echo off
setlocal
cd /d "%~dp0" || exit /b 1

if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" auto_clicker.py
) else (
    where py.exe >nul 2>&1
    if errorlevel 1 (
        python auto_clicker.py
    ) else (
        py -3 auto_clicker.py
    )
)
if errorlevel 1 (
    echo AutoClicker failed to start. See README.md for setup instructions.
    pause
    exit /b 1
)
