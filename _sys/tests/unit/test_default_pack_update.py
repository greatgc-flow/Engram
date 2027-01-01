"""Managed app update scope at the public update entry point."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import json
import os
import shutil
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from checks import check_tool_updates
from core import env_manifest, layout_migration, pack_cli, updater, version, version_resolver
from core.pack_installed import _release
from test_pack_signed_release import signing, wire


@pytest.fixture
def update_root(tmp_path, monkeypatch):
    from importlib import import_module

    sys_dir = tmp_path / "_sys"
    monkeypatch.setattr(updater, "_SYS_DIR", sys_dir)
    monkeypatch.setattr(updater, "_PORTABLE_ROOT", tmp_path)
    monkeypatch.setattr(layout_migration, "supported_layout", lambda *args: True)
    monkeypatch.setattr(updater.provisioner, "load_json_with_fallback", lambda path, **kwargs: {})
    monkeypatch.setattr(updater, "check_components", lambda *args: {})
    monkeypatch.setattr(version, "load_version_info", lambda *args: {"version": "3.11.13"})
    monkeypatch.setattr(version_resolver, "resolve_latest", lambda **kwargs: {"status": "ok"})
    python_status = {"checked": True, "installed": None, "commands": [], "report_lines": []}
    monkeypatch.setattr(check_tool_updates, "run", lambda **kwargs: {
        "artifact_dir": "mock", "updates_discovered": [],
        "python_status": python_status,
    })
    fake_repair = SimpleNamespace(update_env_main=lambda ctx, components: {"components": components},
                                  python_update_status=lambda *args, **kwargs: python_status)
    monkeypatch.setattr(import_module("core"), "repair", fake_repair, raising=False)
    return sys_dir


@pytest.mark.parametrize("marker", ["package-registry.json", "fixture-packs"])
def test_default_scope_reports_pack_evidence_as_unchecked(update_root, capsys, marker):
    path = update_root / "data" / "state" / marker
    path.parent.mkdir(parents=True)
    path.write_bytes(b"untrusted fixture marker")
    with pytest.raises(SystemExit) as result:
        updater.run({"args": ["--check"]})
    assert result.value.code == 1
    output = capsys.readouterr().out
    assert "Managed app packs" in output and "Not checked" in output
    assert "Everything is up to date" not in output
    assert path.read_bytes() == b"untrusted fixture marker"


def test_default_scope_without_pack_evidence_preserves_legacy_check(update_root, capsys):
    with pytest.raises(SystemExit) as result:
        updater.run({"args": ["--check"]})
    assert result.value.code == 0
    assert "Managed app packs" not in capsys.readouterr().out


def test_explicit_pack_exclusion_and_python_selector(update_root, capsys):
    path = update_root / "data" / "state" / "package-registry.json"
    path.parent.mkdir(parents=True)
    path.touch()
    with pytest.raises(SystemExit) as result:
        updater.run({"args": ["--check", "--without-pack"]})
    assert result.value.code == 0
    assert "Managed app packs" not in capsys.readouterr().out
    assert updater.run({"args": ["--only", "packages"]}) == {"components": {"packages"}}


@pytest.fixture
def catalog_inputs(update_root, signing):
    openssl, public_pem, sign = signing
    verifier = update_root / "core" / "pack-verifier" / "openssl.exe"
    verifier.parent.mkdir(parents=True)
    shutil.copy2(openssl, verifier)
    dependencies = {}
    if os.name == "nt":
        for dependency in openssl.parent.glob("*.dll"):
            shutil.copy2(dependency, verifier.parent)
            dependencies[dependency.name] = sha256(dependency.read_bytes()).hexdigest()

    defaults = update_root / "defaults" / "packages"
    defaults.mkdir(parents=True)
    expiry = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    publisher = {"package_id": "contentflow", "profile": "lite", "publisher_key_id": "approved-publisher"}
    catalog = {"fixture_only": False, "schema_version": "1.0", "sequence": 8, "expires_at": expiry,
               "signing_key_id": "core-catalog", "releases": [publisher | {"manifest_sha256": "a" * 64}]}
    trust = {"schema_version": "1.0", "key_id": "core-catalog", "public_key_pem": public_pem.decode("ascii"),
             "valid_until": expiry, "minimum_sequence": 8, "verifier_sha256": sha256(openssl.read_bytes()).hexdigest(),
             "verifier_dependencies": dependencies, "approved_publishers": [publisher]}
    trust_file = defaults / "update-trust.json"
    catalog_file = defaults / "update-catalog.json"
    signature_file = defaults / "update-catalog.sig"

    def write_package_inputs(doc, *, policy=None, domain=b"ENGRAM-PACK-UPDATE-CATALOG-1\0"):
        raw = wire(doc)
        trust_file.write_bytes(wire(trust | {"catalog_sha256": sha256(raw).hexdigest()} | (policy or {})))
        catalog_file.write_bytes(raw)
        signature_file.write_bytes(sign(domain + raw))

    return defaults, catalog, write_package_inputs


def test_public_pack_preflight_requires_production_signature(update_root, capsys, catalog_inputs):
    registry = update_root / "data" / "state" / "package-registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_bytes(b"test inventory that the preflight must not adopt")
    defaults, catalog, write_package_inputs = catalog_inputs
    catalog_file = defaults / "update-catalog.json"
    signature_file = defaults / "update-catalog.sig"

    def check_message(expected):
        with pytest.raises(SystemExit) as result:
            updater.run({"args": ["--check"]})
        assert result.value.code == 1
        output = capsys.readouterr().out
        assert expected in output
        assert "Everything is up to date" not in output

    write_package_inputs(catalog)
    check_message("catalog sequence 8 verified")
    assert updater.run({"args": ["--yes"]})["status"] == "incomplete"
    assert updater.run({"args": ["--dry-run"]})["status"] == "success"
    assert registry.read_bytes() == b"test inventory that the preflight must not adopt"
    assert sorted(p.name for p in registry.parent.iterdir()) == [registry.name]
    capsys.readouterr()

    write_package_inputs(catalog, domain=b"EPP-FIXTURE-CATALOG-1\0")
    check_message("detached signature verification failed")
    write_package_inputs(catalog | {"fixture_only": True})
    check_message("invalid production catalog")
    write_package_inputs(catalog, policy={"minimum_sequence": 9})
    check_message("sequence is stale")
    write_package_inputs(catalog | {"expires_at": "2000-01-01T00:00:00Z"})
    check_message("catalog has expired")
    write_package_inputs(catalog | {"releases": [catalog["releases"][0] | {"publisher_key_id": "other"}]})
    check_message("release publisher is not approved")
    write_package_inputs(catalog, policy={"verifier_sha256": "0" * 64})
    check_message("executable pin mismatch")
    write_package_inputs(catalog)
    catalog_file.write_bytes(catalog_file.read_bytes() + b" ")
    check_message("catalog digest does not match")
    write_package_inputs(catalog)
    signature_file.unlink()
    check_message("trusted application update catalog is unavailable")
    with pytest.raises(SystemExit) as result:
        updater.run({"args": ["--check", "--without-pack"]})
    assert result.value.code == 0


@pytest.fixture
def installed_pack(update_root, catalog_inputs, monkeypatch, request):
    """A production-shaped ContentFlow install with signed release metadata and offline archives."""
    from core import pack_install, pack_launch

    # The transaction tests use small PROGRAM payloads. Native wheel tests exercise the real builder.
    monkeypatch.setattr(pack_install, "_managed_python", lambda root, package: root / "python.exe")

    def build_venv(root, package, release, interpreter, slot):
        (root / pack_launch.venv_relative(slot, "gen-" + release.manifest_sha256)).mkdir(parents=True)

    monkeypatch.setattr(pack_install, "build_venv", build_venv)
    defaults, base, write_catalog = catalog_inputs
    metadata = defaults / "manifests"
    metadata.mkdir()
    env_manifest.write_manifest(update_root, {"schema_version": 1, "install_id": "update-test",
                                              "root": str(update_root.parent)})
    index = update_root / "data/state/package-registry.json"
    package = base["releases"][0]
    receipt = wire({"installation_id": "update-test", "package_id": "contentflow", "slot_rel": "ContentFlow"})
    owner = update_root / "ContentFlow/state/ownership.json"
    owner.parent.mkdir(parents=True)
    owner.write_bytes(receipt)

    def release(version, *, schema=1, archive=True, package_id="contentflow"):
        files = {"bin/app.py": f"print('{package_id} {version}')\n".encode(), "lib/data.txt": b"shared bytes"}
        bundle = BytesIO()
        with ZipFile(bundle, "w") as zipped:
            for name, data in files.items():
                zipped.writestr(name, data)
        raw = bundle.getvalue()
        data = wire({"schema_version": "1.0", "fixture_only": False, "host": "windows-x64",
                     "manager_protocol": "1.0", "package_id": package_id, "profile": "lite",
                     "signing_key_id": package["publisher_key_id"], "version": version,
                     "runtime_lock_sha256": "b" * 64, "license_evidence_ref": "approved-license",
                     "workspace_schema": schema, "artifact_sha256": sha256(raw).hexdigest(),
                     "artifact_bytes": len(raw),
                     "members": [{"path_rel": name, "sha256": sha256(body).hexdigest(), "bytes": len(body),
                                  "asset_class": "PROGRAM"} for name, body in files.items()]})
        digest = sha256(data).hexdigest()
        (metadata / f"{digest}.json").write_bytes(data)
        store = update_root / "data/packages/artifacts"
        store.mkdir(parents=True, exist_ok=True)
        if archive:
            (store / f"{sha256(raw).hexdigest()}.zip").write_bytes(raw)
        return package | {"package_id": package_id, "manifest_sha256": digest}, files

    current, program = release(getattr(request, "param", "1.2.3"))
    active = "gen-" + current["manifest_sha256"]
    generation = update_root / "ContentFlow/app/generations" / active
    for name, data in program.items():
        (generation / name).parent.mkdir(parents=True, exist_ok=True)
        (generation / name).write_bytes(data)
    row = {"package_id": "contentflow", "profile": "lite", "slot_rel": "ContentFlow", "state": "INSTALLED",
           "active_generation": active, "previous_generation": None,
           "release_manifest_sha256": current["manifest_sha256"],
           "runtime_binding_ids": [], "ownership_receipt_sha256": sha256(receipt).hexdigest()}
    installed = {"schema_version": "1.0", "fixture_only": False, "installation_id": "update-test",
                 "revision": 1, "entries": [row]}
    index.write_bytes(wire(installed))
    return SimpleNamespace(base=base, write_catalog=write_catalog, release=release, current=current,
                           generation=generation, program=program, index=index, installed=installed,
                           row=row, owner=owner, receipt=receipt, package=package)


def _check(capsys, code, expected):
    with pytest.raises(SystemExit) as exc:
        updater.run({"args": ["--check"]})
    assert exc.value.code == code
    output = capsys.readouterr().out
    assert expected in output, output
    return output


def _tree(path):
    return {p.relative_to(path).as_posix(): p.read_bytes() for p in path.rglob("*") if p.is_file()}


@pytest.mark.parametrize("installed_pack", ["0.1.0"], indirect=True)
def test_install_and_update_distinguish_patch_from_migration(update_root, installed_pack, capsys):
    pack = installed_pack
    status = {"0.1.1": "PATCH_CANDIDATE", "0.2.0": "MIGRATION_REQUIRED"}
    for version, token in status.items():
        url = f"https://github.com/greatgc-flow/ContentFlow/releases/download/v{version}/contentflow-{version}.zip"
        reference, _ = pack.release(version)
        reference |= {"source_url": url}
        pack.write_catalog(pack.base | {"releases": [reference]}, policy={"installed_manifests": [pack.current]})
        preview = _check(capsys, int(version == "0.2.0"), f"contentflow/lite: {token} (0.1.0 -> {version})")
        results = [pack_cli.run({"sys_dir": update_root, "args": ["install", "contentflow", mode]})
                   for mode in ("--dry-run", "--yes")]
        assert all(result["exit_code"] == 1 for result in results)
        assert results[0]["detail"] == results[1]["detail"]
        detail = results[0]["detail"]
        if version == "0.1.1":
            assert "engram update" in detail and "MIGRATION_REQUIRED" not in detail
            continue
        digest, size = _release(update_root, reference).artifact
        steps = [url, "engram pack install contentflow --verify-only --from PATH",
                 "engram pack remove contentflow", "engram pack install contentflow --from PATH"]
        for output in (preview, detail):
            assert token in output and f"{size} bytes" in output and digest in output
            positions = [output.index(step) for step in steps]
            assert positions == sorted(positions)
    assert pack.index.read_bytes() == wire(pack.installed)


def test_public_update_reports_installed_pack_release(update_root, installed_pack, capsys):
    pack = installed_pack
    unavailable, _ = pack.release("1.2.4", archive=False)
    pack.write_catalog(pack.base | {"releases": [unavailable]}, policy={"installed_manifests": [pack.current]})
    _check(capsys, 1, "contentflow/lite: ARTIFACT_UNVERIFIED (1.2.3 -> 1.2.4)")
    assert updater.run({"args": ["--yes"]})["status"] == "incomplete"
    assert _tree(pack.generation) == pack.program and pack.index.read_bytes() == wire(pack.installed)
    capsys.readouterr()

    minor, _ = pack.release("1.3.0")
    pack.write_catalog(pack.base | {"releases": [minor]}, policy={"installed_manifests": [pack.current]})
    _check(capsys, 1, "contentflow/lite: MIGRATION_REQUIRED (1.2.3 -> 1.3.0)")
    schema, _ = pack.release("1.2.5", schema=2)
    pack.write_catalog(pack.base | {"releases": [schema]}, policy={"installed_manifests": [pack.current]})
    _check(capsys, 1, "contentflow/lite: MIGRATION_REQUIRED (1.2.3 -> 1.2.5)")
    pack.write_catalog(pack.base | {"releases": [pack.current]})
    _check(capsys, 0, "contentflow/lite: CURRENT (1.2.3)")
    journal = pack.index.parent / "env-op.journal.jsonl"
    journal.write_bytes(b"incomplete test journal")
    _check(capsys, 1, "environment journal requires recovery")
    assert journal.read_bytes() == b"incomplete test journal"
    journal.unlink()
    pack.index.write_bytes(wire(pack.installed | {"fixture_only": True}))
    _check(capsys, 1, "package registry rejected")
    pack.index.write_bytes(wire(pack.installed))
    pack.owner.write_bytes(b"wrong owner")
    _check(capsys, 1, "contentflow/lite: RECOVERY_REQUIRED")
    pack.owner.write_bytes(pack.receipt)
    gamma = pack.package | {"package_id": "gamma"}
    pack.write_catalog(pack.base | {"releases": [pack.current, gamma]}, policy={"approved_publishers": [
        {name: pack.current[name] for name in ("package_id", "profile", "publisher_key_id")},
        {name: gamma[name] for name in ("package_id", "profile", "publisher_key_id")},
    ]})
    _check(capsys, 0, "gamma/lite: ABSENT")
    assert not (update_root / "packages/gamma").exists()
    retained = pack.row | {"state": "DATA_RETAINED", "active_generation": None, "release_manifest_sha256": None}
    pack.index.write_bytes(wire(pack.installed | {"entries": [retained]}))
    _check(capsys, 0, "contentflow/lite: DATA_RETAINED")
    assert _tree(pack.generation) == pack.program


def test_confirmed_update_applies_signed_patch(update_root, installed_pack, capsys):
    pack = installed_pack
    patch, files = pack.release("1.2.4")
    pack.write_catalog(pack.base | {"releases": [patch]}, policy={"installed_manifests": [pack.current]})
    output = _check(capsys, 0, "contentflow/lite: PATCH_CANDIDATE (1.2.3 -> 1.2.4)")
    assert "Apply managed app pack changes" in output and "Everything is up to date" not in output
    assert updater.run({"args": ["--dry-run"]})["status"] == "success"
    assert pack.index.read_bytes() == wire(pack.installed)

    result = updater.run({"args": ["--yes"]})
    assert result["status"] == "success", result
    assert result["managed_pack_results"] == ["contentflow/lite: APPLIED (1.2.3 -> 1.2.4)"]
    registry = json.loads(pack.index.read_bytes())
    row = registry["entries"][0]
    assert registry["revision"] == 2 and row["release_manifest_sha256"] == patch["manifest_sha256"]
    assert row["active_generation"] == "gen-" + patch["manifest_sha256"]
    assert row["previous_generation"] == pack.generation.name
    assert _tree(pack.generation.parent / row["active_generation"]) == files
    assert _tree(pack.generation) == pack.program
    assert not list((update_root / "ContentFlow/app/staging").iterdir())
    capsys.readouterr()
    pack.write_catalog(pack.base | {"releases": [patch]},
                       policy={"installed_manifests": [pack.current, patch]})
    _check(capsys, 0, "contentflow/lite: CURRENT (1.2.4)")


def test_patch_refuses_a_changed_archive_or_stale_plan(update_root, installed_pack, capsys):
    from core import pack_apply, pack_installed, pack_update_catalog

    pack = installed_pack
    patch, _ = pack.release("1.2.4")
    pack.write_catalog(pack.base | {"releases": [patch]}, policy={"installed_manifests": [pack.current]})
    manifest = json.loads((update_root / "defaults/packages/manifests" / f"{patch['manifest_sha256']}.json").read_bytes())
    archive = update_root / "data/packages/artifacts" / f"{manifest['artifact_sha256']}.zip"
    good = archive.read_bytes()
    archive.write_bytes(good[:-1] + bytes([good[-1] ^ 1]))
    _check(capsys, 1, "contentflow/lite: ARTIFACT_UNVERIFIED")
    archive.write_bytes(good)

    now = datetime.now(timezone.utc)
    catalog = pack_update_catalog.verify_shipped_catalog(update_root, now=now)
    findings, _, raw = pack_installed.inspect_installed(update_root, catalog)
    changed = wire(pack.installed | {"revision": 2})
    pack.index.write_bytes(changed)
    [(finding, outcome)] = pack_apply.apply(update_root, catalog, findings, raw, now=now)
    assert outcome["phase"] is None and "registry changed" in outcome["detail"]
    pack.index.write_bytes(raw)
    monkey_limit = pack_apply._MAX_PATH
    pack_apply._MAX_PATH = 10
    try:
        [(_, outcome)] = pack_apply.apply(update_root, catalog, findings, raw, now=now)
    finally:
        pack_apply._MAX_PATH = monkey_limit
    assert "shorter folder" in outcome["detail"]
    assert pack.index.read_bytes() == raw
    assert sorted(p.name for p in pack.generation.parent.iterdir()) == [pack.generation.name]


def test_verifier_folder_requires_pinned_dependencies(update_root, installed_pack, capsys):
    pack = installed_pack
    pack.write_catalog(pack.base | {"releases": [pack.current]})
    extra = update_root / "core/pack-verifier/injected.dll"
    extra.write_bytes(b"not reviewed")
    _check(capsys, 1, "verifier folder differs from its pinned file list")
    extra.unlink()
    _check(capsys, 0, "contentflow/lite: CURRENT (1.2.3)")


@pytest.mark.parametrize("crash, mode, legacy", [("stage-signed-generation", "rollback", False),
                                                  ("publish-pack-registry", "resume", False),
                                                  ("stage-signed-generation", "rollback", True),
                                                  ("publish-pack-registry", "resume", True)])
def test_interrupted_patch_is_recovered_by_confirmed_update(
    update_root, installed_pack, capsys, monkeypatch, crash, mode, legacy
):
    from core import env_ops, pack_apply, pack_installed, pack_update_catalog

    pack = installed_pack
    patch, files = pack.release("1.2.4")
    pack.write_catalog(pack.base | {"releases": [patch]}, policy={"installed_manifests": [pack.current]})
    now = datetime.now(timezone.utc)
    catalog = pack_update_catalog.verify_shipped_catalog(update_root, now=now)
    findings, _, raw = pack_installed.inspect_installed(update_root, catalog)
    with monkeypatch.context() as scoped:
        if legacy:
            plan, steps = pack_apply._plan, pack_apply._steps

            def legacy_plan(*args, **kwargs):
                data, release, interpreter = plan(*args, **kwargs)
                del data["venv_rel"], data["had_venv"]
                return data, release, interpreter

            scoped.setattr(pack_apply, "_plan", legacy_plan)
            scoped.setattr(pack_apply, "_steps", lambda *args: steps(*args, with_venv=False))
        with pytest.raises(env_ops.SimulatedCrash):
            pack_apply.apply(update_root, catalog, findings, raw, now=now, crash_after=crash)
    staged = pack.generation.parent / ("gen-" + patch["manifest_sha256"])
    assert _tree(staged) == files

    output = _check(capsys, 1, f"contentflow/lite: INTERRUPTED (patch")
    assert f"confirmed update will {mode}" in output
    result = updater.run({"args": ["--yes"]})
    registry = json.loads(pack.index.read_bytes())
    if mode == "rollback":
        assert result["status"] == "incomplete" and "run engram update again" in result["detail"]
        assert registry == pack.installed and not staged.exists()
        result = updater.run({"args": ["--yes"]})
        registry = json.loads(pack.index.read_bytes())
    assert result["status"] == "success", result
    assert registry["revision"] == 2 and registry["entries"][0]["active_generation"] == staged.name
    assert _tree(staged) == files and _tree(pack.generation) == pack.program
    assert env_ops.active_journal(update_root) is None


def test_changed_program_is_restored_from_signed_archive(update_root, installed_pack, capsys):
    pack = installed_pack
    pack.write_catalog(pack.base | {"releases": [pack.current]})
    member = pack.generation / "bin/app.py"
    member.write_bytes(b"tampered")
    _check(capsys, 0, "contentflow/lite: PROGRAM_CHANGED (1.2.3)")
    result = updater.run({"args": ["--yes"]})
    assert result["status"] == "success", result
    assert result["managed_pack_results"] == ["contentflow/lite: RESTORED (1.2.3)"]
    assert _tree(pack.generation) == pack.program
    assert pack.index.read_bytes() == wire(pack.installed)
    [quarantined] = (update_root / "ContentFlow/app/quarantine").iterdir()
    assert (quarantined / "bin/app.py").read_bytes() == b"tampered"
    capsys.readouterr()

    shutil.rmtree(pack.generation)
    _check(capsys, 0, "contentflow/lite: PROGRAM_CHANGED (1.2.3)")
    assert updater.run({"args": ["--yes"]})["status"] == "success"
    assert _tree(pack.generation) == pack.program
    capsys.readouterr()

    member.write_bytes(b"tampered again")
    for archive in (update_root / "data/packages/artifacts").glob("*.zip"):
        archive.unlink()
    _check(capsys, 1, "contentflow/lite: RECOVERY_REQUIRED (1.2.3)")


def test_recovery_refuses_journal_paths_outside_the_package_layout(update_root, installed_pack):
    from core import env_ops, pack_apply

    pack = installed_pack
    op = "20261130T000000Z-pack-release-apply-0123abcd"
    data = {"action": "restore", "package": "contentflow", "profile": "lite",
            "manifest_sha256": pack.current["manifest_sha256"], "before": "{}", "after": None, "reuse": False,
            "slot_rel": "ContentFlow", "generation_rel": "ContentFlow/app/generations/../../data",
            "staging_rel": f"ContentFlow/app/staging/{op}", "quarantine_rel": "x"}
    active = {"kind": pack_apply.KIND, "op_id": op, "phase": "STEPS_RUNNING", "data": data,
              "steps": {"quarantine-changed-program": "started"}}
    with pytest.raises(env_ops.JournalError, match="paths differ"):
        pack_apply.recovery_steps(update_root, active, "rollback")
    good = data | {"generation_rel": "ContentFlow/app/generations/" + pack.generation.name,
                   "quarantine_rel": f"ContentFlow/app/quarantine/{op}"}
    # A dot segment would turn the op folders into the whole app folder.
    dotted = good | {"staging_rel": "ContentFlow/app/staging/..", "quarantine_rel": "ContentFlow/app/quarantine/.."}
    with pytest.raises(env_ops.JournalError, match="invalid pack recovery identity"):
        pack_apply.recovery_steps(update_root, active | {"op_id": "..", "data": dotted}, "rollback")
    with pytest.raises(env_ops.JournalError, match="invalid pack recovery identity"):
        pack_apply.recovery_steps(update_root, active | {"data": good | {"package": "../x"}}, "rollback")
    with pytest.raises(env_ops.JournalError, match="only be rolled back"):
        pack_apply.recovery_steps(update_root, active | {"data": good}, "resume")
    assert [step.name for step in pack_apply.recovery_steps(update_root, active | {"data": good}, "rollback")] == [
        "quarantine-changed-program", "stage-signed-generation"]


def test_confirmed_tools_record_unchecked_pack_scope(update_root, monkeypatch):
    registry = update_root / "data" / "state" / "package-registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_bytes(b"protected registry evidence")
    monkeypatch.setattr(check_tool_updates, "run", lambda **kwargs: {
        "artifact_dir": "mock", "updates_discovered": [{"tool": "jq", "section": "tools"}],
        "python_status": {"checked": True, "installed": None, "commands": [], "report_lines": []},
    })
    def apply_proposal(artifact, *, yes, reconcile):
        assert yes
        reconcile()
        return 0, {"planned_changes": ["jq"]}

    monkeypatch.setattr(check_tool_updates, "apply_proposal", apply_proposal)
    monkeypatch.setattr(layout_migration, "update_layout", lambda ctx: {"status": "success"})
    monkeypatch.setattr(updater.provisioner, "deploy", lambda ctx: {"installed": ["jq"]})

    result = updater.run({"args": ["--yes"]})
    assert result["status"] == "incomplete" and result["exit_code"] == 1
    receipt = json.loads((registry.parent / "update" / "receipts" / "mock.json").read_bytes())
    assert receipt["applied"] == ["jq"]
    assert receipt["managed_packs_unchecked"] == "trusted application update catalog is unavailable"
    assert registry.read_bytes() == b"protected registry evidence"


def test_damaged_archive_copy_does_not_hide_a_valid_one(update_root, installed_pack, capsys):
    pack = installed_pack
    patch, files = pack.release("1.2.4")
    pack.write_catalog(pack.base | {"releases": [patch]}, policy={"installed_manifests": [pack.current]})
    manifest = json.loads((update_root / "defaults/packages/manifests" / f"{patch['manifest_sha256']}.json").read_bytes())
    shipped = update_root / "defaults/packages/artifacts" / f"{manifest['artifact_sha256']}.zip"
    shipped.parent.mkdir(parents=True)
    shipped.write_bytes(b"truncated")
    _check(capsys, 0, "contentflow/lite: PATCH_CANDIDATE (1.2.3 -> 1.2.4)")
    assert updater.run({"args": ["--yes"]})["status"] == "success"
    assert _tree(pack.generation.parent / ("gen-" + patch["manifest_sha256"])) == files


def test_recovery_already_finished_elsewhere_is_reported(update_root, installed_pack, monkeypatch, capsys):
    from core import pack_apply

    pack = installed_pack
    pack.write_catalog(pack.base | {"releases": [pack.current]})
    plan = {"recover": {"op_id": "op", "package": "contentflow", "profile": "lite",
                        "action": "patch", "mode": "rollback"}}
    lines, unresolved, failure = updater._apply_managed_packs(update_root, plan)
    assert failure is None and lines[0] == "contentflow/lite: ALREADY_RECOVERED (op)"
    assert "contentflow/lite: CURRENT (1.2.3)" in lines


def _publishers(*releases):
    return [{name: release[name] for name in ("package_id", "profile", "publisher_key_id")} for release in releases]


def test_ai_and_contentflow_update_together_and_independently(update_root, installed_pack, capsys):
    pack = installed_pack
    ai_current, ai_files = pack.release("0.4.0", package_id="ai")
    ai_generation = update_root / "AI/app/generations" / ("gen-" + ai_current["manifest_sha256"])
    for name, data in ai_files.items():
        (ai_generation / name).parent.mkdir(parents=True, exist_ok=True)
        (ai_generation / name).write_bytes(data)
    receipt = wire({"installation_id": "update-test", "package_id": "ai", "slot_rel": "AI"})
    (update_root / "AI/state").mkdir(parents=True)
    (update_root / "AI/state/ownership.json").write_bytes(receipt)
    ai_row = pack.row | {"package_id": "ai", "slot_rel": "AI", "active_generation": ai_generation.name,
                         "release_manifest_sha256": ai_current["manifest_sha256"],
                         "ownership_receipt_sha256": sha256(receipt).hexdigest()}
    pack.index.write_bytes(wire(pack.installed | {"entries": [ai_row, pack.row]}))

    cf_patch, cf_files = pack.release("1.2.4")
    ai_patch, ai_patch_files = pack.release("0.4.1", package_id="ai")
    history = [pack.current, ai_current]
    pack.write_catalog(pack.base | {"releases": [ai_patch, cf_patch]},
                       policy={"approved_publishers": _publishers(ai_patch, cf_patch), "installed_manifests": history})
    output = _check(capsys, 0, "ai/lite: PATCH_CANDIDATE (0.4.0 -> 0.4.1)")
    assert "contentflow/lite: PATCH_CANDIDATE (1.2.3 -> 1.2.4)" in output
    result = updater.run({"args": ["--yes"]})
    assert result["status"] == "success", result
    assert result["managed_pack_results"] == ["ai/lite: APPLIED (0.4.0 -> 0.4.1)",
                                              "contentflow/lite: APPLIED (1.2.3 -> 1.2.4)"]
    registry = json.loads(pack.index.read_bytes())
    rows = {row["package_id"]: row for row in registry["entries"]}
    assert registry["revision"] == 3
    assert _tree(ai_generation.parent / rows["ai"]["active_generation"]) == ai_patch_files
    assert _tree(pack.generation.parent / rows["contentflow"]["active_generation"]) == cf_files
    capsys.readouterr()

    # A later AI-only release leaves ContentFlow untouched.
    ai_next, ai_next_files = pack.release("0.4.2", package_id="ai")
    pack.write_catalog(pack.base | {"releases": [ai_next, cf_patch]},
                       policy={"approved_publishers": _publishers(ai_next, cf_patch),
                               "installed_manifests": [*history, ai_patch]})
    output = _check(capsys, 0, "contentflow/lite: CURRENT (1.2.4)")
    assert "ai/lite: PATCH_CANDIDATE (0.4.1 -> 0.4.2)" in output
    assert updater.run({"args": ["--yes"]})["status"] == "success"
    after = {row["package_id"]: row for row in json.loads(pack.index.read_bytes())["entries"]}
    assert after["contentflow"] == rows["contentflow"]
    assert after["ai"]["previous_generation"] == rows["ai"]["active_generation"]
    assert _tree(ai_generation.parent / after["ai"]["active_generation"]) == ai_next_files
    assert _tree(pack.generation.parent / rows["contentflow"]["active_generation"]) == cf_files


def test_crash_before_quarantine_keeps_the_original_program(update_root, installed_pack, monkeypatch, capsys):
    from core import env_ops, pack_apply, pack_installed, pack_update_catalog

    pack = installed_pack
    pack.write_catalog(pack.base | {"releases": [pack.current]})
    (pack.generation / "bin/app.py").write_bytes(b"tampered")
    now = datetime.now(timezone.utc)
    catalog = pack_update_catalog.verify_shipped_catalog(update_root, now=now)
    findings, _, raw = pack_installed.inspect_installed(update_root, catalog)

    def crash(source, target, **kwargs):
        raise env_ops.SimulatedCrash("before the quarantine rename")

    with monkeypatch.context() as scoped:
        scoped.setattr(pack_apply, "_rename", crash)
        with pytest.raises(env_ops.SimulatedCrash):
            pack_apply.apply(update_root, catalog, findings, raw, now=now)
    assert (pack.generation / "bin/app.py").read_bytes() == b"tampered"
    outcome = pack_apply.recover(update_root)
    assert outcome["phase"] == "ROLLED_BACK" and outcome["mode"] == "rollback"
    assert (pack.generation / "bin/app.py").read_bytes() == b"tampered"
    assert not (update_root / "ContentFlow/app/quarantine").exists() or not any(
        (update_root / "ContentFlow/app/quarantine").iterdir())
    assert updater.run({"args": ["--yes"]})["status"] == "success"
    assert _tree(pack.generation) == pack.program
