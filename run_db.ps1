# Start / stop / status of the portable MariaDB that DbSim uses (no service, no admin).
#   .\run_db.ps1 start | stop | status
# Server files: C:\Users\ginlo\mariadb\mariadb-11.8.9-winx64 ; data: C:\Users\ginlo\mariadb\data ; port 3307
param([string]$cmd = "status")
$base = "C:\Users\ginlo\mariadb"
$exe = "$base\mariadb-11.8.9-winx64\bin\mariadbd.exe"
$proc = Get-CimInstance Win32_Process -Filter "Name = 'mariadbd.exe'" | Where-Object { $_.CommandLine -like "*$base*" }
switch ($cmd) {
  "start" {
    if ($proc) { Write-Output "already running (pid $($proc.ProcessId))"; break }
    Start-Process -FilePath $exe -ArgumentList "--defaults-file=$base\my.ini" -WindowStyle Hidden `
      -RedirectStandardOutput "$base\logs\stdout.log" -RedirectStandardError "$base\logs\stderr.log"
    for ($i = 0; $i -lt 30; $i++) { Start-Sleep 1; if (Get-NetTCPConnection -State Listen -LocalPort 3307 -ErrorAction SilentlyContinue) { Write-Output "listening on 3307"; break } }
  }
  "stop" {
    if (-not $proc) { Write-Output "not running"; break }
    # a clean shutdown through the admin client; falls back to Stop-Process
    $pw = (Get-Content "$base\.rootpw" -Raw).Trim()
    & "$base\mariadb-11.8.9-winx64\bin\mariadb-admin.exe" -uroot "-p$pw" -h127.0.0.1 -P3307 shutdown
    Start-Sleep 2
    if (Get-Process -Id $proc.ProcessId -ErrorAction SilentlyContinue) { Stop-Process -Id $proc.ProcessId -Force }
    Write-Output "stopped"
  }
  default {
    if ($proc) { Write-Output "running pid $($proc.ProcessId)"; Get-Content "$base\logs\error.log" -Tail 3 } else { Write-Output "not running" }
  }
}
