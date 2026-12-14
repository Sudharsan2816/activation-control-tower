# One-time setup on Windows: virtualenv, packages, browser, and dev.env with fresh random secrets.
# Run from the project folder:   powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

# Find a real Python 3.10+ (the "python" in a fresh Windows may be the Microsoft Store stub).
$base = $null
foreach ($line in @("py -3", "python", "python3")) {
    try {
        $cand = $line -split " "; $exe = $cand[0]; $rest = @($cand | Select-Object -Skip 1)
        $ver = & $exe @rest -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $ver -and [version]$ver -ge [version]"3.10") { $base = $cand; break }
    } catch { }
}
if (-not $base) { throw "Python 3.10 or newer not found. Install it from python.org (tick 'Add python.exe to PATH') and try again." }
Write-Host "Using Python $ver"

if (-not (Test-Path .venv)) {
    $exe = $base[0]; $rest = @($base | Select-Object -Skip 1)
    & $exe @rest -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw "could not create .venv" }
}
$py = if (Test-Path .venv\Scripts\python.exe) { (Resolve-Path .venv\Scripts\python.exe).Path } else { (Resolve-Path .venv/bin/python).Path }

& $py -m pip install -q --upgrade pip
& $py -m pip install -q -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }
if ($env:ACT_BROWSER_EXECUTABLE) { Write-Host "using the browser at ACT_BROWSER_EXECUTABLE, no download" }
else {
    & $py -m playwright install chromium
    if ($LASTEXITCODE -ne 0) { throw "Chromium download failed" }
}

if (Test-Path dev.env) { Move-Item -Force dev.env dev.env.bak; Write-Host "old dev.env saved as dev.env.bak" }
function Hex { & $py -c "import secrets; print(secrets.token_hex(32))" }
$lines = @(
    "WEBHOOK_SECRET_STREAMLY=$(Hex)",
    "WEBHOOK_SECRET_TUNEBOX=$(Hex)",
    "WEBHOOK_SECRET_CINEBOX=$(Hex)",
    "WEBHOOK_SECRET_DAILYREAD=$(Hex)",
    "PARTNER_API_KEY_TUNEBOX=$(Hex)",
    "CONTROL_TOWER_WEBHOOK_URL=http://127.0.0.1:8000/webhooks/email",
    "VAULT_KEY=$(& $py -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')",
    "ACT_HEADLESS=0"
)
if ($env:ACT_BROWSER_EXECUTABLE) { $lines += "ACT_BROWSER_EXECUTABLE=$env:ACT_BROWSER_EXECUTABLE" }
# Plain UTF-8 without a BOM, so the bash scripts can read the same file.
[IO.File]::WriteAllText((Join-Path (Get-Location) "dev.env"), (($lines -join "`n") + "`n"), (New-Object Text.UTF8Encoding $false))

if (Test-Path data) { Remove-Item -Recurse -Force data }   # new vault key = old encrypted data can't be read
Write-Host "setup done. Next:  powershell -ExecutionPolicy Bypass -File scripts\present.ps1"
