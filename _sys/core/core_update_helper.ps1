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
    if ($RetainedPaths.Count) { $journal.retained_paths = $RetainedPaths }
    if ($RollbackFailedPaths.Count) { $journal.rollback_failed_paths = $RollbackFailedPaths }
    $json = $journal | ConvertTo-Json
    # Publish the status and inventory together, including on an interrupted rerun.
    $journalTemp = "$JournalPath.tmp"
    for ($attempt = 0; ; $attempt++) {
        try {
            $json | Set-Content -LiteralPath $journalTemp -Encoding UTF8
            if (Test-Path -LiteralPath $JournalPath) {
                try {
                    [IO.File]::Replace($journalTemp, $JournalPath, [NullString]::Value)
                } catch [System.IO.IOException] {
                    $errorCode = $_.Exception.GetBaseException().HResult -band 0xffff
                    if ($env:OS -ne 'Windows_NT' -or $errorCode -notin @(1, 50)) { throw }
                    Move-JournalOverExisting $journalTemp $JournalPath
                }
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

function Move-JournalOverExisting {
    param([string]$Source, [string]$Destination)
    if (-not ('Engram.CoreUpdateJournal' -as [type])) {
        Add-Type -Namespace Engram -Name CoreUpdateJournal -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("kernel32.dll", CharSet = System.Runtime.InteropServices.CharSet.Unicode, SetLastError = true)]
private static extern bool MoveFileEx(string source, string destination, int flags);
public static void Publish(string source, string destination) {
    const int replaceExisting = 1;
    const int writeThrough = 8;
    if (!MoveFileEx(source, destination, replaceExisting | writeThrough)) {
        int error = System.Runtime.InteropServices.Marshal.GetLastWin32Error();
        throw new System.IO.IOException(new System.ComponentModel.Win32Exception(error).Message,
                                        unchecked((int)0x80070000) | error);
    }
}
'@
    }
    [Engram.CoreUpdateJournal]::Publish($Source, $Destination)
}

function Test-OriginalFile {
    param([string]$Path, [string]$RelativePath)
    return (Test-Path -LiteralPath $Path -PathType Leaf) -and
        (Get-Sha256 $Path) -eq $OriginalHashes[$RelativePath]
}

function Save-ChangedFile {
    param([string]$Path, [string]$RelativePath, [string]$Candidate, [string]$JournalStatus)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return }
    $hash = Get-Sha256 $Path
    if ($hash -eq $OriginalHashes[$RelativePath] -or
        ($Candidate -and $hash -eq (Get-Sha256 $Candidate))) { return }
    $copy = Join-Path $EditBackupDir $RelativePath
    if (Test-Path -LiteralPath $copy) {
        if ((Get-Sha256 $copy) -eq $hash) { return }
        $copy = Join-Path "$BackupDir.edits-$([guid]::NewGuid().ToString('N'))" $RelativePath
    }
    [IO.Directory]::CreateDirectory((Split-Path -LiteralPath $copy)) | Out-Null
    Copy-Item -LiteralPath $Path -Destination $copy
    if ((Get-Sha256 $copy) -ne $hash -or (Get-Sha256 $Path) -ne $hash) {
        throw "Changed file could not be preserved: $RelativePath"
    }
    $RetainedPaths.Add($copy)
    if ($JournalStatus) { Write-Journal $JournalStatus }
    Write-Warning "Preserved changed file at $copy"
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
$StagedByPath = @{}
$RetainedPaths = [Collections.Generic.List[string]]::new()
$EditBackupDir = "$BackupDir.edits-$([guid]::NewGuid().ToString('N'))"
$FailurePhase = $null
$InventoryReady = $false
$PreviousJournalReadable = $false
$Resuming = $false

# Recheck independently after the parent exits and before touching the live tree.
try {
    $previousJournal = $null
    if (Test-Path -LiteralPath $JournalPath -PathType Leaf) {
        $previousJournal = Get-Content -LiteralPath $JournalPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($null -eq $previousJournal -or -not $previousJournal.status) {
            throw 'Update journal has no status.'
        }
    }
    $PreviousJournalReadable = $true
    $Resuming = $null -ne $previousJournal -and $previousJournal.status -in @(
        'IN_PROGRESS', 'ROLLBACK_IN_PROGRESS', 'FAILED_ROLLBACK_FAILED'
    )

    $StagedItems = @(Get-ChildItem -LiteralPath $StagedDir -Recurse -Force)
    $StagedFiles = @($StagedItems | Where-Object { -not $_.PSIsContainer })
    Assert-UnlinkedTarget $TargetDir '.'
    foreach ($item in ($StagedItems | Sort-Object { $_.FullName.Length })) {
        $relative = Get-TargetRelativePath $item.FullName
        Assert-UnlinkedTarget (Join-Path $TargetDir $relative) $relative
    }
    foreach ($File in $StagedFiles) {
        $relative = Get-TargetRelativePath $File.FullName
        $StagedByPath[$relative] = $File.FullName
        if ($Resuming -and (Test-Path -LiteralPath (Join-Path $TargetDir $relative) -PathType Container)) {
            throw "Candidate file conflicts with directory: $relative"
        }
        $parts = $File.FullName.Substring($StagedDir.Length + 1) -split '[\\/]'
        if ($parts.Length -ge 2 -and $parts[0] -in @('_sys', $SysDirName) -and
            $parts[1].TrimEnd(' ', '.') -in @('ai', 'contentflow', 'packages')) {
            throw 'The staged update overlaps an optional package slot.'
        }
    }

    if ($Resuming) {
        if ($null -eq $previousJournal.original_hashes) {
            throw 'Unfinished update has no original inventory. Its backups were left in place.'
        }
        foreach ($entry in $previousJournal.original_hashes.PSObject.Properties) {
            $OriginalHashes[$entry.Name] = $entry.Value
        }
        $CreatedFiles = @($previousJournal.created_files)
        $CreatedDirectories = @($previousJournal.created_directories)
        foreach ($path in $previousJournal.retained_paths) { $RetainedPaths.Add($path) }
        $InventoryReady = $true
        $stagedPaths = @($StagedFiles | ForEach-Object { Get-TargetRelativePath $_.FullName })
        $stagedDirectories = @($StagedItems | Where-Object PSIsContainer | ForEach-Object { Get-TargetRelativePath $_.FullName })
        $inventoriedPaths = @($OriginalHashes.Keys) + $CreatedFiles
        if ($inventoriedPaths.Count -ne $stagedPaths.Count -or
            @($inventoriedPaths | Where-Object { $_ -notin $stagedPaths }).Count -or
            @($CreatedDirectories | Where-Object { $_ -notin $stagedDirectories }).Count) {
            throw 'Staged paths changed after the update inventory was recorded.'
        }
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
    if ($PreviousJournalReadable -and -not $Resuming) {
        Write-Journal 'REFUSED_UNSAFE_PLAN' $_.Exception.Message
    }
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
        if (Test-Path -LiteralPath $BackupDir) {
            $history = "$BackupDir.history-$([guid]::NewGuid().ToString('N'))"
            [IO.Directory]::Move($BackupDir, $history)
            $RetainedPaths.Add($history)
            Write-Warning "Preserved earlier update backup at $history"
        }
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
        if (-not (Test-OriginalFile $TargetPath $TargetRelPath)) {
            throw "Original unavailable for backup: $TargetRelPath"
        }
        $BackupFileDir = Split-Path $BackupFilePath
        if (-not (Test-Path -LiteralPath $BackupFileDir)) {
            New-Item -ItemType Directory -Force -Path $BackupFileDir | Out-Null
        }
        Save-ChangedFile $BackupFilePath $TargetRelPath -JournalStatus 'IN_PROGRESS'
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
            Save-ChangedFile $keptLauncher 'Engram.exe' -JournalStatus 'IN_PROGRESS'
            Move-Item -LiteralPath $launcher -Destination $keptLauncher -Force
        }
    }
    
    $Phase = 'replace'
    if ($Resuming) {
        foreach ($relative in $StagedByPath.Keys) {
            Save-ChangedFile (Join-Path $TargetDir $relative) $relative $StagedByPath[$relative]
        }
        if ($RetainedPaths.Count) { Write-Journal 'IN_PROGRESS' }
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
    
    $Phase = 'commit_journal'
    Write-Journal "COMPLETED"
} catch {
    $FailurePhase = $Phase
    $FailureCode = $_.Exception.HResult
    if ($Phase -in @('inventory_journal', 'backup') -and -not $Resuming) {
        Write-Journal 'FAILED_ROLLED_BACK'
        exit 1
    }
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
            Save-ChangedFile $Restored $RelPath $StagedByPath[$RelPath] 'ROLLBACK_IN_PROGRESS'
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
                Save-ChangedFile $CreatedPath $RelPath $StagedByPath[$RelPath] 'ROLLBACK_IN_PROGRESS'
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
