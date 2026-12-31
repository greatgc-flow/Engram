"""Public pack install and launch against a real wheel and signed local catalog."""
from base64 import urlsafe_b64encode
from dataclasses import replace
from datetime import datetime, timezone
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
from core import pack_artifact, pack_installed, pack_remove, pack_update_catalog, python_install
from core import updater
from test_default_pack_update import catalog_inputs, update_root
from test_pack_signed_release import signing, wire
from test_python_provider import make_archive

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows-native pack installation")
SYS = Path(pack_launch.__file__).resolve().parents[1]


def _release(defaults, source, package, version):
    spec = pack_launch.PACKS[package]
    dist_info = f"{spec.wheel_dist}-{version}.dist-info"
    files = {
        f"{spec.module}/__init__.py": b"",
        f"{spec.module}/__main__.py": f"""import json, os, sys
if sys.argv[1:] == ["--help"]:
    sys.exit(0)
if sys.argv[1:] == ["--version"]:
    print({version!r})
    sys.exit(0)
assert sys.flags.isolated and sys.flags.dont_write_bytecode
print(json.dumps({{"args": sys.argv[1:], "cwd": os.getcwd()}}))
sys.exit(37)
""".encode(),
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

    def make(package="contentflow", version="1.2.3", *, others=(), history=(), sequence=None):
        source = tmp_path / f"{package}-{version}.zip"
        reference, members = _release(defaults, source, package, version)
        releases = [reference, *others]
        sequence = catalog["sequence"] if sequence is None else sequence
        write_catalog(catalog | {"releases": releases, "sequence": sequence}, policy={
            "minimum_sequence": sequence,
            "approved_publishers": [{k: row[k] for k in ("package_id", "profile", "publisher_key_id")}
                                    for row in releases],
            "installed_manifests": list(history),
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
    source = cache / python_install.python_provider.asset_name(pinned)
    make_archive(source, patch=pinned.version, dll="python312.dll")
    raw = source.read_bytes()
    pinned = replace(pinned, sha256=sha256(raw).hexdigest(), size=len(raw))
    monkeypatch.setattr(python_install, "offline_artifacts", lambda: [pinned])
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


def _install_host(root):
    _runner(root / "env/python")
    # catalog_inputs supplies the verifier pinned by its signed test catalog.
    shutil.copytree(SYS / "core", root / "core", dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__", "pack-verifier"))


def test_host_fixture_copies_journal_recovery_files(tmp_path, monkeypatch):
    monkeypatch.setitem(globals(), "_runner", lambda destination: None)
    verifier = tmp_path / "core/pack-verifier/openssl.exe"
    verifier.parent.mkdir(parents=True)
    verifier.write_bytes(b"fixture verifier")
    _install_host(tmp_path)
    for name in ("journal_runtime.bat", "journal_recovery.py"):
        assert (tmp_path / "core" / name).read_bytes() == (SYS / "core" / name).read_bytes()
    assert verifier.read_bytes() == b"fixture verifier"


@pytest.mark.parametrize("package", ["contentflow", "ai"])
def test_install_shim_and_reinstall(update_root, make_release, provision, tmp_path, capsys, monkeypatch, package):
    pack = make_release(package)
    shutil.copy2(SYS / "dispatch.json", update_root)
    monkeypatch.setattr(dispatcher, "sys_dir", update_root)
    monkeypatch.setattr(dispatcher, "base_dir", update_root.parent)
    monkeypatch.setattr(dispatcher, "_load_json", lambda path: json.loads(path.read_text(encoding="utf-8")))
    monkeypatch.setenv("ENGRAM_CALLER_CWD", str(tmp_path))
    if package == "ai":
        # T070. Installing the AI wheel never fetches the workflow pack or a model service.
        monkeypatch.setattr(pack_artifact, "download_exact", lambda *a, **kw: pytest.fail("unexpected download"))
        dispatcher.run_pipeline("pack", ["install", package, "--offline", "--from", pack.source.name, "--yes"])
        assert not (update_root / "ContentFlow").exists()
    else:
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

    _install_host(update_root)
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

    newer = make_release(package, "1.2.4", history=(pack.reference,))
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


@pytest.mark.parametrize("corrupt", [False, True], ids=["missing", "corrupt"])
def test_missing_or_corrupt_python_prerequisite_skips_pack_acquisition(
        update_root, make_release, provision, monkeypatch, corrupt):
    pack = make_release()
    cache = update_root / "data/setup-files/python-archives"
    [archive] = cache.iterdir()
    if corrupt:
        raw = archive.read_bytes()
        archive.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
    else:
        archive.unlink()

    def acquire(*args, **kwargs):
        pytest.fail("pack acquisition ran without a Python prerequisite")

    monkeypatch.setattr(pack_install, "ensure_artifact", acquire)
    for flags in (("--dry-run",), ()):
        result = _install(update_root, pack, *flags)
        assert result["exit_code"] == 1, result
        assert "engram python install 3.12" in result["detail"]
    assert not provision


def test_install_preview_reports_managed_or_verified_cached_python(update_root, make_release, provision, monkeypatch):
    pack = make_release()
    cache = update_root / "data/setup-files/python-archives"
    [archive] = cache.iterdir()

    def provision_during_preview(*args, **kwargs):
        pytest.fail("preview tried to provision Python")

    for use_managed in (False, True):
        expected = archive
        if use_managed:
            pack_install._provision_python(update_root, pack.package)
            expected = pack_install._managed_python(update_root, pack.package)
            archive.unlink()
        before = {path: path.stat().st_mtime_ns for path in update_root.parent.rglob("*")}
        with monkeypatch.context() as scoped:
            scoped.setattr(pack_install, "_provision_python", provision_during_preview)
            result = _install(update_root, pack, "--dry-run")
        assert result["exit_code"] == 0, result
        assert str(expected) in result["detail"]
        assert {path: path.stat().st_mtime_ns for path in update_root.parent.rglob("*")} == before
    assert provision == ["3.12.16"]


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
    assert provision == ["3.12.16"] and pack_install._managed_python(update_root, pack.package).is_file()
    assert not pack.slot.exists() and not pack.shim.exists()
    assert (pack.registry.read_bytes() if pack.registry.exists() else None) == before
    if before:
        assert prior.shim.exists() and prior.venv.exists()


def test_batch_gate_routes_pack_recovery(update_root, make_release, provision):
    pack = make_release()
    with pytest.raises(env_ops.SimulatedCrash):
        pack_install.install(update_root, pack.package, pack.source, yes=True, dry_run=False,
                             confirm=None, crash_after=pack_apply.STAGE)
    _install_host(update_root)
    cmd = shutil.copy2(SYS.parent / "engram.cmd", update_root.parent)
    (update_root / "core/dispatch.bat").write_text("@echo DISPATCH=%*\n@exit /b 0\n", encoding="ascii")
    assert _cmd(cmd, "pack list", update_root.parent).returncode == 14
    result = _cmd(cmd, "update --yes", update_root.parent)
    assert result.returncode == 0 and "DISPATCH=update --yes" in result.stdout


def test_remove_dry_run_keeps_the_entire_tree(update_root, make_release, provision, monkeypatch):
    pack = make_release()
    assert _install(update_root, pack)["exit_code"] == 0
    _install_host(update_root)
    shutil.copy2(SYS / "dispatch.json", update_root)
    cmd = shutil.copy2(SYS.parent / "engram.cmd", update_root.parent)
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)

    def snapshot():
        return {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in update_root.parent.rglob("*")}

    before = snapshot()
    result = _cmd(cmd, f"pack remove {pack.package} --dry-run --yes", update_root.parent)
    assert result.returncode == 0 and "retain its data" in result.stdout, (result.stdout, result.stderr)
    assert snapshot() == before


def test_remove_and_reinstall_retained_data(update_root, make_release, provision, capsys):
    pack = make_release()
    assert _install(update_root, pack)["exit_code"] == 0
    receipt = pack.slot / "state/ownership.json"
    owner = receipt.read_bytes()
    data = pack.slot / "data"
    data.mkdir()
    (data / "notes.txt").write_text("keep me", encoding="ascii")
    unknown = pack.generation.parent / "keep.me"
    unknown.write_bytes(b"unknown")
    document = json.loads(pack.registry.read_bytes())
    [row] = document["entries"]
    prior = "gen-" + "f" * 64
    row.update(previous_generation=prior, runtime_binding_ids=["fixture-runtime"])
    pack.registry.write_bytes(wire(document))
    for parent in (pack.generation.parent, pack.venv.parent):
        (parent / prior).mkdir()
        (parent / prior / "keep").write_bytes(b"previous")

    result = _run(update_root, "remove", pack.package, "--yes")
    assert result["exit_code"] == 0, result
    assert not any(path.exists() for path in (pack.generation, pack.venv, pack.shim))
    retained = json.loads(pack.registry.read_bytes())
    assert retained["revision"] == 2
    assert retained["entries"] == [row | {"state": "DATA_RETAINED", "active_generation": None,
                                         "previous_generation": None, "release_manifest_sha256": None,
                                         "runtime_binding_ids": []}]
    quarantine = pack.slot / "app/quarantine" / result["op_id"]
    assert (quarantine / "generations" / pack.generation.name).is_dir()
    assert (quarantine / "venvs" / pack.venv.name / "pyvenv.cfg").is_file()
    for lane in ("generations", "venvs"):
        assert (quarantine / lane / prior / "keep").read_bytes() == b"previous"
    assert unknown.read_bytes() == b"unknown"
    capsys.readouterr()
    assert _run(update_root, "list")["exit_code"] == 0 and "retained data" in capsys.readouterr().out
    before_reinstall = pack.registry.read_bytes()
    with pytest.raises(env_ops.SimulatedCrash):
        pack_install.install(update_root, pack.package, pack.source, yes=True, dry_run=False,
                             confirm=None, crash_after=pack_install.RECEIPT)
    assert pack_apply.recover(update_root)["phase"] == "ROLLED_BACK"
    assert not pack.shim.exists() and receipt.read_bytes() == owner
    assert pack.registry.read_bytes() == before_reinstall

    assert _install(update_root, pack)["exit_code"] == 0
    reinstalled = json.loads(pack.registry.read_bytes())
    [active] = reinstalled["entries"]
    assert reinstalled["revision"] == 3 and active["state"] == "INSTALLED"
    assert active["active_generation"] == pack.generation.name
    assert pack.shim.is_file() and pack.venv.is_dir() and quarantine.is_dir()
    assert (data / "notes.txt").read_text(encoding="ascii") == "keep me"
    assert receipt.read_bytes() == owner and provision == ["3.12.16"]


@pytest.mark.parametrize("recovery", ["update", "--rollback"])
def test_interrupted_remove_restores_partial_quarantine(update_root, make_release, provision, monkeypatch,
                                                        capsys, recovery):
    pack = make_release()
    assert _install(update_root, pack)["exit_code"] == 0
    before = pack.registry.read_bytes()
    rename = pack_apply._rename

    def crash(source, target, **kwargs):
        assert env_lock.inspect(update_root)["state"] == "held"
        if source == pack.venv:
            raise env_ops.SimulatedCrash("mid-quarantine")
        rename(source, target, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(pack_apply, "_rename", crash)
        with pytest.raises(env_ops.SimulatedCrash):
            pack_remove.remove(update_root, pack.package, yes=True, dry_run=False, confirm=None)
    assert not pack.shim.exists() and not pack.generation.exists() and pack.venv.is_dir()
    assert env_ops.active_journal(update_root)["kind"] == pack_remove.KIND
    _install_host(update_root)
    cmd = shutil.copy2(SYS.parent / "engram.cmd", update_root.parent)
    (update_root / "core/dispatch.bat").write_text("@echo DISPATCH=%*\n@exit /b 0\n", encoding="ascii")
    assert _cmd(cmd, "pack list", update_root.parent).returncode == 14
    if recovery == "update":
        result = _cmd(cmd, "update --yes", update_root.parent)
        assert result.returncode == 0 and "DISPATCH=update --yes" in result.stdout
        with pytest.raises(SystemExit) as checked:
            updater.run({"args": ["--check"]})
        assert checked.value.code == 1 and "confirmed update will rollback" in capsys.readouterr().out
        assert updater.run({"args": ["--yes"]})["status"] == "success"
        assert "ROLLED_BACK" in capsys.readouterr().out
    else:
        repair = import_module("core.repair")
        monkeypatch.setattr(repair.layout_migration, "supported_layout", lambda *args, **kwargs: True)
        result = repair.repair_main({"sys_dir": update_root, "base_dir": update_root.parent,
                                     "args": [recovery, "--only", "python-envs"]})
        assert result["exit_code"] == 0 and result["phase"] == "ROLLED_BACK"
    assert env_ops.active_journal(update_root) is None
    assert pack.shim.is_file() and pack.generation.is_dir() and pack.venv.is_dir()
    assert pack.registry.read_bytes() == before


def _offline_archive(root, pack):
    raw = pack.source.read_bytes()
    (root / "data/packages/artifacts" / f"{sha256(raw).hexdigest()}.zip").write_bytes(raw)


def test_verify_only_checks_supplied_zip_while_old_pack_is_active(update_root, make_release, provision,
                                                                 monkeypatch, capsys):
    old = make_release(version="0.1.0")
    assert _install(update_root, old)["exit_code"] == 0
    new = make_release(version="0.2.0", history=(old.reference,))
    raw = new.source.read_bytes()
    before = old.registry.read_bytes()
    journal = env_ops.journal_path(update_root).read_bytes()
    program = {path.name: path.read_bytes() for path in old.generation.iterdir()}

    def unexpected(*args, **kwargs):
        pytest.fail("verification tried to acquire a ZIP or provision Python")

    monkeypatch.setattr(pack_install, "ensure_artifact", unexpected)
    monkeypatch.setattr(pack_install, "_provision_python", unexpected)
    with pytest.raises(SystemExit) as usage:
        _run(update_root, "install", new.package, "--verify-only")
    assert usage.value.code == 2
    captured = capsys.readouterr()
    assert "--verify-only requires --from" in captured.out + captured.err

    def check(code):
        tree = {path: path.stat().st_mtime_ns for path in update_root.rglob("*")}
        result = _install(update_root, new, "--verify-only")
        assert result["exit_code"] == code, result
        assert {path: path.stat().st_mtime_ns for path in update_root.rglob("*")} == tree
        assert old.registry.read_bytes() == before
        assert env_ops.journal_path(update_root).read_bytes() == journal
        assert {path.name: path.read_bytes() for path in old.generation.iterdir()} == program
        assert old.venv.is_dir() and old.shim.is_file()
        return result

    assert "Verified contentflow 0.2.0" in check(0)["detail"]
    _offline_archive(update_root, new)
    new.source.write_bytes(raw[:-1])
    assert "archive digest differs" in check(1)["detail"]


def test_seq1_to_seq2_offline_migration_retains_user_data(update_root, make_release, provision, monkeypatch, capsys):
    def unexpected_download(*args, **kwargs):
        pytest.fail("offline migration tried to download a ZIP")

    monkeypatch.setattr(pack_artifact, "download_exact", unexpected_download)
    old = make_release(version="0.1.0", sequence=1)
    assert _install(update_root, old)["exit_code"] == 0
    sentinel = old.slot / "data/notes.bin"
    sentinel.parent.mkdir()
    original = b"fixture workspace\x00\xff"
    sentinel.write_bytes(original)
    new = make_release(version="0.2.0", sequence=2, history=(old.reference,))
    catalog = pack_update_catalog.verify_shipped_catalog(update_root, now=datetime.now(timezone.utc))
    assert catalog.sequence == 2
    capsys.readouterr()
    assert _run(update_root, "list", "--json")["exit_code"] == 0
    [row] = json.loads(capsys.readouterr().out)
    assert row["state"] == "installed" and row["installed_version"] == "0.1.0"
    raw = new.source.read_bytes()
    assert _install(update_root, new, "--verify-only")["exit_code"] == 0
    assert _run(update_root, "remove", old.package, "--yes")["exit_code"] == 0
    new.source.write_bytes(raw[:-1])
    assert _install(update_root, new)["exit_code"] == 1
    new.source.write_bytes(raw)
    result = _install(update_root, new)
    assert result["exit_code"] == 0 and result["detail"] == "Installed contentflow 0.2.0", result
    assert sentinel.read_bytes() == original and new.source.read_bytes() == raw
    assert new.generation.is_dir() and new.venv.is_dir()
    [active] = json.loads(new.registry.read_bytes())["entries"]
    assert active["state"] == "INSTALLED" and active["release_manifest_sha256"] == new.reference["manifest_sha256"]


def _apply_crash(root, step):
    now = datetime.now(timezone.utc)
    catalog = pack_update_catalog.verify_shipped_catalog(root, now=now)
    findings, _, raw = pack_installed.inspect_installed(root, catalog)
    with pytest.raises(env_ops.SimulatedCrash):
        pack_apply.apply(root, catalog, findings, raw, now=now, crash_after=step)


def _assert_shim_version(shim, version, cwd):
    result = _cmd(shim, "--version", cwd)
    assert result.returncode == 0 and result.stdout.strip() == version, (result.stdout, result.stderr)


# Initial install, interrupted build and retry each create a real Windows venv.
@pytest.mark.timeout(120)
def test_patch_builds_venv_before_publication_and_rolls_it_back(update_root, make_release, provision):
    old = make_release()
    assert _install(update_root, old)["exit_code"] == 0
    _install_host(update_root)
    new = make_release(version="1.2.4", history=(old.reference,))
    _offline_archive(update_root, new)
    before = old.registry.read_bytes()
    old_config = (old.venv / "pyvenv.cfg").read_bytes()
    _apply_crash(update_root, pack_apply.BUILD)
    assert (new.venv / "Scripts/python.exe").is_file() and new.registry.read_bytes() == before
    assert updater.run({"args": ["--yes"]})["status"] == "incomplete"
    assert not new.venv.exists() and not new.generation.exists()
    assert (old.venv / "pyvenv.cfg").read_bytes() == old_config
    _assert_shim_version(old.shim, "1.2.3", update_root.parent)

    assert updater.run({"args": ["--yes"]})["status"] == "success"
    [row] = json.loads(new.registry.read_bytes())["entries"]
    assert row["active_generation"] == new.generation.name and row["previous_generation"] == old.generation.name
    assert old.generation.is_dir() and old.venv.is_dir() and new.venv.is_dir()
    _assert_shim_version(new.shim, "1.2.4", update_root.parent)


# Initial install, interrupted build and retry each create a real Windows venv.
@pytest.mark.timeout(120)
def test_restore_builds_venv_and_rollback_keeps_original(update_root, make_release, provision):
    pack = make_release()
    assert _install(update_root, pack)["exit_code"] == 0
    _install_host(update_root)
    wheel = next(pack.generation.glob("*.whl"))
    wheel.write_bytes(b"tampered")
    preserved = pack.venv / "original"
    preserved.write_bytes(b"original venv")
    _apply_crash(update_root, pack_apply.BUILD)
    assert not preserved.exists()
    result = env_ops.rollback(update_root, lambda active: pack_apply.recovery_steps(update_root, active, "rollback"))
    assert result["phase"] == "ROLLED_BACK", result
    assert preserved.read_bytes() == b"original venv" and wheel.read_bytes() == b"tampered"
    assert updater.run({"args": ["--yes"]})["status"] == "success"
    assert not preserved.exists() and wheel.read_bytes() == pack.members[wheel.name]
    _assert_shim_version(pack.shim, "1.2.3", update_root.parent)


# Moving and copying both build a real Windows pack venv before and after relocation.
@pytest.mark.timeout(120)
@pytest.mark.parametrize("recovery", [
    pytest.param(None, id="move"),
    pytest.param("resume", id="copy-resume"),
    pytest.param("rollback", id="copy-rollback"),
])
def test_relocate_rebuilds_pack_venv_offline(update_root, make_release, provision, monkeypatch, recovery, capsys):
    pack = make_release()
    portable = update_root.parent
    with monkeypatch.context() as scoped:
        # Use a complete, movable base instead of the fixture's external-base launcher.
        scoped.setitem(globals(), "_runner", lambda dest: shutil.copytree(
            Path(sys._base_executable).parent, dest, dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("__pycache__", "site-packages")))
        assert _install(update_root, pack)["exit_code"] == 0
    _install_host(update_root)
    managed = pack_install._managed_python(update_root, pack.package)
    relative_venv = pack.venv.relative_to(update_root)
    config = pack.venv / "pyvenv.cfg"
    assert f"home = {managed.parent}" in config.read_text(encoding="utf-8")
    shim = pack.shim.read_bytes()
    registry = pack.registry.read_bytes()
    receipt_rel = "ContentFlow/state/ownership.json"
    receipt = (update_root / receipt_rel).read_bytes()
    runtime_rel = "data/state/python-registry.json"
    runtime = (update_root / runtime_rel).read_bytes()
    shutil.rmtree(update_root / "data/packages/artifacts")
    archive = pack.source.read_bytes()
    pack.source.unlink()

    destination = portable.with_name("copy-" + portable.name.removeprefix("test_") if recovery
                                    else portable.name + "-moved")
    if recovery:
        shutil.copytree(portable, destination)
    else:
        portable.rename(destination)
    root = destination / update_root.name
    config = root / relative_venv / config.name
    assert f"home = {managed.parent}" in config.read_text(encoding="utf-8")
    repair = import_module("core.repair")
    monkeypatch.setattr(repair.layout_migration, "supported_layout", lambda *args, **kwargs: True)
    monkeypatch.setattr(repair.venv_repair, "plan_venv_repair", lambda *args, **kwargs: [])
    ctx = {"sys_dir": root, "base_dir": destination, "command": "relocate"}
    preview = repair.relocate_main(ctx | {"args": ["--offline"]})
    assert preview["exit_code"] == 0, preview
    assert "relocate-pack-contentflow" in {step["name"] for step in preview["plan"]["steps"]}
    assert f"home = {managed.parent}" in config.read_text(encoding="utf-8")
    apply = ctx | {"args": ["--apply", "--yes", "--offline"]}
    copied_registry = root / pack.registry.relative_to(update_root)
    if recovery:
        assert "rebind-pack-copy" in {step["name"] for step in preview["plan"]["steps"]}
        write = env_manifest._atomic_write_text

        def interrupt(path, text, **kwargs):
            if path == copied_registry:
                raise env_ops.SimulatedCrash("after rebinding receipts and Python")
            write(path, text, **kwargs)

        with monkeypatch.context() as scoped:
            scoped.setattr(env_manifest, "_atomic_write_text", interrupt)
            with pytest.raises(env_ops.SimulatedCrash):
                repair.relocate_main(apply)
        assert copied_registry.read_bytes() == registry
        assert (root / receipt_rel).read_bytes() != receipt
        assert env_manifest.read_manifest(root).data["install_id"] == "pack-fixture"
        result = repair.relocate_main(ctx | {"args": [f"--{recovery}"]})
        if recovery == "rollback":
            assert result["phase"] == "ROLLED_BACK", result
            assert copied_registry.read_bytes() == registry
            assert (root / receipt_rel).read_bytes() == receipt
            assert (root / runtime_rel).read_bytes() == runtime
            assert f"home = {managed.parent}" in config.read_text(encoding="utf-8")
            result = repair.relocate_main(apply)
    else:
        result = repair.relocate_main(apply)
    assert result["exit_code"] == 0 and result["phase"] == "COMMITTED", result
    assert f"home = {root / managed.parent.relative_to(update_root)}" in config.read_text(encoding="utf-8")
    relocated_shim = destination / pack.shim.relative_to(portable)
    assert relocated_shim.read_bytes() == shim
    _assert_shim_version(relocated_shim, "1.2.3", destination)
    if recovery:
        new_id = env_manifest.read_manifest(root).data["install_id"]
        assert new_id != "pack-fixture" and json.loads(copied_registry.read_bytes())["installation_id"] == new_id
        assert json.loads((root / receipt_rel).read_bytes())["installation_id"] == new_id
        assert pack_install._managed_python(root, pack.package) == root / managed.relative_to(update_root)
        capsys.readouterr()
        assert _run(root, "list", "--json")["exit_code"] == 0
        assert json.loads(capsys.readouterr().out)[0]["state"] == "installed"
        pack.source.write_bytes(archive)
        assert "already installed" in _install(root, pack)["detail"]
        assert _run(root, "remove", pack.package, "--yes")["exit_code"] == 0
        reinstalled = _install(root, pack)
        assert reinstalled["exit_code"] == 0, reinstalled
        assert pack.registry.read_bytes() == registry
        assert (update_root / receipt_rel).read_bytes() == receipt
        assert (update_root / runtime_rel).read_bytes() == runtime
    else:
        assert copied_registry.read_bytes() == registry


def test_T071_shipped_catalog_accepts_recovered_archives_offline(update_root, tmp_path, monkeypatch):
    shutil.copytree(SYS / "defaults/packages", update_root / "defaults/packages")
    shutil.copytree(SYS / "core/pack-verifier", update_root / "core/pack-verifier")
    monkeypatch.setattr(pack_artifact, "download_exact", lambda *a, **kw: pytest.fail("unexpected download"))
    catalog = pack_update_catalog.verify_shipped_catalog(update_root, now=datetime.now(timezone.utc))
    with ZipFile(SYS.parent / "packs/recovery/releases.zip") as recovery:
        for package in ("ai", "contentflow"):
            release = pack_installed._release(update_root, catalog.candidates[package, "lite"])
            name = f"{package}-{release.version}.zip"
            source = tmp_path / name
            source.write_bytes(recovery.read(f"{package}-v{release.version}/{name}"))
            result = _run(update_root, "install", package, "--offline", "--verify-only", "--from", str(source))
            assert result["exit_code"] == 0, result
    assert not (update_root / "data/state/package-registry.json").exists()
