param(
    [ValidateRange(1024, 65535)][int]$Port = 8000,
    [switch]$NoBrowser,
    [switch]$Stop
)
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot
$baseUrl = "http://127.0.0.1:$Port"
$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
$log = Join-Path $PSScriptRoot "data\launcher-$Port.log"

function Test-PaperTradeReady {
    try {
        $health = Invoke-RestMethod -Uri "$baseUrl/health" -TimeoutSec 2
        return ($health.status -eq "ok" -and $health.app -eq "papertrade-pro")
    } catch { return $false }
}

function Test-PaperTradePort {
    $socket = New-Object System.Net.Sockets.TcpClient
    try {
        $socket.Connect("127.0.0.1", $Port)
        return $true
    } catch { return $false }
    finally { $socket.Dispose() }
}

function Initialize-PaperTrade {
    if (-not (Test-Path -LiteralPath $python)) {
        & python -m venv .venv
        if ($LASTEXITCODE -ne 0) { throw "Install Python 3.11 or newer, then try again." }
    }
    $marker = ".venv\papertrade-requirements.sha256"
    $hash = (Get-FileHash -LiteralPath "requirements.txt").Hash
    if (!(Test-Path -LiteralPath $marker) -or (Get-Content -LiteralPath $marker) -ne $hash) {
        & $python -m pip install --disable-pip-version-check -q -r requirements.txt
        if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed. Run start.bat for details." }
        Set-Content -LiteralPath $marker -Value $hash -Encoding ascii
    }
    if (!(Test-Path -LiteralPath ".env")) { Copy-Item -LiteralPath ".env.example" -Destination ".env" }
    New-Item -Path "data" -ItemType Directory -Force | Out-Null
}

function Stop-PaperTradeServer {
    if (!(Test-PaperTradePort)) { return }
    if (!(Test-PaperTradeReady)) { throw "Cannot verify PaperTrade on port $Port. No process was stopped." }
    $listener = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort $Port -State Listen
    $server = Get-CimInstance Win32_Process -Filter "ProcessId = $($listener.OwningProcess)"
    if (!$server -or $server.CommandLine -notmatch " -m uvicorn app\.main:app --host 127\.0\.0\.1 --port $Port --no-access-log\s*$") {
        throw "The server was started differently. Stop it from its original terminal."
    }
    Stop-Process -Id $server.ProcessId -ErrorAction Stop
}

$mutex = New-Object System.Threading.Mutex($false, "Local\PaperTradePro-$Port")
$owned = $false
try {
    $owned = $mutex.WaitOne(120000)
    if (!$owned) { throw "Another PaperTrade launch is still in progress." }
    if ($Stop) { Stop-PaperTradeServer; return }
    if (!(Test-PaperTradeReady)) {
        if (Test-PaperTradePort) {
            throw "Port $Port is in use. Close the previous server before starting PaperTrade."
        }
        Initialize-PaperTrade
        $server = Start-Process -FilePath $python -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -PassThru -RedirectStandardError $log -RedirectStandardOutput "$log.stdout.log" -ArgumentList "-m uvicorn app.main:app --host 127.0.0.1 --port $Port --no-access-log"
        $deadline = (Get-Date).AddSeconds(90)
        while (!(Test-PaperTradeReady)) {
            if ($server.HasExited -or (Get-Date) -ge $deadline) {
                throw "PaperTrade failed to start. Check $log"
            }
            Start-Sleep -Milliseconds 350
        }
    }
    Write-Host "PaperTrade ready at $baseUrl"
    if (!$NoBrowser) { Start-Process -FilePath $baseUrl }
} finally {
    if ($owned) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
