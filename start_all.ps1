# Bring DbSim up end to end (idempotent): MariaDB -> web server :8030 -> cloudflared tunnel -> Adminer.
#   powershell -ExecutionPolicy Bypass -File C:\Users\ginlo\dbsim\start_all.ps1
$root = "C:\Users\ginlo\dbsim"
$cf = "C:\Users\ginlo\AppData\Local\Microsoft\WinGet\Packages\Cloudflare.cloudflared_Microsoft.Winget.Source_8wekyb3d8bbwe\cloudflared.exe"
New-Item -ItemType Directory -Force "$root\logs" | Out-Null

# 1. MariaDB (portable, port 3307)
& "$root\run_db.ps1" start

# 2. web server (port 8030), only when nothing listens there
if (-not (Get-NetTCPConnection -State Listen -LocalPort 8030 -ErrorAction SilentlyContinue)) {
  $env:DELTASIM_TODAY = "2026-07-23"
  & "$root\run.ps1" -bg
} else { Write-Output "8030 already listening" }

# 3. cloudflared named tunnel dbsim -> dbsim.haruannu-lab.com
$running = Get-CimInstance Win32_Process -Filter "Name = 'cloudflared.exe'" | Where-Object { $_.CommandLine -like "*dbsim.yml*" }
if (-not $running) {
  $yml = Get-Content "C:\Users\ginlo\.cloudflared\dbsim.yml"
  $id = ($yml | Select-String -Pattern "^tunnel:\s*(\S+)").Matches[0].Groups[1].Value
  Start-Process -FilePath $cf -ArgumentList "tunnel --config C:\Users\ginlo\.cloudflared\dbsim.yml run $id" -WindowStyle Hidden `
    -RedirectStandardOutput "$root\logs\tunnel.out.log" -RedirectStandardError "$root\logs\tunnel.err.log"
  Write-Output "tunnel dbsim started"
} else { Write-Output "tunnel dbsim already running" }

# 4. Adminer on http://127.0.0.1:8081 (local only; PHP built-in server)
& "C:\Users\ginlo\adminer\run_adminer.ps1"
