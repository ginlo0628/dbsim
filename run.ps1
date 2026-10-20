# Start the DbSim web server on port 8030 (MariaDB must be up: .\run_db.ps1 start).
#   .\run.ps1            foreground
#   .\run.ps1 -bg        background, logs in logs\
param([switch]$bg)
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$py = "$root\.venv\Scripts\python.exe"
New-Item -ItemType Directory -Force "$root\logs" | Out-Null
if ($bg) {
  Start-Process -FilePath $py -ArgumentList "-m uvicorn app:app --host 127.0.0.1 --port 8030" -WorkingDirectory $root -WindowStyle Hidden `
    -RedirectStandardOutput "$root\logs\uvicorn.out.log" -RedirectStandardError "$root\logs\uvicorn.err.log"
  Write-Output "started on http://127.0.0.1:8030/app"
} else {
  & $py -m uvicorn app:app --host 127.0.0.1 --port 8030
}
