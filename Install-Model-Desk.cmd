@echo off
setlocal
where.exe pwsh.exe >nul 2>&1
if not errorlevel 1 (
    set "DESK_PWSH=pwsh.exe"
) else if exist "%ProgramFiles%\PowerShell\7\pwsh.exe" (
    set "DESK_PWSH=%ProgramFiles%\PowerShell\7\pwsh.exe"
) else (
    echo PowerShell 7 is required to install Model Desk.
    pause
    exit /b 1
)
"%DESK_PWSH%" -NoLogo -NoProfile -STA -ExecutionPolicy Bypass -File "%~dp0scripts\install-workbench.ps1"
set "DESK_EXIT=%ERRORLEVEL%"
if not "%DESK_EXIT%"=="0" pause
exit /b %DESK_EXIT%
