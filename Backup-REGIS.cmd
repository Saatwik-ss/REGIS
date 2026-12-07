@echo off
setlocal
cd /d "%~dp0"
echo Shut down REGIS before creating a backup.
echo This local archive includes private files and credentials. It is not encrypted.
wsl.exe -d REGIS-Dev -u regis --exec sh image/launch --export-backup "%LOCALAPPDATA%\REGIS\Backups"
if errorlevel 1 (
    echo Backup failed. See the diagnostic above.
    pause
    exit /b 1
)
echo Verified archive saved under "%LOCALAPPDATA%\REGIS\Backups"
pause
