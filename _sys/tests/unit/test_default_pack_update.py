"""Managed app update scope at the public update entry point."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
import shutil
from types import SimpleNamespace

import pytest

from checks import check_tool_updates
from core import layout_migration, updater, version, version_resolver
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


def test_public_pack_preflight_requires_production_signature(update_root, capsys, signing):
    openssl, public_pem, sign = signing
    verifier = update_root / "core" / "pack-verifier" / "openssl.exe"
    verifier.parent.mkdir(parents=True)
    shutil.copy2(openssl, verifier)
    if os.name == "nt":
        for dependency in openssl.parent.glob("*.dll"):
            shutil.copy2(dependency, verifier.parent)

    registry = update_root / "data" / "state" / "package-registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_bytes(b"test inventory that the preflight must not adopt")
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
