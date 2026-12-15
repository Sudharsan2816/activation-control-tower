# Inject a fault into the running demo (started with scripts\present.ps1), then watch the robot detect it:
#   powershell -ExecutionPolicy Bypass -File scripts\inject.ps1 payment     a monthly charge fails; the robot's check finds it
#   powershell -ExecutionPolicy Bypass -File scripts\inject.ps1 decline     Cinebox refuses every card: one new card, then a person
#   powershell -ExecutionPolicy Bypass -File scripts\inject.ps1 captcha     Streamly CAPTCHA at login: the robot pauses for a person
#   powershell -ExecutionPolicy Bypass -File scripts\inject.ps1 rename      Streamly renames its cancel buttons: proposal, a person approves
#   powershell -ExecutionPolicy Bypass -File scripts\inject.ps1 unused      a service looks unused: notice, Keep active, or a confirmed cancel
#   powershell -ExecutionPolicy Bypass -File scripts\inject.ps1 all         all of the above at once
#   powershell -ExecutionPolicy Bypass -File scripts\inject.ps1 clean       back to a clean run: every provider behaves
# Extra options go to act\inject.py, e.g.  payment -Provider cinebox,  -NoFollow  to return at once.
param([Parameter(Mandatory = $true)][ValidateSet("payment", "decline", "captcha", "rename", "unused", "all", "clean")][string]$Fault,
      [ValidateSet("", "streamly", "tunebox", "cinebox", "dailyread")][string]$Provider = "",
      [switch]$NoFollow)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)
if (-not (Test-Path demo-data/pids)) { Write-Host "the demo is not running: start it with scripts\present.ps1"; exit 1 }
$py = if (Test-Path .venv\Scripts\python.exe) { (Resolve-Path .venv\Scripts\python.exe).Path } else { (Resolve-Path .venv/bin/python).Path }
foreach ($file in "dev.env", "demo-data/pace.env") {
    if (-not (Test-Path $file)) { continue }
    foreach ($line in Get-Content $file) {
        if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$') { Set-Item -Path "env:$($Matches[1])" -Value $Matches[2].Trim().Trim('"') }
    }
}
$env:ACT_DATA_DIR = "demo-data"
$env:CONTROL_TOWER_URL = "http://127.0.0.1:8100"
$env:PYTHONUTF8 = "1"; $env:PYTHONIOENCODING = "utf-8"
$pyArgs = @("-m", "act.inject", $Fault)
if ($Provider) { $pyArgs += @("--provider", $Provider) }
if ($NoFollow) { $pyArgs += "--no-follow" }
& $py @pyArgs
exit $LASTEXITCODE
