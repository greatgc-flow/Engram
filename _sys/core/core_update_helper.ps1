param (
    [string]$PlanPath,
    [string]$SysDirName = ""
)
$ErrorActionPreference = "Stop"

$Plan = Get-Content $PlanPath | ConvertFrom-Json
$JournalPath = $Plan.journal_path
$ParentPID = $Plan.parent_pid
$StagedDir = $Plan.staged_dir
$TargetDir = $Plan.target_dir
$BackupDir = $Plan.backup_dir

if (-not $SysDirName) {
    if ($Plan.PSObject.Properties['sys_dir_name'] -and $Plan.sys_dir_name) {
        $SysDirName = $Plan.sys_dir_name
    } else {
        $SysDirName = "_sys"
    }
}
$SysDirName = $SysDirName.TrimEnd('\', '/')

try {
    if (-not ($Plan.PSObject.Properties['skip_process_wait'] -and $Plan.skip_process_wait -eq $true)) {
        $parent = Get-Process -Id $ParentPID -ErrorAction SilentlyContinue
        if ($parent) {
            $parent.WaitForExit()
        }
    }
} catch {
}

function Get-Sha256 {
    param([string]$FilePath)
    $stream = [System.IO.File]::OpenRead($FilePath)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        return [BitConverter]::ToString($sha.ComputeHash($stream))
    } finally {
        $stream.Dispose()
        $sha.Dispose()
    }
}

function Write-Journal {
    param([string]$Status, [string]$Reason)
    $journal = @{ status = $Status; created_files = @($CreatedFiles) }
    if ($Reason) { $journal.reason = $Reason }
    $journal | ConvertTo-Json | Set-Content -Path $JournalPath -Encoding UTF8
}

function ConvertTo-CoreVersion {
    param($Value)
    $parsed = $null
    if ($Value -is [string] -and $Value.Trim() -match '^v?[0-9]+\.[0-9]+\.[0-9]+$' -and
        [version]::TryParse($Value.Trim().TrimStart('v', 'V'), [ref]$parsed)) {
        return $parsed
    }
}

function Read-CoreVersion {
    param([string]$Path)
    try {
        $metadata = Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json
        ConvertTo-CoreVersion $metadata.version
    } catch {
        return $null
    }
}

$CreatedFiles = @()
$OriginalHashes = @{}
$BackedUpFiles = @()
$ExeRenamed = $false

# Recheck independently after the parent exits and before touching the live tree.
try {
    $StagedFiles = @(Get-ChildItem -LiteralPath $StagedDir -Recurse -File -Force)
    foreach ($File in $StagedFiles) {
        $parts = $File.FullName.Substring($StagedDir.Length + 1) -split '[\\/]'
        if ($parts.Length -ge 2 -and $parts[0] -in @('_sys', $SysDirName) -and
            $parts[1].TrimEnd(' ', '.') -in @('ai', 'contentflow', 'packages')) {
            throw 'The staged update overlaps an optional package slot.'
        }
    }

    $liveSys = Join-Path $TargetDir $SysDirName
    $state = Join-Path $liveSys 'data\state'
    $managed = (Test-Path -LiteralPath (Join-Path $state 'package-registry.json')) -or
               (Test-Path -LiteralPath (Join-Path $state 'fixture-packs'))
    $versioned = $null -ne $Plan.PSObject.Properties['target_version'] -or
                 $null -ne $Plan.PSObject.Properties['current_version']
    if ($managed -or $versioned) {
        $current = Read-CoreVersion (Join-Path $liveSys 'core\version.json')
        $next = Read-CoreVersion (Join-Path $StagedDir '_sys\core\version.json')
        if ($null -eq $next -or ($managed -and $null -eq $current)) {
            throw 'Core version metadata is missing or unreadable.'
        }
        if ($versioned -and (($next -ne (ConvertTo-CoreVersion $Plan.target_version)) -or
            ($current -ne (ConvertTo-CoreVersion $Plan.current_version)))) {
            throw 'Core versions changed after the update was planned.'
        }
        if ($null -ne $current -and $next -le $current) {
            throw 'The staged core version must be newer than the installed core.'
        }
    }
} catch {
    Write-Journal 'REFUSED_UNSAFE_PLAN' $_.Exception.Message
    Write-Warning $_.Exception.Message
    exit 1
}

Write-Journal "IN_PROGRESS"

try {
    New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null
    
    foreach ($File in $StagedFiles) {
        $RelPath = $File.FullName.Substring($StagedDir.Length + 1)
        if ($SysDirName -ne "_sys" -and ($RelPath -like "_sys\*" -or $RelPath -like "_sys/*")) {
            $TargetRelPath = $SysDirName + $RelPath.Substring(4)
        } else {
            $TargetRelPath = $RelPath
        }
        $TargetPath = Join-Path $TargetDir $TargetRelPath
        if (Test-Path -LiteralPath $TargetPath -PathType Container) {
            throw "Candidate file conflicts with directory: $TargetRelPath"
        }
        if (Test-Path -LiteralPath $TargetPath -PathType Leaf) {
            $OriginalHashes[$TargetRelPath] = (Get-Sha256 $TargetPath)
            $BackupFilePath = Join-Path $BackupDir $TargetRelPath
            $BackupFileDir = Split-Path $BackupFilePath
            if (-not (Test-Path $BackupFileDir)) {
                New-Item -ItemType Directory -Force -Path $BackupFileDir | Out-Null
            }
            Copy-Item -LiteralPath $TargetPath -Destination $BackupFilePath -Force
            $BackedUpFiles += $TargetRelPath
        } else {
            $CreatedFiles += $TargetRelPath
        }
    }
    
    Write-Journal "IN_PROGRESS"
    $EngramExe = Join-Path $TargetDir "Engram.exe"
    if (Test-Path $EngramExe) {
        Rename-Item -Path $EngramExe -NewName "Engram.exe.old" -Force
        $ExeRenamed = $true
    }
    
    if ($SysDirName -ne "_sys") {
        Get-ChildItem -Path $StagedDir | Where-Object { $_.Name -ne "_sys" } | ForEach-Object {
            if ($_.PSIsContainer) {
                $destSubDir = Join-Path $TargetDir $_.Name
                if (-not (Test-Path $destSubDir)) {
                    New-Item -ItemType Directory -Force -Path $destSubDir | Out-Null
                }
                Copy-Item -Path (Join-Path $_.FullName "*") -Destination $destSubDir -Recurse -Force
            } else {
                Copy-Item -Path $_.FullName -Destination $TargetDir -Force
            }
        }
        $StagedSys = Join-Path $StagedDir "_sys"
        if (Test-Path $StagedSys) {
            $TargetSys = Join-Path $TargetDir $SysDirName
            if (-not (Test-Path $TargetSys)) {
                New-Item -ItemType Directory -Force -Path $TargetSys | Out-Null
            }
            Copy-Item -Path "$StagedSys\*" -Destination $TargetSys -Recurse -Force
        }
    } else {
        Copy-Item -Path "$StagedDir\*" -Destination $TargetDir -Recurse -Force
    }
    
    Write-Journal "COMPLETED"
} catch {
    Write-Journal "ROLLBACK_IN_PROGRESS"
    try {
        foreach ($RelPath in $CreatedFiles) {
            $CreatedPath = Join-Path $TargetDir $RelPath
            if (Test-Path -LiteralPath $CreatedPath -PathType Leaf) {
                Remove-Item -LiteralPath $CreatedPath -Force
            }
        }
        if ($ExeRenamed) {
            Move-Item -LiteralPath (Join-Path $TargetDir "Engram.exe.old") -Destination (Join-Path $TargetDir "Engram.exe") -Force
        }
        foreach ($RelPath in $BackedUpFiles) {
            Copy-Item -LiteralPath (Join-Path $BackupDir $RelPath) -Destination (Join-Path $TargetDir $RelPath) -Force
        }
        foreach ($RelPath in $OriginalHashes.Keys) {
            $Restored = Join-Path $TargetDir $RelPath
            if (-not (Test-Path -LiteralPath $Restored -PathType Leaf) -or
                (Get-Sha256 $Restored) -ne $OriginalHashes[$RelPath]) {
                throw "Rollback verification failed: $RelPath"
            }
        }
        foreach ($RelPath in $CreatedFiles) {
            if (Test-Path -LiteralPath (Join-Path $TargetDir $RelPath)) {
                throw "Rollback left candidate file: $RelPath"
            }
        }
        Write-Journal "FAILED_ROLLED_BACK"
    } catch {
        Write-Journal "FAILED_ROLLBACK_FAILED"
    }
    exit 1
}
exit 0
