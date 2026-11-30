"""Tested signed admission with an independently pinned, ephemeral trust key."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from time import monotonic, sleep
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "tools/feasibility"))
from pack_catalog import load_fixtures

NOW = datetime(2026, 11, 28, tzinfo=timezone.utc)
LOCK = sha256(b"synthetic runtime lock").hexdigest()
SBOM = sha256(b"synthetic SBOM").hexdigest()


@pytest.fixture
def signing(tmp_path):
    mapped = shutil.which("openssl")
    if mapped is None and os.name == "nt":
        git = shutil.which("git")
        candidate = Path(git).parents[1] / "usr/bin/openssl.exe" if git else None
        if candidate and candidate.is_file():
            mapped = candidate
    if mapped is None:
        pytest.skip("OpenSSL CLI is unavailable")
    openssl = Path(mapped).resolve()
    private, public = tmp_path / "private.pem", tmp_path / "public.pem"

    def run(*args):
        subprocess.run([openssl, *args], check=True, capture_output=True, timeout=15)

    run("genpkey", "-algorithm", "ED25519", "-out", private)
    run("pkey", "-in", private, "-pubout", "-out", public)

    def sign(raw):
        manifest, signature = tmp_path / "manifest.json", tmp_path / "manifest.sig"
        manifest.write_bytes(raw)
        run("pkeyutl", "-sign", "-inkey", private, "-rawin", "-in", manifest, "-out", signature)
        return signature.read_bytes()

    return openssl, public.read_bytes(), sign


def build_release(members):
    bundle = BytesIO()
    with ZipFile(bundle, "w") as zipped:
        for name, data in members.items():
            zipped.writestr(name, data)
    bundle = bundle.getvalue()
    manifest = {"fixture_only": True, "schema_version": "1.0", "package_id": "contentflow",
                "version": "0.1.0", "profile": "lite", "host": "windows-x64", "manager_protocol": "1.0",
                "artifact_ref": "synthetic-package", "artifact_sha256": sha256(bundle).hexdigest(),
                "artifact_bytes": len(bundle), "expanded_bytes": sum(map(len, members.values())),
                "members": [{"path_rel": name, "sha256": sha256(data).hexdigest(),
                             "bytes": len(data), "asset_class": "PROGRAM"} for name, data in members.items()],
                "runtime_lock_sha256": LOCK, "sbom_sha256": SBOM, "license_evidence_ref": "fixture-license",
                "signing_key_id": "synthetic-key", "signature_ref": "manifest.sig", "app_entry_rel": "bin/app.py",
                "adapter_entry_rel": None, "read_schema_min": 1, "read_schema_max": 1}
    return manifest, bundle


def wire(doc):
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def policy_and_descriptor(signing):
    from optional_pack_release import TrustPolicy
    openssl, public, _ = signing
    policy = TrustPolicy(openssl, sha256(openssl.read_bytes()).hexdigest(), "synthetic-key",
                         public, NOW + timedelta(days=1), False, LOCK, SBOM, "fixture-license")
    descriptor, = load_fixtures([REPO / "_sys/tests/fixtures/optional-pack/cf.descriptor.json"])
    return policy, descriptor


def test_signed_release_stage_and_exact_program_execution(tmp_path, signing):
    from optional_pack_release import admit, run_staged, stage

    policy, descriptor = policy_and_descriptor(signing)
    program = b'import json; print(json.dumps({"fixture": True, "status": "ready"}))\n'
    doc, artifact = build_release({"bin/app.py": program})
    data = wire(doc)
    result = admit(descriptor, policy, data, signing[2](data), artifact, sha256(data).hexdigest(), NOW)
    root = tmp_path / "staged Korean 경로"
    stage(result, root)
    output = run_staged(result, root, Path(sys.executable).resolve(),
                        sha256(Path(sys.executable).resolve().read_bytes()).hexdigest())
    assert json.loads(output) == {"fixture": True, "status": "ready"}
    (root / "bin/app.py").write_bytes(b"changed")
    with pytest.raises(ValueError):
        run_staged(result, root, Path(sys.executable).resolve(),
                   sha256(Path(sys.executable).resolve().read_bytes()).hexdigest())


def test_signed_release_rejects_stale_trust_and_byte_mismatch(signing):
    from optional_pack_release import admit
    policy, descriptor = policy_and_descriptor(signing)
    doc, artifact = build_release({"bin/app.py": b"print('fixture')"})
    data = wire(doc)
    signature = signing[2](data)
    for trust, raw, sig, archive, expected, now in (
        (replace(policy, revoked=True), data, signature, artifact, sha256(data).hexdigest(), NOW),
        (policy, data, signature, artifact, sha256(data).hexdigest(), policy.valid_until),
        (policy, data, signature, artifact, "0" * 64, NOW),
        (policy, data, bytes(64), artifact, sha256(data).hexdigest(), NOW),
        (policy, data, signature, artifact[:-1] + b"X", sha256(data).hexdigest(), NOW),
        (replace(policy, openssl_sha256="0" * 64), data, signature, artifact, sha256(data).hexdigest(), NOW),
    ):
        with pytest.raises(ValueError):
            admit(descriptor, trust, raw, sig, archive, expected, now)


def test_one_offline_update_plan_preserves_other_packages_and_requires_exact_approval(tmp_path, signing):
    from optional_pack_group import initialize_fixture
    from optional_pack_update_catalog import admit_update_catalog, bind_update_sources
    from optional_pack_release import admit, install_signed, launch_signed
    from optional_pack_updates import UpdateSource, apply_update, preview_updates

    root = tmp_path / "workspace"
    root.mkdir()
    initialize_fixture(root)
    policy, contentflow = policy_and_descriptor(signing)
    fixture = REPO / "_sys/tests/fixtures/optional-pack"
    ai, gamma = load_fixtures([fixture / "ai.descriptor.json", fixture / "gamma.descriptor.json"])
    exe = Path(sys.executable).resolve()
    pin = sha256(exe.read_bytes()).hexdigest()

    def release(descriptor, version, label, **changes):
        doc, artifact = build_release({"bin/app.py": f"print({label!r})".encode("ascii")})
        doc.update(package_id=descriptor.package_id, profile=descriptor.default_profile, version=version)
        doc.update(changes)
        raw = wire(doc)
        return admit(descriptor, policy, raw, signing[2](raw), artifact, sha256(raw).hexdigest(), NOW)

    current = release(contentflow, "0.1.0", "contentflow old")
    candidate = release(contentflow, "0.1.1", "contentflow patched")
    agent = release(ai, "0.1.0", "existing local AI")
    third = release(gamma, "0.1.0", "not installed")
    install_signed(root, contentflow, 0, "runtime-a", current, policy=policy, now=NOW)
    install_signed(root, ai, 0, "runtime-a", agent, policy=policy, now=NOW)
    private = root / "AI" / "memory.sqlite3"
    private.write_bytes(b"retained AI workspace")
    inputs = (UpdateSource(contentflow, current, candidate, 1),
              UpdateSource(ai, agent, agent, 1), UpdateSource(gamma, None, third, 1))
    catalog_wire = wire({"fixture_only": True, "schema_version": "1.0", "sequence": 2,
                         "expires_at": "2026-11-28T09:00:00Z", "signing_key_id": policy.key_id,
                         "releases": [{"package_id": source.descriptor.package_id,
                                       "profile": source.candidate.profile,
                                       "publisher_key_id": source.candidate.policy.key_id,
                                       "manifest_sha256": source.candidate.manifest_sha256}
                                      for source in inputs]})
    signature = signing[2](b"EPP-FIXTURE-CATALOG-1\0" + catalog_wire)
    catalog = admit_update_catalog([contentflow, ai, gamma], policy, catalog_wire, signature,
                                   expected_sha256=sha256(catalog_wire).hexdigest(), sequence_floor=2, now=NOW)
    with pytest.raises(ValueError, match="catalog release"):
        bind_update_sources(catalog, (replace(inputs[0], candidate=current),), now=NOW)
    with pytest.raises(ValueError, match="missing its admitted candidate"):
        bind_update_sources(catalog, (replace(inputs[0], candidate=None),), now=NOW)
    with pytest.raises(ValueError, match="catalog is expired"):
        bind_update_sources(catalog, inputs, now=NOW + timedelta(hours=9))
    inputs = bind_update_sources(catalog, inputs, now=NOW)
    plan = preview_updates(root, inputs, now=NOW)
    assert [row["status"] for row in plan] == ["CURRENT", "READY", "ABSENT"]
    ready = next(row for row in plan if row["status"] == "READY")
    with pytest.raises(ValueError, match="approval"):
        apply_update(root, inputs[0], ready, approved_sha256="0" * 64, now=NOW)
    assert launch_signed(root, contentflow, current, exe, pin, policy=policy, now=NOW).strip() == b"contentflow old"
    incompatible = release(contentflow, "0.1.1", "needs migration", read_schema_min=2, read_schema_max=2)
    major = release(contentflow, "1.0.0", "major change")
    for item, schema in ((incompatible, 1), (major, 1), (candidate, None)):
        status, = preview_updates(root, (UpdateSource(contentflow, current, item, schema),), now=NOW)
        assert status["status"] == "BLOCKED"
    same_version = release(contentflow, "0.1.0", "different bytes")
    blocked, = preview_updates(root, (UpdateSource(contentflow, current, same_version, 1),), now=NOW)
    assert blocked["status"] == "BLOCKED"
    assert apply_update(root, inputs[0], ready, approved_sha256=ready["plan_sha256"], now=NOW)["phase"] == "COMMITTED"
    with pytest.raises(ValueError, match="stale"):
        apply_update(root, inputs[0], ready, approved_sha256=ready["plan_sha256"], now=NOW)
    assert launch_signed(root, contentflow, candidate, exe, pin, policy=policy, now=NOW).strip() == b"contentflow patched"
    assert launch_signed(root, ai, agent, exe, pin, policy=policy, now=NOW).strip() == b"existing local AI"
    assert private.read_bytes() == b"retained AI workspace"
    assert not (root / gamma.slot_rel).exists()


def test_fixture_update_batch_reports_partial_commit_without_starting_later_packs(monkeypatch):
    from types import SimpleNamespace
    import optional_pack_updates as updates

    ids = ("ai", "contentflow", "gamma")
    sources = [SimpleNamespace(descriptor=SimpleNamespace(package_id=key)) for key in ids]
    rows = [{"package": key, "status": "READY", "plan_sha256": str(index) * 64}
            for index, key in enumerate(ids)]
    monkeypatch.setattr(updates, "preview_updates", lambda *args, **kwargs: rows)
    attempted = []

    def change(root, source, plan, **kwargs):
        attempted.append(plan["package"])
        if plan["package"] == "contentflow":
            raise ValueError("fixture update plan is stale or altered")
        return {"phase": "COMMITTED"}

    monkeypatch.setattr(updates, "apply_update", change)
    approvals = {row["package"]: row["plan_sha256"] for row in rows}
    results = updates.apply_updates(None, sources, approvals, now=NOW)
    assert [(row["package"], row["status"]) for row in results] == [
        ("ai", "COMMITTED"), ("contentflow", "FAILED"), ("gamma", "NOT_ATTEMPTED"),
    ]
    assert attempted == ["ai", "contentflow"]


@pytest.mark.parametrize("name", ["../outside", "bin/APP.PY", "bin/com1.txt", "bin/sub/../x", "bin/app.py/x"])
def test_valid_signature_does_not_admit_unsafe_archive_names(name, signing):
    from optional_pack_release import admit
    policy, descriptor = policy_and_descriptor(signing)
    doc, artifact = build_release({"bin/app.py": b"print('fixture')", name: b"unexpected"})
    data = wire(doc)
    with pytest.raises(ValueError):
        admit(descriptor, policy, data, signing[2](data), artifact, sha256(data).hexdigest(), NOW)


def test_signed_activation_relocates_and_blocks_wrong_active_release(tmp_path, signing):
    from optional_pack_group import initialize_fixture
    from optional_pack_release import admit, install_signed, launch_signed

    policy, descriptor = policy_and_descriptor(signing)
    root = tmp_path / "old root"
    root.mkdir()
    initialize_fixture(root)
    doc, artifact = build_release({"bin/app.py": b"print('signed generation')"})
    data = wire(doc)
    release = admit(descriptor, policy, data, signing[2](data), artifact, sha256(data).hexdigest(), NOW)
    exe = Path(sys.executable).resolve()
    exe_pin = sha256(exe.read_bytes()).hexdigest()
    assert install_signed(root, descriptor, 0, "runtime-a", release, policy=policy, now=NOW)["phase"] == "COMMITTED"
    assert launch_signed(root, descriptor, release, exe, exe_pin, policy=policy, now=NOW).strip() == b"signed generation"
    moved = tmp_path / "moved 경로"
    root.rename(moved)
    assert launch_signed(moved, descriptor, release, exe, exe_pin, policy=policy, now=NOW).strip() == b"signed generation"
    new_doc, new_artifact = build_release({"bin/app.py": b"print('foreign generation')"})
    new_data = wire(new_doc)
    foreign = admit(descriptor, policy, new_data, signing[2](new_data), new_artifact,
                    sha256(new_data).hexdigest(), NOW)
    with pytest.raises(ValueError):
        launch_signed(moved, descriptor, foreign, exe, exe_pin, policy=policy, now=NOW)
    assert launch_signed(moved, descriptor, release, exe, exe_pin, policy=policy, now=NOW).strip() == b"signed generation"


def test_signed_generation_switch_recovers_without_touching_retained_state(tmp_path, signing):
    from core.env_ops import SimulatedCrash
    from optional_pack_group import initialize_fixture, recover
    from optional_pack_release import admit, install_signed, launch_signed

    policy, descriptor = policy_and_descriptor(signing)
    root = tmp_path / "fixture"
    root.mkdir()
    initialize_fixture(root)
    state = root / "ContentFlow/data/user.txt"
    state.parent.mkdir(parents=True)
    state.write_bytes(b"durable owner bytes")

    def release(label):
        doc, artifact = build_release({"bin/app.py": f"print({label!r})".encode()})
        data = wire(doc)
        return admit(descriptor, policy, data, signing[2](data), artifact, sha256(data).hexdigest(), NOW)

    old, new = release("old"), release("new")
    exe = Path(sys.executable).resolve()
    pinned = sha256(exe.read_bytes()).hexdigest()
    install_signed(root, descriptor, 0, "runtime-a", old, policy=policy, now=NOW)
    with pytest.raises(SimulatedCrash):
        install_signed(root, descriptor, 1, "runtime-b", new, policy=policy, now=NOW,
                       crash_after="fixture-runtime")
    with pytest.raises(ValueError, match="recovery"):
        launch_signed(root, descriptor, old, exe, pinned, policy=policy, now=NOW)
    assert recover(root, descriptor, "rollback")["phase"] == "ROLLED_BACK"
    assert launch_signed(root, descriptor, old, exe, pinned, policy=policy, now=NOW).strip() == b"old"
    assert state.read_bytes() == b"durable owner bytes"


def test_signed_install_blocks_legacy_uninstall_before_handoff(tmp_path, signing, monkeypatch):
    from core import uninstaller
    from optional_pack_group import initialize_fixture
    from optional_pack_release import admit, install_signed

    policy, descriptor = policy_and_descriptor(signing)
    root = tmp_path / "portable fixture" / "_sys"
    root.mkdir(parents=True)
    initialize_fixture(root)
    doc, artifact = build_release({"bin/app.py": b"print('fixture')"})
    data = wire(doc)
    release = admit(descriptor, policy, data, signing[2](data), artifact, sha256(data).hexdigest(), NOW)
    install_signed(root, descriptor, 0, "runtime-a", release, policy=policy, now=NOW)
    pointer = root / "data/state/fixture-packs/contentflow/package.json"
    original = pointer.read_bytes()

    def forbid_handoff(*args):
        pytest.fail("uninstall attempted a detached handoff with live signed package state")

    monkeypatch.setenv("TEMP", str(tmp_path))
    monkeypatch.setattr(uninstaller.provisioner, "_launch_detached_powershell_helper", forbid_handoff)
    with pytest.raises(SystemExit) as result:
        uninstaller.run({"base_dir": root.parent, "sys_dir": root, "args": ["--apply", "--yes"],
                         "paths": {"localappdata": tmp_path / "host"}})
    assert result.value.code == 1
    assert pointer.read_bytes() == original
    assert not (tmp_path / "host").exists()


def test_retired_fixture_recovery_export_and_clean_restore(tmp_path, signing, monkeypatch):
    from core import uninstaller
    from optional_pack_group import initialize_fixture
    import optional_pack_recovery
    from optional_pack_recovery import export_retired_data, restore_retired_data
    from optional_pack_release import admit, install_signed, launch_signed, remove_signed

    policy, descriptor = policy_and_descriptor(signing)
    old = tmp_path / "old fixture"
    clean = tmp_path / "clean 복구" / "_sys"
    clean.parent.mkdir()
    for root in (old, clean):
        root.mkdir()
        initialize_fixture(root)
    doc, artifact = build_release({"bin/app.py": b"print('verified exact release')"})
    raw = wire(doc)
    release = admit(descriptor, policy, raw, signing[2](raw), artifact, sha256(raw).hexdigest(), NOW)
    install_signed(old, descriptor, 0, "runtime-a", release, policy=policy, now=NOW)
    live = old / descriptor.slot_rel / "data"
    live.mkdir()
    (live / "workspace.db").write_bytes(b"closed user workspace")
    workspace = live.parent / "workspaces"
    workspace.mkdir()
    (workspace / "project.txt").write_bytes(b"project bytes")
    excluded = live.parent / "config"
    excluded.mkdir()
    (excluded / "token").write_bytes(b"synthetic credential")
    archive = tmp_path / "owner recovery.zip"

    with pytest.raises(ValueError, match="retired"):
        export_retired_data(old, descriptor, release, archive, policy=policy, now=NOW)
    assert not archive.exists()
    remove_signed(old, descriptor, 1, release, policy=policy, now=NOW)
    with pytest.raises(ValueError, match="outside"):
        export_retired_data(old, descriptor, release, old / "inside.zip", policy=policy, now=NOW)
    wal = live / "workspace.db-wal"
    wal.touch()
    with pytest.raises(ValueError, match="SQLite"):
        export_retired_data(old, descriptor, release, archive, policy=policy, now=NOW)
    assert not archive.exists()
    wal.unlink()

    def unavailable_link(*args):
        raise OSError("fixture destination does not support hard links")

    with monkeypatch.context() as portable:
        portable.setattr(optional_pack_recovery, "os", SimpleNamespace(
            name="nt", path=os.path, link=unavailable_link,
        ))
        receipt = export_retired_data(old, descriptor, release, archive, policy=policy, now=NOW)
    with pytest.raises(FileExistsError):
        export_retired_data(old, descriptor, release, archive, policy=policy, now=NOW)
    assert len(receipt["sha256"]) == 64
    original = archive.read_bytes()
    assert receipt["sha256"] == sha256(original).hexdigest()
    with ZipFile(archive) as bundle:
        assert set(bundle.namelist()) == {"recovery.json", "data/workspace.db", "workspaces/project.txt"}
    from optional_pack_release import quarantine_retired_program

    quarantine = quarantine_retired_program(old, descriptor, 2, release, policy=policy, now=NOW)
    program = old / quarantine["path_rel"] / "bin/app.py"
    quarantined_archive = tmp_path / "quarantined recovery.zip"
    verified = program.read_bytes()
    program.write_bytes(verified + b"changed")
    with pytest.raises(ValueError, match="release bytes changed"):
        export_retired_data(old, descriptor, release, quarantined_archive, policy=policy, now=NOW)
    assert not quarantined_archive.exists()
    program.write_bytes(verified)
    exported = export_retired_data(old, descriptor, release, quarantined_archive, policy=policy, now=NOW)
    assert exported["release_sha256"] == receipt["release_sha256"]
    with ZipFile(quarantined_archive) as moved_bundle, ZipFile(archive) as original_bundle:
        assert {name: moved_bundle.read(name) for name in moved_bundle.namelist()} == {
            name: original_bundle.read(name) for name in original_bundle.namelist()}

    with pytest.raises(ValueError, match="ordinary file"):
        restore_retired_data(clean, descriptor, release, tmp_path, receipt["sha256"], policy=policy, now=NOW)
    archive.write_bytes(original + b"changed")
    with pytest.raises(ValueError, match="digest"):
        restore_retired_data(clean, descriptor, release, archive, receipt["sha256"], policy=policy, now=NOW)
    assert not (clean / descriptor.slot_rel).exists()
    assert not (clean / "data/state/fixture-packs").exists()
    archive.write_bytes(original)
    dst = clean / descriptor.slot_rel
    original_rename = Path.rename
    block_publication = True

    def publish_with_guard(source, target):
        if source.name == "payload" and target == dst:
            assert uninstaller._has_package_recovery_state(clean)
            assert not dst.exists()
            if block_publication:
                raise PermissionError("simulated publication failure")
        return original_rename(source, target)

    with monkeypatch.context() as staged:
        staged.setattr(Path, "rename", publish_with_guard)
        with pytest.raises(PermissionError, match="simulated publication failure"):
            restore_retired_data(clean, descriptor, release, archive, receipt["sha256"], policy=policy, now=NOW)
        assert not dst.exists()
        assert uninstaller._has_package_recovery_state(clean)
        assert archive.read_bytes() == original
        block_publication = False
        restore_retired_data(clean, descriptor, release, archive, receipt["sha256"], policy=policy, now=NOW)
    assert (dst / "data/workspace.db").read_bytes() == b"closed user workspace"
    assert (dst / "workspaces/project.txt").read_bytes() == b"project bytes"
    assert not (dst / "config").exists()
    assert not (dst / "app").exists()
    assert not (clean / "data/state/fixture-packs/contentflow/package.json").exists()

    def reject_unsafe_handoff(*args):
        pytest.fail("uninstall handed off before the restored data was protected")

    monkeypatch.setenv("TEMP", str(tmp_path))
    monkeypatch.setattr(uninstaller.provisioner, "_launch_detached_powershell_helper", reject_unsafe_handoff)
    host = tmp_path / "uninstall-state"
    with pytest.raises(SystemExit) as result:
        uninstaller.run({"base_dir": clean.parent, "sys_dir": clean, "args": ["--apply", "--yes"],
                         "paths": {"localappdata": host}})
    assert result.value.code == 1
    assert not host.exists()
    assert (dst / "data/workspace.db").read_bytes() == b"closed user workspace"
    with pytest.raises(FileExistsError):
        restore_retired_data(clean, descriptor, release, archive, receipt["sha256"], policy=policy, now=NOW)
    install_signed(clean, descriptor, 0, "runtime-a", release, policy=policy, now=NOW)
    exe = Path(sys.executable).resolve()
    result = launch_signed(clean, descriptor, release, exe, sha256(exe.read_bytes()).hexdigest(), policy=policy, now=NOW)
    assert result.strip() == b"verified exact release"


@pytest.mark.skipif(os.name != "nt", reason="native Windows detached uninstall")
def test_packaged_core_uninstall_then_restore_from_external_bundle(tmp_path, signing, monkeypatch):
    from contextlib import closing
    import sqlite3
    from optional_pack_group import initialize_fixture
    from optional_pack_recovery import export_retired_data, restore_retired_data
    from optional_pack_release import admit, install_signed, launch_signed, remove_signed
    from tools.winget.build_package import collect_package_files, create_portable_archive

    stage = tmp_path / "package stage"
    for source, relative in collect_package_files(REPO):
        target = stage / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    portable, *_ = create_portable_archive(stage, tmp_path / "portable archive", "0.0.0")

    def extract_fixture(base):
        root = base / "_sys"
        root.mkdir(parents=True)
        initialize_fixture(root)
        with ZipFile(portable) as packaged:
            packaged.extractall(base)
        return root

    base = tmp_path / "old 설치 & core"
    old = extract_fixture(base)
    retained_layout = {
        path.relative_to(base): sha256(path.read_bytes()).hexdigest()
        for path in (old / "limitations.json", *(old / "extensions").rglob("*"))
        if path.is_file()
    }
    assert len(retained_layout) > 1
    policy, descriptor = policy_and_descriptor(signing)
    program = b"""from pathlib import Path
import sqlite3
from contextlib import closing
db = Path(__file__).resolve().parents[4] / "data" / "workspace.db"
with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as connection:
    print(connection.execute("SELECT text FROM notes").fetchone()[0])
"""
    doc, artifact = build_release({"bin/app.py": program})
    manifest = wire(doc)
    release = admit(descriptor, policy, manifest, signing[2](manifest), artifact,
                    sha256(manifest).hexdigest(), NOW)
    install_signed(old, descriptor, 0, "runtime-a", release, policy=policy, now=NOW)
    slot = old / descriptor.slot_rel
    db = slot / "data" / "workspace.db"
    db.parent.mkdir()
    with closing(sqlite3.connect(db)) as connection, connection:
        connection.execute("CREATE TABLE notes (text TEXT)")
        connection.execute("INSERT INTO notes VALUES (?)", ("portable recovery verified",))
    project = slot / "workspaces" / "project.txt"
    project.parent.mkdir()
    project.write_bytes("독립 복구".encode("utf-8"))
    original = {path.relative_to(slot): sha256(path.read_bytes()).hexdigest() for path in (db, project)}

    host, temporary = tmp_path / "host", tmp_path / "handoff temp"
    temporary.mkdir()
    env = os.environ | {"TEMP": str(temporary), "LOCALAPPDATA": str(host)}
    command = [sys.executable, "-I", "-B", "-X", "utf8", str(old / "core" / "dispatcher.py"),
               "uninstall", "--apply", "--yes"]
    denied = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, timeout=35)
    assert denied.returncode == 1 and b"optional package recovery state" in denied.stdout
    assert (base / "Engram.exe").is_file() and not host.exists()

    remove_signed(old, descriptor, 1, release, policy=policy, now=NOW)
    archive = tmp_path / "external recovery.zip"
    original_rename = Path.rename

    def concurrent_archive(source, destination):
        if destination == archive:
            archive.write_bytes(b"another writer's recovery file")
        return original_rename(source, destination)

    with monkeypatch.context() as race:
        race.setattr(Path, "rename", concurrent_archive)
        with pytest.raises(FileExistsError):
            export_retired_data(old, descriptor, release, archive, policy=policy, now=NOW)
    assert archive.read_bytes() == b"another writer's recovery file"
    backup = tmp_path / "verified recovery.zip"
    receipt = export_retired_data(old, descriptor, release, backup, policy=policy, now=NOW)

    # Transfer only the known disposable fixture paths to a separate quarantine.
    quarantine = tmp_path / "retired fixture quarantine"
    quarantine.mkdir()
    for path in (slot, old / "data/state/fixture-packs", old / "fixture-root.txt"):
        path.rename(quarantine / path.name)

    removed = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, timeout=35)
    assert removed.returncode == 0, removed.stdout + removed.stderr
    install_id = sha256(str(base.resolve()).lower().encode("utf-8")).hexdigest()
    journal = host / "Engram" / "uninstall" / install_id / "journal.json"
    deadline = monotonic() + 35
    status = "IN_PROGRESS"
    while status == "IN_PROGRESS" and monotonic() < deadline:
        try:
            status = json.loads(journal.read_text(encoding="utf-8-sig"))["status"]
        except (FileNotFoundError, json.JSONDecodeError):
            pass
        if status == "IN_PROGRESS":
            sleep(0.05)
    assert status == "COMPLETED", (status, removed.stdout, removed.stderr)
    remaining = {path.relative_to(base): sha256(path.read_bytes()).hexdigest()
                 for path in base.rglob("*") if path.is_file()}
    assert remaining == retained_layout

    # The replacement receives only the release and verified external archive.
    base.rename(quarantine / "retained core layout")
    quarantine.rename(tmp_path / "unavailable original fixture")
    assert not base.exists()
    clean = extract_fixture(tmp_path / "replacement 복구")
    restore_retired_data(clean, descriptor, release, backup, receipt["sha256"], policy=policy, now=NOW)
    install_signed(clean, descriptor, 0, "runtime-a", release, policy=policy, now=NOW)
    restored = clean / descriptor.slot_rel
    assert {path: sha256((restored / path).read_bytes()).hexdigest() for path in original} == original
    exe = Path(sys.executable).resolve()
    output = launch_signed(clean, descriptor, release, exe, sha256(exe.read_bytes()).hexdigest(),
                           policy=policy, now=NOW)
    assert output.strip() == b"portable recovery verified"


def test_adapter_starts_signed_member_and_rejects_wrong_echo(tmp_path, signing):
    from optional_pack_group import initialize_fixture
    from optional_pack_release import AdapterOutcomeUnknown, admit, install_signed, launch_adapter

    policy, descriptor = policy_and_descriptor(signing)
    root = tmp_path / "fixture"
    root.mkdir()
    initialize_fixture(root)
    app = b"raise RuntimeError('application should not run for adapter calls')"
    adapter = b"""import json, sys
req = json.load(sys.stdin)
keys = ('fixture_only', 'schema_version', 'protocol_version', 'request_id', 'parent_op_id',
        'installation_id', 'package_id', 'generation', 'operation')
reply = {k: req[k] for k in keys}
if sys.argv[1:] == ['wrong']:
    reply['parent_op_id'] = 'wrong'
if sys.argv[1:] == ['slow']:
    import time
    time.sleep(0.5)
if sys.argv[1:] == ['oversize']:
    print('x' * 65537)
    raise SystemExit(0)
reply.update(status='OK', findings=[], receipt={'effect_id':'receipt','checkpoint_sha256':None,
    'observed_state':'UNCHANGED','owned_process_ids':[]}, next_action='NONE')
if req['operation'] == 'checkpoint':
    reply['receipt'].update(observed_state='NEW',checkpoint_sha256='b'*64)
print(json.dumps(reply))
"""
    doc, artifact = build_release({"bin/app.py": app, "bin/adapter.py": adapter})
    doc["adapter_entry_rel"] = "bin/adapter.py"
    data = wire(doc)
    release = admit(descriptor, policy, data, signing[2](data), artifact, sha256(data).hexdigest(), NOW)
    exe = Path(sys.executable).resolve()
    pin = sha256(exe.read_bytes()).hexdigest()
    install_signed(root, descriptor, 0, "runtime-a", release, policy=policy, now=NOW)
    generation = "gen-" + release.manifest_sha256
    request = {"fixture_only": True, "schema_version": "1.0", "protocol_version": "1.0",
               "request_id": "req", "parent_op_id": "op", "installation_id": "fixture",
               "package_id": "contentflow", "generation": generation, "operation": "health",
               "working_rel": "ContentFlow/app/generations/" + generation, "checkpoint_rel": None,
               "phase": "COMMITTED", "plan_digest": "a"*64, "scope": ["PROGRAM"],
               "deadline": (NOW + timedelta(minutes=1)).isoformat()}
    answer = launch_adapter(root, descriptor, release, exe, pin, request, (), policy=policy, now=NOW)
    assert answer["status"] == "OK" and answer["request_id"] == "req"
    with pytest.raises(ValueError, match="echo"):
        launch_adapter(root, descriptor, release, exe, pin, request, ("wrong",), policy=policy, now=NOW)

    with pytest.raises(ValueError, match="output"):
        launch_adapter(root, descriptor, release, exe, pin, request, ("oversize",), policy=policy, now=NOW)
    short = request | {"operation": "checkpoint", "phase": "DRAINED", "scope": ["BACKUP"],
                       "checkpoint_rel": "ContentFlow/checkpoints/first",
                       "deadline": (NOW + timedelta(milliseconds=150)).isoformat()}
    with pytest.raises(AdapterOutcomeUnknown) as exc:
        launch_adapter(root, descriptor, release, exe, pin, short, ("slow",), policy=policy, now=NOW)
    assert isinstance(exc.value.__cause__, subprocess.TimeoutExpired)


def test_retire_and_update_refuse_live_signed_program_then_preserve_workspace(tmp_path, signing, monkeypatch):
    from contextlib import contextmanager
    from threading import Event, Thread

    from core import env_lock
    from optional_pack_group import initialize_fixture
    import optional_pack_release
    from optional_pack_release import admit, install_signed, launch_signed, remove_signed

    policy, descriptor = policy_and_descriptor(signing)
    root = tmp_path / "fixture"
    root.mkdir()
    initialize_fixture(root)
    release_child = tmp_path / "let-child-finish"
    program = ("from pathlib import Path\n"
               "from time import monotonic, sleep\n"
               f"stop = Path({ascii(str(release_child))})\n"
               "deadline = monotonic() + 15\n"
               "while not stop.is_file() and monotonic() < deadline:\n"
               "    sleep(0.01)\n"
               "assert stop.is_file()\n"
               "print('owned signed child')\n").encode("ascii")
    doc, artifact = build_release({"bin/app.py": program})
    data = wire(doc)
    release = admit(descriptor, policy, data, signing[2](data), artifact, sha256(data).hexdigest(), NOW)
    exe = Path(sys.executable).resolve()
    pin = sha256(exe.read_bytes()).hexdigest()
    trust = dict(policy=policy, now=NOW)
    install_signed(root, descriptor, 0, "runtime-a", release, **trust)
    state = root / "ContentFlow/workspaces/user.txt"
    state.parent.mkdir()
    state.write_bytes(b"original workspace")
    gate_released = Event()
    spawn = subprocess.Popen
    activation = optional_pack_release._activation
    children = []

    def observed_start(*args, **kwargs):
        children.append(spawn(*args, **kwargs))
        return children[-1]

    @contextmanager
    def observed_activation(*args):
        with activation(*args) as current:
            yield current
        gate_released.set()

    result = []
    with monkeypatch.context() as changes:
        changes.setattr("optional_pack_release.subprocess.Popen", observed_start)
        changes.setattr(optional_pack_release, "_activation", observed_activation)
        runner = Thread(target=lambda: result.append(launch_signed(root, descriptor, release, exe, pin, **trust)))
        runner.start()
        try:
            assert gate_released.wait(10)
            assert env_lock.inspect(root)["state"] == "free"
            assert children[0].poll() is None
            with pytest.raises(ValueError, match="execution lease"):
                remove_signed(root, descriptor, 1, release, **trust)
            with pytest.raises(ValueError, match="execution lease"):
                install_signed(root, descriptor, 1, "runtime-a", release, **trust)
        finally:
            release_child.touch()
            runner.join(timeout=10)
    assert result and result[0].strip() == b"owned signed child"
    assert remove_signed(root, descriptor, 1, release, **trust)["phase"] == "COMMITTED"
    with pytest.raises(ValueError, match="active signed generation"):
        launch_signed(root, descriptor, release, exe, pin, **trust)
    assert install_signed(root, descriptor, 2, "runtime-a", release, reuse_retained=True,
                          **trust)["phase"] == "COMMITTED"
    assert launch_signed(root, descriptor, release, exe, pin, **trust).strip() == b"owned signed child"
    assert state.read_bytes() == b"original workspace"


def test_verified_retired_program_only_is_quarantined_and_can_be_reinstalled(tmp_path, signing):
    from optional_pack_group import initialize_fixture
    from optional_pack_release import admit, install_signed, launch_signed, quarantine_retired_program, remove_signed

    root = tmp_path / "fixture"
    root.mkdir()
    initialize_fixture(root)
    policy, descriptor = policy_and_descriptor(signing)
    script = b"print('retained fixture')"
    doc, artifact = build_release({"bin/app.py": script})
    raw = wire(doc)
    release = admit(descriptor, policy, raw, signing[2](raw), artifact, sha256(raw).hexdigest(), NOW)
    trust = {"policy": policy, "now": NOW}
    assert install_signed(root, descriptor, 0, "runtime-a", release, **trust)["phase"] == "COMMITTED"
    active = root / "ContentFlow/app/generations" / f"gen-{release.manifest_sha256}"
    workspace = root / "ContentFlow/workspaces"
    workspace.mkdir()
    (workspace / "data.txt").write_bytes(b"original workspace")
    shared = root / "env/shared.bin"
    shared.parent.mkdir()
    shared.write_bytes(b"shared runtime")
    with pytest.raises(ValueError, match="retired"):
        quarantine_retired_program(root, descriptor, 1, release, **trust)

    assert remove_signed(root, descriptor, 1, release, **trust)["phase"] == "COMMITTED"
    extra = active / "unknown.txt"
    extra.write_bytes(b"unowned")
    with pytest.raises(ValueError, match="inventory"):
        quarantine_retired_program(root, descriptor, 2, release, **trust)
    assert extra.read_bytes() == b"unowned"
    extra.unlink()
    with pytest.raises(ValueError, match="revision"):
        quarantine_retired_program(root, descriptor, 1, release, **trust)
    receipt = quarantine_retired_program(root, descriptor, 2, release, **trust)
    kept = root / receipt["path_rel"]
    assert receipt["status"] == "QUARANTINED" and not active.exists()
    assert (kept / "bin/app.py").read_bytes() == script
    assert quarantine_retired_program(root, descriptor, 2, release, **trust)["status"] == "ALREADY_QUARANTINED"
    assert (workspace / "data.txt").read_bytes() == b"original workspace"
    assert shared.read_bytes() == b"shared runtime"

    assert install_signed(root, descriptor, 2, "runtime-a", release, reuse_retained=True, **trust)["phase"] == "COMMITTED"
    exe = Path(sys.executable).resolve()
    assert launch_signed(root, descriptor, release, exe, sha256(exe.read_bytes()).hexdigest(),
                         **trust).strip() == b"retained fixture"
    assert (kept / "bin/app.py").read_bytes() == script


def test_signed_third_package_shares_runtime_without_changing_other_consumers(tmp_path, signing):
    from core import env_manifest, python_registry
    from optional_pack_group import initialize_fixture
    from optional_pack_release import admit, install_signed, launch_signed, remove_signed
    from optional_pack_updates import UpdateSource, apply_updates, preview_updates

    root = tmp_path / "three package fixture"
    root.mkdir()
    initialize_fixture(root)
    env_manifest.write_manifest(root, {"schema_version": 1, "install_id": "three-packages",
                                       "root": {"physical": str(root), "logical": str(root)}})
    fixtures = REPO / "_sys/tests/fixtures/optional-pack"
    descriptors = load_fixtures([fixtures / f"{name}.descriptor.json" for name in ("ai", "cf", "gamma")])
    policy, _ = policy_and_descriptor(signing)
    trust = {"policy": policy, "now": NOW}
    exe = Path(sys.executable).resolve()
    pinned = sha256(exe.read_bytes()).hexdigest()
    build_id = "shared-build"
    shared_rel = f"env/python-versions/3.14/{build_id}/python.exe"
    shared = root / shared_rel
    shared.parent.mkdir(parents=True)
    shared.write_bytes(b"retained shared interpreter fixture")
    registry = {"schema_version": "1.0", "revision": 0, "installation_id": "three-packages",
                "default_binding": "legacy-default", "series": {}, "builds": {}, "environments": {},
                "bindings": {"legacy-default": {"kind": "legacy", "executable_rel": "env/venv/Scripts/python.exe"}},
                "external_refs": [], "rollback_refs": [], "vendor_exceptions": []}
    registry["series"]["3.14"] = {"channel": "stable", "active_build": build_id, "policy": "compatible_patch"}
    registry["builds"][build_id] = {"implementation": "cpython", "series": "3.14", "version": "3.14.10",
                                   "abi": "cp314", "arch": "win_amd64", "provider": "fixture",
                                   "flavor": "full", "sha256": sha256(shared.read_bytes()).hexdigest(),
                                   "artifact_ref": "fixture-base", "executable_rel": shared_rel,
                                   "state": "ACTIVE", "owner": "engram"}

    def admitted(descriptor, label, version="0.1.0"):
        doc, artifact = build_release({"bin/app.py": f"print({label!r})".encode("ascii")})
        doc.update(package_id=descriptor.package_id, profile=descriptor.default_profile, version=version)
        raw = wire(doc)
        return admit(descriptor, policy, raw, signing[2](raw), artifact, sha256(raw).hexdigest(), NOW)

    releases, workspaces = {}, {}
    for index, descriptor in enumerate(descriptors):
        owner = descriptor.package_id
        release = releases[owner] = admitted(descriptor, owner)
        env_id = f"{owner}-env"
        registry["revision"] = index + 1
        registry["environments"][env_id] = {"owner": owner, "generation": 1, "build_id": build_id,
                                               "root_rel": f"env/python-envs/{owner}/{env_id}",
                                               "lock_ref": f"{owner}-lock"}
        registry["bindings"][owner] = {"kind": "app", "build_id": build_id, "env_id": env_id,
                                          "constraint_ref": "fixture-lock"}
        assert install_signed(root, descriptor, 0, build_id, release, registry_proposal=(index, registry),
                              **trust)["phase"] == "COMMITTED"
        workspace = workspaces[owner] = root / descriptor.slot_rel / "workspaces/project.txt"
        workspace.parent.mkdir(parents=True)
        workspace.write_bytes(owner.encode("ascii"))
        assert launch_signed(root, descriptor, release, exe, pinned, **trust).strip() == owner.encode("ascii")

    gamma, = [row for row in descriptors if row.package_id == "gamma"]
    candidates = {row.package_id: admitted(row, f"{row.package_id} updated", "0.1.1") for row in descriptors}
    sources = [UpdateSource(row, releases[row.package_id], candidates[row.package_id], 1) for row in descriptors]
    plan = preview_updates(root, sources, now=NOW)
    assert len(plan) == 3
    assert all(row["status"] == "READY" and len(row["runtime_binding_sha256"]) == 64 for row in plan)
    approvals = {row["package"]: row["plan_sha256"] for row in plan}
    before = python_registry.registry_path(root).read_bytes()
    with pytest.raises(ValueError, match="exact batch approval"):
        apply_updates(root, sources, approvals | {"gamma": "0" * 64}, now=NOW)
    assert preview_updates(root, sources, now=NOW) == plan
    assert apply_updates(root, sources, approvals, now=NOW) == [
        {"package": name, "status": "COMMITTED"} for name in sorted(approvals)
    ]
    assert python_registry.registry_path(root).read_bytes() == before
    for descriptor in descriptors:
        name = descriptor.package_id
        assert launch_signed(root, descriptor, candidates[name], exe, pinned, **trust).strip() == f"{name} updated".encode()
    assert remove_signed(root, gamma, 2, candidates["gamma"], **trust)["phase"] == "COMMITTED"
    after = python_registry.inventory(root)["registry"]
    assert after["builds"] == registry["builds"] and after["environments"] == registry["environments"]
    assert after["bindings"] == {k: v for k, v in registry["bindings"].items() if k != "gamma"}
    for descriptor in descriptors:
        owner = descriptor.package_id
        assert workspaces[owner].read_bytes() == owner.encode("ascii")
        if owner != "gamma":
            assert launch_signed(root, descriptor, candidates[owner], exe, pinned, **trust).strip() == f"{owner} updated".encode()
    assert shared.read_bytes() == b"retained shared interpreter fixture"
