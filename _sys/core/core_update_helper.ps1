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
    $journal = @{
        status = $Status
        created_files = @($CreatedFiles)
        created_directories = @($CreatedDirectories)
    }
    if ($Reason) { $journal.reason = $Reason }
    if ($FailurePhase) {
        $journal.failure_phase = $FailurePhase
        $journal.failure_code = $FailureCode
    }
    $json = $journal | ConvertTo-Json
    # A short-lived journal reader must not force a second file replacement.
    for ($attempt = 0; ; $attempt++) {
        try {
            $json | Set-Content -LiteralPath $JournalPath -Encoding UTF8
            return
        } catch [System.IO.IOException] {
            if ($attempt -ge 2) { throw }
            Start-Sleep -Milliseconds 100
        }
    }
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

function Get-TargetRelativePath {
    param([string]$StagedPath)
    $relative = $StagedPath.Substring($StagedDir.Length + 1)
    if ($SysDirName -ne "_sys" -and
        ($relative -eq "_sys" -or $relative -like "_sys\*" -or $relative -like "_sys/*")) {
        return $SysDirName + $relative.Substring(4)
    }
    return $relative
}

function Assert-UnlinkedTarget {
    param([string]$Path, [string]$RelativePath)
    $item = Get-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
    if ($item -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -and
        $item.LinkType -in @('SymbolicLink', 'Junction')) {
        throw "Candidate path overlaps an installed link: $RelativePath"
    }
}

$CreatedFiles = @()
$CreatedDirectories = @()
$OriginalHashes = @{}
$BackedUpFiles = @()
$FailurePhase = $null

# Recheck independently after the parent exits and before touching the live tree.
try {
    $StagedItems = @(Get-ChildItem -LiteralPath $StagedDir -Recurse -Force)
    $StagedFiles = @($StagedItems | Where-Object { -not $_.PSIsContainer })
    Assert-UnlinkedTarget $TargetDir '.'
    foreach ($item in ($StagedItems | Sort-Object { $_.FullName.Length })) {
        $relative = Get-TargetRelativePath $item.FullName
        Assert-UnlinkedTarget (Join-Path $TargetDir $relative) $relative
    }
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
    $Phase = 'backup'
    New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null
    
    $CreatedDirectories = @(
        Get-ChildItem -LiteralPath $StagedDir -Recurse -Directory -Force | ForEach-Object {
            $relative = Get-TargetRelativePath $_.FullName
            if (-not (Test-Path -LiteralPath (Join-Path $TargetDir $relative))) {
                $relative
            }
        }
    )
    foreach ($File in $StagedFiles) {
        $TargetRelPath = Get-TargetRelativePath $File.FullName
        $TargetPath = Join-Path $TargetDir $TargetRelPath
        if (Test-Path -LiteralPath $TargetPath -PathType Container) {
            throw "Candidate file conflicts with directory: $TargetRelPath"
        }
        if (Test-Path -LiteralPath $TargetPath -PathType Leaf) {
            $OriginalHashes[$TargetRelPath] = (Get-Sha256 $TargetPath)
            if ($TargetRelPath -eq 'Engram.exe') { continue }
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
    
    $Phase = 'inventory_journal'
    Write-Journal "IN_PROGRESS"
    $Phase = 'launcher'
    if ($OriginalHashes.ContainsKey('Engram.exe')) {
        Move-Item -LiteralPath (Join-Path $TargetDir 'Engram.exe') -Destination (Join-Path $BackupDir 'Engram.exe') -Force
        $BackedUpFiles += 'Engram.exe'
    }
    
    $Phase = 'replace'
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
    
    $Phase = 'commit_journal'
    Write-Journal "COMPLETED"
} catch {
    $FailurePhase = $Phase
    $FailureCode = $_.Exception.HResult
    # Losing the progress marker must never prevent restoration of user files.
    try {
        Write-Journal "ROLLBACK_IN_PROGRESS"
    } catch {
        Write-Warning 'Could not record rollback progress. Continuing restoration.'
    }
    try {
        # Before replacement, only backup copies were written. A failed launcher
        # move leaves the original in place, so verify it without replaying copies.
        $ReplacementStarted = $Phase -in @('replace', 'commit_journal')
        if ($ReplacementStarted) {
            foreach ($RelPath in $CreatedFiles) {
                $CreatedPath = Join-Path $TargetDir $RelPath
                if (Test-Path -LiteralPath $CreatedPath -PathType Leaf) {
                    Remove-Item -LiteralPath $CreatedPath -Force
                }
            }
            foreach ($RelPath in $BackedUpFiles) {
                Copy-Item -LiteralPath (Join-Path $BackupDir $RelPath) -Destination (Join-Path $TargetDir $RelPath) -Force
            }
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
        if ($ReplacementStarted) {
            foreach ($RelPath in ($CreatedDirectories | Sort-Object { ($_ -split '[\\/]').Count } -Descending)) {
                $CreatedPath = Join-Path $TargetDir $RelPath
                if ((Test-Path -LiteralPath $CreatedPath -PathType Container) -and
                    -not (Get-ChildItem -LiteralPath $CreatedPath -Force | Select-Object -First 1)) {
                    [System.IO.Directory]::Delete($CreatedPath, $false)
                }
            }
        }
        $Outcome = 'FAILED_ROLLED_BACK'
    } catch {
        $Outcome = 'FAILED_ROLLBACK_FAILED'
    }
    Write-Journal $Outcome
    exit 1
}
exit 0
