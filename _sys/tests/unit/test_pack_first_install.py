"""Public pack install and launch against a real wheel and signed local catalog."""
from base64 import urlsafe_b64encode
from hashlib import sha256
from importlib import import_module
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from core import dispatcher, env_lock, env_manifest, env_ops, pack_apply, pack_cli, pack_install, pack_launch
from core import python_install
from core import updater
from test_default_pack_update import catalog_inputs, update_root
from test_pack_signed_release import signing, wire

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows-native pack installation")
SYS = Path(pack_launch.__file__).resolve().parents[1]


def _release(defaults, source, package, version):
    spec = pack_launch.PACKS[package]
    dist_info = f"{spec.wheel_dist}-{version}.dist-info"
    files = {
        f"{spec.module}/__init__.py": b"",
        f"{spec.module}/__main__.py": b"""import json, os, sys
if sys.argv[1:] == ["--help"]:
    sys.exit(0)
assert sys.flags.isolated and sys.flags.dont_write_bytecode
print(json.dumps({"args": sys.argv[1:], "cwd": os.getcwd()}))
sys.exit(37)
""",
        f"{dist_info}/METADATA": (
            f"Metadata-Version: 2.4\nName: {spec.wheel_dist.replace('_', '-')}\nVersion: {version}\n"
            "License-Expression: MIT\n\n"
        ).encode(),
        f"{dist_info}/WHEEL": b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        f"{dist_info}/licenses/LICENSE": b"MIT",
    }
    records = []
    for name, data in files.items():
        digest = urlsafe_b64encode(sha256(data).digest()).decode().rstrip("=")
        records.append(f"{name},sha256={digest},{len(data)}\n")
    record = f"{dist_info}/RECORD"
    files[record] = ("".join(records) + f"{record},,\n").encode()
    wheel = BytesIO()
    with ZipFile(wheel, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    members = {f"{spec.wheel_dist}-{version}-py3-none-any.whl": wheel.getvalue(), "runtime.lock": b""}
    with ZipFile(source, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    raw = source.read_bytes()
    reference = {"package_id": package, "profile": "lite", "publisher_key_id": "approved-publisher"}
    manifest = wire({
        "fixture_only": False, "schema_version": "1.0", "manager_protocol": "1.0", "host": "windows-x64",
        "package_id": package, "profile": "lite", "signing_key_id": reference["publisher_key_id"],
        "version": version, "runtime_lock_sha256": sha256(b"").hexdigest(), "license_evidence_ref": f"{package}-mit-1",
        "workspace_schema": 1, "artifact_sha256": sha256(raw).hexdigest(), "artifact_bytes": len(raw),
        "members": [{"path_rel": name, "sha256": sha256(data).hexdigest(), "bytes": len(data), "asset_class": "PROGRAM"}
                    for name, data in members.items()],
    })
    digest = sha256(manifest).hexdigest()
    manifests = defaults / "manifests"
    manifests.mkdir(exist_ok=True)
    (manifests / f"{digest}.json").write_bytes(manifest)
    return reference | {"manifest_sha256": digest}, members


@pytest.fixture
def make_release(update_root, catalog_inputs, tmp_path):
    defaults, catalog, write_catalog = catalog_inputs

    def make(package="contentflow", version="1.2.3", *, others=()):
        source = tmp_path / f"{package}-{version}.zip"
        reference, members = _release(defaults, source, package, version)
        releases = [reference, *others]
        write_catalog(catalog | {"releases": releases}, policy={
            "approved_publishers": [{k: row[k] for k in ("package_id", "profile", "publisher_key_id")}
                                    for row in releases],
        })
        slot = update_root / ("ContentFlow" if package == "contentflow" else "AI")
        generation = "gen-" + reference["manifest_sha256"]
        return SimpleNamespace(package=package, source=source, reference=reference, members=members, slot=slot,
                               generation=slot / "app/generations" / generation, venv=slot / "app/venvs" / generation,
                               shim=tmp_path / pack_launch.shim_path(package),
                               registry=update_root / "data/state/package-registry.json")
    return make


def _run(root, *args):
    return pack_cli.run({"sys_dir": root, "args": list(args)})


def _install(root, pack, *flags):
    return _run(root, "install", pack.package, "--from", str(pack.source), "--yes", *flags)


def _runner(destination):
    # Put a native launcher at the managed executable path while using the test CPython base.
    subprocess.run([sys._base_executable, "-I", "-B", "-m", "venv", "--without-pip", destination],
                   check=True, capture_output=True, timeout=45)
    shutil.copy2(destination / "Scripts/python.exe", destination / "python.exe")


@pytest.fixture
def provision(update_root, tmp_path, monkeypatch):
    env_manifest.write_manifest(update_root, {"schema_version": 1, "install_id": "pack-fixture",
                                            "root": {"physical": str(tmp_path), "logical": str(tmp_path)}})
    cache = update_root / "data/setup-files/python-archives"
    cache.mkdir(parents=True)
    pinned = next(item for item in python_install.offline_artifacts() if item.version == "3.12.16")
    (cache / python_install.python_provider.asset_name(pinned)).touch()
    observations = []

    def stage(root, destination, artifact, source, offline):
        assert offline and artifact == pinned and source.parent == cache
        assert env_lock.inspect(root)["state"] != "held" and env_ops.active_journal(root) is None
        observations.append(artifact.version)
        _runner(destination)

    monkeypatch.setattr(python_install, "_stage", stage)
    return observations


def _cmd(path, args, cwd):
    return subprocess.run(f'cmd.exe /d /s /c ""{path}" {args}"', cwd=cwd, capture_output=True,
                          text=True, encoding="utf-8", timeout=60)


@pytest.mark.parametrize("package", ["contentflow", "ai"])
def test_install_shim_and_reinstall(update_root, make_release, provision, tmp_path, capsys, monkeypatch, package):
    pack = make_release(package)
    shutil.copy2(SYS / "dispatch.json", update_root)
    monkeypatch.setattr(dispatcher, "sys_dir", update_root)
    monkeypatch.setattr(dispatcher, "base_dir", update_root.parent)
    monkeypatch.setattr(dispatcher, "_load_json", lambda path: json.loads(path.read_text(encoding="utf-8")))
    monkeypatch.setenv("ENGRAM_CALLER_CWD", str(tmp_path))
    dispatcher.run_pipeline("pack", ["install", package, "--from", pack.source.name, "--yes"])
    assert provision == ["3.12.16"]
    registry = pack.registry.read_bytes()
    document = json.loads(registry)
    assert document["revision"] == 1 and document["installation_id"] == "pack-fixture"
    [row] = document["entries"]
    assert row["state"] == "INSTALLED" and row["active_generation"] == pack.generation.name
    assert {p.name: p.read_bytes() for p in pack.generation.iterdir()} == pack.members
    raw = pack.source.read_bytes()
    assert (update_root / f"data/packages/artifacts/{sha256(raw).hexdigest()}.zip").read_bytes() == raw

    _runner(update_root / "env/python")
    for path in (SYS / "core").glob("*.py"):
        shutil.copy2(path, update_root / "core" / path.name)
    cwd = tmp_path / "a&b!"
    cwd.mkdir()
    result = _cmd(pack.shim, '"two words" "" "a&b!" --flag', cwd)
    assert result.returncode == 37, (result.stdout, result.stderr)
    assert json.loads(result.stdout) == {"args": ["two words", "", "a&b!", "--flag"], "cwd": str(cwd)}
    capsys.readouterr()
    assert _run(update_root, "list", "--json")["exit_code"] == 0
    [listed] = json.loads(capsys.readouterr().out)
    assert listed["state"] == "installed" and listed["installed_version"] == "1.2.3"
    journal = env_ops.journal_path(update_root).read_bytes()
    assert "already installed" in _install(update_root, pack)["detail"]
    assert pack.registry.read_bytes() == registry and env_ops.journal_path(update_root).read_bytes() == journal
    assert provision == ["3.12.16"]

    newer = make_release(package, "1.2.4")
    assert "engram update" in _install(update_root, newer)["detail"]
    row.update(state="DATA_RETAINED", active_generation=None, release_manifest_sha256=None)
    pack.registry.write_bytes(wire(document))
    capsys.readouterr()
    assert _run(update_root, "list")["exit_code"] == 0
    assert "retained data" in capsys.readouterr().out
    result = _cmd(pack.shim, "--help", cwd)
    assert result.returncode == 1 and f"Run: engram pack install {package} --from <zip>" in result.stderr


def test_list_is_read_only_and_rejects_unavailable_catalog(update_root, make_release, capsys):
    assert _run(update_root, "list")["exit_code"] == 1
    make_release()
    before = set(update_root.rglob("*"))
    assert _run(update_root, "list", "--json")["exit_code"] == 0
    assert json.loads(capsys.readouterr().out) == [{"package": "contentflow", "profile": "lite", "version": "1.2.3",
                                                  "state": "absent", "installed_version": None}]
    assert set(update_root.rglob("*")) == before
    signature = update_root / "defaults/packages/update-catalog.sig"
    signature.write_bytes(b"x" * 64)
    assert _run(update_root, "list")["exit_code"] == 1


def test_tampered_zip_and_dry_run_have_no_effect(update_root, make_release, provision):
    pack = make_release()
    before = set(update_root.parent.rglob("*"))
    assert "use --from" in _run(update_root, "install", pack.package)["detail"]
    assert _install(update_root, pack, "--dry-run")["exit_code"] == 0
    raw = pack.source.read_bytes()
    for damaged in (raw + b"x", bytes([raw[0] ^ 1]) + raw[1:]):
        pack.source.write_bytes(damaged)
        result = _install(update_root, pack)
        assert result["exit_code"] == 1 and "archive digest differs" in result["detail"]
        assert set(update_root.parent.rglob("*")) == before and not provision


@pytest.mark.parametrize("step, recovery", [(pack_apply.STAGE, "update"), (pack_install.BUILD, "--resume"),
                                            (pack_apply.PUBLISH, "--rollback"), (pack_apply.PUBLISH, "update")])
def test_install_crash_rolls_back(update_root, make_release, provision, capsys, monkeypatch, step, recovery):
    before = None
    if recovery == "--rollback":
        prior = make_release("ai")
        assert _install(update_root, prior)["exit_code"] == 0
        # Recovery must preserve the exact original bytes, including formatting.
        before = json.dumps(json.loads(prior.registry.read_bytes()), indent=2).replace("\n", "\r\n").encode()
        prior.registry.write_bytes(before)
    pack = make_release(others=(prior.reference,) if before else ())
    with pytest.raises(env_ops.SimulatedCrash):
        pack_install.install(update_root, pack.package, pack.source, yes=True, dry_run=False,
                             confirm=None, crash_after=step)
    assert pack.generation.is_dir()
    assert pack.venv.exists() == (step != pack_apply.STAGE)
    assert pack.registry.exists() == (before is not None or step == pack_apply.PUBLISH)
    assert env_ops.active_journal(update_root)["data"]["before"] == (before.decode() if before else None)
    if recovery == "update":
        with pytest.raises(SystemExit) as checked:
            updater.run({"args": ["--check"]})
        assert checked.value.code == 1 and "confirmed update will rollback" in capsys.readouterr().out
        assert updater.run({"args": ["--yes"]})["status"] == "success"
    else:
        repair = import_module("core.repair")
        monkeypatch.setattr(repair.layout_migration, "supported_layout", lambda *args, **kwargs: True)
        result = repair.repair_main({"sys_dir": update_root, "base_dir": update_root.parent,
                                     "args": [recovery, "--only", "python-envs"]})
        assert result["exit_code"] == 0 and result["phase"] == "ROLLED_BACK", result
    assert env_ops.active_journal(update_root) is None and env_ops.current_phase(update_root) == "ROLLED_BACK"
    assert not pack.slot.exists() and not pack.shim.exists()
    assert (pack.registry.read_bytes() if pack.registry.exists() else None) == before
    if before:
        assert prior.shim.exists() and prior.venv.exists()


def test_batch_gate_routes_pack_recovery(update_root, make_release, provision):
    pack = make_release()
    with pytest.raises(env_ops.SimulatedCrash):
        pack_install.install(update_root, pack.package, pack.source, yes=True, dry_run=False,
                             confirm=None, crash_after=pack_apply.STAGE)
    cmd = shutil.copy2(SYS.parent / "engram.cmd", update_root.parent)
    (update_root / "core/dispatch.bat").write_text("@echo DISPATCH=%*\n@exit /b 0\n", encoding="ascii")
    _runner(update_root / "env/python")
    assert _cmd(cmd, "pack list", update_root.parent).returncode == 14
    result = _cmd(cmd, "update --yes", update_root.parent)
    assert result.returncode == 0 and "DISPATCH=update --yes" in result.stdout
