# One-click start (contract 10):  powershell -File backend/scripts/dev_up.ps1 [-InstallDeps] [-WithFrontend]
# ASCII-only on purpose: Windows PowerShell 5.1 reads BOM-less .ps1 as GBK and mangles UTF-8 Chinese.
param([switch]$InstallDeps, [switch]$WithFrontend)
$backend = Split-Path $PSScriptRoot -Parent
$root    = Split-Path $backend -Parent
Set-Location $backend

if (-not (Test-Path ".env")) {
  Copy-Item (Join-Path $root ".env.example") ".env"
  Write-Host "backend/.env created - set PUBLIC_BASE_URL to this machine IP for LAN (contract 12.1)" -ForegroundColor Yellow
}
if ($InstallDeps) { pip install -r (Join-Path $root "requirements.txt") }

$py = if (Test-Path "D:\python\python.exe") { "D:\python\python.exe" } else { (Get-Command python).Source }
& $py scripts/init_db.py
if ($LASTEXITCODE -ne 0) { Write-Host "init_db failed, abort" -ForegroundColor Red; exit 1 }

Write-Host "Firewall inbound (admin, one time, contract 12.3):"
Write-Host '  netsh advfirewall firewall add rule name="chexian-backend-8000" dir=in action=allow protocol=TCP localport=8000'

$shell = (Get-Process -Id $PID).Path   # works with or without pwsh installed
$log = Join-Path $backend "data\uvicorn_window.log"
Start-Process $shell -ArgumentList "-NoExit","-Command","cd '$backend'; & '$py' -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1 *>&1 | Tee-Object -FilePath '$log'"
if ($WithFrontend -and (Test-Path (Join-Path $root "frontend/package.json"))) {
  Start-Process $shell -ArgumentList "-NoExit","-Command","cd '$root/frontend'; npm run dev -- --host"
}
Start-Sleep 4
Start-Process "http://127.0.0.1:8000/docs"
Write-Host "Backend up on :8000 - logs live in the new console window; /docs = live contract" -ForegroundColor Green
