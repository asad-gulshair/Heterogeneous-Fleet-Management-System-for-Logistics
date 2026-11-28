@echo off
REM Starts the TusCore server (production mode, no auto-reload) and opens the Fleet Console in the browser.
REM Close this window or run stop.bat to stop TusCore.
title TusCore Fleet Console - server (close this window to stop)
cd /d "%~dp0backend"
if not exist .venv\Scripts\python.exe (
  echo TusCore is not installed yet - running the installer first.
  call "%~dp0install.bat"
  exit /b
)
if "%TUSCORE_PORT%"=="" set TUSCORE_PORT=8000
start "" /b cmd /c "timeout /t 4 /nobreak >nul & start http://localhost:%TUSCORE_PORT%"
echo.
echo  TusCore Fleet Console: http://localhost:%TUSCORE_PORT%    API docs: http://localhost:%TUSCORE_PORT%/docs
echo  First login: admin / admin. Close this window to stop TusCore.
echo.
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port %TUSCORE_PORT%
