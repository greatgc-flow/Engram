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
    if ($InventoryReady) { $journal.original_hashes = $OriginalHashes }
    if ($RollbackFailedPaths.Count) { $journal.rollback_failed_paths = $RollbackFailedPaths }
    $json = $journal | ConvertTo-Json
    # Publish the status and inventory together, including on an interrupted rerun.
    $journalTemp = "$JournalPath.tmp"
    for ($attempt = 0; ; $attempt++) {
        try {
            $json | Set-Content -LiteralPath $journalTemp -Encoding UTF8
            if (Test-Path -LiteralPath $JournalPath) {
                [IO.File]::Replace($journalTemp, $JournalPath, [NullString]::Value)
            } else {
                [IO.File]::Move($journalTemp, $JournalPath)
            }
            return
        } catch [System.IO.IOException] {
            if ($attempt -ge 2) { throw }
            Start-Sleep -Milliseconds 100
        }
    }
}

function Test-OriginalFile {
    param([string]$Path, [string]$RelativePath)
    return (Test-Path -LiteralPath $Path -PathType Leaf) -and
        (Get-Sha256 $Path) -eq $OriginalHashes[$RelativePath]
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
$RollbackFailedPaths = @()
$FailurePhase = $null
$InventoryReady = $false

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

    $previousJournal = $null
    if (Test-Path -LiteralPath $JournalPath -PathType Leaf) {
        $previousJournal = Get-Content -LiteralPath $JournalPath -Raw -Encoding UTF8 | ConvertFrom-Json
    }
    $Resuming = $null -ne $previousJournal -and $null -ne $previousJournal.PSObject.Properties['original_hashes']
    if ($Resuming) {
        foreach ($entry in $previousJournal.original_hashes.PSObject.Properties) {
            $OriginalHashes[$entry.Name] = $entry.Value
        }
        $CreatedFiles = @($previousJournal.created_files)
        $CreatedDirectories = @($previousJournal.created_directories)
        $InventoryReady = $true
        $stagedPaths = @($StagedFiles | ForEach-Object { Get-TargetRelativePath $_.FullName })
        $stagedDirectories = @($StagedItems | Where-Object PSIsContainer | ForEach-Object { Get-TargetRelativePath $_.FullName })
        $inventoriedPaths = @($OriginalHashes.Keys) + $CreatedFiles
        if ($inventoriedPaths.Count -ne $stagedPaths.Count -or
            @($inventoriedPaths | Where-Object { $_ -notin $stagedPaths }).Count -or
            @($CreatedDirectories | Where-Object { $_ -notin $stagedDirectories }).Count) {
            throw 'Staged paths changed after the update inventory was recorded.'
        }
    } elseif ((Test-Path -LiteralPath $BackupDir) -and
        (Get-ChildItem -LiteralPath $BackupDir -Force | Select-Object -First 1)) {
        throw 'Update backups already exist without an original inventory.'
    }

    $liveSys = Join-Path $TargetDir $SysDirName
    $state = Join-Path $liveSys 'data\state'
    $managed = (Test-Path -LiteralPath (Join-Path $state 'package-registry.json')) -or
               (Test-Path -LiteralPath (Join-Path $state 'fixture-packs'))
    $versioned = $null -ne $Plan.PSObject.Properties['target_version'] -or
                 $null -ne $Plan.PSObject.Properties['current_version']
    if ($managed -or $versioned) {
        $versionRel = Join-Path $SysDirName 'core\version.json'
        $versionPath = Join-Path $TargetDir $versionRel
        if ($OriginalHashes.ContainsKey($versionRel) -and -not (Test-OriginalFile $versionPath $versionRel)) {
            $versionPath = Join-Path $BackupDir $versionRel
            if (-not (Test-OriginalFile $versionPath $versionRel)) {
                throw 'The original core version metadata could not be verified.'
            }
        }
        $current = Read-CoreVersion $versionPath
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

try {
    $Phase = 'backup'
    if (-not $Resuming) {
        $CreatedDirectories = @(
            $StagedItems | Where-Object PSIsContainer | ForEach-Object {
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
                $OriginalHashes[$TargetRelPath] = Get-Sha256 $TargetPath
            } else {
                $CreatedFiles += $TargetRelPath
            }
        }
        $InventoryReady = $true
    }

    # Keep the original inventory before touching any backup or installed file.
    $Phase = 'inventory_journal'
    Write-Journal "IN_PROGRESS"
    $Phase = 'backup'
    New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null
    foreach ($TargetRelPath in $OriginalHashes.Keys) {
        if ($TargetRelPath -eq 'Engram.exe') { continue }
        $TargetPath = Join-Path $TargetDir $TargetRelPath
        $BackupFilePath = Join-Path $BackupDir $TargetRelPath
        if (Test-OriginalFile $BackupFilePath $TargetRelPath) { continue }
        if ($Resuming -and -not (Test-OriginalFile $TargetPath $TargetRelPath)) {
            throw "Original unavailable for backup: $TargetRelPath"
        }
        $BackupFileDir = Split-Path $BackupFilePath
        if (-not (Test-Path -LiteralPath $BackupFileDir)) {
            New-Item -ItemType Directory -Force -Path $BackupFileDir | Out-Null
        }
        Copy-Item -LiteralPath $TargetPath -Destination $BackupFilePath -Force
        if (-not (Test-OriginalFile $BackupFilePath $TargetRelPath)) {
            throw "Backup verification failed: $TargetRelPath"
        }
    }
    
    $Phase = 'launcher'
    if ($OriginalHashes.ContainsKey('Engram.exe')) {
        $launcher = Join-Path $TargetDir 'Engram.exe'
        $keptLauncher = Join-Path $BackupDir 'Engram.exe'
        if (-not (Test-OriginalFile $keptLauncher 'Engram.exe')) {
            if (-not (Test-OriginalFile $launcher 'Engram.exe')) {
                throw 'Original unavailable for backup: Engram.exe'
            }
            Move-Item -LiteralPath $launcher -Destination $keptLauncher -Force
        }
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
    $restoreOrder = @($OriginalHashes.Keys | Sort-Object { $_ -ne 'Engram.exe' }, { $_ })
    foreach ($RelPath in $restoreOrder) {
        try {
            $Restored = Join-Path $TargetDir $RelPath
            if (Test-OriginalFile $Restored $RelPath) { continue }
            $kept = Join-Path $BackupDir $RelPath
            if (-not (Test-OriginalFile $kept $RelPath)) {
                throw "Original backup unavailable: $RelPath"
            }
            Copy-Item -LiteralPath $kept -Destination $Restored -Force
            if (-not (Test-OriginalFile $Restored $RelPath)) {
                throw "Rollback verification failed: $RelPath"
            }
        } catch {
            $RollbackFailedPaths += $RelPath
        }
    }
    foreach ($RelPath in $CreatedFiles) {
        try {
            $CreatedPath = Join-Path $TargetDir $RelPath
            if (Test-Path -LiteralPath $CreatedPath -PathType Leaf) {
                Remove-Item -LiteralPath $CreatedPath -Force
            }
            if (Test-Path -LiteralPath $CreatedPath) {
                throw "Rollback left candidate file: $RelPath"
            }
        } catch {
            $RollbackFailedPaths += $RelPath
        }
    }
    foreach ($RelPath in ($CreatedDirectories | Sort-Object { ($_ -split '[\\/]').Count } -Descending)) {
        try {
            $CreatedPath = Join-Path $TargetDir $RelPath
            if (Test-Path -LiteralPath $CreatedPath -PathType Container) {
                [System.IO.Directory]::Delete($CreatedPath, $false)
            }
        } catch {
            $RollbackFailedPaths += $RelPath
        }
    }
    $Outcome = if ($RollbackFailedPaths.Count) { 'FAILED_ROLLBACK_FAILED' } else { 'FAILED_ROLLED_BACK' }
    Write-Journal $Outcome
    exit 1
}
exit 0
