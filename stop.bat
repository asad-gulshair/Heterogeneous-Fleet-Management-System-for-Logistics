@echo off
REM Stops the TusCore server started by start.bat (whatever listens on the TusCore port, 8000 by default).
if "%TUSCORE_PORT%"=="" set TUSCORE_PORT=8000
powershell -NoProfile -Command "$p = Get-NetTCPConnection -LocalPort %TUSCORE_PORT% -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique; if ($p) { $p | ForEach-Object { Stop-Process -Id $_ -Force }; 'TusCore stopped.' } else { 'TusCore is not running.' }"
