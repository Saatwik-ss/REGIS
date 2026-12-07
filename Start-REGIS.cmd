@echo off
setlocal
cd /d "%~dp0"
title REGIS desktop
echo Starting REGIS. Enter your password inside the REGIS window.
echo To release the keyboard and pointer, press Ctrl+Alt+G.
python -m updates.windows %*
if errorlevel 1 (
    echo REGIS could not start. See the diagnostic above.
    pause
    exit /b 1
)
