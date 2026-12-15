# Run the whole product locally on Windows (the same as scripts/present.sh):
#   powershell -ExecutionPolicy Bypass -File scripts\present.ps1          (robot's browser hidden)
#   powershell -ExecutionPolicy Bypass -File scripts\present.ps1 watch    (see the robot click, slowed down)
#   powershell -ExecutionPolicy Bypass -File scripts\present.ps1 stop
# Options (any mode):
#   -Run clean         every provider behaves: no CAPTCHA, no renamed buttons, cards accepted (the default)
#   -Run faults        after start-up, inject every fault (failed charge, refused cards, CAPTCHA, renamed buttons,
#                      unused service) and print what the robot detects, as it detects it
#   -TypeDelayMs 250   the robot types each field key by key, 250 ms per key (watch: 120 by default)
#   -SlowMoMs 600      a pause before every click and key, in ms (watch: 350 by default)
#   -CheckEveryS 30    how often the robot checks each live account (20 s; watch: 120 s, or 30 s with -Run faults)
# e.g.  powershell -ExecutionPolicy Bypass -File scripts\present.ps1 watch -Run faults -TypeDelayMs 250
# Inject one fault at a time while presenting:  scripts\inject.ps1 payment   (see scripts\inject.ps1)
# Every start is a clean start, in its own data folder (demo-data\) and ports (8100-8104).
param([string]$Mode = "",
      [ValidateSet("clean", "faults")][string]$Run = "clean",
      [int]$TypeDelayMs = -1,
      [int]$SlowMoMs = -1,
      [int]$CheckEveryS = 0)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)
$Mode = $Mode.TrimStart("-").ToLower()
$onWindows = $env:OS -eq "Windows_NT"
$pidFile = "demo-data/pids"

function Stop-Ours([int]$id) {
    $p = Get-Process -Id $id -ErrorAction SilentlyContinue
    if (-not $p -or $p.ProcessName -notmatch "python|uvicorn") { return }   # a reused pid of another program is left alone
    # /T also ends the children: the real python.exe behind the venv launcher, and the robot's browsers.
    try {
        if ($onWindows) { taskkill /PID $id /T /F 2>&1 | Out-Null } else { Stop-Process -Id $id -Force -ErrorAction SilentlyContinue }
    } catch { }   # already gone
}

function Get-Leftovers {
    # Demo programs this script started earlier but no longer knows the pid of: an earlier start that was
    # interrupted, or the real python.exe left behind when only its venv launcher was stopped.
    if (-not $onWindows) { return @() }
    Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
        Where-Object { $_.CommandLine -match "uvicorn (act\.server|providers\.\w+):app --port 810[0-4]|-m act\.runner" }
}

function Port-Busy([int]$port) {
    $c = New-Object Net.Sockets.TcpClient
    try { $c.Connect("127.0.0.1", $port); $c.Close(); return $true } catch { return $false } finally { $c.Dispose() }
}

function Stop-Demo {
    if (Test-Path $pidFile) {
        Get-Content $pidFile | Where-Object { $_ } | ForEach-Object { Stop-Ours ([int]$_) }
        Remove-Item -Force $pidFile
    }
    Get-Leftovers | ForEach-Object { Stop-Ours ([int]$_.ProcessId) }
    # A stopped server can hold its port for a few seconds while it exits: wait for that, not a fixed second.
    for ($i = 0; $i -lt 15 -and (8100..8104 | Where-Object { Port-Busy $_ }); $i++) { Start-Sleep -Seconds 1 }
}

Stop-Demo
if ($Mode -eq "stop") { Write-Host "demo stopped"; exit 0 }

if (-not ((Test-Path dev.env) -and (Test-Path .venv))) { Write-Host "run first: powershell -ExecutionPolicy Bypass -File scripts\setup.ps1"; exit 1 }
$py = if (Test-Path .venv\Scripts\python.exe) { (Resolve-Path .venv\Scripts\python.exe).Path } else { (Resolve-Path .venv/bin/python).Path }

# Load dev.env into this process; every program started below inherits it.
foreach ($line in Get-Content dev.env) {
    if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$') { Set-Item -Path "env:$($Matches[1])" -Value $Matches[2].Trim().Trim('"') }
}
$env:ACT_DATA_DIR = "demo-data"
$env:PYTHONUTF8 = "1"            # logs and pages are UTF-8 whatever the Windows code page is
$env:PYTHONIOENCODING = "utf-8"
$env:ACT_HEADLESS = "1"
$env:CONTROL_TOWER_URL = "http://127.0.0.1:8100"
$env:STREAMLY_URL = "http://127.0.0.1:8101"; $env:TUNEBOX_URL = "http://127.0.0.1:8102"
$env:CINEBOX_URL = "http://127.0.0.1:8103";  $env:DAILYREAD_URL = "http://127.0.0.1:8104"
if (-not $env:ACT_CHECK_EVERY_S) { $env:ACT_CHECK_EVERY_S = "20" }                 # every account each 20 s here; once a day by default
if (-not $env:ACT_AUTO_CANCEL_NOTICE_S) { $env:ACT_AUTO_CANCEL_NOTICE_S = "60" }   # notice before an automatic cancel: 60 s here, 7 days by default
foreach ($k in "WEBHOOK_SECRET_CINEBOX", "WEBHOOK_SECRET_DAILYREAD") {
    if (-not (Get-Item "env:$k" -ErrorAction SilentlyContinue)) { Set-Item "env:$k" (& $py -c "import secrets; print(secrets.token_hex(32))") }
}
$env:CONTROL_TOWER_WEBHOOK_URL = "$($env:CONTROL_TOWER_URL)/webhooks/email"

foreach ($port in 8100..8104) {
    if (Port-Busy $port) {
        $owner = if ($onWindows) { Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1 }
        $what = if ($owner) { (Get-CimInstance Win32_Process -Filter "ProcessId = $($owner.OwningProcess)").CommandLine } else { "" }
        Write-Host "port $port is in use by another program (pid $($owner.OwningProcess): $what). End it in Task Manager, then start again."
        exit 1
    }
}

if (Test-Path demo-data) { Remove-Item -Recurse -Force demo-data }
New-Item -ItemType Directory -Force demo-data/logs | Out-Null

function Run([string]$name, [string[]]$pyArgs) {
    $opts = @{ FilePath = $py; ArgumentList = $pyArgs; PassThru = $true
               RedirectStandardOutput = "demo-data/logs/$name.log"; RedirectStandardError = "demo-data/logs/$name.err.log" }
    if ($onWindows) { $opts.WindowStyle = "Hidden" } else { $opts.NoNewWindow = $true }
    $p = Start-Process @opts
    Add-Content $pidFile $p.Id
}

Run control_tower @("-m", "uvicorn", "act.server:app", "--port", "8100")
Run streamly      @("-m", "uvicorn", "providers.streamly:app", "--port", "8101")
Run tunebox       @("-m", "uvicorn", "providers.tunebox:app", "--port", "8102")
Run cinebox       @("-m", "uvicorn", "providers.cinebox:app", "--port", "8103")
Run dailyread     @("-m", "uvicorn", "providers.dailyread:app", "--port", "8104")

foreach ($url in "$($env:CONTROL_TOWER_URL)/", "$($env:STREAMLY_URL)/", "$($env:TUNEBOX_URL)/", "$($env:CINEBOX_URL)/", "$($env:DAILYREAD_URL)/") {
    $up = $false
    for ($i = 0; $i -lt 40 -and -not $up; $i++) {
        try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 -Uri $url | Out-Null; $up = $true } catch { Start-Sleep -Seconds 1 }
    }
    if (-not $up) { Write-Host "$url did not start; see demo-data\logs\"; exit 1 }
}

Run runner @("-m", "act.runner")
Write-Host "Setting up three existing members with the real robot (about 10 s)..."
& $py -m act.seed
if ($LASTEXITCODE -ne 0) { Write-Host "seeding failed; see demo-data\logs\runner.err.log"; exit 1 }

# Demo pace. The three members above were set up fast and hidden; from here on the robot runs at this pace.
$watch = $Mode -eq "watch"
if ($TypeDelayMs -lt 0) { $TypeDelayMs = if ($watch) { 120 } else { 0 } }
if ($SlowMoMs -lt 0) { $SlowMoMs = if ($watch) { 350 } else { 0 } }
if ($CheckEveryS -le 0) { $CheckEveryS = if (-not $watch) { [int]$env:ACT_CHECK_EVERY_S } elseif ($Run -eq "faults") { 30 } else { 120 } }
if ($watch -or $TypeDelayMs -gt 0 -or $SlowMoMs -gt 0 -or $CheckEveryS -ne [int]$env:ACT_CHECK_EVERY_S) {
    $ids = @(Get-Content $pidFile | Where-Object { $_ })
    Stop-Ours ([int]$ids[-1])   # the runner that set up the members
    Set-Content $pidFile ($ids | Select-Object -SkipLast 1)
    $env:ACT_HEADLESS = if ($watch) { "0" } else { "1" }
    $env:ACT_SLOW_MO_MS = "$SlowMoMs"; $env:ACT_TYPE_DELAY_MS = "$TypeDelayMs"; $env:ACT_CHECK_EVERY_S = "$CheckEveryS"
    Run runner_paced @("-m", "act.runner")
}
Set-Content demo-data/pace.env "ACT_CHECK_EVERY_S=$CheckEveryS"   # read by scripts\inject.ps1
Write-Host "Robot pace: $TypeDelayMs ms per key typed, $SlowMoMs ms before each action, each account checked every $CheckEveryS s"

if ($env:ANTHROPIC_API_KEY) { Write-Host "AI decisions by: $(if ($env:ACT_HEAL_MODEL) { $env:ACT_HEAL_MODEL } else { 'claude-opus-5-5' })" }
elseif ($env:GROQ_API_KEY) { Write-Host "AI decisions by: Groq, $(if ($env:GROQ_MODEL) { $env:GROQ_MODEL } else { 'openai/gpt-oss-20b' })" }
else { Write-Host "AI decisions by: the offline rules (no ANTHROPIC_API_KEY or GROQ_API_KEY in dev.env)" }
Write-Host "Member side:  $($env:CONTROL_TOWER_URL)/"
Write-Host "Operations:   $($env:CONTROL_TOWER_URL)/ops"
Write-Host "Sandbox:      $($env:CONTROL_TOWER_URL)/sandbox"
Write-Host "Admin:        $($env:CONTROL_TOWER_URL)/admin   (tick the faults and CAPTCHAs you want, watch the terminal)"
Write-Host "Stop with:    powershell -ExecutionPolicy Bypass -File scripts\present.ps1 stop"

if ($Run -eq "clean") {
    & $py -m act.inject clean   # the setup above turned Streamly's CAPTCHA on; a clean run has none
    Write-Host "Clean run. To inject faults while presenting, open the Admin page."
} else {
    Write-Host ""
    Write-Host "Injecting faults. This window and the Admin page show what the robot detects."
    & $py -m act.inject all
}
