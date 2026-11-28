@echo off
REM TusCore installer: Python environment + desktop and Start-menu shortcuts. Safe to run again (repairs / updates).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install.ps1"
pause
