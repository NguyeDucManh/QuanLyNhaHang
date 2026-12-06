@echo off
setlocal
if /I "%~1"=="ngrok" (
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start-local-tunnel.ps1" -Hostname "unworldly-kabob-violin.ngrok-free.dev" -Publish
) else (
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start-local-tunnel.ps1" -CloudflareQuick %*
)
set "START_EXIT=%ERRORLEVEL%"
if not "%START_EXIT%"=="0" pause
exit /b %START_EXIT%
