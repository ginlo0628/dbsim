# Start the DB-backed DeltaSim on port 8030 (MariaDB must be up: .\run_db.ps1 start).
#   .\run.ps1            foreground
#   .\run.ps1 -bg        background, logs in logs\
# The planning date follows the data set (DELTASIM_TODAY); the last generation
# is restored from MariaDB at startup (DELTASIM_AUTOLOAD=1).
param([switch]$bg, [string]$today = "")
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$py = "$root\.venv\Scripts\python.exe"
New-Item -ItemType Directory -Force "$root\logs" | Out-Null
if ($today) { $env:DELTASIM_TODAY = $today }
if (-not $env:DELTASIM_AUTOLOAD) { $env:DELTASIM_AUTOLOAD = "1" }
if ($bg) {
  $ts = Get-Date -Format "yyyyMMdd-HHmmss"
  Start-Process -FilePath $py -ArgumentList "-m uvicorn app:app --host 127.0.0.1 --port 8030" -WorkingDirectory $root -WindowStyle Hidden `
    -RedirectStandardOutput "$root\logs\uvicorn8030.$ts.out.log" -RedirectStandardError "$root\logs\uvicorn8030.$ts.err.log"
  Write-Output "started on http://127.0.0.1:8030/app (logs\uvicorn8030.$ts.*.log)"
} else {
  & $py -m uvicorn app:app --host 127.0.0.1 --port 8030
}
