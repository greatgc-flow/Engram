import io
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest

from _sys.core.root import find_root

_SYS_DIR = find_root(__file__)
REPO_ROOT = _SYS_DIR.parent

if str(_SYS_DIR) not in sys.path:
    sys.path.insert(0, str(_SYS_DIR))


def _get_dummy_exited_pid():
    """Return a PID of a process that has already exited."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


@pytest.fixture
def uninstall_fixture(tmp_path):
    """Full realistic Engram directory fixture with data, legacy files, and program files."""
    base_dir = tmp_path / "engram_test_inst"
    base_dir.mkdir(parents=True, exist_ok=True)
    sys_dir = base_dir / "_sys"
    sys_dir.mkdir(parents=True, exist_ok=True)

    # 1. User data to preserve by default
    engram_dir = base_dir / ".engram"
    (engram_dir / "claude").mkdir(parents=True, exist_ok=True)
    (engram_dir / "claude" / ".credentials.json").write_text('{"token": "secret123"}', encoding="utf-8")
    (engram_dir / "codex").mkdir(parents=True, exist_ok=True)
    (engram_dir / "codex" / "auth.json").write_text('{"auth": "token456"}', encoding="utf-8")
    (engram_dir / "gh").mkdir(parents=True, exist_ok=True)
    (engram_dir / "gh" / "hosts.yml").write_text("github.com:\n  user: test", encoding="utf-8")
    (engram_dir / "nested" / "dir").mkdir(parents=True, exist_ok=True)
    (engram_dir / "nested" / "dir" / "state.txt").write_text("nested state", encoding="utf-8")

    workspace_dir = base_dir / "workspace"
    (workspace_dir / "proj" / ".peerhub").mkdir(parents=True, exist_ok=True)
    (workspace_dir / "proj" / ".peerhub" / "peerhub.sqlite3").write_text("fake sqlite content", encoding="utf-8")
    (workspace_dir / "proj" / "main.py").write_text("print('hello')", encoding="utf-8")

    # Unknown user files at root
    (base_dir / "notes.txt").write_text("important user notes", encoding="utf-8")

    # Legacy _sys items that must be kept
    (sys_dir / "claude" / "config").mkdir(parents=True, exist_ok=True)
    (sys_dir / "claude" / "config" / "x.json").write_text('{"legacy": true}', encoding="utf-8")

    # User-authored config under _sys that must be kept
    (sys_dir / "local.config.bat").write_text("set CUSTOM_VAR=1", encoding="utf-8")

    # 2. Shipped root program files
    (base_dir / "Engram.exe").write_text("fake exe", encoding="utf-8")
    (base_dir / "engram.cmd").write_text("fake cmd", encoding="utf-8")
    (base_dir / "README.md").write_text("# Engram", encoding="utf-8")
    (base_dir / "LICENSE").write_text("MIT", encoding="utf-8")
    (base_dir / "UPDATE.bat").write_text("fake bat", encoding="utf-8")
    (base_dir / "wrapper.cs").write_text("// cs", encoding="utf-8")
    (base_dir / "CONVENTION.md").write_text("convention", encoding="utf-8")

    # 3. Shipped _sys program directories and files (v3.2.7 constant set)
    for d in ["checks", "cli", "config", "core", "data", "docs", "env", "tests", "tools"]:
        (sys_dir / d).mkdir(parents=True, exist_ok=True)
        (sys_dir / d / "sample.txt").write_text(f"content of {d}", encoding="utf-8")

    # Specific nested files to simulate real tree
    (sys_dir / "env" / "python").mkdir(parents=True, exist_ok=True)
    (sys_dir / "env" / "python" / "python.exe").write_text("fake py", encoding="utf-8")
    (sys_dir / "tools" / "rg").mkdir(parents=True, exist_ok=True)
    (sys_dir / "tools" / "rg" / "rg.exe").write_text("fake rg", encoding="utf-8")

    for f in [
        "context_menu.json", "dispatch.json", "env.json", "local.config.bat.template",
        "managed-links.json", "paths.json", "runtimes.json", "start.bat", "tool-catalog.v1.json"
    ]:
        (sys_dir / f).write_text(f'{{"file": "{f}"}}', encoding="utf-8")

    localappdata = tmp_path / "localappdata"
    localappdata.mkdir(parents=True, exist_ok=True)
    temp_dir = tmp_path / "temp"
    temp_dir.mkdir(parents=True, exist_ok=True)

    state_dir = sys_dir / "data" / "state"
    state_dir.mkdir(parents=True, exist_ok=True)

    ctx = {
        "base_dir": base_dir,
        "sys_dir": sys_dir,
        "paths": {
            "state": state_dir,
            "generated": sys_dir / "data" / "generated",
            "localappdata": localappdata,
        },
        "args": [],
        "state": {},
    }
    return ctx, localappdata, temp_dir


def _build_dir_manifest(dir_path: Path) -> dict:
    manifest = {}
    if not dir_path.exists():
        return manifest
    for root, _, files in os.walk(dir_path):
        for f in files:
            p = Path(root) / f
            rel = str(p.relative_to(dir_path)).replace("\\", "/")
            manifest[rel] = p.read_bytes()
    return manifest


# =============================================================================
# Shape tests: PowerShell helper & dispatch pipeline
# =============================================================================

def test_uninstall_happy_path(uninstall_fixture):
    """Test uninstall handoff writes plan.json and spawns PowerShell helper."""
    ctx, localappdata, temp_dir = uninstall_fixture
    ctx["args"] = ["--yes"]

    from core.uninstaller import run

    with patch("subprocess.Popen") as mock_popen, \
         patch("sys.exit", side_effect=SystemExit) as mock_exit, \
         patch.dict(os.environ, {"LOCALAPPDATA": str(localappdata), "TEMP": str(temp_dir)}):

        with pytest.raises(SystemExit):
            run(ctx)

        mock_exit.assert_called_once_with(0)
        mock_popen.assert_called_once()

        call_args = mock_popen.call_args[0][0]
        assert call_args[0] == "powershell.exe"
        assert "-NoProfile" in call_args
        assert "-NonInteractive" in call_args
        assert "-ExecutionPolicy" in call_args
        assert "Bypass" in call_args
        assert "-File" in call_args
        assert "-PlanPath" in call_args

        plan_path_idx = call_args.index("-PlanPath") + 1
        plan_file = Path(call_args[plan_path_idx])
        assert plan_file.exists()
        plan_data = json.loads(plan_file.read_text(encoding="utf-8"))

        assert "targets" in plan_data
        assert "base_dir" in plan_data
        assert "journal_path" in plan_data
        assert "parent_pid" in plan_data

        journal_file = Path(plan_data["journal_path"])
        assert journal_file.exists()
        journal = json.loads(journal_file.read_text(encoding="utf-8"))
        assert journal["operation"] == "uninstall"
        assert journal["status"] == "IN_PROGRESS"


def test_uninstall_registered_branch(uninstall_fixture):
    """If registered, uninstaller calls registrar.remove but NOT virtualizer.unmount."""
    ctx, localappdata, temp_dir = uninstall_fixture
    ctx["args"] = ["--yes"]

    # Mark as registered
    (ctx["paths"]["state"] / "register.state.json").write_text("{}", encoding="utf-8")

    from core.uninstaller import run

    with patch("subprocess.Popen"), \
         patch("sys.exit", side_effect=SystemExit), \
         patch("core.registrar.remove") as mock_remove, \
         patch.dict(os.environ, {"LOCALAPPDATA": str(localappdata), "TEMP": str(temp_dir)}):

        with pytest.raises(SystemExit):
            run(ctx)

        mock_remove.assert_called_once_with(ctx)
        # Verify virtualizer is not used in v3.2.7 uninstaller
        assert not hasattr(sys.modules.get("core.uninstaller"), "unmount")


def test_uninstall_failure_path(uninstall_fixture):
    """If registrar.remove fails, journal records FAILED_RECOVERABLE and exits 1."""
    ctx, localappdata, temp_dir = uninstall_fixture
    ctx["args"] = ["--yes"]

    (ctx["paths"]["state"] / "register.state.json").write_text("{}", encoding="utf-8")

    from core.uninstaller import run

    with patch("core.registrar.remove", side_effect=Exception("registry remove failed")), \
         patch("subprocess.Popen") as mock_popen, \
         patch("sys.exit", side_effect=SystemExit) as mock_exit, \
         patch.dict(os.environ, {"LOCALAPPDATA": str(localappdata), "TEMP": str(temp_dir)}):

        with pytest.raises(SystemExit):
            run(ctx)

        mock_exit.assert_called_once_with(1)
        mock_popen.assert_not_called()


# =============================================================================
# Ratified §6.2 Cases 1-7
# =============================================================================

def test_case_1_default_uninstall_preserves_data_with_yes(uninstall_fixture):
    """Case 1: Default uninstall with --yes.
    Manifests of .engram/, workspace/ and _sys/claude/ are byte-identical;
    every planned program path is gone; root still exists.
    Real powershell.exe runs with parent wait bypassed.
    """
    ctx, localappdata, temp_dir = uninstall_fixture
    ctx["args"] = ["--yes"]
    base_dir = ctx["base_dir"]

    manifest_engram_before = _build_dir_manifest(base_dir / ".engram")
    manifest_workspace_before = _build_dir_manifest(base_dir / "workspace")
    manifest_legacy_sys_before = _build_dir_manifest(base_dir / "_sys" / "claude")

    exited_pid = _get_dummy_exited_pid()

    from core.uninstaller import run

    real_popen = subprocess.Popen
    spawned_procs = []

    def capturing_popen(*args, **kwargs):
        p = real_popen(*args, **kwargs)
        spawned_procs.append(p)
        return p

    with patch("os.getpid", return_value=exited_pid), \
         patch("subprocess.Popen", side_effect=capturing_popen), \
         patch("sys.exit", side_effect=SystemExit) as mock_exit, \
         patch.dict(os.environ, {"LOCALAPPDATA": str(localappdata), "TEMP": str(temp_dir)}):

        with pytest.raises(SystemExit):
            run(ctx)

        mock_exit.assert_called_once_with(0)

    for p in spawned_procs:
        p.wait(timeout=30)
        assert p.returncode == 0

    manifest_engram_after = _build_dir_manifest(base_dir / ".engram")
    manifest_workspace_after = _build_dir_manifest(base_dir / "workspace")
    manifest_legacy_sys_after = _build_dir_manifest(base_dir / "_sys" / "claude")

    assert manifest_engram_after == manifest_engram_before, ".engram bytes must be identical"
    assert manifest_workspace_after == manifest_workspace_before, "workspace bytes must be identical"
    assert manifest_legacy_sys_after == manifest_legacy_sys_before, "_sys/claude bytes must be identical"

    # local.config.bat and notes.txt must also be kept
    assert (base_dir / "_sys" / "local.config.bat").exists()
    assert (base_dir / "notes.txt").exists()

    # Program files must be gone
    assert not (base_dir / "Engram.exe").exists()
    assert not (base_dir / "engram.cmd").exists()
    assert not (base_dir / "README.md").exists()
    assert not (base_dir / "LICENSE").exists()
    assert not (base_dir / "UPDATE.bat").exists()
    assert not (base_dir / "_sys" / "checks").exists()
    assert not (base_dir / "_sys" / "env").exists()
    assert not (base_dir / "_sys" / "tools").exists()
    assert not (base_dir / "_sys" / "runtimes.json").exists()

    # Base dir still exists because kept data remains
    assert base_dir.exists()


def test_case_2_default_uninstall_declined_at_prompt(uninstall_fixture):
    """Case 2: Default uninstall with stdin 'n': nothing is deleted, exit 3."""
    ctx, localappdata, temp_dir = uninstall_fixture
    ctx["args"] = []
    base_dir = ctx["base_dir"]

    from core.uninstaller import run

    with patch("sys.stdin", io.StringIO("n\n")), \
         patch("subprocess.Popen") as mock_popen, \
         patch("sys.exit", side_effect=SystemExit) as mock_exit, \
         patch.dict(os.environ, {"LOCALAPPDATA": str(localappdata), "TEMP": str(temp_dir)}):

        with pytest.raises(SystemExit):
            run(ctx)

        mock_exit.assert_called_once_with(3)
        mock_popen.assert_not_called()

    # Nothing deleted
    assert (base_dir / "Engram.exe").exists()
    assert (base_dir / ".engram").exists()
    assert (base_dir / "workspace").exists()


def test_case_3_purge_data_with_matching_name_confirmation(uninstall_fixture):
    """Case 3: --purge-data --yes with stdin = correct folder name:
    .engram/ and workspace/ are deleted; unknown notes.txt at root is kept.
    """
    ctx, localappdata, temp_dir = uninstall_fixture
    ctx["args"] = ["--purge-data", "--yes"]
    base_dir = ctx["base_dir"]

    exited_pid = _get_dummy_exited_pid()

    from core.uninstaller import run

    real_popen = subprocess.Popen
    spawned_procs = []

    def capturing_popen(*args, **kwargs):
        p = real_popen(*args, **kwargs)
        spawned_procs.append(p)
        return p

    # Feed exact base directory name
    stdin_input = f"{base_dir.name}\n"

    with patch("sys.stdin", io.StringIO(stdin_input)), \
         patch("os.getpid", return_value=exited_pid), \
         patch("subprocess.Popen", side_effect=capturing_popen), \
         patch("sys.exit", side_effect=SystemExit) as mock_exit, \
         patch.dict(os.environ, {"LOCALAPPDATA": str(localappdata), "TEMP": str(temp_dir)}):

        with pytest.raises(SystemExit):
            run(ctx)

        mock_exit.assert_called_once_with(0)

    for p in spawned_procs:
        p.wait(timeout=30)
        assert p.returncode == 0

    # Data directories are gone
    assert not (base_dir / ".engram").exists()
    assert not (base_dir / "workspace").exists()

    # Unknown file at root is kept
    assert (base_dir / "notes.txt").exists()
    assert (base_dir / "notes.txt").read_text(encoding="utf-8") == "important user notes"


def test_case_4_purge_data_with_mismatched_name_or_eof(uninstall_fixture):
    """Case 4: --purge-data --yes with wrong name or EOF: nothing deleted, exit 3."""
    ctx, localappdata, temp_dir = uninstall_fixture
    ctx["args"] = ["--purge-data", "--yes"]
    base_dir = ctx["base_dir"]

    from core.uninstaller import run

    # 1. Wrong name
    with patch("sys.stdin", io.StringIO("wrong_folder_name\n")), \
         patch("subprocess.Popen") as mock_popen, \
         patch("sys.exit", side_effect=SystemExit) as mock_exit, \
         patch.dict(os.environ, {"LOCALAPPDATA": str(localappdata), "TEMP": str(temp_dir)}):

        with pytest.raises(SystemExit):
            run(ctx)

        mock_exit.assert_called_once_with(3)
        mock_popen.assert_not_called()

    # 2. EOF
    with patch("sys.stdin", io.StringIO("")), \
         patch("subprocess.Popen") as mock_popen, \
         patch("sys.exit", side_effect=SystemExit) as mock_exit, \
         patch.dict(os.environ, {"LOCALAPPDATA": str(localappdata), "TEMP": str(temp_dir)}):

        with pytest.raises(SystemExit):
            run(ctx)

        mock_exit.assert_called_once_with(3)
        mock_popen.assert_not_called()

    # Verify nothing was deleted
    assert (base_dir / "Engram.exe").exists()
    assert (base_dir / ".engram").exists()
    assert (base_dir / "workspace").exists()


def test_case_5_junction_under_delete_target_refused(uninstall_fixture, tmp_path):
    """Case 5: A junction planted at _sys/env/link -> outside: refused, exit 1, outside untouched."""
    ctx, localappdata, temp_dir = uninstall_fixture
    ctx["args"] = ["--yes"]
    base_dir = ctx["base_dir"]

    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir(parents=True, exist_ok=True)
    outside_file = outside_dir / "secret.txt"
    outside_file.write_text("critical outside data", encoding="utf-8")

    link_target = base_dir / "_sys" / "env" / "link"
    try:
        # Create junction using _winapi if available
        import _winapi
        _winapi.CreateJunction(str(outside_dir), str(link_target))
    except Exception:
        # Fallback to mklink /J
        res = subprocess.run(f'cmd.exe /c mklink /J "{link_target}" "{outside_dir}"', shell=True, capture_output=True)
        if res.returncode != 0:
            pytest.skip("Could not create junction on this host/filesystem")

    from core.uninstaller import run

    with patch("subprocess.Popen") as mock_popen, \
         patch("sys.exit", side_effect=SystemExit) as mock_exit, \
         patch.dict(os.environ, {"LOCALAPPDATA": str(localappdata), "TEMP": str(temp_dir)}):

        with pytest.raises(SystemExit):
            run(ctx)

        mock_exit.assert_called_once_with(1)
        mock_popen.assert_not_called()

    # Outside untouched
    assert outside_file.exists()
    assert outside_file.read_text(encoding="utf-8") == "critical outside data"


def test_file_symlinks_under_delete_target_are_allowed(uninstall_fixture, tmp_path):
    """Venv file links are safe: uninstall removes links, not their targets."""
    ctx, _localappdata, _temp_dir = uninstall_fixture
    target_dir = ctx["base_dir"] / "_sys" / "env" / "venv" / "Scripts"
    target_dir.mkdir(parents=True, exist_ok=True)

    outside_dir = tmp_path / "outside_file_targets"
    outside_dir.mkdir()
    created = []
    for extension in (".dll", ".pyd", ".zip", ".exe"):
        outside = outside_dir / f"runtime{extension}"
        outside.write_bytes(b"outside data")
        link = target_dir / f"runtime-link{extension}"
        try:
            os.symlink(outside, link, target_is_directory=False)
        except OSError as exc:
            pytest.skip(f"File symlinks are unavailable on this host: {exc}")
        created.append((link, outside))

    from core.uninstaller import check_links_under_targets

    assert check_links_under_targets([ctx["base_dir"] / "_sys" / "env"]) == []
    for link, outside in created:
        assert link.is_symlink()
        assert outside.read_bytes() == b"outside data"


def test_file_link_guard_policy_is_deterministic_without_symlink_privilege(
    tmp_path, monkeypatch
):
    """Unit-level regression for hosts where creating symlinks needs elevation."""
    root = tmp_path / "env"
    root.mkdir()
    link = root / "python314.dll"
    link.write_bytes(b"link placeholder")

    original_is_symlink = Path.is_symlink

    def fake_is_symlink(path: Path) -> bool:
        return path == link or original_is_symlink(path)

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)

    from core.uninstaller import check_links_under_targets

    assert check_links_under_targets([root]) == []


def test_case_6_powershell_helper_in_ampersand_and_special_chars_dir(tmp_path):
    """Case 6: Paths tmp_path/'a&b!c%d': helper completes cleanly without batch/cmd parsing errors."""
    special_dir = tmp_path / "a&b!c%d"
    special_dir.mkdir(parents=True, exist_ok=True)

    target_file = special_dir / "file_to_remove.txt"
    target_file.write_text("delete me", encoding="utf-8")

    keep_file = special_dir / "keep_me.txt"
    keep_file.write_text("keep me", encoding="utf-8")

    journal_dir = tmp_path / "journal_special"
    journal_dir.mkdir(parents=True, exist_ok=True)
    journal_path = journal_dir / "journal.json"
    journal_path.write_text(json.dumps({
        "operation": "uninstall",
        "status": "IN_PROGRESS",
        "steps": [],
        "error_recoverable": False
    }), encoding="utf-8")

    plan_path = special_dir / "plan.json"
    exited_pid = _get_dummy_exited_pid()
    plan_path.write_text(json.dumps({
        "targets": [str(target_file)],
        "base_dir": str(special_dir),
        "sys_dir": str(special_dir / "_sys"),
        "journal_path": str(journal_path),
        "parent_pid": exited_pid
    }), encoding="utf-8")

    helper_source = _SYS_DIR / "core" / "uninstall_helper.ps1"
    assert helper_source.exists(), "uninstall_helper.ps1 must exist in _sys/core"

    helper_copy = special_dir / "uninstall_helper.ps1"
    helper_copy.write_text(helper_source.read_text(encoding="utf-8"), encoding="utf-8")

    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy", "Bypass",
        "-File", str(helper_copy),
        "-PlanPath", str(plan_path),
    ]

    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert proc.returncode == 0, f"Helper failed with stderr: {proc.stderr}\nstdout: {proc.stdout}"

    assert not target_file.exists(), "Target file must be removed"
    assert keep_file.exists(), "Keep file must remain"

    journal_data = json.loads(journal_path.read_text(encoding="utf-8-sig"))
    assert journal_data["status"] == "COMPLETED"


def test_powershell_helper_removes_file_links_without_touching_targets(tmp_path):
    """The detached helper must allow venv file reparse points safely."""
    base_dir = tmp_path / "file_link_install"
    target_dir = base_dir / "_sys" / "env" / "venv" / "Scripts"
    target_dir.mkdir(parents=True)
    outside_dir = tmp_path / "outside_file_link"
    outside_dir.mkdir()
    outside_file = outside_dir / "python314.dll"
    outside_file.write_bytes(b"must survive")
    link = target_dir / "python314.dll"
    try:
        os.symlink(outside_file, link, target_is_directory=False)
    except OSError as exc:
        pytest.skip(f"File symlinks are unavailable on this host: {exc}")

    journal_path = tmp_path / "file_link_journal.json"
    journal_path.write_text(json.dumps({
        "operation": "uninstall",
        "status": "IN_PROGRESS",
        "steps": [],
        "error_recoverable": False,
    }), encoding="utf-8")
    plan_path = tmp_path / "file_link_plan.json"
    plan_path.write_text(json.dumps({
        "targets": [str(base_dir / "_sys" / "env")],
        "base_dir": str(base_dir),
        "sys_dir": str(base_dir / "_sys"),
        "journal_path": str(journal_path),
        "parent_pid": _get_dummy_exited_pid(),
    }), encoding="utf-8")

    helper = _SYS_DIR / "core" / "uninstall_helper.ps1"
    proc = subprocess.run([
        "powershell.exe", "-NoProfile", "-NonInteractive",
        "-ExecutionPolicy", "Bypass", "-File", str(helper),
        "-PlanPath", str(plan_path),
    ], capture_output=True, text=True, encoding="utf-8", errors="replace")

    assert proc.returncode == 0, f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
    assert not link.exists()
    assert outside_file.read_bytes() == b"must survive"
    journal = json.loads(journal_path.read_text(encoding="utf-8-sig"))
    assert journal["status"] == "COMPLETED"


def test_powershell_helper_refuses_external_directory_junction(tmp_path):
    """The helper's TOCTOU recheck remains fail-closed for escaping dirs."""
    base_dir = tmp_path / "junction_install"
    target_dir = base_dir / "_sys" / "env"
    target_dir.mkdir(parents=True)
    outside_dir = tmp_path / "junction_outside"
    outside_dir.mkdir()
    outside_file = outside_dir / "keep.txt"
    outside_file.write_text("must survive", encoding="utf-8")
    junction = target_dir / "escape"
    try:
        import _winapi
        _winapi.CreateJunction(str(outside_dir), str(junction))
    except Exception:
        res = subprocess.run(
            f'cmd.exe /c mklink /J "{junction}" "{outside_dir}"',
            shell=True,
            capture_output=True,
        )
        if res.returncode != 0:
            pytest.skip("Could not create junction on this host/filesystem")

    journal_path = tmp_path / "junction_journal.json"
    journal_path.write_text(json.dumps({
        "operation": "uninstall",
        "status": "IN_PROGRESS",
        "steps": [],
        "error_recoverable": False,
    }), encoding="utf-8")
    plan_path = tmp_path / "junction_plan.json"
    plan_path.write_text(json.dumps({
        "targets": [str(target_dir)],
        "base_dir": str(base_dir),
        "sys_dir": str(base_dir / "_sys"),
        "journal_path": str(journal_path),
        "parent_pid": _get_dummy_exited_pid(),
    }), encoding="utf-8")

    helper = _SYS_DIR / "core" / "uninstall_helper.ps1"
    proc = subprocess.run([
        "powershell.exe", "-NoProfile", "-NonInteractive",
        "-ExecutionPolicy", "Bypass", "-File", str(helper),
        "-PlanPath", str(plan_path),
    ], capture_output=True, text=True, encoding="utf-8", errors="replace")

    assert proc.returncode == 1
    assert target_dir.exists()
    assert outside_file.read_text(encoding="utf-8") == "must survive"
    journal = json.loads(journal_path.read_text(encoding="utf-8-sig"))
    assert journal["status"] == "FAILED_RECOVERABLE"


def test_case_7_engram_cmd_uninstall_forwards_arguments(tmp_path):
    """Case 7: engram.cmd uninstall --yes reaches dispatch.bat with its args."""
    engram_cmd_src = REPO_ROOT / "engram.cmd"
    content = engram_cmd_src.read_text(encoding="utf-8")

    fixture_dir = tmp_path / "engram_cmd_test"
    fixture_dir.mkdir(parents=True, exist_ok=True)
    engram_cmd_copy = fixture_dir / "engram.cmd"
    engram_cmd_copy.write_text(content, encoding="utf-8")

    # Dummy python.exe so 'set up' condition holds by default
    py_dir = fixture_dir / "_sys" / "env" / "python"
    py_dir.mkdir(parents=True, exist_ok=True)
    import sys, shutil
    shutil.copy(sys.executable, py_dir / "python.exe")

    # Dummy layout.json to bypass migrate-layout auto-trigger
    state_dir = fixture_dir / "_sys" / "data" / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "layout.json").write_text('{"layout_version": 2}', encoding="utf-8")

    # Create stub _sys/core/dispatch.bat
    core_dir = fixture_dir / "_sys" / "core"
    core_dir.mkdir(parents=True, exist_ok=True)
    stub_dispatch = core_dir / "dispatch.bat"
    stub_dispatch.write_text(
        "@echo off\r\necho DISPATCH_CALLED\r\necho ARGS=%*\r\nexit /b 0\r\n",
        encoding="utf-8"
    )

    proc = subprocess.run(
        ["cmd.exe", "/c", str(engram_cmd_copy), "uninstall", "--yes", "--purge-data"],
        cwd=str(fixture_dir),
        capture_output=True,
        text=True,
        encoding="mbcs",
        errors="replace"
    )
    if "&" in str(engram_cmd_copy) and "DISPATCH_CALLED" not in proc.stdout:
        proc = subprocess.run(
            f'cmd.exe /c ""{engram_cmd_copy}" uninstall --yes --purge-data"',
            cwd=str(fixture_dir),
            capture_output=True,
            text=True,
            encoding="mbcs",
            errors="replace"
        )

    assert "DISPATCH_CALLED" in proc.stdout, (
        f"Expected dispatch.bat to be invoked by engram.cmd uninstall.\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
    )
    assert "uninstall --yes --purge-data" in proc.stdout, (
        f"Expected arguments to be forwarded.\nstdout: {proc.stdout}"
    )


@pytest.mark.parametrize("flag", ["--help", "-h", "/?"])
def test_uninstaller_help_flag_prints_help_and_returns_success(flag, monkeypatch, capsys):
    """--help/-h//? must display usage without deletion planning or confirmation prompt."""
    from core import uninstaller

    def _fail_plan(*args, **kwargs):
        raise AssertionError("plan_uninstall must not be called when help flag is requested")

    monkeypatch.setattr(uninstaller, "plan_uninstall", _fail_plan)

    res = uninstaller.run({"args": [flag]})
    assert res.get("status") == "success"

    out = capsys.readouterr().out
    assert "engram uninstall - Safe, allowlist-based uninstaller for Engram" in out
    assert "Usage: engram uninstall [--yes|-y] [--purge-data]" in out
    assert "--yes" in out
    assert "--purge-data" in out
    assert "Examples:" in out
    assert "Uninstall Engram from" not in out


def test_uninstaller_plan_and_run_dry_run(uninstall_fixture, capsys):
    """--dry-run prints preview and returns status='dry_run' without prompting or deleting."""
    ctx, _localappdata, _temp_dir = uninstall_fixture
    ctx["args"] = ["--dry-run"]

    from core import uninstaller
    res = uninstaller.run(ctx)
    assert res is not None
    assert res.get("status") == "dry_run"
    assert "plan" in res

    out = capsys.readouterr().out
    assert "Dry-run preview complete: no changes were made" in out
    assert (ctx["base_dir"] / "Engram.exe").exists()


def test_uninstaller_discovers_dotdirs_for_purge(tmp_path):
    """Custom dotdirs at root (.peerhub) are preserved by default, targeted on purge_data."""
    from core.uninstaller import plan_uninstall

    base_dir = tmp_path / "inst"
    base_dir.mkdir()
    sys_dir = base_dir / "_sys"
    sys_dir.mkdir()

    peerhub_dir = base_dir / ".peerhub"
    peerhub_dir.mkdir()
    (peerhub_dir / "peerhub.sqlite3").write_text("db", encoding="utf-8")

    # 1. Default plan (purge_data=False)
    plan_keep = plan_uninstall(base_dir=base_dir, sys_dir=sys_dir, purge_data=False)
    kept_paths = [p for p, _ in plan_keep.items_to_keep]
    assert peerhub_dir in kept_paths
    assert peerhub_dir not in plan_keep.targets

    # 2. Purge plan (purge_data=True)
    plan_purge = plan_uninstall(base_dir=base_dir, sys_dir=sys_dir, purge_data=True)
    assert peerhub_dir in plan_purge.targets




def test_whole_uninstall_refuses_unexported_package_state(uninstall_fixture, capsys):
    from core import uninstaller

    ctx, _, _ = uninstall_fixture
    ctx["args"] = ["--apply", "--yes"]
    registry = ctx["sys_dir"] / "data/state/package-registry.json"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_bytes(b"package recovery evidence, even if format is unknown")
    with pytest.raises(SystemExit) as exc:
        uninstaller.run(ctx)
    assert exc.value.code == 1
    output = capsys.readouterr().out
    assert "engram pack remove NAME" in output and "keep or back up" in output
    assert "Retained package state still blocks whole-core uninstall." in output
    assert registry.read_bytes() == b"package recovery evidence, even if format is unknown"
    assert (ctx["base_dir"] / "Engram.exe").is_file()


@pytest.mark.parametrize("marker", [
    "data/state/python-registry.json",
    "env/python-versions/retained/python.exe",
    "env/python-envs/app/prior/pyvenv.cfg",
    "AI/apps/app/envs/prior/pyvenv.cfg",
])
@pytest.mark.parametrize("purge", [False, True])
def test_uninstall_keeps_managed_python_recovery_roots(uninstall_fixture, marker, purge):
    from core.uninstaller import plan_uninstall

    ctx, *_ = uninstall_fixture
    root = ctx["sys_dir"]
    evidence = root / marker
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_bytes(b"synthetic runtime evidence")
    backup = root / "data/backups/python-offline.zip"
    backup.parent.mkdir(parents=True)
    backup.write_bytes(b"synthetic backup")
    before = _build_dir_manifest(ctx["base_dir"])
    plan = plan_uninstall(ctx["base_dir"], root, purge_data=purge)
    assert {root / "env", root / "data"}.isdisjoint(plan.targets)
    assert {root / "env", root / "data"} <= {path for path, _ in plan.items_to_keep}
    assert ctx["base_dir"] / "engram.cmd" in plan.targets
    assert _build_dir_manifest(ctx["base_dir"]) == before


@pytest.mark.skipif(os.name != "nt", reason="native Windows uninstall helper")
def test_detached_uninstall_completes_without_touching_managed_python(uninstall_fixture):
    from core.uninstaller import plan_uninstall

    ctx, localappdata, temp_dir = uninstall_fixture
    root, base = ctx["sys_dir"], ctx["base_dir"]
    runtime = root / "env/python-versions/retained/python.exe"
    runtime.parent.mkdir(parents=True)
    runtime.write_bytes(b"retained interpreter")
    backup = root / "data/backups/python-offline.zip"
    backup.parent.mkdir(parents=True)
    backup.write_bytes(b"retained recovery archive")
    empty = root / "env/python-envs/app/pending"
    empty.mkdir(parents=True)
    plan = plan_uninstall(base, root)
    assert base / "Engram.exe" in plan.targets
    journal, document = localappdata / "journal.json", temp_dir / "plan.json"
    journal.write_text(json.dumps({"status": "IN_PROGRESS", "steps": [], "error_recoverable": False}),
                       encoding="utf-8")
    document.write_text(json.dumps({"targets": [str(path) for path in plan.targets],
                                    "base_dir": str(base), "sys_dir": str(root), "journal_path": str(journal),
                                    "parent_pid": _get_dummy_exited_pid()}), encoding="utf-8")
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                             "-File", str(_SYS_DIR / "core/uninstall_helper.ps1"), "-PlanPath", str(document)],
                            capture_output=True, timeout=25)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(journal.read_text(encoding="utf-8-sig"))["status"] == "COMPLETED"
    assert not (base / "Engram.exe").exists()
    assert runtime.read_bytes() == b"retained interpreter"
    assert backup.read_bytes() == b"retained recovery archive"
    assert empty.is_dir()


@pytest.mark.skipif(os.name != "nt", reason="native Windows uninstall helper")
@pytest.mark.parametrize("marker", [
    "data/state/package-registry.json",
    "data/state/fixture-packs/contentflow/package.json",
    "data/state/python-registry.json",
    "env/python-versions/retained/python.exe",
    "AI/apps/app/envs/prior/pyvenv.cfg",
])
def test_detached_uninstall_refuses_package_state_added_after_planning(tmp_path, marker):
    base_dir = tmp_path / "portable fixture"
    sys_dir = base_dir / "_sys"
    launcher = base_dir / "Engram.exe"
    sys_dir.mkdir(parents=True)
    launcher.write_bytes(b"launcher")
    journal = tmp_path / "journal.json"
    journal.write_text(json.dumps({"status": "IN_PROGRESS", "steps": [], "error_recoverable": False}),
                       encoding="utf-8")
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"targets": [str(launcher), str(sys_dir / "data")],
                                "base_dir": str(base_dir), "sys_dir": str(sys_dir),
                                "journal_path": str(journal), "parent_pid": _get_dummy_exited_pid()}),
                    encoding="utf-8")
    evidence = sys_dir / marker
    evidence.parent.mkdir(parents=True)
    evidence.write_bytes(b"optional recovery evidence")

    proc = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                           "-File", str(_SYS_DIR / "core/uninstall_helper.ps1"), "-PlanPath", str(plan)],
                          capture_output=True, timeout=20)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    if marker.startswith(("data/state/package-registry.json", "data/state/fixture-packs/")):
        output = proc.stdout + proc.stderr
        assert b"engram pack remove NAME" in output and b"keep or back up" in output
    assert launcher.read_bytes() == b"launcher"
    assert evidence.read_bytes() == b"optional recovery evidence"
    receipt = json.loads(journal.read_text(encoding="utf-8-sig"))
    assert receipt["status"] == "FAILED_RECOVERABLE"
    assert receipt["error_recoverable"] is True
