"""Prove a Windows patch transaction and exact pin with two real publisher archives."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

SYSTEM = Path(__file__).resolve().parents[2] / "_sys"
sys.path.insert(0, str(SYSTEM))
from checks import backup_personal_data  # noqa: E402
from core import env_manifest, python_cli, python_env_restore, python_install, python_provider, python_registry, repair, updater  # noqa: E402
from core.python_artifact import Artifact  # noqa: E402


def version(exe):
    return subprocess.check_output([exe, "-I", "-B", "--version"], text=True, timeout=30).strip()


def verify_app_rebind(root, wheel, cli):
    pins = json.loads(Path(__file__).with_name("windows-python.lock.json").read_bytes())
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    assert wheel.name == pins["wheel"]["filename"] and digest == pins["wheel"]["sha256"]
    wheel_cache = root / python_env_restore._WHEELS
    wheel_cache.mkdir(parents=True)
    shutil.copyfile(wheel, wheel_cache / wheel.name)
    lock_store = root / python_env_restore._LOCKS
    lock_store.mkdir(parents=True)
    registry = python_registry.inventory(root)["registry"]
    old_id = next(key for key, build in registry["builds"].items() if build["state"] == "RETAINED")
    new_id = registry["series"]["3.14"]["active_build"]

    def create_lock(build_id):
        raw = json.dumps({"schema": 1, "build_sha256": registry["builds"][build_id]["sha256"],
                          "wheels": [{"filename": wheel.name, "sha256": digest}]}).encode("utf-8")
        reference = "sha256-" + hashlib.sha256(raw).hexdigest()
        (lock_store / (reference + ".json")).write_bytes(raw)
        return reference

    registry["environments"]["app-g1"] = {"build_id": old_id, "owner": "demo", "generation": 1,
                                          "root_rel": "AI/apps/demo/envs/app-g1", "lock_ref": create_lock(old_id)}
    registry["bindings"]["demo"] = {"kind": "app", "build_id": old_id, "env_id": "app-g1",
                                     "constraint_ref": "compatible-patch-v1"}
    target_lock = create_lock(new_id)
    previous_revision = registry["revision"]
    registry["revision"] += 1
    assert python_registry.publish(root, previous_revision, registry)["phase"] == "COMMITTED"
    initial = repair.repair_main({"sys_dir": root, "base_dir": root.parent,
                                 "args": ["--only", "python-envs", "--offline", "--apply", "--yes", "--json"]})
    assert initial["exit_code"] == 0, initial
    old = Path(cli("where", "--app", "demo")["executable"])
    before = python_registry.registry_path(root).read_bytes()
    args = ["rebind", "--app", "demo", "--lock", target_lock, "--probe"]
    preview = cli(*args, "markupsafe._speedups")
    assert preview["preview"] and not (root / preview["destination"]).exists()

    failure = python_cli.run({"sys_dir": root, "args": [*args, "engram_fixture_missing", "--apply", "--json"]})
    assert failure["phase"] == "ROLLED_BACK"
    assert python_registry.registry_path(root).read_bytes() == before
    assert old.is_file() and not (root / preview["destination"]).exists()

    applied = cli(*args, "markupsafe._speedups", "--apply")
    selected = Path(cli("where", "--app", "demo")["executable"])
    assert selected.samefile(root / applied["destination"] / "Scripts/python.exe")
    assert version(old) == "Python " + registry["builds"][old_id]["version"]
    assert version(selected) == "Python " + registry["builds"][new_id]["version"]
    assert cli(*args, "markupsafe._speedups", "--apply")["changed"] is False

    observed = cli("where", "--app", "demo")
    assert observed["retained_generations"] == [{"env_id": "app-g1", "generation": 1, "build_id": old_id}]
    rollback_args = ["rollback-app", "--app", "demo", "--to-env", "app-g1", "--probe"]
    before_rollback = python_registry.registry_path(root).read_bytes()
    assert cli(*rollback_args, "markupsafe._speedups")["preview"]
    failed = python_cli.run({"sys_dir": root, "args": [*rollback_args, "fixture_missing", "--apply", "--json"]})
    assert failed["phase"] == "ROLLED_BACK" and python_registry.registry_path(root).read_bytes() == before_rollback
    rolled_back = cli(*rollback_args, "markupsafe._speedups", "--apply")
    assert Path(cli("where", "--app", "demo")["executable"]).samefile(old)
    assert version(selected) == "Python " + registry["builds"][new_id]["version"]
    after = python_registry.inventory(root)["registry"]
    assert after["series"]["3.14"]["active_build"] == new_id and rolled_back["changed"]
    assert cli(*rollback_args, "markupsafe._speedups", "--apply")["changed"] is False
    return applied["revision"], rolled_back["revision"]


def main(cache, wheel):
    if sys.platform != "win32":
        raise RuntimeError("The patch proof requires Windows.")
    artifact = Artifact(**json.loads(Path(__file__).with_name("windows-python-patch.lock.json").read_bytes()))
    series = "3.14"
    with tempfile.TemporaryDirectory(prefix="engram-patch-") as tmp:
        base = Path(tmp)
        root = base / "system"
        project = base / "project 한글"
        (project / ".git").mkdir(parents=True)
        os.environ["ENGRAM_CALLER_CWD"] = str(project)
        env_manifest.write_manifest(root, {"schema_version": 1, "install_id": "wp3-patch-fixture",
                                            "root": {"physical": tmp, "logical": tmp}})

        def cli(*args):
            result = python_cli.run({"sys_dir": root, "args": [*args, "--json"]})
            if result["exit_code"]:
                raise RuntimeError(f"{args[0]} failed: {result}")
            return result

        initial = python_registry.new_document(root)
        # Seed the old release only in this disposable fixture using the real verifier and apply.
        baseline = python_install.InstallPlan(initial, [{"series": series, "status": "READY"}],
                                              [(series, artifact, cache / python_provider.asset_name(artifact))],
                                              offline=True)
        assert python_install.apply(root, baseline)["revision"] == 1
        old_path = Path(cli("where", series)["executable"])
        assert version(old_path) == "Python " + artifact.version
        pin = cli("pin", series)
        pin_before = Path(pin["pin"]).read_bytes()

        backup = base / "runtime backup 한글.zip"
        backup_personal_data.run_backup({"sys_dir": root, "base_dir": base,
                                         "args": ["--only", "python-runtime", "--out", str(backup)]})
        before = python_registry.registry_path(root).read_bytes()
        preview = cli("update", "--check", "--offline", "--cache-dir", str(cache))
        assert preview["plan"][0]["installed"] == artifact.version
        assert preview["plan"][0]["status"] == "READY"
        assert python_registry.registry_path(root).read_bytes() == before

        destination_cache = root / "data/setup-files/python-archives"
        destination_cache.mkdir(parents=True)
        shutil.copyfile(cache / preview["plan"][0]["asset"], destination_cache / preview["plan"][0]["asset"])

        def scoped_update(*flags):
            return updater.run({"sys_dir": root, "base_dir": base, "command": "update",
                                "args": ["--only", "python-versions", "--offline", "--json", *flags]})

        assert scoped_update()["plan"] == preview["plan"]
        assert python_registry.registry_path(root).read_bytes() == before
        updated = scoped_update("--yes")
        assert updated["revision"] == 2 and updated["plan"][0]["status"] == "UPDATED"
        new_version = updated["plan"][0]["version"]
        assert Path(pin["pin"]).read_bytes() == pin_before
        assert Path(cli("where", series)["executable"]).samefile(old_path)
        assert version(old_path) == "Python " + artifact.version
        cli("unpin")
        # A retained build with no registered app or project references can
        # still have an active process. Observe one owned child, then close it.
        before_scan = cli("doctor", series, "--scan-processes")
        assert not any("LIVE_PROCESS" in row["references"] for row in before_scan["builds"])
        with subprocess.Popen([old_path, "-I", "-B", "-u", "-c",
                               "print('ready', flush=True); input()"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
            try:
                assert child.stdout.readline().strip() == "ready"
                observed = cli("doctor", series, "--scan-processes")
                retained = next(row for row in observed["builds"] if row["state"] == "RETAINED")
                assert retained["retirement"] == "PROTECTED" and retained["references"] == ["LIVE_PROCESS"]
                assert observed["coverage"]["live_processes"] == "PARTIAL"
            finally:
                child.communicate(input="done\n", timeout=30)
        after_scan = cli("doctor", series, "--scan-processes")
        retained = next(row for row in after_scan["builds"] if row["state"] == "RETAINED")
        assert retained["retirement"] == "UNVERIFIED" and not retained["references"]
        saved = cli("doctor", series, "--scan-processes", "--backup", str(backup))
        retained = next(row for row in saved["builds"] if row["state"] == "RETAINED")
        assert retained["retirement"] == "PROTECTED" and retained["references"] == ["BACKUP_REFERENCE"]
        assert saved["coverage"]["backups"] == "PARTIAL"
        new_path = Path(cli("where", series)["executable"])
        assert not new_path.samefile(old_path) and version(new_path) == "Python " + new_version
        assert cli("update", "--offline", "--cache-dir", str(cache), "--yes")["revision"] == 2
        old_path.parent.rename(base / "held-previous-build")
        state = python_registry.registry_path(root).read_bytes()

        def repair_cli(*flags):
            return repair.repair_main({"sys_dir": root, "base_dir": base, "command": "repair",
                                       "args": ["--only", "python-versions", "--offline", "--json", *flags]})

        missing = repair_cli("--dry-run")
        assert missing["exit_code"] == 11 and "Missing offline archive" in missing["detail"]
        assert not old_path.parent.exists()
        name = python_provider.asset_name(artifact)
        shutil.copyfile(cache / name, destination_cache / name)
        preview_restore = repair_cli("--dry-run")
        assert preview_restore["exit_code"] == 0 and len(preview_restore["plan"]["steps"]) == 1
        assert not old_path.parent.exists()
        restored = repair_cli("--apply", "--yes")
        assert restored["exit_code"] == 0, restored
        assert version(old_path) == "Python " + artifact.version
        assert version(new_path) == "Python " + new_version
        assert python_registry.registry_path(root).read_bytes() == state
        app_revision, rollback_revision = verify_app_rebind(root, wheel, cli)
        print(json.dumps({"python_patch": "PASS", "old": artifact.version, "new": new_version,
                          "exact_pin_preserved": True, "old_executable_retained": True,
                          "offline_exact_restore": True, "unified_extra_scope": True,
                          "retained_live_process_detected": True, "retained_backup_reference_detected": True,
                          "revision": 2, "app_patch_rebind": "PASS", "app_revision": app_revision,
                          "app_generation_rollback": "PASS", "rollback_revision": rollback_revision}))


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
