@echo off
setlocal
cd /d "%~dp0"
where.exe pwsh.exe >nul 2>&1
if errorlevel 1 (
    echo PowerShell 7 is required: winget install --id Microsoft.PowerShell
    pause
    exit /b 1
)
if not exist "%~dp0Start-JBD.ps1" (
    echo Start-JBD.ps1 is missing. Extract the complete project.
    pause
    exit /b 1
)
pwsh.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0Start-JBD.ps1" -Archive
set "JBD_EXIT=%ERRORLEVEL%"
if not "%JBD_EXIT%"=="0" pause
exit /b %JBD_EXIT%
