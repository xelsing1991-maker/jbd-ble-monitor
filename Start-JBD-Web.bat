@echo off
setlocal
cd /d "%~dp0"
where.exe pwsh.exe >nul 2>&1
if errorlevel 1 (
    echo PowerShell 7 is required: winget install --id Microsoft.PowerShell
    pause
    exit /b 1
)
pwsh.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0Start-JBD.ps1" -Web
set "JBD_EXIT=%ERRORLEVEL%"
if not "%JBD_EXIT%"=="0" pause
exit /b %JBD_EXIT%
