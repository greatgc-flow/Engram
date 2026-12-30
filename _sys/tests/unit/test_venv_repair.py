import os
import sys
import ntpath
import pytest
import shutil
import json
from pathlib import Path

# Fallback in case core.env_ops doesn't exist during test discovery
try:
    from core.env_ops import Step, OpContext
except ImportError:
    class Step:
        def __init__(self, name, do, undo=None, done=None, group="A"):
            self.name = name
            self.do = do
            self.undo = undo
            self.done = done
            self.group = group
    class OpContext:
        def __init__(self, sys_dir, op_id, kind, paths=None, data=None):
            self.sys_dir = Path(sys_dir)
            self.op_id = op_id
            self.kind = kind
            self.paths = paths or {}
            self.data = data or {}

from core.venv_repair import (
    rewrite_pyvenv_cfg,
    regenerate_console_scripts,
    plan_venv_repair,
    restore_packages_step_data,
    rebase_path
)

class FakeRunner:
    def __init__(self, rc=0, out=""):
        self.rc = rc
        self.out = out
        self.calls = []
    def __call__(self, argv, timeout):
        self.calls.append(argv)
        return self.rc, self.out


@pytest.mark.parametrize("fault", ["conflict", "timeout", "tool"])
def test_repaired_venv_pip_check_failure_rolls_back_and_retains_failed_tree(tmp_path, capsys, fault):
    import subprocess
    from core import backups, env_ops, python_manager, repair
    sys_dir = tmp_path / "_sys"
    venv = sys_dir / "env" / "venv"
    venv.mkdir(parents=True)
    (venv / "original-package").write_bytes(b"original package identity")

    def runner(argv, timeout):
        if argv[1:3] == ["-m", "virtualenv"]:
            (venv / "Scripts").mkdir(parents=True)
            (venv / "Scripts" / "python.exe").write_text("rebuilt interpreter")
            (venv / "failed-package").write_bytes(b"failed rebuild identity")
            return 0, ""
        if argv[1:] == ["-m", "pip", "check"]:
            assert Path(argv[0]) == venv / "Scripts" / "python.exe"
            if fault == "timeout":
                raise subprocess.TimeoutExpired(argv, timeout)
            if fault == "tool":
                raise OSError("pip unavailable")
            return 1, "package dependency conflict"
        return 0, json.dumps({"regenerated": 0, "failed": []})

    steps = plan_venv_repair(sys_dir, [{"name": "venv_interpreter", "level": "error"}], runner=runner)
    paths = python_manager.allocate_paths(sys_dir, "repair-check", env_ops.utc_now)
    res = repair._cli_result(env_ops.execute(sys_dir, "repair", steps, paths=paths,
                                            op_id="repair-check"), mode="apply", sys_dir=sys_dir)
    assert res["exit_code"] == 12 and res["phase"] == "ROLLED_BACK"
    assert (venv / "original-package").read_bytes() == b"original package identity"
    assert not (venv / "failed-package").exists()
    failed = [r for r in backups.scan(sys_dir).valid if "failed-rebuild" in r.path.name]
    assert len(failed) == 1
    assert (failed[0].path / backups.PAYLOAD / "failed-package").read_bytes() == b"failed rebuild identity"
    assert capsys.readouterr().out.count("[Warning] Venv dependency verification failed:") == 1

def test_rewrite_pyvenv_cfg(tmp_path):
    venv_dir = tmp_path / "venv"
    venv_dir.mkdir()
    cfg = venv_dir / "pyvenv.cfg"
    original = b"home = C:\\old\r\nversion = 3.14.7\r\n"
    cfg.write_bytes(original)
    
    managed = tmp_path / "managed"
    managed.mkdir()
    
    changed = rewrite_pyvenv_cfg(venv_dir, managed, python_version="3.14.8")
    assert changed
    
    content = cfg.read_bytes()
    assert b"home = " + str(managed).encode("utf-8") + b"\r\n" in content
    assert b"version = 3.14.8\r\n" in content
    
    changed2 = rewrite_pyvenv_cfg(venv_dir, managed, python_version="3.14.8")
    assert not changed2

def test_regenerate_console_scripts(tmp_path):
    venv_dir = tmp_path / "venv"
    scripts = venv_dir / "Scripts"
    site_packages = venv_dir / "Lib" / "site-packages"
    dist_info = site_packages / "foo-1.0.dist-info"
    dist_info.mkdir(parents=True)
    
    ep = dist_info / "entry_points.txt"
    ep.write_text("[console_scripts]\nfoo = foo:main\n")
    
    def real_runner(argv, timeout):
        import subprocess
        res = subprocess.run(argv, capture_output=True, text=True)
        return res.returncode, res.stdout + res.stderr
        
    real_scripts_dir = Path(sys.prefix) / "Scripts"
    initial_scripts = []
    if real_scripts_dir.exists():
        initial_scripts = sorted([(f.name, f.stat().st_mtime) for f in real_scripts_dir.iterdir()])

    res = regenerate_console_scripts(venv_dir, python_exe=Path(sys.executable), runner=real_runner)
    
    assert res.get("regenerated", 0) >= 1
    assert (scripts / "foo.exe").exists()
    
    if real_scripts_dir.exists():
        final_scripts = sorted([(f.name, f.stat().st_mtime) for f in real_scripts_dir.iterdir()])
        assert initial_scripts == final_scripts

def test_regenerate_script_no_sys_prefix():
    from core.venv_repair import _REGENERATE_SCRIPT
    assert "sys.prefix" not in _REGENERATE_SCRIPT

def test_plan_venv_repair_rebuild(tmp_path):
    findings = [{"name": "venv_interpreter", "level": "error"}]
    steps = plan_venv_repair(tmp_path, findings)
    names = [s.name for s in steps]
    assert names == ["quarantine-venv", "create-venv", "restore-packages", "regenerate-console-scripts"]

def test_plan_venv_repair_patch_skew(tmp_path):
    findings = [{"name": "venv_interpreter_skew", "level": "warning", "detail": "patch-skew"}]
    steps = plan_venv_repair(tmp_path, findings)
    names = [s.name for s in steps]
    assert names == ["backup-interpreter-files", "refresh-interpreter", "record-interpreter-hashes"]

def test_plan_venv_repair_rewrite(tmp_path):
    findings = [{"name": "pyvenv_home", "level": "error"}]
    steps = plan_venv_repair(tmp_path, findings)
    assert steps[0].name == "rewrite-pyvenv-cfg"
    
def test_plan_venv_repair_console(tmp_path):
    findings = [{"name": "console_scripts", "level": "warning", "detail": "stale-launchers: foo"}]
    steps = plan_venv_repair(tmp_path, findings)
    assert steps[0].name == "regenerate-console-scripts"

def test_restore_packages_step_data(tmp_path):
    pkg_dir = tmp_path / "pkg"
    pkg_dir.mkdir()
    import urllib.request
    url = "file:///" + urllib.request.pathname2url(str(pkg_dir)).lstrip("/")
    
    snapshot = {
        "packages": [
            {"name": "filelock", "version": "1.0"},
            {"name": "pytest", "version": "7.0", "requested": True},
            {"name": "my-pkg", "editable": True, "editable_url": url},
            {"name": "skipped-pkg", "editable": True, "editable_url": "file:///D:/does/not/exist"}
        ]
    }
    plan = restore_packages_step_data(snapshot)
    assert plan["t1"] == ["filelock==1.0"]
    assert plan["t2"] == ["pytest==7.0"]
    assert str(pkg_dir) in plan["t3"]
    assert "skipped-pkg" in plan["skipped_editable"]
    assert "pytest==7.0" in plan["constraints_text"]

def test_restore_packages_credential_scrubbing(tmp_path):
    snapshot = {
        "packages": [
            {"name": "my-pkg", "editable": True, "editable_url": "file:///D:/pkg?token=secret"}
        ]
    }
    plan = restore_packages_step_data(snapshot)
    assert "token=secret" not in plan["t3"]
    
def test_rebase_path_cases():
    assert rebase_path(r"D:\old\foo", r"d:\old", r"E:\new") == ntpath.normpath(r"E:\new\foo")
    assert rebase_path(r"D:\other\foo", r"d:\old", r"E:\new") is None
    assert rebase_path(r"D:\old\foo", r"d:\old\\", r"E:\new") == ntpath.normpath(r"E:\new\foo")
    assert rebase_path(r"\\server\share\old\foo", r"\\server\share\old", r"E:\new") == ntpath.normpath(r"E:\new\foo")

def test_rebuild_undo_quarantines(tmp_path):
    sys_dir = tmp_path / "_sys"
    sys_dir.mkdir()
    venv_dir = sys_dir / "env" / "venv"
    venv_dir.mkdir(parents=True)
    (venv_dir / "test.txt").write_text("old venv")
    
    findings = [{"name": "venv_interpreter", "level": "error"}]
    steps = plan_venv_repair(sys_dir, findings, runner=FakeRunner())
    
    paths = {
        "venv_backup": str(sys_dir / "data" / "backups" / "env" / "venv" / "bkp"),
        "venv_failed_backup": str(sys_dir / "data" / "backups" / "env" / "venv" / "failed"),
    }
    ctx = OpContext(sys_dir, "op-1", "repair", paths, {})
    
    # quarantine
    steps[0].do(ctx)
    assert not venv_dir.exists()
    
    # create
    venv_dir.mkdir(parents=True)
    (venv_dir / "test2.txt").write_text("new venv")
    
    # undo create (moves new venv into a failed-rebuild backup)
    steps[1].undo(ctx)
    assert not (venv_dir / "test2.txt").exists()
    
    # undo quarantine (restores old venv)
    steps[0].undo(ctx)
    assert (venv_dir / "test.txt").exists()

def test_rebuild_undo_quarantines_crash(tmp_path):
    sys_dir = tmp_path / "_sys"
    sys_dir.mkdir()
    venv_dir = sys_dir / "env" / "venv"
    venv_dir.mkdir(parents=True)
    (venv_dir / "test.txt").write_text("old venv")
    
    findings = [{"name": "venv_interpreter", "level": "error"}]
    steps = plan_venv_repair(sys_dir, findings, runner=FakeRunner())
    
    paths = {
        "venv_backup": str(sys_dir / "data" / "backups" / "env" / "venv" / "bkp"),
        "venv_failed_backup": str(sys_dir / "data" / "backups" / "env" / "venv" / "failed"),
    }
    ctx = OpContext(sys_dir, "op-1", "repair", paths, {})
    
    # quarantine
    steps[0].do(ctx)
    assert not venv_dir.exists()
    
    # create half-built replacement
    venv_dir.mkdir(parents=True)
    (venv_dir / "test2.txt").write_text("half-built venv")
    
    # crash between move and done simulated by empty ctx.data
    from core import backups
    marker_only = sys_dir / "data" / "backups" / "env" / "venv" / "marker-only"
    marker_only.mkdir(parents=True)
    meta = {"schema_version": 1, "kind": "venv", "state": "pending", "created_at": "now", "op_id": "op-1", "label": "broken-venv"}
    (marker_only / backups.MARKER).write_text(json.dumps(meta))
    
    ctx.data = {}
    # undo quarantine directly without undo create to simulate crash logic checking missing payload
    steps[0].undo(ctx)
    
    assert (venv_dir / "test.txt").exists()
    assert not (venv_dir / "test2.txt").exists()
    assert (Path(paths["venv_failed_backup"]) / backups.PAYLOAD / "test2.txt").exists()

def test_refresh_foreign_files(tmp_path):
    sys_dir = tmp_path / "_sys"
    sys_dir.mkdir()
    venv_dir = sys_dir / "env" / "venv"
    venv_dir.mkdir(parents=True)
    scripts = venv_dir / "Scripts"
    scripts.mkdir(parents=True)
    
    old_dll = scripts / "python3.dll"
    old_dll.write_bytes(b"old")
    foreign = scripts / "user.dll"
    foreign.write_bytes(b"foreign")
    stale_dll = scripts / "stale.dll"
    stale_dll.write_bytes(b"stale")
    
    managed_py = sys_dir / "env" / "python"
    managed_py.mkdir(parents=True)
    (managed_py / "python.exe").touch()
    
    def fake_runner(argv, timeout):
        probe_scripts = Path(argv[-1]) / "Scripts"
        probe_scripts.mkdir(parents=True)
        (probe_scripts / "python3.dll").write_bytes(b"new")
        (probe_scripts / "python.exe").touch()
        return 0, ""
        
    findings = [{"name": "venv_interpreter_skew", "level": "warning", "detail": "patch-skew"}]
    
    import hashlib
    manifest = {
        "venv": {
            "interpreter_hashes": {
                "Scripts/python3.dll": hashlib.sha256(b"old").hexdigest(),
                "Scripts/stale.dll": hashlib.sha256(b"stale").hexdigest()
            }
        }
    }
    
    steps = plan_venv_repair(sys_dir, findings, manifest=manifest, runner=fake_runner)
    paths = {"venv_interp_backup": str(sys_dir / "data" / "backups" / "env" / "venv-interp" / "bkp")}
    ctx = OpContext(sys_dir, "op-1", "repair", paths, {})
    
    steps[0].do(ctx) # backup
    steps[1].do(ctx) # refresh
    
    assert (scripts / "python3.dll").read_bytes() == b"new"
    assert foreign.exists()
    assert "Scripts/user.dll" in ctx.data["kept_foreign_files"]
    assert not stale_dll.exists()

    # Case 2: No baseline recorded -> treat NOTHING as removable
    stale_dll.write_bytes(b"stale")
    old_dll.write_bytes(b"old")
    
    paths2 = {"venv_interp_backup": str(sys_dir / "data" / "backups" / "env" / "venv-interp" / "bkp2")}
    ctx2 = OpContext(sys_dir, "op-2", "repair", paths2, {})
    steps_no_baseline = plan_venv_repair(sys_dir, findings, manifest=None, runner=fake_runner)
    
    steps_no_baseline[0].do(ctx2) # backup
    steps_no_baseline[1].do(ctx2) # refresh
    
    assert foreign.exists()
    assert "Scripts/user.dll" in ctx2.data["kept_foreign_files"]
    assert stale_dll.exists()
    assert "Scripts/stale.dll" in ctx2.data["kept_foreign_files"]

def test_failed_refresh_keeps_files(tmp_path):
    sys_dir = tmp_path / "_sys"
    sys_dir.mkdir()
    venv_dir = sys_dir / "env" / "venv"
    venv_dir.mkdir(parents=True)
    
    findings = [{"name": "venv_interpreter_skew", "level": "warning", "detail": "patch-skew"}]
    
    def failing_runner(argv, timeout):
        return 1, "failed"
        
    steps = plan_venv_repair(sys_dir, findings, runner=failing_runner)
    paths = {"venv_interp_backup": str(sys_dir / "data" / "backups" / "env" / "venv-interp" / "bkp")}
    ctx = OpContext(sys_dir, "op-1", "repair", paths, {})
    
    steps[0].do(ctx)
    with pytest.raises(RuntimeError, match="failed"):
        steps[1].do(ctx)

@pytest.mark.skipif(os.name != "nt", reason="Windows sharing modes")
def test_lock_probe_abort(tmp_path):
    sys_dir = tmp_path / "_sys"
    sys_dir.mkdir()
    venv_dir = sys_dir / "env" / "venv"
    scripts = venv_dir / "Scripts"
    scripts.mkdir(parents=True)
    python_exe = scripts / "python.exe"
    python_exe.write_bytes(b"exe")
    
    findings = [{"name": "venv_interpreter_skew", "level": "warning", "detail": "patch-skew"}]
    steps = plan_venv_repair(sys_dir, findings)
    paths = {"venv_interp_backup": str(sys_dir / "data" / "backups" / "env" / "venv-interp" / "bkp")}
    ctx = OpContext(sys_dir, "op-1", "repair", paths, {})
    
    import _winapi
    handle = _winapi.CreateFile(str(python_exe), 0x80000000, 3, 0, 3, 0, 0)
    try:
        with pytest.raises(PermissionError):
            steps[0].do(ctx)
        assert python_exe.exists()
        assert not (scripts / "python.exe.lockprobe").exists()
    finally:
        _winapi.CloseHandle(handle)


def _require_real_venv(managed_py):
    reason = ("Explicit real venv skip requested" if os.environ.get("ENGRAM_SKIP_REAL_VENV_TESTS") == "1"
              else f"Embedded python not found at {managed_py}" if not managed_py.exists() else None)
    if reason:
        if os.environ.get("ENGRAM_REQUIRE_REAL_VENV") == "1":
            pytest.fail(reason)
        pytest.skip(reason)


def test_real_venv_refresh_and_regen(tmp_path):
    repo_root = Path(__file__).parent.parent.parent.parent
    managed_py = repo_root / "_sys" / "env" / "python" / "python.exe"
    _require_real_venv(managed_py)
        
    venv_dir = tmp_path / "venv"
    import subprocess
    # Seeded on purpose: console-script regeneration needs pip's vendored distlib inside the venv.
    subprocess.run([str(managed_py), "-m", "virtualenv", str(venv_dir)], check=True)
    
    venv_py = venv_dir / "Scripts" / "python.exe"
    assert venv_py.exists()
    
    subprocess.run([str(managed_py), "-m", "virtualenv", str(venv_dir)], check=True)
    
    site_packages = venv_dir / "Lib" / "site-packages"
    dist_info = site_packages / "fake-1.0.dist-info"
    dist_info.mkdir(parents=True, exist_ok=True)
    (dist_info / "entry_points.txt").write_text("[console_scripts]\nfake-tool = fake:main\n")
    
    def real_runner(argv, timeout):
        res = subprocess.run(argv, capture_output=True, text=True)
        return res.returncode, res.stdout + res.stderr
        
    res = regenerate_console_scripts(venv_dir, python_exe=venv_py, runner=real_runner)
    assert res.get("failed") == [], res
    assert (venv_dir / "Scripts" / "fake-tool.exe").exists()


def test_rebuild_commits_quarantine_backup_on_success(tmp_path):
    from core import backups
    sys_dir = tmp_path / "_sys"
    venv_dir = sys_dir / "env" / "venv"
    venv_dir.mkdir(parents=True)
    (venv_dir / "test.txt").write_text("old venv")
    steps = plan_venv_repair(sys_dir, [{"name": "venv_interpreter", "level": "error"}], runner=FakeRunner(0, json.dumps({"regenerated": 0, "failed": []})))
    paths = {"venv_backup": str(sys_dir / "data" / "backups" / "env" / "venv" / "bkp"),
             "venv_failed_backup": str(sys_dir / "data" / "backups" / "env" / "venv" / "failed")}
    ctx = OpContext(sys_dir, "op-1", "repair", paths, {})
    steps[0].do(ctx)
    states = [r.meta["state"] for r in backups.scan(sys_dir).valid if r.meta.get("op_id") == "op-1"]
    assert states == ["pending"]
    venv_dir.mkdir(parents=True)
    by_name = {s.name: s for s in steps}
    by_name["regenerate-console-scripts"].do(ctx)
    states = [r.meta["state"] for r in backups.scan(sys_dir).valid if r.meta.get("op_id") == "op-1"]
    assert states == ["committed"]


def test_regenerate_reports_missing_distlib_as_failure(tmp_path):
    venv_dir = tmp_path / "venv"
    venv_dir.mkdir()
    res = regenerate_console_scripts(
        venv_dir, python_exe=venv_dir / "python.exe",
        runner=lambda argv, timeout: (0, json.dumps({"error": "distlib.scripts not found"})))
    assert res["regenerated"] == 0 and res["failed"] and "distlib" in res["failed"][0]


def _patch_skew_ctx(tmp_path, runner):
    sys_dir = tmp_path / "_sys"
    scripts = sys_dir / "env" / "venv" / "Scripts"
    scripts.mkdir(parents=True)
    (scripts / "python.exe").write_text("ORIGINAL")
    steps = plan_venv_repair(
        sys_dir, [{"name": "venv_interpreter_skew", "level": "warning", "detail": "patch-skew"}], runner=runner)
    paths = {"venv_interp_backup": str(sys_dir / "data" / "backups" / "env" / "venv-interp" / "bkp")}
    return sys_dir, scripts, {s.name: s for s in steps}, OpContext(sys_dir, "op-1", "repair", paths, {})


def test_refresh_lock_probe_never_renames_interpreter(tmp_path, monkeypatch):
    _, scripts, steps, ctx = _patch_skew_ctx(tmp_path, FakeRunner())
    executable = scripts / "python.exe"
    original = executable.stat()
    rename = os.rename

    def refuse_probe(source, target):
        assert Path(source) != executable
        return rename(source, target)

    monkeypatch.setattr(os, "rename", refuse_probe)
    steps["backup-interpreter-files"].do(ctx)
    assert executable.stat().st_ino == original.st_ino


@pytest.mark.skipif(os.name != "nt", reason="Windows junction")
def test_refresh_preserves_unrelated_junction_and_hardlinks(tmp_path):
    import _winapi
    from core import env_ops

    def generate(argv, timeout):
        target = Path(argv[-1])
        (target / "Scripts").mkdir(parents=True, exist_ok=True)
        (target / "Scripts/python.exe").write_bytes(b"new")
        return 0, ""

    sys_dir, scripts, steps, ctx = _patch_skew_ctx(tmp_path, generate)
    external = tmp_path / "external"
    external.mkdir()
    first, second = external / "first", external / "second"
    first.write_bytes(b"package data")
    os.link(first, second)
    junction = scripts.parent / "Lib"
    _winapi.CreateJunction(str(external), str(junction))
    original = junction.lstat().st_ino, first.stat().st_ino
    result = env_ops.execute(sys_dir, "repair", list(steps.values()), paths=ctx.paths)
    assert result["phase"] == "COMMITTED"
    assert (scripts / "python.exe").read_bytes() == b"new"
    assert (junction.lstat().st_ino, second.stat().st_ino) == original


def _interrupted_operation(root, operation):
    sys_dir = root / "_sys"
    backup_root = sys_dir / "data/backups/env"
    live = sys_dir / "env/venv"
    paths = {"venv_interp_backup": backup_root / "venv-interp/original",
             "venv_backup": backup_root / "venv/original", "venv_failed_backup": backup_root / "venv/failed"}
    ctx = OpContext(sys_dir, "interrupt", "repair", paths, {})

    def runner(argv, timeout):
        scripts = Path(argv[-1]) / "Scripts"
        scripts.mkdir(parents=True)
        (scripts / "python.exe").write_bytes(b"updated")
        (scripts / "pythonw.exe").write_bytes(b"new file")
        return 0, ""

    if operation == "rebuild":
        findings = [{"name": "venv_interpreter", "level": "error"}]
        quarantine, create, *_ = plan_venv_repair(sys_dir, findings, runner=runner)
        return [quarantine.do, create.do], [create.undo, quarantine.undo], ctx, live
    findings = [{"name": "venv_interpreter_skew", "detail": "patch-skew"}]
    prepare, refresh, *_ = plan_venv_repair(sys_dir, findings, runner=runner)
    return [prepare.do, refresh.do], [refresh.undo], ctx, live


def test_rebuild_undo_finishes_interrupted_restore(tmp_path, monkeypatch):
    from core import backups

    forward, undo, ctx, live = _interrupted_operation(tmp_path, "rebuild")
    original = live / "original.txt"
    original.parent.mkdir(parents=True)
    original.write_text("original", encoding="utf-8")
    forward[0](ctx)
    write_meta = backups._write_meta

    def fail_finalization(path, meta):
        if meta["state"] == "restored":
            raise PermissionError("restore marker write")
        write_meta(path, meta)

    with monkeypatch.context() as inject:
        inject.setattr(backups, "_write_meta", fail_finalization)
        with pytest.raises(PermissionError, match="restore marker write"):
            undo[1](ctx)
    dest = ctx.paths["venv_backup"]
    assert original.is_file() and not (dest / backups.PAYLOAD).exists()
    assert backups.scan(ctx.sys_dir).valid[0].meta["state"] == "pending"
    for _ in range(2):
        undo[1](ctx)
        assert backups.scan(ctx.sys_dir).valid[0].meta["state"] == "restored"
        assert original.read_text(encoding="utf-8") == "original"


def _exit_after_mutation(root, operation, phase, boundary):
    from core import backups

    forward, undo, ctx, _ = _interrupted_operation(Path(root), operation)
    if phase == "undo":
        for step in forward:
            step(ctx)

    def stop_after(mutation):
        def call(*args, **kwargs):
            nonlocal boundary
            value = mutation(*args, **kwargs)
            boundary -= 1
            if boundary == 0:
                os._exit(73)
            return value
        return call

    backups._write_meta = stop_after(backups._write_meta)
    backups._move_dir = stop_after(backups._move_dir)
    for step in forward if phase == "forward" else undo:
        stop_after(step)(ctx)


@pytest.mark.parametrize("operation,phase,boundaries", [
    ("rebuild", "forward", 4), ("rebuild", "undo", 6),
    ("refresh", "forward", 7), ("refresh", "undo", 4),
])
def test_abrupt_exit_at_backup_refresh_and_undo_boundaries(tmp_path, operation, phase, boundaries):
    import subprocess
    import sys

    script = """
import runpy, sys
sys.path.insert(0, '_sys')
test, root, operation, phase, boundary = sys.argv[1:]
runpy.run_path(test)['_exit_after_mutation'](root, operation, phase, int(boundary))
"""
    for boundary in range(1, boundaries + 1):
        root = tmp_path / str(boundary)
        _, undo, ctx, live = _interrupted_operation(root, operation)
        executable = live / "Scripts/python.exe"
        executable.parent.mkdir(parents=True)
        executable.write_bytes(b"original")
        file_id = executable.stat().st_ino
        result = subprocess.run([sys.executable, "-c", script, __file__, str(root), operation, phase, str(boundary)],
                                capture_output=True, timeout=15)
        assert result.returncode == 73, (boundary, result.stderr)
        for _ in range(2):
            for step in undo:
                step(ctx)
            assert executable.read_bytes() == b"original"
            assert executable.stat().st_ino == file_id
            assert not (live / "Scripts/pythonw.exe").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows virtualenv layout and batch activation")
def test_seedless_refresh_installs_real_activators_and_keeps_packages(tmp_path, monkeypatch):
    import subprocess
    import sys

    pytest.importorskip("virtualenv")
    monkeypatch.setenv("VIRTUALENV_OVERRIDE_APP_DATA", str(tmp_path / "virtualenv-cache"))

    def runner(argv, timeout):
        result = subprocess.run([sys.executable, *argv[1:]], capture_output=True, text=True, timeout=timeout)
        return result.returncode, result.stdout + result.stderr

    _, scripts, steps, ctx = _patch_skew_ctx(tmp_path / "name with % and ' characters", runner)
    package = scripts.parent / "Lib/site-packages/local.txt"
    package.parent.mkdir(parents=True)
    package.write_bytes(b"local package")
    old_id = package.stat().st_ino
    steps["backup-interpreter-files"].do(ctx)
    steps["refresh-interpreter"].do(ctx)
    escaped_batch_path = str(scripts.parent).replace("%", "%%").encode()
    assert b'@set "VIRTUAL_ENV=' + escaped_batch_path + b'"' in (scripts / "activate.bat").read_bytes()
    result = subprocess.run([str(scripts / "python.exe"), "-c", "import sys; print(sys.prefix)"],
                            capture_output=True, text=True, timeout=15, check=True)
    assert Path(result.stdout.strip()) == scripts.parent
    assert package.stat().st_ino == old_id
    steps["refresh-interpreter"].undo(ctx)
    assert (scripts / "python.exe").read_text() == "ORIGINAL"
    assert package.stat().st_ino == old_id


@pytest.mark.parametrize("linked", [False, True])
def test_refresh_undo_restores_original_interpreter_files(tmp_path, linked):
    def failing(argv, timeout):
        return 1, "boom"
    sys_dir, scripts, by_name, ctx = _patch_skew_ctx(tmp_path, failing)
    executable = scripts / "python.exe"
    engine = sys_dir / "env/python.exe"
    if linked:
        executable.rename(engine)
        try:
            executable.symlink_to(Path("../../python.exe"))
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
            pytest.skip("account cannot create symlinks")
        assert executable.read_text() == "ORIGINAL"
    by_name["backup-interpreter-files"].do(ctx)
    with pytest.raises(RuntimeError):
        by_name["refresh-interpreter"].do(ctx)
    by_name["refresh-interpreter"].undo(ctx)
    assert executable.read_text() == "ORIGINAL"
    assert executable.is_symlink() is linked
    if linked:
        assert executable.readlink() == Path("../../python.exe")


def test_refresh_undo_restores_dangling_links_and_absence(tmp_path):
    from core import env_ops

    def failing(argv, timeout):
        target = Path(argv[-1])
        (target / "Scripts").mkdir()
        (target / "Scripts/python3.dll").symlink_to("wrong.dll")
        (target / "Scripts/python313.dll").symlink_to("also-missing.dll")
        (target / "Scripts/activate.bat").write_text("changed")
        (target / "Lib").mkdir()
        (target / "Lib/_virtualenv.pth").write_text("new")
        return 0, ""

    sys_dir, scripts, by_name, ctx = _patch_skew_ctx(tmp_path, failing)
    dangling = scripts / "python3.dll"
    extra = scripts / "python313.dll"
    activation = scripts / "activate.bat"
    activation.write_text("original")
    new_dir = scripts.parent / "Lib"
    try:
        dangling.symlink_to("missing.dll")
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        pytest.skip("account cannot create symlinks")
    result = env_ops.execute(sys_dir, "repair", list(by_name.values()) + [
        env_ops.Step("forced-failure", lambda ctx: (_ for _ in ()).throw(RuntimeError("failed after refresh"))),
    ], paths=ctx.paths)
    assert result["phase"] == "ROLLED_BACK"
    assert dangling.readlink() == Path("missing.dll")
    assert not os.path.lexists(extra)
    assert activation.read_text() == "original"
    assert not new_dir.exists()


def test_refresh_undo_fails_loudly_without_backup(tmp_path):
    sys_dir, scripts, by_name, ctx = _patch_skew_ctx(tmp_path, FakeRunner())
    with pytest.raises(RuntimeError, match="backup not found"):
        by_name["refresh-interpreter"].undo(ctx)


def test_regen_failure_raises_and_does_not_commit_backups(tmp_path):
    from core import backups
    sys_dir = tmp_path / "_sys"
    venv_dir = sys_dir / "env" / "venv"
    venv_dir.mkdir(parents=True)
    (venv_dir / "test.txt").write_text("old venv")
    bad = FakeRunner(0, json.dumps({"regenerated": 0, "failed": ["pip.exe"]}))
    steps = plan_venv_repair(sys_dir, [{"name": "venv_interpreter", "level": "error"}], runner=bad)
    paths = {"venv_backup": str(sys_dir / "data" / "backups" / "env" / "venv" / "bkp"),
             "venv_failed_backup": str(sys_dir / "data" / "backups" / "env" / "venv" / "failed")}
    ctx = OpContext(sys_dir, "op-1", "repair", paths, {})
    by_name = {s.name: s for s in steps}
    by_name["quarantine-venv"].do(ctx)
    venv_dir.mkdir(parents=True)
    with pytest.raises(RuntimeError, match="regeneration failed"):
        by_name["regenerate-console-scripts"].do(ctx)
    states = [r.meta["state"] for r in backups.scan(sys_dir).valid if r.meta.get("op_id") == "op-1"]
    assert states == ["pending"]


def test_combined_skew_and_stale_commits_only_after_regen(tmp_path):
    from core import backups
    sys_dir = tmp_path / "_sys"
    (sys_dir / "env" / "venv" / "Scripts").mkdir(parents=True)
    (sys_dir / "env" / "venv" / "Scripts" / "python.exe").write_text("X")
    findings = [{"name": "venv_interpreter_skew", "level": "warning", "detail": "patch-skew"},
                {"name": "console_scripts", "level": "warning", "detail": "stale-launchers: 1"}]
    bad = FakeRunner(0, json.dumps({"regenerated": 0, "failed": ["pip.exe"]}))
    steps = plan_venv_repair(sys_dir, findings, runner=bad)
    by_name = {s.name: s for s in steps}
    ctx = OpContext(sys_dir, "op-1", "repair",
                    {"venv_interp_backup": str(sys_dir / "data" / "backups" / "env" / "venv-interp" / "bkp")}, {})
    by_name["backup-interpreter-files"].do(ctx)
    by_name["record-interpreter-hashes"].do(ctx)
    st = lambda: [r.meta["state"] for r in backups.scan(sys_dir).valid if r.meta.get("op_id") == "op-1"]
    assert st() == ["pending"]
    with pytest.raises(RuntimeError):
        by_name["regenerate-console-scripts"].do(ctx)
    assert st() == ["pending"]


def _leftover_quarantine_tree(tmp_path):
    sys_dir = tmp_path / "_sys"
    site = sys_dir / "env" / "venv" / "Lib" / "site-packages"
    info = site / "pkg-1.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text("Name: pkg\nVersion: 1\n")
    (info / "RECORD").write_text("pkg.py,,\n")
    (site / "pkg.py").write_text("payload")
    old = site / "~duplicate.dist-info"
    old.mkdir()
    (old / "METADATA").write_text("Name: pkg\nVersion: 0\n")
    return sys_dir, site, info, old


@pytest.mark.parametrize("case", ["bare", "guessed", "unhealthy", "namespace", "unsafe"])
def test_swap_quarantine_keeps_unproven_ownership(tmp_path, monkeypatch, capsys, case):
    from core import backups, env_ops, python_manager, venv_manager, venv_repair
    sys_dir, site, info, old = _leftover_quarantine_tree(tmp_path)
    if case in ("bare", "guessed"):
        (old / "METADATA").unlink()
    elif case == "unhealthy":
        (info / "RECORD").write_text("pkg/missing.py,,\n")
    elif case == "namespace":
        (site / "pkg").mkdir()
        (info / "RECORD").write_text("pkg/,,\n")
    else:
        plain = venv_manager._pip_plain
        monkeypatch.setattr(venv_manager, "_pip_plain", lambda path: path != old and plain(path))
    monkeypatch.setattr(python_manager, "default_holders", lambda paths: [])
    result = env_ops.execute(sys_dir, "update", venv_repair.plan_pip_leftover_quarantine(sys_dir))
    assert result["status"] == "success" and old.exists()
    assert not backups.scan(sys_dir).valid
    assert f"[Warning] Pip leftover kept: {old}." in capsys.readouterr().out


@pytest.mark.parametrize("fault", ["health-race", "long-path", "wrong-op", "wrong-source"])
def test_swap_quarantine_revalidates_paths_and_backup_identity(tmp_path, monkeypatch, capsys, fault):
    from core import backups, env_ops, python_manager, venv_repair
    sys_dir, site, info, old = _leftover_quarantine_tree(tmp_path)
    monkeypatch.setattr(python_manager, "default_holders", lambda paths: [])
    steps = venv_repair.plan_pip_leftover_quarantine(sys_dir)
    ctx = env_ops.OpContext(sys_dir, "identity-op", "update", {}, {})
    steps[0].do(ctx)
    if fault == "health-race":
        (site / "pkg.py").unlink()
    elif fault == "long-path":
        monkeypatch.setattr(backups, "backups_root", lambda sys_dir: sys_dir / ("x" * 220))
    steps[1].do(ctx)
    if fault in ("health-race", "long-path"):
        assert old.exists() and not backups.scan(sys_dir).valid
        assert "[Warning] Pip leftover kept:" in capsys.readouterr().out
        return
    ref = backups.scan(sys_dir).valid[0]
    key = "op_id" if fault == "wrong-op" else "source_path"
    value = ref.meta[key]
    ref.meta[key] = "wrong"
    backups._write_meta(ref.path, ref.meta)
    with pytest.raises(RuntimeError, match="identity mismatch"):
        steps[1].undo(ctx)
    assert not old.exists() and (ref.path / backups.PAYLOAD / "METADATA").exists()
    ref.meta[key] = value
    backups._write_meta(ref.path, ref.meta)
    steps[1].undo(ctx)
    assert (old / "METADATA").read_text() == "Name: pkg\nVersion: 0\n"


@pytest.mark.parametrize('skip,missing', [(True, False), (False, True)])
def test_required_real_venv_cannot_skip(monkeypatch, skip, missing):
    monkeypatch.setenv('ENGRAM_REQUIRE_REAL_VENV', '1')
    monkeypatch.setenv('ENGRAM_SKIP_REAL_VENV_TESTS', '1' if skip else '0')
    monkeypatch.setattr(Path, 'exists', lambda self: not missing)
    with pytest.raises(pytest.fail.Exception):
        _require_real_venv(Path('managed-python.exe'))
