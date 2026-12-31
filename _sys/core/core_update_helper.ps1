param (
    [string]$PlanPath,
    [string]$SysDirName = ""
)
$ErrorActionPreference = "Stop"

$Plan = Get-Content -LiteralPath $PlanPath -Raw | ConvertFrom-Json
$JournalPath = $Plan.journal_path
$ParentPID = $Plan.parent_pid
$StagedDir = $Plan.staged_dir
$TargetDir = [IO.Path]::GetFullPath($Plan.target_dir)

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

function Publish-Journal {
    param([string]$JournalPath, [string]$json)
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

function Write-Journal {
    param([string]$Status, [string]$Reason)
    $Record.status = $Status
    if ($Reason) { $Record.reason = $Reason }
    $json = $Record | ConvertTo-Json -Depth 5
    if ($AttemptDir) { Publish-Journal (Join-Path $AttemptDir 'journal.json') $json }
    Publish-Journal $JournalPath $json
}

function Read-Journal {
    param([string]$Path)
    $record = @{}
    $data = Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json
    if (-not $data.status) { throw 'Update journal has no status.' }
    foreach ($property in $data.PSObject.Properties) { $record[$property.Name] = $property.Value }
    foreach ($field in 'original_hashes', 'candidate_hashes') {
        $hashes = @{}
        if ($null -ne $record[$field]) {
            foreach ($entry in $record[$field].PSObject.Properties) { $hashes[$entry.Name] = $entry.Value }
            $record[$field] = $hashes
        }
    }
    return $record
}

function Get-InstalledHash {
    param([string]$Path)
    if (Test-Path -LiteralPath $Path -PathType Leaf) { Get-Sha256 $Path }
}

function Save-ChangedFile {
    param([string]$Path, [string]$RelativePath, [string]$Hash)
    if (-not $Hash -or $Hash -eq $Record.original_hashes[$RelativePath] -or
        ($Record.candidate_hashes -and $Hash -eq $Record.candidate_hashes[$RelativePath])) { return }
    $root = if ($AttemptDir) { $AttemptDir } else { Split-Path -LiteralPath $JournalPath }
    $name = Join-Path "edits-$([guid]::NewGuid().ToString('N'))" $RelativePath
    $copy = Join-Path $root $name
    [IO.Directory]::CreateDirectory((Split-Path -LiteralPath $copy)) | Out-Null
    Copy-Item -LiteralPath $Path -Destination $copy
    if ((Get-Sha256 $copy) -ne $Hash -or (Get-Sha256 $Path) -ne $Hash) {
        throw "Changed file could not be preserved: $RelativePath"
    }
    $Record.retained_paths = @($Record.retained_paths | Where-Object { $_ }) + $(if ($AttemptDir) { $name } else { $copy })
    Write-Journal $Record.status
    Write-Warning "Preserved changed file at $copy"
}

function Assert-RecoveryPath {
    param([string]$RelativePath)
    if ([IO.Path]::IsPathRooted($RelativePath) -or ($RelativePath -split '[\\/]' -contains '..')) {
        throw "Invalid path in update inventory: $RelativePath"
    }
    for ($item = $RelativePath; $item; $item = Split-Path -LiteralPath $item) {
        Assert-UnlinkedTarget (Join-Path $TargetDir $item) $RelativePath
    }
}

function Restore-Originals {
    $Record.rollback_failed_paths = @()
    $Record.status = 'ROLLBACK_IN_PROGRESS'
    try { Write-Journal $Record.status } catch { Write-Warning 'Could not record rollback progress.' }
    $paths = @($Record.original_hashes.Keys) + @($Record.created_files) |
        Sort-Object { $_ -ne 'Engram.exe' }, { $_ }
    foreach ($relative in $paths) {
        try {
            $path = Join-Path $TargetDir $relative
            Assert-RecoveryPath $relative
            if (Test-Path -LiteralPath $path -PathType Container) { throw 'File is now a directory.' }
            $hash = Get-InstalledHash $path
            $original = $Record.original_hashes[$relative]
            if ($hash -eq $original) { continue }
            if ($original) {
                $kept = Join-Path $BackupDir $relative
                if ((Get-InstalledHash $kept) -ne $original) { throw 'Original backup unavailable.' }
            }
            Save-ChangedFile $path $relative $hash
            if ($original) {
                [IO.Directory]::CreateDirectory((Split-Path -LiteralPath $path)) | Out-Null
                Copy-Item -LiteralPath $kept -Destination $path -Force
            } else {
                Remove-Item -LiteralPath $path -Force
            }
            if ((Get-InstalledHash $path) -ne $original) { throw 'Rollback verification failed.' }
        } catch {
            $Record.rollback_failed_paths += $relative
        }
    }
    foreach ($relative in ($Record.created_directories | Sort-Object Length -Descending)) {
        try {
            $path = Join-Path $TargetDir $relative
            Assert-RecoveryPath $relative
            if (Test-Path -LiteralPath $path -PathType Container) { [IO.Directory]::Delete($path, $false) }
        } catch {
            $Record.rollback_failed_paths += $relative
        }
    }
    if ($Record.rollback_failed_paths.Count) { Write-Journal 'FAILED_ROLLBACK_FAILED' }
    else { Write-Journal 'FAILED_ROLLED_BACK' }
}

function Recover-PreviousAttempt {
    param([string]$JournalPath)
    $AttemptDir = $null
    if (Test-Path -LiteralPath $JournalPath -PathType Leaf) {
        $VersionDir = Split-Path -LiteralPath $JournalPath
        $Record = Read-Journal $JournalPath
        if ($Record.attempt) {
            if ($Record.attempt -notmatch '^attempt-[0-9a-f]{16}$') { throw 'Invalid update attempt name.' }
            $AttemptDir = Join-Path $VersionDir $Record.attempt
            $attemptJournal = Join-Path $AttemptDir 'journal.json'
            if (Test-Path -LiteralPath $attemptJournal -PathType Leaf) {
                $published = $Record.status
                $Record = Read-Journal $attemptJournal
                if ($Record.status -in $ended -and $Record.status -ne $published) {
                    Publish-Journal $JournalPath ($Record | ConvertTo-Json -Depth 5)
                }
            } elseif ($Record.status -notin ($ended + 'PREPARING')) {
                throw 'Unfinished update attempt journal is missing.'
            }
            $BackupDir = Join-Path $AttemptDir 'backup'
        } else {
            $BackupDir = if ($JournalPath -eq $Plan.journal_path) { $Plan.backup_dir }
                         else { Join-Path $VersionDir 'backup' }
        }
        if ($Record.status -eq 'PREPARING') {
            [IO.Directory]::CreateDirectory($AttemptDir) | Out-Null
            Write-Journal 'FAILED_ROLLED_BACK'
        } elseif ($Record.status -notin $ended) {
            if ($null -eq $Record.original_hashes -or $Record.status -notin @(
                    'IN_PROGRESS', 'REPLACING', 'ROLLBACK_IN_PROGRESS', 'FAILED_ROLLBACK_FAILED')) {
                throw 'Unfinished update has no usable inventory. Its backups were left in place.'
            }
            Restore-Originals
            if ($Record.status -ne 'FAILED_ROLLED_BACK') { throw 'Core update rollback remains unfinished.' }
        }
        if (-not $AttemptDir -and $JournalPath -eq $Plan.journal_path) {
            Publish-Journal (Join-Path $VersionDir 'legacy-journal.json') ($Record | ConvertTo-Json -Depth 5)
        }
    }
}

$VersionDir = Split-Path -LiteralPath $JournalPath
$ended = @('COMPLETED', 'FAILED_ROLLED_BACK', 'REFUSED_UNSAFE_PLAN')
try {
    $LockPath = if ($Plan.lock_path) { $Plan.lock_path } else { "$JournalPath.lock" }
    $lock = [IO.File]::Open($LockPath, 'OpenOrCreate', 'ReadWrite', 'None')
    Assert-UnlinkedTarget $TargetDir '.'
    if ($Plan.lock_path) {
        foreach ($version in (Get-ChildItem -LiteralPath (Split-Path -LiteralPath $VersionDir) -Directory)) {
            Recover-PreviousAttempt (Join-Path $version.FullName 'journal.json')
        }
    } else {
        Recover-PreviousAttempt $JournalPath
    }

    $AttemptName = if ($Plan.attempt) { $Plan.attempt } else { "attempt-$([guid]::NewGuid().ToString('N').Substring(0, 16))" }
    if ($AttemptName -notmatch '^attempt-[0-9a-f]{16}$') { throw 'Invalid update attempt name.' }
    if (Test-Path -LiteralPath (Join-Path $VersionDir $AttemptName)) { throw 'Update attempt already exists.' }
    $Record = @{
        attempt = $AttemptName
        original_hashes = @{}; candidate_hashes = @{}
        created_files = @(); created_directories = @()
    }
    $AttemptDir = Join-Path $VersionDir $Record.attempt
    $BackupDir = Join-Path $AttemptDir 'backup'
    # Publish the pointer before creating its folder. A missing PREPARING folder has no live changes.
    $Record.status = 'PREPARING'
    Publish-Journal $JournalPath ($Record | ConvertTo-Json -Depth 5)
    [IO.Directory]::CreateDirectory($AttemptDir) | Out-Null
    Write-Journal 'PREPARING'

    $Phase = 'validate'
    $StagedFiles = [ordered]@{}
    foreach ($item in (Get-ChildItem -LiteralPath $StagedDir -Recurse -Force | Sort-Object { $_.FullName.Length })) {
        $relative = Get-TargetRelativePath $item.FullName
        $path = Join-Path $TargetDir $relative
        Assert-UnlinkedTarget $path $relative
        $parts = $relative -split '[\\/]'
        if ($parts.Length -ge 2 -and $parts[0] -in @('_sys', $SysDirName) -and
            $parts[1].TrimEnd(' ', '.') -in @('ai', 'contentflow', 'packages')) {
            throw 'The staged update overlaps an optional package slot.'
        }
        if (-not $item.PSIsContainer) { $StagedFiles.Add($relative, $item.FullName) }
        elseif (-not (Test-Path -LiteralPath $path)) { $Record.created_directories += $relative }
        elseif (-not (Test-Path -LiteralPath $path -PathType Container)) {
            throw "Candidate directory conflicts with file: $relative"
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

    $Phase = 'backup'
    foreach ($relative in $StagedFiles.Keys) {
        $path = Join-Path $TargetDir $relative
        if (Test-Path -LiteralPath $path -PathType Container) {
            throw "Candidate file conflicts with directory: $relative"
        }
        $Record.candidate_hashes[$relative] = Get-Sha256 $StagedFiles[$relative]
        $hash = Get-InstalledHash $path
        if (-not $hash) {
            $Record.created_files += $relative
        } else {
            $Record.original_hashes[$relative] = $hash
        }
    }
    Write-Journal 'PREPARING'
    foreach ($relative in $Record.original_hashes.Keys) {
        $path = Join-Path $TargetDir $relative
        $kept = Join-Path $BackupDir $relative
        [IO.Directory]::CreateDirectory((Split-Path -LiteralPath $kept)) | Out-Null
        Copy-Item -LiteralPath $path -Destination $kept
        if ((Get-Sha256 $kept) -ne $Record.original_hashes[$relative]) { throw "Backup verification failed: $relative" }
    }

    $Phase = 'inventory_journal'
    Write-Journal 'REPLACING'
    $Replacing = $true
    $Phase = 'replace'
    foreach ($relative in $Record.created_directories) {
        [IO.Directory]::CreateDirectory((Join-Path $TargetDir $relative)) | Out-Null
    }
    foreach ($relative in ($StagedFiles.Keys | Sort-Object { $_ -ne 'Engram.exe' }, { $_ })) {
        $path = Join-Path $TargetDir $relative
        Assert-RecoveryPath $relative
        if (Test-Path -LiteralPath $path -PathType Container) { throw "File is now a directory: $relative" }
        $hash = Get-InstalledHash $path
        Save-ChangedFile $path $relative $hash
        if ($relative -eq 'Engram.exe' -and $hash) {
            $Phase = 'launcher'
            Move-Item -LiteralPath $path -Destination (Join-Path $AttemptDir 'displaced-launcher')
            $Phase = 'replace'
        }
        Copy-Item -LiteralPath $StagedFiles[$relative] -Destination $path -Force
        if ((Get-Sha256 $path) -ne $Record.candidate_hashes[$relative]) {
            throw "Replacement verification failed: $relative"
        }
    }
    $Phase = 'commit_journal'
    Write-Journal 'COMPLETED'
} catch {
    if ($Phase) {
        $Record.failure_phase = $Phase
        $Record.failure_code = $_.Exception.HResult
        if ($Replacing) { Restore-Originals }
        elseif ($Phase -eq 'validate') { Write-Journal 'REFUSED_UNSAFE_PLAN' $_.Exception.Message }
        else { Write-Journal 'FAILED_ROLLED_BACK' }
    } else {
        Write-Warning $_.Exception.Message
    }
    exit 1
} finally {
    if ($lock) { $lock.Dispose() }
}
exit 0
