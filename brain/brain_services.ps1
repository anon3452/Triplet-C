# City Brain services on Windows, started hidden (no console windows). Output goes to logs\services\*.log.
#   brain_services.ps1 start [--live] [--mock-guardian] [--with-mock]
#   brain_services.ps1 stop
#   brain_services.ps1 status
# start_brain.bat and stop_brain.bat call this script.
#   --live           the Triplet C Twin (settings in ..\.env); the axis engines start with their own stand-ins
#   --mock-guardian  with --live: the Brain's built-in Guardian stand-in instead of guardian.verdicts on Kafka
#   --with-mock      with --live: also a mock-only Brain (8510) and its control center (8766)
#   --with-transport also the transport engine and its stand-ins (needs SUMO installed)
param([string]$Command = "start", [Parameter(ValueFromRemainingArguments = $true)][string[]]$Rest)

$ErrorActionPreference = "Stop"
$B = $PSScriptRoot                                   # ...\tsyp-brain\brain
$Root = Split-Path $B -Parent                        # ...\tsyp-brain
$LogDir = Join-Path $Root "logs\services"
$PidFile = Join-Path $LogDir "pids.txt"
New-Item -ItemType Directory -Force $LogDir | Out-Null

function Start-Hidden([string]$Name, [string]$Dir, [string]$CmdLine) {
    $out = Join-Path $LogDir "$Name.log"
    $err = Join-Path $LogDir "$Name.err.log"
    $p = Start-Process -FilePath "cmd.exe" -ArgumentList "/d /c $CmdLine" -WorkingDirectory $Dir `
        -WindowStyle Hidden -RedirectStandardOutput $out -RedirectStandardError $err -PassThru
    Add-Content -Path $PidFile -Value "$($p.Id) $Name"
    Write-Host ("  {0,-22} pid {1,-6} log logs\services\{0}.log" -f $Name, $p.Id)
}

function Stop-All {
    if (-not (Test-Path $PidFile)) { Write-Host "Nothing to stop (no logs\services\pids.txt)."; return }
    foreach ($line in Get-Content $PidFile) {
        $id, $name = $line -split " ", 2
        if ($id -and (Get-Process -Id $id -ErrorAction SilentlyContinue)) {
            $ErrorActionPreference = "Continue"
            & taskkill.exe /PID $id /T /F 2>&1 | Out-Null
            $ErrorActionPreference = "Stop"
        }
        Write-Host "  stopped $name"
    }
    Remove-Item $PidFile -Force
    Write-Host "City Brain stopped."
}

function Show-Status {
    if (-not (Test-Path $PidFile)) { Write-Host "Not running."; return }
    foreach ($line in Get-Content $PidFile) {
        $id, $name = $line -split " ", 2
        $alive = [bool](Get-Process -Id $id -ErrorAction SilentlyContinue)
        Write-Host ("  {0,-22} pid {1,-6} {2}" -f $name, $id, $(if ($alive) { "running" } else { "STOPPED (see its .err.log)" }))
    }
}

switch ($Command.ToLower()) {
    "stop"   { Stop-All; exit 0 }
    "status" { Show-Status; exit 0 }
    "start"  { }
    default  { Write-Host "usage: brain_services.ps1 start|stop|status [--live] [--mock-guardian] [--with-mock]"; exit 1 }
}

$Live = $Rest -contains "--live" -or $Rest -contains "--kafka"
$MockGuardian = $Rest -contains "--mock-guardian"
$WithMock = $Rest -contains "--with-mock"
$WithTransport = $Rest -contains "--with-transport"   # the transport engine needs SUMO: off unless asked

if (Test-Path $PidFile) { Write-Host "Already started: stopping the previous run first."; Stop-All }
if (-not (Get-Command python -ErrorAction SilentlyContinue)) { Write-Host "Python was not found on the PATH."; exit 1 }

if (-not $env:BRAIN_TOKEN) { $env:BRAIN_TOKEN = "tsyp14-brain-dev-token" }
if (-not $env:ORCHESTRATOR_TOKEN) { $env:ORCHESTRATOR_TOKEN = "tsyp14-control-center-token" }
$env:PYTHONIOENCODING = "utf-8"
$env:NO_BROWSER = "1"

Write-Host "Installing requirements (quiet)..."
& python -m pip install --quiet --disable-pip-version-check -r (Join-Path $B "requirements.txt") 2>&1 | Out-Null

Write-Host "Starting City Brain (hidden):"

function Write-Json($Obj, [string]$Path) {
    [IO.File]::WriteAllText($Path, ($Obj | ConvertTo-Json -Depth 20), (New-Object Text.UTF8Encoding $false))
}
# The pollution engine normally listens on 8100, which the Triplet C Twin's Red Team API uses: move it to 8110.
$PolPort = 8110
$P = Join-Path $B "axes\pollution\engine\brain"
$polCfg = Get-Content (Join-Path $P "config\brain.json") -Raw | ConvertFrom-Json
$polCfg.listen.port = $PolPort
$polBrain = Join-Path $LogDir "pollution_brain.json"; Write-Json $polCfg $polBrain
$polMocks = Join-Path $LogDir "pollution_mocks.json"
$mocksRaw = Get-Content (Join-Path $P "config\mocks.json") -Raw
[IO.File]::WriteAllText($polMocks, $mocksRaw.Replace("127.0.0.1:8100", "127.0.0.1:$PolPort"), (New-Object Text.UTF8Encoding $false))

# Control center configs (generated, so the repository's config.json is left as it is)
$ccCfg = Get-Content (Join-Path $B "control_center\config.json") -Raw | ConvertFrom-Json
$ccCfg.backends.waste_air.url = "http://127.0.0.1:$PolPort"
$cc = Join-Path $LogDir "control_center.json"; Write-Json $ccCfg $cc
$ccCfg.listen.port = 8766
$ccCfg.backends.brain.url = "http://127.0.0.1:8510"
$ccMock = Join-Path $LogDir "control_center_mock.json"; Write-Json $ccCfg $ccMock

if ($Live) {
    if (-not (Test-Path (Join-Path $Root ".env"))) { Write-Host "  WARNING: ..\.env not found (copy .env.example to .env)." }
    $guardian = if ($MockGuardian) { "mock" } else { "kafka" }
    Start-Hidden "orchestrator-live" $B "python run_brain.py --source live --guardian $guardian"
    if ($WithMock) { Start-Hidden "orchestrator-mock" $B "python run_brain.py --source mock --guardian mock --port 8510" }
} else {
    Start-Hidden "orchestrator" $B "python run_brain.py"
}

# Axis engines (each with its own stand-ins), shared by both control centers
$env:PYTHONPATH = "src;."
Start-Hidden "energy-engine" (Join-Path $B "axes\energy\engine\brain") "python -m pip install --quiet -r requirements.txt && python -m sim.server --port 8400 --speed 4"
Remove-Item Env:PYTHONPATH
if ($WithTransport) {
    $T = Join-Path $B "axes\transportation\engine\brain"
    $env:LOGS_DIR = Join-Path $B "axes\transportation\engine\logs"
    $env:BRAIN_URL = "http://127.0.0.1:8010"
    Start-Hidden "transport-mock-twin" $T "python -m mocks.mock_twin"
    Start-Hidden "transport-mock-guardian" $T "python -m mocks.mock_guardian"
    Start-Hidden "transport-engine" $T "call `"$T\run_city.bat`""
} else { Write-Host "  transport engine      skipped (needs SUMO; add --with-transport)" }
$env:BRAIN_CONFIG = $polBrain; $env:MOCKS_CONFIG = $polMocks
Start-Hidden "pollution-engine" $P "python -m pip install --quiet -r requirements.txt && python -m demo.live --no-browser"
Remove-Item Env:BRAIN_CONFIG, Env:MOCKS_CONFIG

Start-Sleep -Seconds 6
Start-Hidden "control-center" (Join-Path $B "control_center") "python server.py --config `"$cc`""
if ($Live -and $WithMock) {
    Start-Hidden "control-center-mock" (Join-Path $B "control_center") "python server.py --config `"$ccMock`" --port 8766"
}
Start-Sleep -Seconds 3
Write-Host ""
Write-Host "Control center: http://localhost:8765" $(if ($Live -and $WithMock) { "  (mock only: http://localhost:8766)" })
Write-Host "Stop everything with stop_brain.bat."
