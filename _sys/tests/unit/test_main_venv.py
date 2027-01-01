"""Public plans and exact file changes in the provisioner's virtualenv."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from time import monotonic, perf_counter, sleep

import pytest

from apps_pip_fixture import wheel
from core import apps_cli, env_lock, env_ops, file_exchange, provisioner, repair, updater
from core.baseline_packages import BASELINE_PACKAGES, runtime_pins


def preview(root, output, *args, scope="main"):
    return apps_cli.run({"sys_dir": root, "args": [
        "environment", "preview", scope, *map(str, args), "--write-plan", str(output),
    ]})["exit_code"]


def apply(root, plan):
    approval = json.loads(plan.read_text("utf-8"))["digest"]
    return apps_cli.run({"sys_dir": root, "args": [
        "apply", "--plan", str(plan), "--approve", approval,
    ]})["exit_code"]


def snapshot(folder):
    return {path.relative_to(folder).as_posix(): (
                os.readlink(path) if path.is_symlink() else file_exchange.digest(path), path.lstat().st_mtime_ns)
            for path in folder.rglob("*") if path.is_file()}


def test_main_reserved_for_provisioner(tmp_path, capsys):
    independent = tmp_path / "independent"
    independent.mkdir()
    assert preview(tmp_path, tmp_path / "wrong.json", "--takeover", independent) in (3, 4)
    captured = capsys.readouterr()
    assert "main belongs to this installation's own environment" in captured.out + captured.err


@pytest.fixture
def installation(tmp_path):
    source = os.environ.get("ENGRAM_TEST_EMBEDDED")
    if not source or os.name != "nt":
        pytest.skip("Supply a copy of the Windows embedded runtime with pip and virtualenv.")
    root = tmp_path / "_sys"
    exe = provisioner.portable_python_exe(root)
    shutil.copytree(source, exe.parent, ignore=shutil.ignore_patterns("__pycache__", "pip-cache"))
    defaults = root / "defaults"
    defaults.mkdir()
    shutil.copyfile(Path(provisioner.__file__).resolve().parents[1] / "defaults/requirements-runtime.txt",
                    defaults / "requirements-runtime.txt")
    live = provisioner.venv_python_exe(root).parents[1]
    subprocess.run([str(exe), "-I", "-B", "-m", "virtualenv", "--no-download",
                    "--app-data", str(tmp_path / "app-data"), str(live)], check=True, capture_output=True)
    index = tmp_path / "wheels"
    index.mkdir()
    pins = runtime_pins()
    for name, _ in BASELINE_PACKAGES:
        wheel(index, name, pins[name].split("==")[1])
    wheel(index, "known", "1.0", entry=True)
    wheel(index, "missing", "1.0")
    wheel(index, "different", "1.0")
    install(live, index, *[pins[name] for name, _ in BASELINE_PACKAGES], "known", "missing", "different")
    (index / "missing-1.0-py3-none-any.whl").unlink()
    (live / "Lib/site-packages/different.py").write_text("value = 42\n", encoding="utf-8")
    return root, live, index


def install(live, index, *specs):
    subprocess.run([str(live / "Scripts/python.exe"), "-I", "-m", "pip", "--isolated",
                    "--disable-pip-version-check", "install", "--no-index", "--find-links",
                    str(index), *specs], check=True, capture_output=True)


@pytest.mark.parametrize("flags", [[], ["--yes", "--force"]])
def test_adopted_updater_refuses_before_discovery(tmp_path, monkeypatch, flags):
    root = tmp_path / "_sys"
    record = root / "data/state/main-venv.json"
    record.parent.mkdir(parents=True)
    record.write_bytes(b'{"schema":1,"current":{}}')
    before = snapshot(root)
    monkeypatch.setattr(updater, "_SYS_DIR", root)
    monkeypatch.setattr(updater, "_PORTABLE_ROOT", tmp_path)
    monkeypatch.setattr(updater.provisioner, "load_json_with_fallback",
                        lambda *args: pytest.fail("Updater entered legacy discovery"))
    result = updater.run({"args": flags})
    assert result["status"] == "failed"
    assert "apps environment preview main" in result["detail"]
    assert snapshot(root) == before


def test_full_updater_excludes_takeover_during_discovery(tmp_path, monkeypatch):
    from checks import check_tool_updates

    root = tmp_path / "_sys"
    monkeypatch.setattr(updater, "_SYS_DIR", root)
    monkeypatch.setattr(updater, "_PORTABLE_ROOT", tmp_path)
    monkeypatch.setattr(provisioner, "load_json_with_fallback", lambda *_: {})
    record = root / "data/state/main-venv.json"
    proposal = root / "proposal.json"

    def discover(**kwargs):
        try:
            with env_lock.guard(root, "concurrent-takeover", settle_exchange=False):
                record.parent.mkdir(parents=True, exist_ok=True)
                record.write_bytes(b'{"schema":1,"current":{}}')
        except env_lock.EnvLockBusy:
            pass
        proposal.write_text("{}", encoding="utf-8")
        return {"errors": ["stop after discovery"]}

    monkeypatch.setattr(check_tool_updates, "run", discover)
    updater.run({"args": ["--yes", "--force", "--offline"]})
    assert proposal.is_file()
    assert not record.exists()


def test_full_updater_stops_when_takeover_holds_lock(tmp_path, monkeypatch):
    root = tmp_path / "_sys"
    monkeypatch.setattr(updater, "_SYS_DIR", root)
    monkeypatch.setattr(updater, "_PORTABLE_ROOT", tmp_path)
    monkeypatch.setattr(provisioner, "load_json_with_fallback",
                        lambda *_: pytest.fail("Updater entered discovery while takeover held the lock"))
    with env_lock.guard(root, "concurrent-takeover", settle_exchange=False):
        before = snapshot(root)
        result = updater.run({"args": ["--yes", "--force", "--offline"]})
        assert result["exit_code"] == 11
        assert snapshot(root) == before


@pytest.mark.parametrize("flags", [[], ["--force"]])
def test_adopted_deploy_refuses_before_writes(tmp_path, monkeypatch, flags):
    root = tmp_path / "_sys"
    record = root / "data/state/main-venv.json"
    record.parent.mkdir(parents=True)
    record.write_bytes(b'{"schema":1,"current":{}}')
    before = snapshot(tmp_path)
    monkeypatch.setattr(provisioner, "_load_runtimes", lambda *_: ({}, {}, {}))
    monkeypatch.setattr(provisioner, "_load_tool_catalog", lambda *_: {})
    monkeypatch.setattr(provisioner, "_deploy", lambda *_: pytest.fail("Legacy deploy ran"))
    result = provisioner.deploy({"sys_dir": root, "base_dir": tmp_path, "args": flags, "state": {}})
    assert result["status"] == "failed"
    assert "apps environment preview main" in result["detail"]
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize("entry", ["setup.py", "provisioner.py"])
@pytest.mark.parametrize("busy", [False, True])
def test_standalone_deploy_reports_refusal(tmp_path, entry, busy):
    root = tmp_path / "_sys"
    source = Path(provisioner.__file__).parents[1]
    shutil.copytree(source / "core", root / "core", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(source / "defaults", root / "defaults")
    record = root / "data/state/main-venv.json"
    record.parent.mkdir(parents=True)
    record.write_text('{"schema":1,"current":{}}', encoding="utf-8")
    before = snapshot(root)

    def run():
        return subprocess.run([sys.executable, "-B", str(root / "core" / entry), "--force"],
                              cwd=tmp_path, capture_output=True, text=True, timeout=30)

    if busy:
        with env_lock.guard(root, "standalone-test"):
            result = run()
        assert result.returncode == 11
        assert "finish or close" in (result.stdout + result.stderr).lower()
    else:
        result = run()
        assert result.returncode == 1
        assert "apps environment preview main" in result.stdout + result.stderr
    assert snapshot(root) == before


@pytest.mark.parametrize("scope", ["packages", "venv", "python"])
def test_adopted_maintenance_refuses_before_diagnostics(tmp_path, monkeypatch, scope):
    root = tmp_path / "_sys"
    record = root / "data/state/main-venv.json"
    record.parent.mkdir(parents=True)
    record.write_bytes(b'{"schema":1,"current":{}}')
    before = snapshot(root)
    monkeypatch.setattr(repair, "detect", lambda *args, **kwargs: pytest.fail("Legacy diagnostics ran"))
    result = repair.update_env_main(
        {"sys_dir": root, "base_dir": tmp_path, "args": ["--apply", "--yes", "--force"]}, {scope},
    )
    assert result["exit_code"] == 11
    assert "apps environment preview main" in result["detail"]
    assert snapshot(root) == before


@pytest.mark.timeout(150)
def test_main_reconciles_changed_declarations_and_undoes(installation, tmp_path, monkeypatch):
    from core import main_venv

    root, live, index = installation
    subprocess.run([str(provisioner.venv_python_exe(root)), "-I", "-B", "-m", "pip", "uninstall", "--yes", "pywinpty"],
                   check=True, capture_output=True)
    takeover = tmp_path / "takeover.json"
    assert preview(root, takeover, "--takeover", "--direct", "filelock", "--index", index) == 0
    assert apply(root, takeover) == 0
    pins = runtime_pins()
    requirements = root / "defaults/requirements-runtime.txt"
    text = requirements.read_text("utf-8")
    updated = text.replace(pins["filelock"], "filelock==88.0").replace(pins["psutil"], "psutil==88.0")
    updated = updated.replace(pins["pywinpty"], "pywinpty==88.0")
    requirements.write_text(updated, encoding="utf-8")
    wheel(index, "filelock", "88.0")
    wheel(index, "psutil", "88.0")
    wheel(index, "pywinpty", "88.0")
    plan = tmp_path / "reconcile.json"
    before = snapshot(live)
    filtered = []
    declared_roots = main_venv._declared_roots

    def track_roots(requirements, direct):
        filtered.append(dict(requirements))
        return declared_roots(requirements, direct)

    with monkeypatch.context() as patch:
        patch.setattr(main_venv, "_declared_roots", track_roots)
        assert preview(root, plan, "--index", index) == 0
    assert len(filtered) == 1
    body = json.loads(plan.read_bytes())["body"]
    assert body["target"]["packages"]["psutil"]["version"] == "88.0"
    assert body["target"]["packages"]["pywinpty"]["version"] == "88.0"
    assert body["target"]["packages"]["filelock"]["version"] == pins["filelock"].split("==")[1]
    assert snapshot(live) == before
    record = root / "data/state/main-venv.json"
    approved_before = record.read_bytes()
    all_before = snapshot(root)
    with pytest.raises(SystemExit) as denied:
        apps_cli.run({"sys_dir": root, "args": ["apply", "--plan", str(plan)]})
    assert denied.value.code == 2
    assert snapshot(root) == all_before

    requirements.write_text(updated.replace("psutil==88.0", "psutil==87.0"), encoding="utf-8")
    stale_before = snapshot(root)
    assert apply(root, plan) != 0
    assert snapshot(root) == stale_before
    requirements.write_text(updated, encoding="utf-8")

    publish = file_exchange._publication
    with monkeypatch.context() as patch:
        def fail_publish(path, prepared, expected):
            if path == record and prepared and prepared.name == "record-publish":
                raise PermissionError("test publication refusal")
            return publish(path, prepared, expected)

        patch.setattr(file_exchange, "_publication", fail_publish)
        assert apply(root, plan) != 0
    assert {key: row[0] for key, row in snapshot(live).items()} == {
        key: row[0] for key, row in before.items()
    }
    assert record.read_bytes() == approved_before
    acquire = env_lock.acquire
    locks = []
    with monkeypatch.context() as patch:
        def record_lock(*args, **kwargs):
            lock = acquire(*args, **kwargs)
            locks.append(lock)
            return lock

        patch.setattr(env_lock, "acquire", record_lock)
        assert apply(root, plan) == 0
    assert len(locks) == 1
    packages = json.loads(record.read_bytes())["current"]["packages"]
    assert packages["psutil"]["version"] == packages["pywinpty"]["version"] == "88.0"
    undo = tmp_path / "undo.json"
    assert preview(root, undo, "--undo") == 0
    assert apply(root, undo) == 0
    # Undo restores package payloads. The changed source's generated cache stays invalidated.
    cache = set((live / "Lib/site-packages/__pycache__").glob("psutil.*.pyc"))
    assert not cache
    assert {key: row[0] for key, row in snapshot(live).items()} == {
        key: row[0] for key, row in before.items() if not key.startswith("Lib/site-packages/__pycache__/psutil.")
    }
    redo = tmp_path / "redo.json"
    assert preview(root, redo, "--undo") == 0
    assert apply(root, redo) == 0
    for operation, version, requirement in (
        ("--add", "1.0", "unrelated>=1.0"),
        ("--update", "2.0", "unrelated==2.0"),
    ):
        wheel(index, "unrelated", version)
        edit = tmp_path / f"edit-{version}.json"
        assert preview(root, edit, operation, requirement, "--index", index) == 0
        assert apply(root, edit) == 0
        current = json.loads(record.read_bytes())["current"]
        assert current["direct"]["filelock"] == pins["filelock"]
        assert current["packages"]["filelock"]["version"] == pins["filelock"].split("==")[1]
        assert current["packages"]["unrelated"]["version"] == version
    restore = tmp_path / "restore.json"
    assert preview(root, restore, "--restore-previous", "--index", index) == 0
    assert apply(root, restore) == 0
    current = json.loads(record.read_bytes())["current"]
    assert current["direct"]["unrelated"] == "unrelated>=1.0"
    assert current["packages"]["unrelated"]["version"] == "1.0"


@pytest.mark.skipif(os.name != "nt", reason="Windows journal byte locking")
def test_main_list_reports_unknown_state_while_committed_journal_is_unreadable(tmp_path, capsys):
    import msvcrt

    env_ops.execute(tmp_path, "probe", [])
    path = env_ops.journal_path(tmp_path)
    with path.open("r+b") as stream:
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        result = apps_cli.run({"sys_dir": tmp_path, "args": ["environment", "list", "main"]})
        assert result["exit_code"] == 4
        output = capsys.readouterr()
        assert not output.out
        assert str(path) in output.err
        assert "state is unknown" in output.err.lower()
        assert "try again" in output.err.lower()
    assert apps_cli.run({"sys_dir": tmp_path, "args": ["environment", "list", "main"]})["exit_code"] == 0


@pytest.mark.timeout(150)
def test_main_reports_damaged_distributions(installation, tmp_path, capsys):
    root, live, index = installation
    site = live / "Lib/site-packages"
    ghost = site / "ghost_demo-1.0.dist-info"
    ghost.mkdir()
    damaged = site / "missing-1.0.dist-info"
    (damaged / "RECORD").unlink()
    (damaged / "entry_points.txt").write_text("missing section header\n", encoding="utf-8")
    before = snapshot(live)

    def check_listing():
        result = apps_cli.run({"sys_dir": root, "args": ["environment", "list", "main"]})
        output = capsys.readouterr()
        assert result["exit_code"] == 0, output.err
        assert json.loads(output.out)["damaged"] == [ghost.name, damaged.name]

    plan = tmp_path / "takeover.json"
    check_listing()
    assert preview(root, plan, "--takeover", "--index", index) == 0
    message = capsys.readouterr().out
    assert "damaged" in message.lower() and ghost.name in message and damaged.name in message
    check_listing()
    assert apply(root, plan) == 0
    capsys.readouterr()
    check_listing()
    assert snapshot(live) == before
    assert ghost.is_dir()
    receipt = json.loads((root / "data/state/main-venv.json").read_bytes())["current"]
    assert "missing" not in receipt["packages"]
    assert "Lib/site-packages/missing.py" in receipt["scaffold"]


@pytest.mark.timeout(150)
def test_main_repairs_only_recorded_damage(installation, tmp_path, monkeypatch, capsys):
    from core import apps_environment_ops, main_venv

    root, live, index = installation
    site = live / "Lib/site-packages"
    takeover = tmp_path / "takeover.json"
    assert preview(root, takeover, "--takeover", "--index", index) == 0
    assert apply(root, takeover) == 0
    capsys.readouterr()
    record = root / main_venv.RECORD
    original_record = record.read_bytes()
    original_mtime = record.stat().st_mtime_ns
    missing = site / "known-1.0.dist-info/RECORD"
    source = site / "known.py"
    launcher = live / "Scripts/hello.exe"
    repaired = {path: path.read_bytes() for path in (missing, source, launcher)}
    missing.unlink()
    source.write_bytes(b"changed")
    launcher.write_bytes(b"damaged")
    cache = site / "__pycache__"
    cache.mkdir(exist_ok=True)
    stale = cache / "known.cpython-315.pyc"
    source_less = cache / "private.cpython-315.pyc"
    neighbour = missing.with_name("private.txt")
    for path in (stale, source_less, neighbour):
        path.write_bytes(b"keep or discard by ownership")

    untouched = site / "missing.py"
    untouched.write_bytes(b"leave until reinstall")
    skipped = site / "missing-1.0.dist-info/RECORD"
    retained = main_venv._blob(root, file_exchange.digest(skipped))
    retained.unlink()
    metadata = skipped.with_name("METADATA")
    corrupt = main_venv._blob(root, file_exchange.digest(metadata))
    skipped_checksum = corrupt.name
    corrupt.write_bytes(b"corrupt retained RECORD")
    skipped.unlink()
    plan = tmp_path / "repair.json"
    assert preview(root, plan, "--repair") == 0
    output = capsys.readouterr().out
    for path in (*repaired, source_less, neighbour, untouched, skipped):
        assert path.relative_to(live).as_posix() in output
    assert "Missing" in output and "Damaged" in output
    assert "--reinstall missing" in output

    capsys.readouterr()
    digest = file_exchange.digest
    with monkeypatch.context() as patch:
        def unreadable(path):
            if path == neighbour:
                raise PermissionError(f"test unreadable: {path}")
            return digest(path)

        patch.setattr(file_exchange, "digest", unreadable)
        assert preview(root, tmp_path / "unreadable.json", "--repair") == 3
    assert neighbour.name in capsys.readouterr().out

    before = snapshot(live)
    stale.write_bytes(b"cache changed after approval")
    assert apply(root, plan) != 0
    stale.write_bytes(b"keep or discard by ownership")
    # Public rollback restores damaged bytes and the absence of RECORD after interruption.
    body = apps_environment_ops.read_plan_evidence(plan, json.loads(plan.read_bytes())["body"])
    with pytest.raises(env_ops.SimulatedCrash):
        apps_environment_ops.apply_environment(root, body, crash_after="exchange")
    assert apply(root, plan) != 0
    result = repair.repair_main({"sys_dir": root, "base_dir": root.parent, "args": ["--rollback", "--json"]})
    assert result["phase"] == "ROLLED_BACK"
    assert snapshot(live).keys() == before.keys()
    assert {path: value[0] for path, value in snapshot(live).items()} == {
        path: value[0] for path, value in before.items()
    }
    assert apply(root, plan) == 0
    for path, content in repaired.items():
        assert path.read_bytes() == content
    assert not stale.exists() and not skipped.exists()
    after = snapshot(live)
    for path in (source_less, neighbour, untouched):
        relative = path.relative_to(live).as_posix()
        assert after[relative] == before[relative]
    assert record.read_bytes() == original_record
    assert record.stat().st_mtime_ns == original_mtime

    missing.write_bytes(b"known.py,,\n\xff\n")
    corrupt_record = tmp_path / "corrupt-record.json"
    assert preview(root, corrupt_record, "--repair") == 0
    assert apply(root, corrupt_record) == 0
    assert missing.read_bytes() == repaired[missing]

    wheel(index, "missing", "1.0")
    reinstall = tmp_path / "reinstall.json"
    assert preview(root, reinstall, "--reinstall", "missing", "--wheel",
                   index / "missing-1.0-py3-none-any.whl") == 0
    assert apply(root, reinstall) == 0
    new_checksum = file_exchange.digest(skipped)
    new_retained = main_venv._blob(root, new_checksum)
    assert file_exchange.digest(new_retained) == new_checksum
    assert file_exchange.digest(corrupt) == skipped_checksum
    assert untouched.read_bytes() != b"leave until reinstall"

    skipped.unlink()
    new_retained.unlink()
    capsys.readouterr()
    assert preview(root, tmp_path / "blocked.json", "--repair") == 3
    guidance = capsys.readouterr().out
    assert "Use the retained wheel with" in guidance and "--reinstall missing" in guidance
    saved_wheel = tmp_path / "saved-wheel.json"
    assert preview(root, saved_wheel, "--reinstall", "missing") == 0
    assert apply(root, saved_wheel) == 0
    assert skipped.is_file()
    assert preview(root, tmp_path / "healthy.json", "--repair") == 3


@pytest.mark.timeout(150)
def test_main_refuses_competing_live_record_claims(installation, tmp_path, capsys):
    root, live, index = installation
    takeover = tmp_path / "takeover.json"
    assert preview(root, takeover, "--takeover", "--index", index) == 0
    assert apply(root, takeover) == 0
    site = live / "Lib/site-packages"
    wheel(index, "known", "2.0", entry=True)
    modes = {
        "update": ("--update", "known==2.0", "--index", index),
        "remove": ("--remove", "known", "--index", index),
        "reinstall": ("--reinstall", "known"),
        "repair": ("--repair",),
    }
    for name, options in modes.items():
        if name == "repair":
            (site / "known.py").write_bytes(b"damaged")
        assert preview(root, tmp_path / f"approved-{name}.json", *options) == 0
    (site / "known-1.0.dist-info/RECORD").unlink()
    wheel(index, "claimant", "1.0", payload={"known.py": "value = 'claimant'\n"})
    install(live, index, "claimant")
    before = snapshot(live)

    capsys.readouterr()
    for name, options in modes.items():
        assert apply(root, tmp_path / f"approved-{name}.json") != 0
        captured = capsys.readouterr()
        assert "Lib/site-packages/known.py is claimed by both known and claimant" in captured.out + captured.err
        assert preview(root, tmp_path / f"blocked-{name}.json", *options) == 3
        assert "Lib/site-packages/known.py is claimed by both known and claimant" in capsys.readouterr().out
    assert snapshot(live) == before


def test_main_same_version_wheel_preserves_sourceless_cache_and_lists_exchange(installation, tmp_path, capsys):
    root, live, index = installation
    takeover = tmp_path / "takeover.json"
    assert preview(root, takeover, "--takeover", "--index", index) == 0
    assert apply(root, takeover) == 0
    cache = live / "Lib/site-packages/__pycache__/new_module.cpython-315.pyc"
    cache.parent.mkdir(exist_ok=True)
    cache.write_bytes(b"private sourceless bytecode")
    stale = cache.with_name("known.cpython-315.pyc")
    stale.write_bytes(b"stale owned cache")
    replacement = tmp_path / "replacement"
    replacement.mkdir()
    artifact = wheel(replacement, "known", "1.0", payload={"new_module.py": "value = 42\n"})
    (live / "Lib/site-packages/known.py").write_bytes(b"damaged")
    (live / "Lib/site-packages/known-1.0.dist-info/WHEEL").unlink()
    before = snapshot(live)
    capsys.readouterr()
    plan = tmp_path / "replace.json"
    assert preview(root, plan, "--reinstall", "known", "--wheel", artifact) == 0
    output = capsys.readouterr().out
    assert "Removed: none" not in output
    assert "Removed paths:" in output and "Scripts/hello.exe" in output
    assert "Removed entry points: hello" in output
    assert "Added paths:" in output and "Lib/site-packages/new_module.py" in output
    body = json.loads(plan.read_bytes())["body"]
    paths = body["main_paths"]
    assert {path: paths[path]["action"] for path in (
        "Lib/site-packages/new_module.py", "Lib/site-packages/known.py", "Lib/site-packages/known-1.0.dist-info/WHEEL",
        cache.relative_to(live).as_posix(), stale.relative_to(live).as_posix(), "Scripts/hello.exe",
    )} == {
        "Lib/site-packages/new_module.py": "added", "Lib/site-packages/known.py": "replaced",
        "Lib/site-packages/known-1.0.dist-info/WHEEL": "restored", cache.relative_to(live).as_posix(): "kept",
        stale.relative_to(live).as_posix(): "removed", "Scripts/hello.exe": "removed",
    }
    assert apply(root, plan) == 0
    after = snapshot(live)
    assert {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)} == {
        path for path, row in paths.items() if row["action"] != "kept"
    }


@pytest.mark.timeout(150)
def test_main_checks_do_not_run_startup_hooks(installation, tmp_path, monkeypatch):
    root, live, index = installation
    base = provisioner.portable_python_exe(root).parent
    unrelated = base / "Lib/site-packages/known-99.0.dist-info"
    unrelated.mkdir()
    (unrelated / "METADATA").write_text("Name: known\nVersion: 99.0\n", encoding="utf-8")
    marker = tmp_path / "live-started"
    (live / "Lib/site-packages/startup_probe.pth").write_text(
        f"import pathlib; pathlib.Path({str(marker)!r}).touch()\n", encoding="utf-8")

    takeover = tmp_path / "takeover.json"
    assert preview(root, takeover, "--takeover", "--index", index) == 0
    assert apply(root, takeover) == 0
    plan = tmp_path / "remove.json"
    assert preview(root, plan, "--remove", "known", "--index", index) == 0
    with monkeypatch.context() as patch:
        def no_child(*args, **kwargs):
            pytest.fail("Applying a staged removal started a child process")

        patch.setattr(subprocess, "run", no_child)
        assert apply(root, plan) == 0
    assert not (live / "Lib/site-packages/known.py").exists()
    assert not marker.exists()


@pytest.mark.timeout(150)
def test_main_reports_cleanup_failure_after_commit(installation, tmp_path, monkeypatch, capsys):
    root, live, index = installation
    takeover = tmp_path / "takeover.json"
    assert preview(root, takeover, "--takeover", "--index", index) == 0
    assert apply(root, takeover) == 0
    plan = tmp_path / "remove.json"
    assert preview(root, plan, "--remove", "known", "--index", index) == 0
    capsys.readouterr()
    rmtree = shutil.rmtree

    def block_cleanup(path, *args, **kwargs):
        if next(Path(path).glob("*/record-before"), None):
            raise PermissionError("simulated sharing violation")
        return rmtree(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "rmtree", block_cleanup)
        assert apply(root, plan) == 0

    journal = env_ops.latest_journal(root)
    assert journal["phase"] == "COMMITTED"
    work = Path(journal["paths"]["work"])
    assert work.is_dir()
    output = capsys.readouterr()
    message = output.out + output.err
    assert "Warning: Exchange cleanup" in message
    assert str(work.parent) in message
    assert env_ops.install_command(root, "repair --rollback") in message.splitlines()
    before = snapshot(root)
    assert apply(root, plan) == 5
    assert snapshot(root) == before
    assert repair.repair_main({"sys_dir": root, "base_dir": tmp_path, "args": ["--rollback"]})["exit_code"] == 0
    assert not work.exists()
    assert not (live / "Lib/site-packages/known.py").exists()


@pytest.mark.timeout(150)
@pytest.mark.parametrize("changed", ["declarations", "runtime", "inventory"])
def test_main_checks_approval_before_and_after_settling(installation, tmp_path, monkeypatch, changed):
    root, live, index = installation
    plan = tmp_path / "takeover.json"
    assert preview(root, plan, "--takeover", "--index", index) == 0
    home = file_exchange._work_home(root)
    residue = home / "earlier-work" / "private"
    residue.parent.mkdir(parents=True)
    residue.write_bytes(b"leftover from an earlier exchange")
    declarations = root / "defaults/requirements-runtime.txt"
    runtime = provisioner.portable_python_exe(root).parent
    after_settlement = None
    settle_writer = env_lock.settle_writer

    def settle_and_change(path):
        nonlocal after_settlement
        settle_writer(path)
        assert not home.exists()
        if changed == "declarations":
            declarations.write_bytes(declarations.read_bytes() + b"\n# changed during settlement\n")
        elif changed == "runtime":
            (runtime / "runtime-note.txt").write_bytes(b"added during settlement\n")
        else:
            (live / "Lib/site-packages/local_only.py").write_bytes(b"value = 42\n")
        after_settlement = snapshot(root)
        after_settlement.pop(env_lock.lock_path(root).relative_to(root).as_posix())

    monkeypatch.setattr(env_lock, "settle_writer", settle_and_change)
    assert apply(root, plan) == 5
    assert after_settlement is not None
    assert snapshot(root) == after_settlement
    assert not home.exists()

    residue.parent.mkdir(parents=True)
    residue.write_bytes(b"leftover from an earlier exchange")
    before = snapshot(root)
    assert apply(root, plan) == 5
    assert snapshot(root) == before


@pytest.mark.timeout(150)
def test_main_takeover_change_and_undo(installation, tmp_path, capsys):
    root, live, index = installation
    wheel(index, "nested-demo", "1.0", payload={
        "nested_demo/__init__.py": "value = 1\n",
        "nested_demo/sub/resource.txt": "owned",
        "shared_demo/owned.txt": "owned",
    })
    install(live, index, "nested-demo")
    site = live / "Lib/site-packages"
    shared = site / "shared_demo/unowned.txt"
    shared.write_text("keep", encoding="utf-8")
    before = snapshot(live)
    plan = tmp_path / "takeover.json"
    assert preview(root, plan, "--takeover", "--direct", "filelock", "--index", index) == 0
    assert apply(root, plan) == 0
    assert snapshot(live) == before
    record = root / "data/state/main-venv.json"
    current = json.loads(record.read_bytes())["current"]
    assert current["direct"]["filelock"] == runtime_pins()["filelock"]
    assert current["packages"]["known"]["artifact"]["file"] == "known-1.0-py3-none-any.whl"
    for name in ("missing", "different"):
        assert current["packages"][name]["artifact"]["unknown"] is True
    spare_cache = site / "unowned.pyc"
    spare_cache.write_bytes(b"unowned bytecode")
    owned_cache = list((site / "__pycache__").glob("missing.*.pyc"))
    assert owned_cache
    remove = tmp_path / "remove.json"
    assert preview(root, remove, "--remove", "missing", "--remove", "nested-demo", "--index", index) == 0
    assert apply(root, remove) == 0
    subprocess.run([str(provisioner.venv_python_exe(root)), "-I", "-B", "-c", """
from importlib import metadata, util
assert util.find_spec('nested_demo') is None
for name in ('missing', 'nested-demo'):
    try:
        metadata.distribution(name)
    except metadata.PackageNotFoundError:
        continue
    raise AssertionError(f'{name} is still discoverable')
"""], check=True)
    assert not (site / "nested_demo").exists()
    assert not (site / "nested_demo-1.0.dist-info").exists()
    assert shared.read_text("utf-8") == "keep"
    assert not (site / "missing.py").exists()
    assert all(not path.exists() for path in owned_cache)
    assert spare_cache.read_bytes() == b"unowned bytecode"
    undo = tmp_path / "undo.json"
    assert preview(root, undo, "--undo") == 0
    assert "Added: missing 1.0" in capsys.readouterr().out
    assert apply(root, undo) == 0
    assert (site / "nested_demo/sub/resource.txt").read_text("utf-8") == "owned"
    assert (site / "nested_demo-1.0.dist-info/METADATA").is_file()
    after = snapshot(live)
    assert all(after[path][0] == checksum for path, (checksum, _) in before.items() if not path.endswith(".pyc"))
    assert spare_cache.read_bytes() == b"unowned bytecode"


@pytest.mark.timeout(150)
def test_main_refuses_unenumerable_ownership_and_stale_approval(installation, tmp_path, capsys):
    root, live, index = installation
    record = live / "Lib/site-packages/missing-1.0.dist-info/RECORD"
    original = record.read_bytes()
    record.write_bytes(original + b"../../../outside.txt,,\n")
    before = snapshot(live)
    assert preview(root, tmp_path / "unsafe.json", "--takeover", "--index", index) == 0
    assert "Damaged distributions, keep unowned bytes: missing-1.0.dist-info." in capsys.readouterr().out
    assert snapshot(live) == before

    record.write_bytes(original)
    plan = tmp_path / "stale.json"
    assert preview(root, plan, "--takeover", "--index", index) == 0
    with env_lock.guard(root, "another-operation", settle_exchange=False):
        busy_before = snapshot(root)
        assert apply(root, plan) == 11
        assert snapshot(root) == busy_before
    (live / "Lib/site-packages/known.py").write_text("value = 42\n", encoding="utf-8")
    before = snapshot(live)
    assert apply(root, plan) == 5
    error = capsys.readouterr().err
    assert "Main files changed since preview: known" in error
    assert "preview main --takeover" in error
    assert snapshot(live) == before
    assert not (root / "data/state/main-venv.json").exists()


@pytest.mark.parametrize("directory_first", [False, True])
@pytest.mark.timeout(150)
def test_main_preview_refuses_file_directory_conflict(installation, tmp_path, capsys, directory_first):
    root, live, index = installation
    first, second = "demo_resource", "demo_resource/child.txt"
    if directory_first:
        first, second = second, first
    wheel(index, "shape", "1.0", payload={first: "before"})
    install(live, index, "shape==1.0")
    takeover = tmp_path / "takeover.json"
    assert preview(root, takeover, "--takeover", "--index", index) == 0
    assert apply(root, takeover) == 0
    wheel(index, "shape", "2.0", payload={second: "after"})
    before = snapshot(live)
    assert preview(root, tmp_path / "update.json", "--update", "shape", "--index", index) == 3
    output = capsys.readouterr().out.replace("\\", "/")
    assert "File and directory conflict" in output
    assert first in output and second in output
    assert snapshot(live) == before


@pytest.mark.timeout(420)
def test_main_launcher_rehearsal(installation, tmp_path):
    root, live, index = installation
    source = Path(provisioner.__file__).resolve().parents[1]
    shutil.copytree(source / "core", root / "core", ignore=shutil.ignore_patterns("__pycache__", "pack-verifier"))
    shutil.copytree(source / "checks", root / "checks", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(source / "defaults", root / "defaults", dirs_exist_ok=True)
    shutil.copyfile(source / "dispatch.json", root / "dispatch.json")
    shutil.copyfile(source / "env.json", root / "env.json")
    (root / "config").mkdir()
    shutil.copyfile(source / "config/environment.json", root / "config/environment.json")
    launcher = tmp_path / "engram.cmd"
    shutil.copyfile(source.parent / "engram.cmd", launcher)
    caller = tmp_path / "caller with spaces"
    caller.mkdir()
    environ = dict(os.environ)
    environ["ENGRAM_SYS_DIR"] = "_sys"
    environ["PATH"] = str(tmp_path) + os.pathsep + environ["PATH"]
    def timed(label, run):
        start = perf_counter()
        try:
            return run()
        finally:
            print("MAIN REHEARSAL", label, round(perf_counter() - start, 2), flush=True)

    def command(*args, expect=0, extra_env=None):
        result = subprocess.run(["cmd.exe", "/d", "/c", "engram.cmd", *map(str, args)],
                                cwd=caller, env=environ | (extra_env or {}), text=True,
                                encoding="utf-8", errors="replace", capture_output=True, timeout=65)
        assert result.returncode == expect, (result.returncode, result.stdout[-2000:], result.stderr[-1500:])
        return result.stdout + result.stderr

    def review(label, *args, offline=True):
        plan = caller / f"{label} plan.json"
        output = timed(label + " preview", lambda: command(
            "apps", "environment", "preview", "main", *args,
            *(["--index", index] if offline else []), "--write-plan", plan.name,
        ))
        return next(line for line in output.splitlines() if line.startswith("engram apps apply ")), output

    def approved(line, *, shell="cmd.exe", expect=0, extra_env=None):
        if shell == "cmd.exe":
            invocation = f'cmd.exe /d /s /c "{line}"'
        else:
            script = caller / "apply.ps1"
            script.write_text(line + "\n", encoding="utf-8")
            invocation = [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)]
        result = subprocess.run(invocation, cwd=caller, env=environ | (extra_env or {}),
                                text=True, encoding="utf-8", errors="replace", capture_output=True, timeout=65)
        assert result.returncode == expect, (result.returncode, result.stdout[-2000:], result.stderr[-1500:])
        return result.stdout + result.stderr

    def payload_is(version):
        output = subprocess.check_output([str(live / "Scripts/python.exe"), "-I", "-B", "-c",
                                          "import demo_native, demo_native._bz2; demo_native.main()"],
                                         text=True)
        assert output.strip() == f"hello {version}"

    names = [f"demo-package-{number:02d}" for number in range(42)]
    for name in names:
        wheel(index, name, "1.0")
    binary = (provisioner.portable_python_exe(root).parent / "_bz2.pyd").read_bytes()
    native_path = "demo_native/_bz2.pyd"
    for version, data in (("1.0", binary), ("2.0", binary + b"test version 2")):
        wheel(index, "demo-native", version, payload={
            native_path: data,
            "demo_native/__init__.py": f'def main():\n    print("hello {version}")\n',
        })
    timed("seed 51 distributions", lambda: install(live, index, *names, "demo-native==1.0"))
    before = snapshot(live)
    line, _ = review("takeover", "--takeover")
    timed("takeover apply", lambda: approved(line, shell="powershell.exe"))
    assert snapshot(live) == before
    payload_is("1.0")

    wheel(index, "demo-extra", "1.0", payload={
        "demo_extra-1.0.dist-info/entry_points.txt":
            "[console_scripts]\ndemo-hello = demo_extra:main\n[gui_scripts]\ndemo-window = demo_extra:window\n",
        "demo_extra-1.0.data/scripts/demo-script.py": "#!python\nprint('raw script')\n",
        "demo_extra.py": "def main():\n    print('console script')\n"
                         "def window():\n    from pathlib import Path\n    import sys\n"
                         "    Path(sys.argv[1]).write_text('GUI script', encoding='utf-8')\n",
    })
    line, output = review("add", "--add", "demo-extra")
    assert "Added: demo-extra 1.0" in output
    timed("add apply", lambda: approved(line))
    scripts = live / "Scripts"
    assert subprocess.check_output([str(scripts / "demo-hello.exe")], text=True).strip() == "console script"
    raw = scripts / "demo-script.py"
    assert str(scripts / "python.exe") in raw.read_text("utf-8").splitlines()[0]
    assert subprocess.check_output([str(scripts / "python.exe"), "-B", str(raw)], text=True).strip() == "raw script"
    gui_result = caller / "gui-result.txt"
    subprocess.run([str(scripts / "demo-window.exe"), str(gui_result)], check=True, timeout=10)
    assert gui_result.read_text("utf-8") == "GUI script"
    line, output = review("update", "--update", "demo-native")
    assert "demo-native 1.0 -> 2.0" in output
    native_live = live / "Lib/site-packages" / native_path
    before = snapshot(live)
    with native_live.open("rb"):
        output = timed("locked update refusal", lambda: approved(line, expect=12))
        assert "_bz2.pyd" in output and "Close programs" in output
        assert snapshot(live) == before
        payload_is("1.0")
    timed("update apply", lambda: approved(line))
    payload_is("2.0")

    line, output = review("remove", "--remove", "demo-extra")
    assert "demo-extra (requested removal)" in output
    timed("remove apply", lambda: approved(line))
    assert not (live / "Lib/site-packages/demo_extra.py").exists()
    line, output = review("undo", "--undo", offline=False)
    assert "demo-extra" in output
    timed("undo apply", lambda: approved(line))
    assert (live / "Lib/site-packages/demo_extra.py").is_file()

    line, _ = review("interrupt", "--update", "demo-native==1.0")
    exchange = root / "core/file_exchange.py"
    code = exchange.read_text("utf-8")
    rename_end = "                raise OSError(f\"Cannot rename {self.path} to {destination}: {exc}\") from exc\n"
    assert code.count(rename_end) == 1
    exchange.write_text(code.replace(rename_end, rename_end +
        "            if os.environ.get('ENGRAM_REHEARSAL_INTERRUPT') and self.path.name == '_bz2.pyd':\n"
        "                os._exit(91)\n"), encoding="utf-8")
    before = snapshot(live)
    record = root / "data/state/main-venv.json"
    approved_record = record.read_bytes()
    timed("interruption", lambda: approved(line, expect=91, extra_env={"ENGRAM_REHEARSAL_INTERRUPT": "1"}))
    assert env_ops.active_journal(root)["kind"] == env_ops.FILE_EXCHANGE_KIND
    assert not native_live.exists()
    assert 'dispatch.bat" repair --rollback' in command("update", "--only", "python", expect=14)
    exe = provisioner.venv_python_exe(root)
    temporarily_missing = exe.with_suffix(".saved")
    exe.rename(temporarily_missing)
    try:
        timed("repair rollback", lambda: command("repair", "--rollback"))
    finally:
        temporarily_missing.rename(exe)
    assert env_ops.active_journal(root) is None
    assert record.read_bytes() == approved_record
    assert {path: value[0] for path, value in snapshot(live).items()} == {
        path: value[0] for path, value in before.items()
    }
    payload_is("2.0")

    runtime = root / "core/apps_pip_runtime.py"
    code = runtime.read_text("utf-8")
    before_run = "    try:\n        result = subprocess.run(\n"
    assert code.count(before_run) == 1
    runtime.write_text(code.replace(before_run,
        "    receipt = os.environ.get('ENGRAM_REHEARSAL_STAGE')\n"
        "    if receipt and '--prefix' in arguments and Path(arguments[arguments.index('--prefix') + 1]).name == 'staged':\n"
        "        arguments = list(map(str, arguments))\n"
        "        arguments[1] = f'import atexit; from pathlib import Path; atexit.register(Path({receipt!r}).touch)\\n' + arguments[1]\n"
        "        subprocess.Popen([str(exe), '-I', '-B', *arguments], cwd=exe.parent, env=environ,\n"
        "                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "        os._exit(92)\n" + before_run), encoding="utf-8")
    receipt = caller / "stage-child-done"
    before = snapshot(live)
    wheel(index, "demo-stage", "1.0")
    started = perf_counter()
    command("apps", "environment", "preview", "main", "--add", "demo-stage", "--index", index,
            "--write-plan", "stage-interrupted.json", expect=92,
            extra_env={"ENGRAM_REHEARSAL_STAGE": str(receipt)})
    deadline = monotonic() + 20
    while not receipt.exists() and monotonic() < deadline:
        sleep(0.05)
    assert receipt.is_file()
    staged = root / "data/temp/apps-resolver"
    assert any(staged.glob("preview-*/staged/Lib/site-packages/demo_stage.py"))
    assert snapshot(live) == before and record.read_bytes() == approved_record
    print("MAIN REHEARSAL staging interruption and child completion", round(perf_counter() - started, 2), flush=True)

    wheel(index, "demo-hand", "1.0")
    timed("pip by hand", lambda: install(live, index, "demo-hand"))
    line, output = review("hand", "--adopt")
    assert "demo-hand 1.0 (added by hand)" in output

    journal_source = root / "core/env_ops.py"
    code = journal_source.read_text("utf-8")
    commit = '                append_record("PHASE", name="COMMITTED")\n'
    assert code.count(commit) == 1
    journal_source.write_text(code.replace(commit, commit +
        "                if os.environ.get('ENGRAM_REHEARSAL_COMMIT_EXIT'):\n"
        "                    os._exit(93)\n"), encoding="utf-8")
    approved(line, expect=93, extra_env={"ENGRAM_REHEARSAL_COMMIT_EXIT": "1"})
    journal = env_ops.latest_journal(root)
    assert journal["phase"] == "COMMITTED"
    work = Path(journal["paths"]["work"])
    assert (work / "record-before").is_file()
    committed = record.read_bytes()
    before = snapshot(live)
    assert "committed revision is intact" in command("repair", "--rollback").lower()
    assert not work.exists()
    assert record.read_bytes() == committed and snapshot(live) == before
