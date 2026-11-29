"""Managed app update scope at the public update entry point."""
from types import SimpleNamespace

import pytest

from checks import check_tool_updates
from core import layout_migration, updater, version, version_resolver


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
