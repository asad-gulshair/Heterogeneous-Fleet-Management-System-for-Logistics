# TusCore installer for Windows. Run install.bat (double-click) - it calls this script.
#  * finds Python 3.10+ (offers to install Python 3.12 with winget if it is missing)
#  * creates backend\.venv and installs the requirements
#  * adds "TusCore Fleet Console" to the desktop and the Start menu (starts the server and opens the browser)
#  * adds "Stop TusCore" and "Uninstall TusCore" to the Start menu
# Nothing is written outside this folder except the shortcuts. Uninstall removes them and the .venv folder.
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Backend = Join-Path $Root "backend"
Write-Host ""
Write-Host "  TusCore Fleet Console - installer" -ForegroundColor Cyan
Write-Host "  Folder: $Root"
Write-Host ""

function Find-Python {
    foreach ($cmd in @("py -3", "python", "python3")) {
        try {
            $v = & cmd /c "$cmd -c ""import sys; print('%d.%d' % sys.version_info[:2])""" 2>$null
            if ($LASTEXITCODE -eq 0 -and $v) {
                $parts = $v.Trim().Split(".")
                if ([int]$parts[0] -eq 3 -and [int]$parts[1] -ge 10) { return $cmd }
            }
        } catch {}
    }
    return $null
}

$py = Find-Python
if (-not $py) {
    Write-Host "Python 3.10 or newer was not found." -ForegroundColor Yellow
    $ans = Read-Host "Install Python 3.12 now with winget? (y/n)"
    if ($ans -eq "y") {
        winget install -e --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements
        $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path", "User")
        $py = Find-Python
    }
    if (-not $py) { Write-Host "Install Python 3.12 from https://www.python.org/downloads/ (tick 'Add to PATH'), then run install.bat again." -ForegroundColor Red; exit 1 }
}
Write-Host "[1/3] Python: $py"

$venv = Join-Path $Backend ".venv"
if (-not (Test-Path (Join-Path $venv "Scripts\python.exe"))) {
    Write-Host "[2/3] Creating the Python environment ..."
    & cmd /c "$py -m venv ""$venv"""
}
$vpy = Join-Path $venv "Scripts\python.exe"
Write-Host "[2/3] Installing packages (first time takes a minute) ..."
& $vpy -m pip install --disable-pip-version-check -q --upgrade pip
& $vpy -m pip install --disable-pip-version-check -q -r (Join-Path $Backend "requirements.txt")
if ($LASTEXITCODE -ne 0) { Write-Host "Package installation failed - check the internet connection and run install.bat again." -ForegroundColor Red; exit 1 }

Write-Host "[3/3] Creating shortcuts ..."
$shell = New-Object -ComObject WScript.Shell
$startMenu = Join-Path ([Environment]::GetFolderPath("Programs")) "TusCore"
New-Item -ItemType Directory -Force -Path $startMenu | Out-Null
$icon = Join-Path $Root "frontend\assets\tuscore.ico"
function New-Link($path, $target, $desc) {
    $l = $shell.CreateShortcut($path)
    $l.TargetPath = $target
    $l.WorkingDirectory = $Root
    $l.Description = $desc
    if (Test-Path $icon) { $l.IconLocation = $icon }
    $l.Save()
}
$desktop = [Environment]::GetFolderPath("Desktop")
New-Link (Join-Path $desktop "TusCore Fleet Console.lnk") (Join-Path $Root "start.bat") "Start TusCore and open the Fleet Console"
New-Link (Join-Path $startMenu "TusCore Fleet Console.lnk") (Join-Path $Root "start.bat") "Start TusCore and open the Fleet Console"
New-Link (Join-Path $startMenu "Stop TusCore.lnk") (Join-Path $Root "stop.bat") "Stop the TusCore server"
New-Link (Join-Path $startMenu "Uninstall TusCore.lnk") (Join-Path $Root "uninstall.bat") "Remove the shortcuts and the Python environment"

Write-Host ""
Write-Host "  Installed. Start TusCore from the desktop icon 'TusCore Fleet Console'." -ForegroundColor Green
Write-Host "  First login: admin / admin (you will be asked to choose a new password)."
Write-Host ""
$ans = Read-Host "Start TusCore now? (y/n)"
if ($ans -eq "y") { Start-Process -FilePath (Join-Path $Root "start.bat") -WorkingDirectory $Root }
