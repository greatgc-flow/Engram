param(
    [Parameter(Mandatory=$true)]
    [string]$PlanPath
)

$ErrorActionPreference = "Continue"

if (-not (Test-Path -LiteralPath $PlanPath)) {
    Write-Error "Plan file not found: $PlanPath"
    exit 1
}

$plan = Get-Content -LiteralPath $PlanPath -Raw -Encoding utf8 | ConvertFrom-Json
$journalPath = $plan.journal_path
$parentPid = $plan.parent_pid
$targets = $plan.targets
$baseDir = $plan.base_dir
$sysDir = $plan.sys_dir

function Update-Journal {
    param(
        [string]$Status,
        [string]$Step,
        [bool]$ErrorRecoverable = $false,
        [string[]]$Remaining = @()
    )
    if (Test-Path -LiteralPath $journalPath) {
        try {
            $j = Get-Content -LiteralPath $journalPath -Raw -Encoding utf8 | ConvertFrom-Json
            $j.status = $Status
            if ($Step -and ($j.steps -notcontains $Step)) {
                $j.steps += $Step
            }
            if ($ErrorRecoverable) {
                $j.error_recoverable = $true
            }
            if ($Remaining.Count -gt 0) {
                $j | Add-Member -NotePropertyName "remaining_targets" -NotePropertyValue $Remaining -Force
            }
            $jsonStr = $j | ConvertTo-Json -Depth 10
            $utf8NoBom = New-Object System.Text.UTF8Encoding $false
            [System.IO.File]::WriteAllText($journalPath, $jsonStr, $utf8NoBom)
        } catch {
            Write-Warning "Failed to update journal: $_"
        }
    }
}

# 1. Wait for parent process (30s timeout -> FAILED_FATAL)
if ($parentPid) {
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    while ($sw.Elapsed.TotalSeconds -lt 30) {
        $p = Get-Process -Id $parentPid -ErrorAction SilentlyContinue
        if (-not $p) { break }
        Start-Sleep -Milliseconds 500
    }
    $p = Get-Process -Id $parentPid -ErrorAction SilentlyContinue
    if ($p) {
        Update-Journal -Status "FAILED_FATAL" -Step "directory_purge_timeout"
        exit 1
    }
}

function Test-RecoveryMarker {
    param([string[]]$Paths)
    if (-not $sysDir) { return $false }
    foreach ($relative in $Paths) {
        try {
            $null = Get-Item -LiteralPath (Join-Path $sysDir $relative) -Force -ErrorAction Stop
        } catch [System.Management.Automation.ItemNotFoundException] {
            continue
        } catch {
            Write-Warning 'Could not verify managed recovery state.'
        }
        return $true
    }
    return $false
}

# Recheck both kinds of recovery state after the parent exits.
if (Test-RecoveryMarker @('data\state\package-registry.json', 'data\state\fixture-packs')) {
    Update-Journal -Status 'FAILED_RECOVERABLE' -Step 'package_recovery_guard' -ErrorRecoverable $true
    Write-Warning ("Optional package recovery state blocks uninstall. " +
        "Run 'engram pack remove NAME' for each installed pack and keep or back up its data. " +
        "Retained package state still blocks whole-core uninstall.")
    exit 1
}

$keepPython = Test-RecoveryMarker @('data\state\python-registry.json', 'env\python-versions', 'env\python-envs', 'AI\apps')
if ($keepPython) {
    $protected = @((Join-Path $sysDir 'env'), (Join-Path $sysDir 'data'))
    foreach ($target in $targets) {
        $full = [System.IO.Path]::GetFullPath($target).TrimEnd('\')
        if ($full -in $protected) {
            Update-Journal -Status 'FAILED_RECOVERABLE' -Step 'python_recovery_guard' -ErrorRecoverable $true
            Write-Warning 'Managed Python recovery state changed the removal plan. Review a fresh plan.'
            exit 1
        }
    }
}

# 2. Re-run link guard and remove targets
#
# File reparse points are expected in some Python 3.14 virtual environments
# (DLL/PYD/ZIP/EXE shims). Removing one deletes the directory entry itself and
# never traverses its target, so only directory links that escape the planned
# removal roots are unsafe.
$directoryRoots = @()
foreach ($plannedTarget in $targets) {
    if (Test-Path -LiteralPath $plannedTarget -PathType Container) {
        try {
            $directoryRoots += [System.IO.Path]::GetFullPath($plannedTarget).TrimEnd('\')
        } catch { }
    }
}

function Test-WithinRemovalRoots {
    param([string]$Candidate)
    if (-not $Candidate) { return $false }
    try { $full = [System.IO.Path]::GetFullPath($Candidate).TrimEnd('\') }
    catch { return $false }
    foreach ($root in $directoryRoots) {
        if ($full.Equals($root, [System.StringComparison]::OrdinalIgnoreCase) -or
            $full.StartsWith($root + '\', [System.StringComparison]::OrdinalIgnoreCase)) {
            return $true
        }
    }
    return $false
}

function Get-ReparseDestination {
    param($Item)
    $raw = $Item.Target
    if ($raw -is [System.Array]) { $raw = $raw | Select-Object -First 1 }
    if ([string]::IsNullOrWhiteSpace([string]$raw)) { return $null }
    try {
        if ([System.IO.Path]::IsPathRooted([string]$raw)) {
            return [System.IO.Path]::GetFullPath([string]$raw)
        }
        return [System.IO.Path]::GetFullPath((Join-Path $Item.DirectoryName ([string]$raw)))
    } catch {
        return $null
    }
}

$skippedTargets = @()
foreach ($target in $targets) {
    if (-not (Test-Path -LiteralPath $target)) {
        continue
    }

    # Check if target itself or anything under it is an unsafe directory
    # reparse point. File reparse points are intentionally allowed.
    $unsafeReparse = $false
    try {
        $item = Get-Item -LiteralPath $target -Force -ErrorAction SilentlyContinue
        if ($item -and $item.PSIsContainer -and
            ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
            $destination = Get-ReparseDestination $item
            if (-not (Test-WithinRemovalRoots $destination)) {
                $unsafeReparse = $true
            }
        } elseif (Test-Path -LiteralPath $target -PathType Container) {
            $reparseItems = Get-ChildItem -LiteralPath $target -Recurse -Force -Attributes ReparsePoint -ErrorAction SilentlyContinue
            foreach ($reparseItem in $reparseItems) {
                if (-not $reparseItem.PSIsContainer) { continue }
                $destination = Get-ReparseDestination $reparseItem
                if (-not (Test-WithinRemovalRoots $destination)) {
                    $unsafeReparse = $true
                    break
                }
            }
        }
    } catch {
        # A directory-link inspection error cannot be proven safe.
        $unsafeReparse = $true
    }

    if ($unsafeReparse) {
        Write-Warning "Skipping target containing external or unverifiable directory link: $target"
        $skippedTargets += $target
        continue
    }

    try {
        Remove-Item -LiteralPath $target -Recurse -Force -ErrorAction SilentlyContinue
    } catch {
        Write-Warning "Failed to remove target $target : $_"
    }
}

# 3. Prune empty directories under sys_dir bottom-up
if (-not $keepPython -and $sysDir -and (Test-Path -LiteralPath $sysDir -PathType Container)) {
    Get-ChildItem -LiteralPath $sysDir -Recurse -Directory -Force -ErrorAction SilentlyContinue |
        Sort-Object -Property { $_.FullName.Length } -Descending |
        ForEach-Object {
            $sub = $_.FullName
            if ((Get-ChildItem -LiteralPath $sub -Force -ErrorAction SilentlyContinue | Measure-Object).Count -eq 0) {
                Remove-Item -LiteralPath $sub -Force -ErrorAction SilentlyContinue
            }
        }
    if ((Get-ChildItem -LiteralPath $sysDir -Force -ErrorAction SilentlyContinue | Measure-Object).Count -eq 0) {
        Remove-Item -LiteralPath $sysDir -Force -ErrorAction SilentlyContinue
    }
}

# 4. Remove base_dir only if it is completely empty
if ($baseDir -and (Test-Path -LiteralPath $baseDir -PathType Container)) {
    if ((Get-ChildItem -LiteralPath $baseDir -Force -ErrorAction SilentlyContinue | Measure-Object).Count -eq 0) {
        Remove-Item -LiteralPath $baseDir -Force -ErrorAction SilentlyContinue
    }
}

# 5. Check remaining targets and update journal
$remaining = @()
foreach ($target in $targets) {
    if (Test-Path -LiteralPath $target) {
        $remaining += $target
    }
}

if ($remaining.Count -eq 0 -and $skippedTargets.Count -eq 0) {
    Update-Journal -Status "COMPLETED" -Step "directory_purge"
    exit 0
} else {
    $allRemaining = @($remaining) + @($skippedTargets)
    Update-Journal -Status "FAILED_RECOVERABLE" -Step "directory_purge" -ErrorRecoverable $true -Remaining $allRemaining
    exit 1
}
