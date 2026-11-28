@echo off
REM Removes the TusCore shortcuts and the Python environment. Your data (data\ folder: database, layouts,
REM floor plans) and this folder stay; delete the folder yourself to remove everything.
call "%~dp0stop.bat"
del "%USERPROFILE%\Desktop\TusCore Fleet Console.lnk" >nul 2>&1
powershell -NoProfile -Command "Remove-Item -Recurse -Force ([Environment]::GetFolderPath('Programs') + '\TusCore') -ErrorAction SilentlyContinue; Remove-Item -Recurse -Force ([Environment]::GetFolderPath('Desktop') + '\TusCore Fleet Console.lnk') -ErrorAction SilentlyContinue"
rmdir /s /q "%~dp0backend\.venv" >nul 2>&1
echo TusCore uninstalled. Your data folder was kept: %~dp0data
pause
