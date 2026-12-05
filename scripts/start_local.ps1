<#
.SYNOPSIS
    One-command local start for Quantara: Ollama, the FastAPI backend and the production frontend.

.DESCRIPTION
    Starts (or reuses) three loopback-only services:
      * Ollama          http://127.0.0.1:11434  (the bundled runtime\ollama build, via serve_ollama.ps1)
      * FastAPI backend http://127.0.0.1:8000
      * Next.js (prod)  http://127.0.0.1:3100
    Services that already listen are left alone. Nothing binds beyond 127.0.0.1, and the
    script never reads or prints .env; the backend loads its own settings.
    Logs go to runtime\logs.

.PARAMETER Rebuild
    Rebuild the frontend (npm run build) and restart the server on port 3100.

.PARAMETER NoOllama
    Do not start Ollama (the assistant then reports the model as unavailable).

.EXAMPLE
    .\scripts\start_local.ps1
    .\scripts\start_local.ps1 -Rebuild
#>
param(
    [switch]$Rebuild,
    [switch]$NoOllama
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$frontend = Join-Path $root 'frontend'
$logs = Join-Path $root 'runtime\logs'
New-Item -ItemType Directory -Force -Path $logs | Out-Null

$loopback = '127.0.0.1'
$ollamaUrl = "http://${loopback}:11434"
$apiUrl = "http://${loopback}:8000"
$webUrl = "http://${loopback}:3100"

function Test-Port([int]$Port) {
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $pending = $client.BeginConnect($loopback, $Port, $null, $null)
        if (-not $pending.AsyncWaitHandle.WaitOne(500)) { return $false }
        $client.EndConnect($pending)
        return $true
    } catch {
        return $false
    } finally {
        $client.Close()
    }
}

function Wait-Http([string]$Url, [int]$Seconds) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $response = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 2
            if ($response.StatusCode -ge 200 -and $response.StatusCode -lt 500) { return $true }
        } catch {
            Start-Sleep -Milliseconds 500
        }
    }
    return $false
}

function Start-Hidden([string]$Name, [string]$File, [string[]]$Arguments, [string]$Directory) {
    $out = Join-Path $logs "$Name.out.log"
    $err = Join-Path $logs "$Name.err.log"
    Start-Process -FilePath $File -ArgumentList $Arguments -WorkingDirectory $Directory `
        -WindowStyle Hidden -RedirectStandardOutput $out -RedirectStandardError $err | Out-Null
}

function Stop-Listener([int]$Port) {
    $owners = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty OwningProcess -Unique
    foreach ($processId in $owners) {
        if ($processId -and $processId -ne 0) {
            Write-Host "  stopping process $processId on port $Port"
            Stop-Process -Id $processId -Force -ErrorAction SilentlyContinue
        }
    }
    $deadline = (Get-Date).AddSeconds(10)
    while ((Test-Port $Port) -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 300 }
}

# --- 1. Ollama -----------------------------------------------------------------------------
$ollamaExe = Join-Path $root 'runtime\ollama\0.35.0\ollama.exe'
$ollamaState = 'skipped (-NoOllama)'
if (-not $NoOllama) {
    if (Test-Port 11434) {
        $ollamaState = 'already running'
    } elseif (Test-Path -LiteralPath $ollamaExe) {
        Write-Host 'Starting Ollama on 127.0.0.1:11434 ...'
        $serve = Join-Path $root 'scripts\serve_ollama.ps1'
        Start-Hidden 'ollama' 'powershell.exe' @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$serve`"") $root
        $ollamaState = if (Wait-Http "$ollamaUrl/api/tags" 15) { 'started' } else { 'not responding (see runtime\logs\ollama.err.log)' }
    } else {
        $ollamaState = 'not installed (run scripts\setup_ollama.ps1)'
    }
}

# --- 2. FastAPI backend --------------------------------------------------------------------
$python = Join-Path $root '.venv\Scripts\python.exe'
$apiState = 'already running'
if (-not (Test-Port 8000)) {
    if (-not (Test-Path -LiteralPath $python)) { throw 'Missing .venv; see docs\LOCAL_SETUP.md.' }
    Write-Host 'Starting the API on 127.0.0.1:8000 ...'
    Start-Hidden 'api' $python @('-m', 'uvicorn', 'app:app', '--app-dir', 'backend', '--host', $loopback, '--port', '8000') $root
    $apiState = if (Wait-Http "$apiUrl/api/v1/health" 20) { 'started' } else { 'not responding (see runtime\logs\api.err.log)' }
}

# --- 3. Production frontend ----------------------------------------------------------------
$buildId = Join-Path $frontend '.next\BUILD_ID'
$needsBuild = $Rebuild -or -not (Test-Path -LiteralPath $buildId)
$webState = 'already running'
if ($needsBuild) {
    # A running server keeps serving the old build's HTML, so it must restart after a build.
    if (Test-Port 3100) { Stop-Listener 3100 }
    Write-Host 'Building the frontend (npm run build) ...'
    Push-Location $frontend
    try {
        & npm.cmd run build
        if ($LASTEXITCODE -ne 0) { throw 'npm run build failed.' }
    } finally {
        Pop-Location
    }
}
if (-not (Test-Port 3100)) {
    Write-Host 'Starting the frontend on 127.0.0.1:3100 ...'
    $env:BACKEND_URL = $apiUrl
    # "npm start" already runs "next start --hostname 127.0.0.1"; only the port is added.
    Start-Hidden 'web' 'npm.cmd' @('start', '--', '-p', '3100') $frontend
    $webState = if (Wait-Http "$webUrl/" 20) { 'started' } else { 'not responding (see runtime\logs\web.err.log)' }
}

# --- Summary -------------------------------------------------------------------------------
$health = $null
try {
    $health = Invoke-RestMethod -Uri "$apiUrl/api/v1/health" -TimeoutSec 3
} catch {
    $health = $null
}
Write-Host ''
Write-Host 'Quantara (loopback only)'
Write-Host ("  Ollama    : {0}" -f $ollamaState)
if ($health) {
    Write-Host ("  API       : {0} ({1}), status {2}" -f $apiState, $apiUrl, $health.status)
    Write-Host ("  Model     : {0} - ready: {1}" -f $health.model, $health.model_ready)
} else {
    Write-Host ("  API       : {0} ({1}), health check failed" -f $apiState, $apiUrl)
}
Write-Host ("  Frontend  : {0}" -f $webState)
Write-Host ''
Write-Host ("  Open      : {0}/" -f $webUrl)
Write-Host ("  Paper bot : {0}/#bot" -f $webUrl)
Write-Host ("  Logs      : {0}" -f $logs)
