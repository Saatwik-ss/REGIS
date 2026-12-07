@echo off
setlocal
cd /d "%~dp0"
echo Stopping REGIS and shutting down WSL...
python -m updates.windows --stop %*
if errorlevel 1 (
    echo REGIS stop encountered an error.
    pause
    exit /b 1
)
