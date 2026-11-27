[CmdletBinding()]
param(
    [string]$RobotAddress = $env:BRIGHT_ROBOT_ADDRESS,
    [string]$ExpectedInstanceId = $env:BRIGHT_PORTAINER_INSTANCE,
    [string]$RawRoot = (Join-Path (Split-Path $PSScriptRoot -Parent) 'field_pack/425_d4'),
    [ValidatePattern('^[A-Za-z0-9_-]+$')][string]$RunLabel = 'd4'
)

$ErrorActionPreference = 'Stop'
if (!$RobotAddress -or !$ExpectedInstanceId) {
    throw 'Set -RobotAddress and -ExpectedInstanceId to the field station values, or set BRIGHT_ROBOT_ADDRESS and BRIGHT_PORTAINER_INSTANCE.'
}
$recorderDir = Join-Path $PSScriptRoot 'field'
$recorder = Join-Path $recorderDir 'Observe-D4.cjs'
$python = Join-Path $PSScriptRoot '.venv/Scripts/python.exe'
$node = (Get-Command node.exe -CommandType Application | Select-Object -First 1).Source
if (!(Test-Path -LiteralPath $python -PathType Leaf)) { throw 'Create the Python environment first. See field/README.md.' }
$rawRoot = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($RawRoot)
$lock = [Threading.Mutex]::new($false, 'Local\Bright425D4LocalObserver')
$owned = $false
try {
    try { $owned = $lock.WaitOne(0) } catch [Threading.AbandonedMutexException] { $owned = $true }
    if (!$owned) { Write-Host 'A local D4 observer already owns the session.'; return }
    $active = @(Get-CimInstance Win32_Process -Filter "Name='node.exe'" | Where-Object {
        $_.CommandLine -match 'Observe-D4\.cjs' -and $_.CommandLine -notmatch '--render'
    })
    if ($active.Count) {
        Write-Host "Local recorder already running, PID $($active.ProcessId -join ', ')."
        return
    }
    $identity = & (Join-Path $recorderDir 'Check-425.ps1') -RobotAddress $RobotAddress -ExpectedInstanceId $ExpectedInstanceId
    if (!$identity.Ready) {
        throw 'The configured field station could not be verified.'
    }
    # Listen on the same bridge as the recorder; confirm idle before allocating a trial.
    $idleProbe = @'
const ws = new WebSocket(`ws://${process.argv[2]}:9090/`);
const topic = "/x2robot_infer/inference_status";
const timer = setTimeout(() => process.exit(2), 6500);
let lastIdle = null;
ws.onopen = () => ws.send(JSON.stringify({op:"subscribe",topic,type:"protocol/msg/InferenceStatus",throttle_rate:200,queue_length:1}));
ws.onmessage = ({data}) => {
    const p = JSON.parse(data);
    if (p.op !== "publish" || p.topic !== topic) return;
    if (![0,5].includes(p.msg?.infer_state)) { console.error("425 inference state =",p.msg?.infer_state); process.exit(3); }
    if (lastIdle !== null && Date.now() - lastIdle >= 160) {
        clearTimeout(timer); ws.close(); process.exit(0);
    }
    if (lastIdle === null) lastIdle = Date.now();
};
ws.onerror = () => process.exit(2);
'@
    $idleProbe | & $node - $identity.Address
    if ($LASTEXITCODE -ne 0) { throw 'Cannot arm a new trial until the verified bridge reports fresh inference_state 0 or 5.' }
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
    $run = Join-Path $PSScriptRoot "runs/$stamp-$RunLabel"
    New-Item -Path $run -ItemType Directory -ErrorAction Stop | Out-Null
    $rawLog = Join-Path $run 'recorder.log'
    $capture = Start-Process -FilePath $node -ArgumentList @("`"$recorder`"",'--robot-address',$identity.Address,'--output-root',"`"$rawRoot`"",'--wait-for-run','--seconds','600','--fps','6') -WindowStyle Hidden -RedirectStandardOutput $rawLog -RedirectStandardError (Join-Path $run 'recorder.err') -PassThru
    $deadline = [DateTime]::UtcNow.AddSeconds(8)
    $raw = $null
    while (!$raw -and !$capture.HasExited -and [DateTime]::UtcNow -lt $deadline) {
        if ((Test-Path -LiteralPath $rawLog) -and (Get-Item -LiteralPath $rawLog).Length) {
            $raw = Get-Content -LiteralPath $rawLog -TotalCount 1
        }
        if (!$raw) { Start-Sleep -Milliseconds 100 }
    }
    if (!$raw -or !(Test-Path -LiteralPath (Join-Path $raw 'samples.jsonl'))) { throw "Raw recorder has not reported a journal. Inspect $run" }
    $raw = (Resolve-Path -LiteralPath $raw).Path
    if ((Split-Path $raw -Parent) -ne (Resolve-Path -LiteralPath $rawRoot).Path) { throw 'Unexpected capture location.' }
    $observation = Join-Path $run 'observation'
    $script = Join-Path $PSScriptRoot 'live.py'
    $env:PYTHONIOENCODING = 'utf-8'
    $observer = Start-Process -FilePath $python -ArgumentList @("`"$script`"","`"$raw`"",'--out',"`"$observation`"") -WindowStyle Hidden -RedirectStandardOutput (Join-Path $run 'observer.log') -RedirectStandardError (Join-Path $run 'observer.err') -PassThru
    Write-Host "425 recorder PID $($capture.Id), local observer PID $($observer.Id)"
    Write-Host "Raw: $raw"
    Write-Host "Run: $run"
    $statusFile = Join-Path $observation 'live-status.json'
    $display = ''
    while (!$observer.HasExited) {
        if (Test-Path -LiteralPath $statusFile) {
            $state = Get-Content -LiteralPath $statusFile -Raw -Encoding UTF8 | ConvertFrom-Json
            $line = "$($state.status) | cameraReady=$($state.cameraReady) | $($state.stage) | $($state.motion_phase)"
            if ($line -ne $display) { Write-Host "$($state.updated) $line"; $display = $line }
        }
        if ($capture.HasExited -and !(Test-Path -LiteralPath (Join-Path $raw 'summary.json'))) {
            $observer.Kill()
            throw "The local capture ended without summary.json. JPEGs and index are in $raw"
        }
        Start-Sleep -Milliseconds 250
    }
    if ($observer.ExitCode -ne 0) { throw "Observer exited. See $run/observer.err. Raw capture is bounded to 600 seconds." }
    & $python (Join-Path $PSScriptRoot 'replay.py') $raw --out (Join-Path $run 'review')
    if ($LASTEXITCODE -ne 0) { throw "Review failed. Raw data: $raw" }
    Write-Host "Review: $run/review/report.html"
} finally {
    if ($owned) { $lock.ReleaseMutex() }
    $lock.Dispose()
}
