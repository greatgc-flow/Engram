"""Managed app update scope at the public update entry point."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
import shutil
from types import SimpleNamespace

import pytest

from checks import check_tool_updates
from core import env_manifest, layout_migration, updater, version, version_resolver
from test_pack_signed_release import signing, wire


@pytest.fixture
def update_root(tmp_path, monkeypatch):
    from importlib import import_module

    sys_dir = tmp_path / "_sys"
    monkeypatch.setattr(updater, "_SYS_DIR", sys_dir)
    monkeypatch.setattr(updater, "_PORTABLE_ROOT", tmp_path)
    monkeypatch.setattr(layout_migration, "supported_layout", lambda *args: True)
    monkeypatch.setattr(updater.provisioner, "load_json_with_fallback", lambda path: {})
    monkeypatch.setattr(updater, "check_components", lambda *args: {})
    monkeypatch.setattr(version, "load_version_info", lambda *args: {"version": "3.11.13"})
    monkeypatch.setattr(version_resolver, "resolve_latest", lambda **kwargs: {"status": "ok"})
    monkeypatch.setattr(check_tool_updates, "run", lambda **kwargs: {
        "artifact_dir": "mock", "updates_discovered": [],
        "python_status": {"checked": True, "installed": None, "commands": [], "report_lines": []},
    })
    fake_repair = SimpleNamespace(update_env_main=lambda ctx, components: {"components": components})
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
    if os.name == "nt":
        for dependency in openssl.parent.glob("*.dll"):
            shutil.copy2(dependency, verifier.parent)

    defaults = update_root / "defaults" / "packages"
    defaults.mkdir(parents=True)
    expiry = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    publisher = {"package_id": "contentflow", "profile": "lite", "publisher_key_id": "approved-publisher"}
    catalog = {"fixture_only": False, "schema_version": "1.0", "sequence": 8, "expires_at": expiry,
               "signing_key_id": "core-catalog", "releases": [publisher | {"manifest_sha256": "a" * 64}]}
    trust = {"schema_version": "1.0", "key_id": "core-catalog", "public_key_pem": public_pem.decode("ascii"),
             "valid_until": expiry, "minimum_sequence": 8, "verifier_sha256": sha256(openssl.read_bytes()).hexdigest(),
             "approved_publishers": [publisher]}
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


def test_public_update_reports_installed_pack_release(update_root, catalog_inputs, capsys):
    defaults, base, write_catalog = catalog_inputs
    metadata = defaults / "manifests"
    metadata.mkdir()
    env_manifest.write_manifest(update_root, {"schema_version": 1, "install_id": "update-test",
                                              "root": str(update_root.parent)})
    index = update_root / "data/state/package-registry.json"
    package = base["releases"][0]
    program = b"synthetic program bytes"
    receipt = wire({"installation_id": "update-test", "package_id": "contentflow", "slot_rel": "ContentFlow"})
    owner = update_root / "ContentFlow/state/ownership.json"
    owner.parent.mkdir(parents=True)
    owner.write_bytes(receipt)

    def release(version):
        data = wire({"schema_version": "1.0", "fixture_only": False, "host": "windows-x64",
                     "manager_protocol": "1.0", "package_id": "contentflow", "profile": "lite",
                     "signing_key_id": package["publisher_key_id"], "version": version,
                     "runtime_lock_sha256": "b" * 64, "license_evidence_ref": "approved-license",
                     "members": [{"path_rel": "bin/app.py", "sha256": sha256(program).hexdigest(),
                                  "bytes": len(program), "asset_class": "PROGRAM"}]})
        digest = sha256(data).hexdigest()
        (metadata / f"{digest}.json").write_bytes(data)
        return package | {"manifest_sha256": digest}

    current = release("1.2.3")
    patch = release("1.2.4")
    minor = release("1.3.0")
    digest = current["manifest_sha256"]
    active = "gen-" + digest
    member = update_root / "ContentFlow/app/generations" / active / "bin/app.py"
    member.parent.mkdir(parents=True)
    member.write_bytes(program)
    row = {"package_id": "contentflow", "profile": "lite", "slot_rel": "ContentFlow", "state": "INSTALLED",
           "active_generation": active, "previous_generation": None, "release_manifest_sha256": digest,
           "runtime_binding_ids": [], "ownership_receipt_sha256": sha256(receipt).hexdigest()}
    installed = {"schema_version": "1.0", "fixture_only": False, "installation_id": "update-test",
                 "revision": 1, "entries": [row]}
    index.write_bytes(wire(installed))

    def run_check(code, expected):
        with pytest.raises(SystemExit) as exc:
            updater.run({"args": ["--check"]})
        assert exc.value.code == code
        output = capsys.readouterr().out
        assert expected in output

    write_catalog(base | {"releases": [patch]}, policy={"installed_manifests": [current]})
    run_check(1, "contentflow/lite: PATCH_CANDIDATE (1.2.3 -> 1.2.4)")
    assert updater.run({"args": ["--yes"]})["status"] == "incomplete"
    assert member.read_bytes() == program and index.read_bytes() == wire(installed)
    capsys.readouterr()

    write_catalog(base | {"releases": [minor]}, policy={"installed_manifests": [current]})
    run_check(1, "contentflow/lite: MIGRATION_REQUIRED (1.2.3 -> 1.3.0)")
    write_catalog(base | {"releases": [current]})
    run_check(0, "contentflow/lite: CURRENT (1.2.3)")
    journal = index.parent / "env-op.journal.jsonl"
    journal.write_bytes(b"incomplete test journal")
    run_check(1, "environment journal requires recovery")
    assert journal.read_bytes() == b"incomplete test journal"
    journal.unlink()
    member.write_bytes(b"x" * len(program))
    run_check(1, "contentflow/lite: RECOVERY_REQUIRED")
    member.write_bytes(program)
    index.write_bytes(wire(installed | {"fixture_only": True}))
    run_check(1, "package registry rejected")
    index.write_bytes(wire(installed))
    owner.write_bytes(b"wrong owner")
    run_check(1, "contentflow/lite: RECOVERY_REQUIRED")
    owner.write_bytes(receipt)
    gamma = package | {"package_id": "gamma"}
    write_catalog(base | {"releases": [current, gamma]}, policy={"approved_publishers": [
        {name: current[name] for name in ("package_id", "profile", "publisher_key_id")},
        {name: gamma[name] for name in ("package_id", "profile", "publisher_key_id")},
    ]})
    run_check(0, "gamma/lite: ABSENT")
    assert not (update_root / "packages/gamma").exists()
    retained = row | {"state": "DATA_RETAINED", "active_generation": None, "release_manifest_sha256": None}
    index.write_bytes(wire(installed | {"entries": [retained]}))
    run_check(0, "contentflow/lite: DATA_RETAINED")
    assert member.read_bytes() == program


def test_confirmed_tools_record_unchecked_pack_scope(update_root, monkeypatch):
    registry = update_root / "data" / "state" / "package-registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_bytes(b"protected registry evidence")
    monkeypatch.setattr(check_tool_updates, "run", lambda **kwargs: {
        "artifact_dir": "mock", "updates_discovered": [{"tool": "jq", "section": "tools"}],
        "python_status": {"checked": True, "installed": None, "commands": [], "report_lines": []},
    })
    monkeypatch.setattr(check_tool_updates, "apply_proposal", lambda *a, **k: (0, {"planned_changes": ["jq"]}))
    monkeypatch.setattr(layout_migration, "update_layout", lambda ctx: {"status": "success"})
    monkeypatch.setattr(updater.provisioner, "deploy", lambda ctx: {"installed": ["jq"]})

    result = updater.run({"args": ["--yes"]})
    assert result["status"] == "incomplete" and result["exit_code"] == 1
    receipt = json.loads((registry.parent / "update" / "receipts" / "mock.json").read_bytes())
    assert receipt["applied"] == ["jq"]
    assert receipt["managed_packs_unchecked"] == "trusted application update catalog is unavailable"
    assert registry.read_bytes() == b"protected registry evidence"
