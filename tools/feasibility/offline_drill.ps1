# Run only from the verified, extracted drill ZIP. No host Python, Git or downloads.
param([switch]$RequireDisconnected, [switch]$VerifyOnly, [string]$CandidateSha256)
$ErrorActionPreference = 'Stop'

function Confirm-DrillIsolation {
    $active = [System.Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces() |
        Where-Object { $_.OperationalStatus -eq 'Up' -and $_.NetworkInterfaceType -ne 'Loopback' }
    if ($active) { throw 'An active non-loopback interface prevents disconnected qualification' }
    Write-Output 'Offline check: no active non-loopback interface'
}

if ($RequireDisconnected) { Confirm-DrillIsolation }
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$media = Join-Path $root 'media'
$candidate = Join-Path $root 'candidate.zip'
if ($CandidateSha256 -or (Test-Path -LiteralPath $candidate) -or $env:ENGRAM_DRILL_RESCUE -eq '1') {
    if ($CandidateSha256 -notmatch '^[a-f0-9]{64}$' -or
        (Get-FileHash -LiteralPath $candidate -Algorithm SHA256).Hash -ne $CandidateSha256) {
        throw 'Portable candidate digest mismatch'
    }
    Write-Output 'Verified portable candidate before setup'
}
$pin = (Get-Content -LiteralPath (Join-Path $root '_sys\defaults\runtimes.json') -Raw -Encoding UTF8 | ConvertFrom-Json).runtimes.python
if ($pin.version -notmatch '^3\.\d+\.\d+$' -or $pin.sha256 -notmatch '^[a-f0-9]{64}$') {
    throw 'Invalid embedded engine pin'
}
$source = Join-Path $media ("python\python-{0}-embed-amd64.zip" -f $pin.version)
$temp = Join-Path ([IO.Path]::GetTempPath()) ('drill-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $temp | Out-Null
try {
    $zip = Join-Path $temp 'engine.zip'
    Copy-Item -LiteralPath $source -Destination $zip
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        $digest = [BitConverter]::ToString($sha.ComputeHash([IO.File]::ReadAllBytes($zip))).Replace('-', '')
    } finally {
        $sha.Dispose()
    }
    if ($digest -ne $pin.sha256) {
        throw 'Embedded engine checksum mismatch'
    }
    $engine = Join-Path $temp 'engine'
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::ExtractToDirectory($zip, $engine)
    $python = Join-Path $engine 'python.exe'
    if ($VerifyOnly) {
        $bootstrap = Join-Path $root 'bootstrap'
        if ($env:ENGRAM_DRILL_RESCUE -eq '1' -or (Test-Path -LiteralPath $bootstrap)) {
            & $python -I -B -X utf8 (Join-Path $root '_sys\core\bootstrap_pip.py') --verify-offline $bootstrap
            if ($LASTEXITCODE -ne 0) { throw 'Offline bootstrap verification failed' }
        }
        $checker = Join-Path $root 'tools\release\pack_catalog.py'
        & $python -I -B -X utf8 $checker check-media --clean --root $root --media $media
        if ($LASTEXITCODE -ne 0) { throw 'Offline media verification failed' }
    } else {
        $options = @()
        if ($CandidateSha256) { $options += @('--candidate-sha256', $CandidateSha256) }
        if ($env:ENGRAM_DRILL_RESCUE -eq '1') {
            if (-not $RequireDisconnected) { throw 'Legacy download test requires isolation' }
            $options += '--disconnected-rescue'
        }
        & $python -I -B -X utf8 (Join-Path $PSScriptRoot 'windows_pack_recovery.py') --offline-media $media @options
        if ($LASTEXITCODE -ne 0) { throw 'Offline rehearsal failed' }
    }
} finally {
    Remove-Item -LiteralPath $temp -Recurse -Force
}
if ($RequireDisconnected) { Confirm-DrillIsolation }
