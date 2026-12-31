"""Regression test for a real NameError introduced and fixed in this repo's
history: deploy()'s venv step referenced a `venv_failed` flag that had been
removed, which only crashed on the path where venv_py doesn't exist AND
creation fails - a path no existing test exercised (test_provisioner_autoinstall
always pre-creates a fake venv_py, so it never reaches this branch)."""
import pytest
import json
import subprocess
import sys
from pathlib import Path

from _sys.core.root import find_root

SYS_DIR = find_root(__file__)  # _sys/
sys.path.insert(0, str(SYS_DIR / "core"))
import provisioner as pv  # noqa: E402


def _make_deploy_ctx_no_venv(tmp_path: Path) -> dict:
    sys_dir = tmp_path / "_sys"
    sys_dir.mkdir()
    (sys_dir / "runtimes.json").write_text(
        json.dumps({"runtimes": {}, "tools": {}}), encoding="utf-8"
    )
    # Deliberately no env/venv/Scripts/python.exe - forces deploy() down the
    # "create venv" branch instead of the "already exists" shortcut.
    return {"base_dir": tmp_path, "sys_dir": sys_dir, "args": [], "state": {}}


def test_deploy_core_only_leaves_component_directories_absent(tmp_path):
    ctx = _make_deploy_ctx_no_venv(tmp_path)
    ctx["only"] = {"core"}

    assert pv.deploy(ctx)["status"] == "success"
    assert list(ctx["sys_dir"].iterdir()) == [ctx["sys_dir"] / "runtimes.json"]
    assert not (tmp_path / "workspace").exists()


def test_deploy_reports_venv_creation_failure_without_crashing(monkeypatch, tmp_path):
    ctx = _make_deploy_ctx_no_venv(tmp_path)

    def _failing_run(args, **kwargs):
        raise subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(pv.subprocess, "run", _failing_run)

    result = pv.deploy(ctx)  # must not raise NameError

    assert result["status"] == "failed"
    venv_failures = [f for f in result["failed"] if f["component"] == "venv"]
    assert len(venv_failures) == 1
    assert venv_failures[0]["status"] == "error"


def _ctx_with_existing_venv(tmp_path: Path) -> dict:
    ctx = _make_deploy_ctx_no_venv(tmp_path)
    venv_py = tmp_path / "_sys" / "env" / "venv" / "Scripts" / "python.exe"
    venv_py.parent.mkdir(parents=True)
    venv_py.write_bytes(b"")
    return ctx


def test_deploy_installs_virtualenv_when_venv_exists_but_module_missing(monkeypatch, tmp_path):
    ctx = _ctx_with_existing_venv(tmp_path)
    calls = []

    def _fake_run(args, **kwargs):
        calls.append(list(args))
        rc = 1 if list(args[1:]) == ["-c", "import virtualenv"] else 0
        return subprocess.CompletedProcess(args, rc)

    monkeypatch.setattr(pv.subprocess, "run", _fake_run)
    pv.deploy(ctx)
    pip = [c for c in calls if c[1:4] == ["-m", "pip", "install"] and "virtualenv" in c]
    assert len(pip) == 1 and pip[0][0] == sys.executable


def test_deploy_skips_virtualenv_install_when_already_importable(monkeypatch, tmp_path):
    ctx = _ctx_with_existing_venv(tmp_path)
    calls = []
    monkeypatch.setattr(pv.subprocess, "run",
                        lambda args, **kw: calls.append(list(args)) or subprocess.CompletedProcess(args, 0))
    pv.deploy(ctx)
    assert not [c for c in calls if "virtualenv" in c and "pip" in c]


@pytest.mark.parametrize("adopted", [False, True])
def test_deploy_legacy_venv_writes_only_before_adoption(monkeypatch, tmp_path, adopted):
    ctx = _ctx_with_existing_venv(tmp_path)
    ctx["only"] = {"venv"}
    if adopted:
        record = ctx["sys_dir"] / "data/state/main-venv.json"
        record.parent.mkdir(parents=True)
        record.write_text('{"schema":1,"current":{}}', encoding="utf-8")
    calls = []
    monkeypatch.setattr(pv.subprocess, "run",
                        lambda args, **kw: calls.append(list(args)) or subprocess.CompletedProcess(args, 0))

    result = pv.deploy(ctx)

    if adopted:
        assert result["status"] == "failed"
        assert "apps environment preview main" in result["failed"][0]["detail"]
        assert calls == []
    else:
        assert result["status"] == "success"
        assert [call[4] for call in calls if call[1:4] == ["-m", "pip", "install"]] == [
            name for name, _ in pv.BASELINE_PACKAGES
        ]


@pytest.mark.parametrize('existing,force,broken', [
    (False, False, False), (True, False, False), (True, True, False), (True, False, True)])
def test_runtime_pins_apply_only_to_fresh_targets(monkeypatch, tmp_path, existing, force, broken):
    ctx = _ctx_with_existing_venv(tmp_path) if existing else _make_deploy_ctx_no_venv(tmp_path)
    if broken:
        (ctx['sys_dir'] / 'env/venv/Scripts/python.exe').unlink()
    ctx['args'] = ['--force'] if force else []
    ctx['only'] = {'venv'}
    calls = []
    def run(args, **kwargs):
        calls.append(list(args))
        if args[1:3] == ['-m', 'virtualenv']:
            target = Path(args[3]) / 'Scripts/python.exe'
            target.parent.mkdir(parents=True, exist_ok=True)
            target.touch()
        return subprocess.CompletedProcess(args, 1 if args[1:3] == ['-c', 'import virtualenv'] else 0)
    monkeypatch.setattr(pv.subprocess, 'run', run)
    pv.deploy(ctx)
    specs = [c[4] for c in calls if c[1:4] == ['-m', 'pip', 'install']]
    assert len(specs) == 5
    assert all(('==' in spec) == (not existing) for spec in specs)
