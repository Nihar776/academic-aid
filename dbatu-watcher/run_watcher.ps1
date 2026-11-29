# DBATU Watcher PowerShell Runner
# Can be scheduled in Windows Task Scheduler or run manually

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ScriptDir

# Optional: activate venv if present
if (Test-Path "$ScriptDir\venv\Scripts\Activate.ps1") {
    & "$ScriptDir\venv\Scripts\Activate.ps1"
}

python "$ScriptDir\watcher.py" $args
