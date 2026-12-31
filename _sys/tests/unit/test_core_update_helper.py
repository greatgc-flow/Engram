import json
import hashlib
import subprocess
import os
from pathlib import Path
import pytest
from _sys.core.root import find_root


@pytest.mark.skipif(os.name != "nt", reason="native Windows detached helper")
@pytest.mark.parametrize(("name", "staged_version", "current_version", "slot_overlay", "allowed"), [
    ("_sys", "3.11.13", "3.11.14", False, False),
    ("_sys", "3.11.14", "3.11.14", False, False),
    ("renamed_system", None, "3.11.14", False, False),
    ("renamed_system", "3.11.15", "3.11.14", True, False),
    ("renamed_system", "3.11.15", "3.11.15", False, False),
    ("renamed_system", "3.11.15", "3.11.14", False, True),
    ("_sys", "3.11.15", "3.11.14", "file link", False),
    ("renamed_system", "3.11.15", "3.11.14", "directory link", False),
])
def test_managed_core_update_helper_rechecks_handoff(tmp_path, name, staged_version, current_version,
                                                    slot_overlay, allowed):
    target, staged = tmp_path / "target", tmp_path / "staged"
    live = target / name
    (live / "core").mkdir(parents=True)
    installed = live / "core/version.json"
    installed.write_text(json.dumps({"version": current_version}), encoding="utf-8")
    launcher = target / "Engram.exe"
    launcher.write_bytes(b"original launcher")
    marker = live / "data/state/fixture-packs/gamma/package.json"
    marker.parent.mkdir(parents=True)
    marker.write_bytes(b"synthetic recovery state")
    workspace = live / "ContentFlow/workspaces/fixture.txt"
    workspace.parent.mkdir(parents=True)
    workspace.write_bytes(b"original workspace bytes")
    (staged / "_sys/core").mkdir(parents=True)
    (staged / "Engram.exe").write_bytes(b"candidate launcher")
    if staged_version:
        (staged / "_sys/core/version.json").write_text(json.dumps({"version": staged_version}),
                                                        encoding="utf-8")
    if slot_overlay in ("file link", "directory link"):
        # Overlap an unrelated target with a symlink at the payload leaf or an ancestor.
        folder = tmp_path / "original"
        folder.mkdir()
        original = folder / "version.json"
        installed.rename(original)
        link = installed if slot_overlay == "file link" else installed.parent
        if link == installed.parent:
            link.rmdir()
        try:
            link.symlink_to(original if link == installed else folder, target_is_directory=link != installed)
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
            pytest.skip("account cannot create symlinks")
    elif slot_overlay:
        foreign = staged / "_sys/cOnTeNtFlOw/workspaces/fixture.txt"
        foreign.parent.mkdir(parents=True)
        foreign.write_bytes(b"unexpected package bytes")
    journal, plan, backup = (tmp_path / n for n in ("journal.json", "plan.json", "backup"))
    plan.write_text(json.dumps({"target_dir": str(target), "staged_dir": str(staged),
                                "backup_dir": str(backup), "journal_path": str(journal),
                                "parent_pid": 999999, "sys_dir_name": name,
                                "current_version": "3.11.14", "target_version": staged_version or "3.11.15"}),
                    encoding="utf-8")
    baseline = {p.relative_to(target): p.read_bytes() for p in target.rglob("*") if p.is_file()}
    helper = find_root(__file__) / "core/core_update_helper.ps1"
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                             "-File", str(helper), "-PlanPath", str(plan)],
                            capture_output=True, timeout=25)
    receipt = json.loads(journal.read_text(encoding="utf-8-sig"))
    if allowed:
        assert result.returncode == 0, result.stdout + result.stderr
        assert receipt["status"] == "COMPLETED"
        assert json.loads(installed.read_text(encoding="utf-8"))["version"] == staged_version
    else:
        assert result.returncode == 1, result.stdout + result.stderr
        assert receipt["status"] == "REFUSED_UNSAFE_PLAN"
        assert {p.relative_to(target): p.read_bytes() for p in target.rglob("*") if p.is_file()} == baseline
        assert not backup.exists()
    assert marker.read_bytes() == b"synthetic recovery state"
    assert workspace.read_bytes() == b"original workspace bytes"

def test_core_update_helper_rollback_byte_identical(tmp_path):
    sys_dir = find_root(__file__)
    ps1_path = sys_dir / "core" / "core_update_helper.ps1"
    
    target_dir = tmp_path / "target"
    target_dir.mkdir()
    staged_dir = tmp_path / "staged"
    staged_dir.mkdir()
    backup_dir = tmp_path / "backup"
    
    journal_path = tmp_path / "journal.json"
    
    # Original target files
    exe_path = target_dir / "Engram.exe"
    exe_path.write_bytes(b"ORIGINAL EXE")
    
    file1_path = target_dir / "file1.txt"
    file1_path.write_bytes(b"ORIGINAL CONTENT 1")
    
    locked_path = target_dir / "locked.txt"
    locked_path.mkdir()
    (locked_path / "dummy").write_text("dummy")
    
    # Staged update files
    (staged_dir / "Engram.exe").write_bytes(b"NEW EXE")
    (staged_dir / "file1.txt").write_bytes(b"NEW CONTENT 1")
    (staged_dir / "locked.txt").write_bytes(b"NEW LOCKED")
    
    plan = {
        "target_dir": str(target_dir),
        "staged_dir": str(staged_dir),
        "backup_dir": str(backup_dir),
        "journal_path": str(journal_path),
        "parent_pid": 999999 # dummy
    }
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan))
    
    cmd = f"& '{ps1_path}' -PlanPath '{plan_path}'"
    cp = subprocess.run([
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-Command",
        cmd
    ], capture_output=True)
        
    assert cp.returncode == 1
    
    journal = json.loads(journal_path.read_text(encoding="utf-8-sig"))
    assert journal["status"] == "FAILED_ROLLED_BACK"
    
    assert (target_dir / "Engram.exe").read_bytes() == b"ORIGINAL EXE"
    assert (target_dir / "file1.txt").read_bytes() == b"ORIGINAL CONTENT 1"
    assert (target_dir / "locked.txt").is_dir()
    assert not (target_dir / "Engram.exe.old").exists()


def test_core_update_helper_renamed_sys_dir_success(tmp_path):
    sys_dir = find_root(__file__)
    ps1_path = sys_dir / "core" / "core_update_helper.ps1"

    target_dir = tmp_path / "target"
    target_dir.mkdir()
    staged_dir = tmp_path / "staged"
    staged_dir.mkdir()
    backup_dir = tmp_path / "backup"
    journal_path = tmp_path / "journal.json"

    # Original target files with renamed sys dir
    exe_path = target_dir / "Engram.exe"
    exe_path.write_bytes(b"ORIGINAL EXE")
    readme_path = target_dir / "README.md"
    readme_path.write_bytes(b"ORIGINAL README")

    custom_sys = target_dir / "my_custom_sys"
    (custom_sys / "core").mkdir(parents=True)
    (custom_sys / "core" / "version.json").write_text('{"version": "1.0.0"}', encoding="utf-8")
    (custom_sys / "local.config.bat").write_text("set CUSTOM=1", encoding="utf-8")

    # Staged update files (always literally _sys per packaging convention)
    (staged_dir / "Engram.exe").write_bytes(b"NEW EXE")
    (staged_dir / "README.md").write_bytes(b"NEW README")
    staged_sys = staged_dir / "_sys"
    (staged_sys / "core").mkdir(parents=True)
    (staged_sys / "core" / "version.json").write_text('{"version": "2.0.0"}', encoding="utf-8")
    (staged_sys / "core" / "new_feature.py").write_text("# new feature", encoding="utf-8")

    plan = {
        "target_dir": str(target_dir),
        "staged_dir": str(staged_dir),
        "backup_dir": str(backup_dir),
        "journal_path": str(journal_path),
        "parent_pid": 999999,  # dummy
        "sys_dir_name": "my_custom_sys",
    }
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")

    cmd = f"& '{ps1_path}' -PlanPath '{plan_path}'"
    cp = subprocess.run([
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-Command",
        cmd,
    ], capture_output=True, text=True, encoding="utf-8", errors="replace")

    assert cp.returncode == 0, f"PowerShell failed with: {cp.stderr}"

    journal = json.loads(journal_path.read_text(encoding="utf-8-sig"))
    assert journal["status"] == "COMPLETED"

    # Root files updated
    assert (target_dir / "Engram.exe").read_bytes() == b"NEW EXE"
    assert (target_dir / "README.md").read_bytes() == b"NEW README"
    assert not (target_dir / "Engram.exe.old").exists()
    assert (journal_path.parent / journal["attempt"] / "backup/Engram.exe").read_bytes() == b"ORIGINAL EXE"

    # Remapped sys content updated inside my_custom_sys
    assert (custom_sys / "core" / "version.json").read_text(encoding="utf-8") == '{"version": "2.0.0"}'
    assert (custom_sys / "core" / "new_feature.py").read_text(encoding="utf-8") == "# new feature"
    assert (custom_sys / "local.config.bat").read_text(encoding="utf-8") == "set CUSTOM=1"

    # CRITICAL: No duplicate _sys directory created at root
    assert not (target_dir / "_sys").exists()


def test_core_update_helper_renamed_sys_dir_rollback(tmp_path):
    sys_dir = find_root(__file__)
    ps1_path = sys_dir / "core" / "core_update_helper.ps1"

    target_dir = tmp_path / "target"
    target_dir.mkdir()
    staged_dir = tmp_path / "staged"
    staged_dir.mkdir()
    backup_dir = tmp_path / "backup"
    journal_path = tmp_path / "journal.json"

    # Original target files
    (target_dir / "Engram.exe").write_bytes(b"ORIGINAL EXE")
    custom_sys = target_dir / "my_custom_sys"
    (custom_sys / "core").mkdir(parents=True)
    (custom_sys / "core" / "layout.py").write_text("# original layout", encoding="utf-8")

    # Staged update files
    (staged_dir / "Engram.exe").write_bytes(b"NEW EXE")
    staged_sys = staged_dir / "_sys"
    (staged_sys / "core").mkdir(parents=True)
    (staged_sys / "core" / "layout.py").write_text("# new layout", encoding="utf-8")

    # Introduce a conflict that causes Copy-Item to fail:
    # A directory where a file wants to be written, or a locked file
    locked_dir = custom_sys / "locked"
    locked_dir.mkdir()
    (locked_dir / "sub").write_text("sub")
    (staged_sys / "locked").write_text("file conflicting with directory")

    plan = {
        "target_dir": str(target_dir),
        "staged_dir": str(staged_dir),
        "backup_dir": str(backup_dir),
        "journal_path": str(journal_path),
        "parent_pid": 999999,
        "sys_dir_name": "my_custom_sys",
    }
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")

    cmd = f"& '{ps1_path}' -PlanPath '{plan_path}'"
    cp = subprocess.run([
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-Command",
        cmd,
    ], capture_output=True, text=True, encoding="utf-8", errors="replace")

    assert cp.returncode == 1

    journal = json.loads(journal_path.read_text(encoding="utf-8-sig"))
    assert journal["status"] == "FAILED_ROLLED_BACK"

    # Original files preserved after rollback
    assert (target_dir / "Engram.exe").read_bytes() == b"ORIGINAL EXE"
    assert (custom_sys / "core" / "layout.py").read_text(encoding="utf-8") == "# original layout"
    assert not (target_dir / "Engram.exe.old").exists()


@pytest.mark.parametrize("transient", [True, False])
def test_core_journal_write_failure(tmp_path, transient):
    """Fail after replacement, including the attempt to announce rollback."""
    target, staged = tmp_path / "installed", tmp_path / "staged"
    target.mkdir()
    staged.mkdir()
    (target / "app.txt").write_bytes(b"old")
    (target / "Engram.exe").write_bytes(b"old launcher")
    (target / "settings.ini").write_bytes(b"user preferences")
    (staged / "app.txt").write_bytes(b"new")
    (staged / "Engram.exe").write_bytes(b"new launcher")
    (staged / "introduced.txt").write_bytes(b"added")
    journal = tmp_path / "journal.json"
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps(dict(target_dir=str(target), staged_dir=str(staged),
                                    backup_dir=str(tmp_path / "backup"), journal_path=str(journal),
                                    skip_process_wait=True)))
    wrapper = tmp_path / "journal-fault.ps1"
    wrapper.write_text(r"""
param($Helper, $PlanPath, $Transient)
$global:attempts = 0
function Set-Content {
    param([Parameter(ValueFromPipeline=$true)]$Value, $Path, $LiteralPath, $Encoding)
    process {
        $status = ($Value | ConvertFrom-Json).status
        if ($status -eq 'COMPLETED') {
            $global:attempts++
            if ($Transient -eq 'True' -and $global:attempts -eq 1) {
                throw [System.IO.IOException]::new('reader busy')
            }
            if ($Transient -eq 'False') { throw 'private-path-must-not-appear' }
        }
        if ($status -eq 'ROLLBACK_IN_PROGRESS') { throw 'journal unavailable' }
        if ($Path) { $LiteralPath = $Path }
        Microsoft.PowerShell.Management\Set-Content -LiteralPath $LiteralPath -Value $Value -Encoding $Encoding
    }
}
& $Helper -PlanPath $PlanPath
exit $LASTEXITCODE
""", encoding="utf-8")
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                             "Bypass", "-File", str(wrapper), str(find_root(__file__) / "core/core_update_helper.ps1"),
                             str(plan), str(transient)], capture_output=True, timeout=30)
    assert (target / "settings.ini").read_bytes() == b"user preferences"
    assert (target / "app.txt").read_bytes() == (b"new" if transient else b"old")
    assert (target / "Engram.exe").read_bytes() == (b"new launcher" if transient else b"old launcher")
    assert not (target / "Engram.exe.old").exists()
    assert (target / "introduced.txt").exists() == transient
    assert result.returncode == (0 if transient else 1), result.stderr
    receipt = json.loads(journal.read_text(encoding="utf-8-sig"))
    assert receipt["status"] == ("COMPLETED" if transient else "FAILED_ROLLED_BACK")
    assert (tmp_path / receipt["attempt"] / "backup/Engram.exe").read_bytes() == b"old launcher"
    if not transient:
        assert receipt["failure_phase"] == "commit_journal"
        assert "private-path" not in str(receipt)


@pytest.mark.parametrize("mode", ["ended", "completed_without_backup", "resume",
                                  "resume_rollback", "replace_unavailable"])
def test_core_retry_keeps_previous_bytes(tmp_path, mode):
    target, staged, backup = (tmp_path / name for name in ("installed", "staged", "backup"))
    for folder in (target, staged):
        folder.mkdir()
    original, edit, candidate = b"old", b"user edit after interruption", b"candidate"
    if mode != "completed_without_backup":
        backup.mkdir()
        (backup / "app.txt").write_bytes(original)
    (target / "app.txt").write_bytes(edit)
    (target / "added.txt").write_bytes(b"user-owned added path")
    (staged / "app.txt").write_bytes(candidate)
    (staged / "added.txt").write_bytes(candidate)
    journal, plan = (tmp_path / name for name in ("journal.json", "plan.json"))
    digest = "-".join(f"{byte:02X}" for byte in hashlib.sha256(original).digest())
    journal.write_text(json.dumps(dict(
        status={"ended": "FAILED_ROLLED_BACK", "completed_without_backup": "COMPLETED"}.get(mode, "IN_PROGRESS"),
        original_hashes={"app.txt": digest}, created_files=["added.txt"], created_directories=[],
    )))
    plan.write_text(json.dumps(dict(target_dir=str(target), staged_dir=str(staged),
                                    backup_dir=str(backup), journal_path=str(journal),
                                    skip_process_wait=True)))
    helper = find_root(__file__) / "core/core_update_helper.ps1"
    if mode in {"resume_rollback", "replace_unavailable"}:
        source = helper.read_text(encoding="utf-8")
        if mode == "resume_rollback":
            source = source.replace("$Phase = 'replace'", "throw 'replacement could not start'")
        else:
            boundary = "[IO.File]::Replace($journalTemp, $JournalPath, [NullString]::Value)"
            assert boundary in source
            source = source.replace(boundary, "throw [IO.IOException]::new('Replace unavailable', -2147024846)")
        helper = tmp_path / "fault.ps1"
        helper.write_text(source, encoding="utf-8")
    run = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                          "Bypass", "-File", str(helper), str(plan)],
                         capture_output=True, timeout=25)
    rollback = mode == "resume_rollback"
    assert run.returncode == int(rollback), run.stdout + run.stderr
    receipt = json.loads(journal.read_text(encoding="utf-8-sig"))
    assert receipt["status"] == ("FAILED_ROLLED_BACK" if rollback else "COMPLETED")
    assert (target / "app.txt").read_bytes() == (original if rollback else candidate)
    fresh_backup = tmp_path / receipt["attempt"] / "backup"
    if mode in {"ended", "completed_without_backup"}:
        assert (fresh_backup / "app.txt").read_bytes() == edit
        assert (fresh_backup / "added.txt").read_bytes() == b"user-owned added path"
        if mode == "ended":
            assert (backup / "app.txt").read_bytes() == original
    else:
        assert (backup / "app.txt").read_bytes() == original
        assert (fresh_backup / "app.txt").read_bytes() == original
        prior = json.loads((tmp_path / "legacy-journal.json").read_text(encoding="utf-8-sig"))
        assert prior["status"] == "FAILED_ROLLED_BACK"
        assert {Path(path).read_bytes() for path in prior["retained_paths"]} == {
            edit, b"user-owned added path"
        }


@pytest.mark.parametrize("before_pointer", [False, True])
def test_core_retry_after_interrupted_preparation_inventories_live_edit(tmp_path, before_pointer):
    target, staged = tmp_path / "installed", tmp_path / "staged"
    target.mkdir()
    staged.mkdir()
    (target / "app.txt").write_bytes(b"original")
    (staged / "app.txt").write_bytes(b"candidate")
    journal, plan = tmp_path / "journal.json", tmp_path / "plan.json"
    plan.write_text(json.dumps(dict(target_dir=str(target), staged_dir=str(staged),
                                    backup_dir=str(tmp_path / "backup"), journal_path=str(journal),
                                    skip_process_wait=True)))
    helper = find_root(__file__) / "core/core_update_helper.ps1"
    wrapper = tmp_path / "interrupt.ps1"
    wrapper.write_text(r"""
param($Helper, $PlanPath, $BeforePointer)
$plan = Get-Content -LiteralPath $PlanPath -Raw | ConvertFrom-Json
function Set-Content {
    param([Parameter(ValueFromPipeline=$true)]$Value, $LiteralPath, $Encoding)
    process {
        if ($BeforePointer -eq 'True' -and $LiteralPath -eq "$($plan.journal_path).tmp") { exit 72 }
        Microsoft.PowerShell.Management\Set-Content @PSBoundParameters
    }
}
function Copy-Item { exit 72 }
& $Helper -PlanPath $PlanPath
exit $LASTEXITCODE
""", encoding="utf-8")
    powershell = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File"]
    interrupted = subprocess.run([*powershell, str(wrapper), str(helper), str(plan), str(before_pointer)],
                                 capture_output=True, timeout=25)
    assert interrupted.returncode == 72, interrupted.stdout + interrupted.stderr
    first_path, = tmp_path.glob("attempt-*/journal.json")
    assert journal.exists() != before_pointer
    first = json.loads(first_path.read_text(encoding="utf-8-sig"))
    (target / "app.txt").write_bytes(b"user edit")
    retry = subprocess.run([*powershell, str(helper), str(plan)], capture_output=True, timeout=25)
    assert retry.returncode == 0, retry.stdout + retry.stderr
    receipt = json.loads(journal.read_text(encoding="utf-8-sig"))
    assert first["status"] == "PREPARING"
    assert receipt["status"] == "COMPLETED"
    assert first["attempt"] != receipt["attempt"]
    assert json.loads(first_path.read_text(encoding="utf-8-sig"))["status"] == "FAILED_ROLLED_BACK"
    assert (tmp_path / receipt["attempt"] / "backup/app.txt").read_bytes() == b"user edit"
    assert (target / "app.txt").read_bytes() == b"candidate"
