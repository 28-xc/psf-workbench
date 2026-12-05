param(
    [switch]$NoBrowser,
    [ValidateRange(1, 65535)][int]$Port = 8772
)
$ErrorActionPreference = 'Stop'
$psfUrl = "http://127.0.0.1:$Port"

if ($env:VIRTUAL_ENV) {
    $psfPython = Join-Path $env:VIRTUAL_ENV 'Scripts/python.exe'
} else {
    $psfPython = (& py -3.13 -c 'import sys; print(sys.executable)')
    if ($LASTEXITCODE -ne 0) { throw 'Python 3.13 is required.' }
}
Push-Location -LiteralPath $PSScriptRoot
try {
    $psfDataJson = & $psfPython -B -c 'import json; from studio.common import DATA; print(json.dumps(str(DATA)))'
    if ($LASTEXITCODE -ne 0) { throw 'Could not load the PSF data directory.' }
    $psfData = $psfDataJson | ConvertFrom-Json
} finally {
    Pop-Location
}

function Test-PsfServer {
    try {
        $health = Invoke-RestMethod -Uri "$psfUrl/api/health" -TimeoutSec 2
        if ($health.service -ne 'PSF-1') { return $false }
        $settings = Invoke-RestMethod -Uri "$psfUrl/api/settings" -TimeoutSec 2
    } catch { return $false }
    if ($settings.data -ne $psfData) {
        throw "Port $Port is already serving PSF data at $($settings.data). Set PSF_DATA to that directory or select a different -Port."
    }
    return $true
}

if (-not (Test-PsfServer)) {
    $null = New-Item -ItemType Directory -Force -Path $psfData
    $stdout = Join-Path $psfData 'server.out.log'
    $stderr = Join-Path $psfData 'server.err.log'
    $psfSvc = Start-Process -FilePath $psfPython -ArgumentList '-B','psf.py','serve','--port',$Port `
        -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -PassThru `
        -RedirectStandardError $stderr -RedirectStandardOutput $stdout
    for ($i = 0; $i -lt 25; $i++) {
        if (Test-PsfServer) { break }
        if ($psfSvc.HasExited) { break }
        Start-Sleep -Milliseconds 400
    }
    if (-not (Test-PsfServer)) { throw "PSF did not start. Check $stderr" }
}
if (-not $NoBrowser) { Start-Process $psfUrl }
Write-Output $psfUrl
