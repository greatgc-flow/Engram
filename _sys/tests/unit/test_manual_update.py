"""Manual updates never use the system npm or automatically qualify a peer."""
import json
import shutil
from pathlib import Path

import pytest

from core import manual_update as manual, updater


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    root = tmp_path / "_sys"
    defaults = root / "defaults"
    defaults.mkdir(parents=True)
    for name in ("tool-catalog.v1.json", "runtimes.json"):
        shutil.copy(Path(__file__).parents[2] / "defaults" / name, defaults)
    monkeypatch.setattr(updater, "_SYS_DIR", root)
    monkeypatch.setattr(manual, "latest", lambda name: "0.180.0")
    monkeypatch.delenv("ENGRAM_PEER_PROBE", raising=False)
    state = {"codex": "0.179.0"}
    monkeypatch.setattr(manual, "installed", lambda root, name: state.get(name))
    monkeypatch.setattr(manual.provisioner, "_is_component_in_use", lambda *a, **kw: False)
    def ensure(name, **kwargs):
        state[name] = manual.entry(manual.provisioner._load_tool_catalog(root), name)["version"]
        return {"status": "success"}
    monkeypatch.setattr(manual.provisioner, "ensure_peer_cli", ensure)
    return root, state


def run(*args):
    return updater.run({"args": list(args)})["status"]


@pytest.mark.parametrize("exists", [False, True])
def test_review_refused_manual_update_restores_catalogue_bytes(sandbox, monkeypatch, exists):
    root, _ = sandbox
    path = root / "tool-catalog.v1.json"
    original = (root / "defaults" / path.name).read_bytes() + b" \r\n"
    if exists:
        path.write_bytes(original)
    monkeypatch.setattr(manual.provisioner, "ensure_peer_cli", lambda *a, **k: {"status": "in_use_deferred"})
    assert run("--only", "codex", "--manual", "-y") == "failed"
    assert (path.read_bytes() if path.exists() else None) == (original if exists else None)


def test_read_only_and_decline(sandbox, monkeypatch, capsys):
    root, state = sandbox
    assert run("--manual", "--check") == "success"
    assert "0.180.0" in capsys.readouterr().out
    monkeypatch.setattr("builtins.input", lambda _: "n")
    assert run("--manual", "--only", "codex") == "success"
    assert not (root / "tool-catalog.v1.json").exists()
    assert state["codex"] == "0.179.0"


def test_legacy_manual_confirmation_shows_and_rechecks_consumer(sandbox, monkeypatch, capsys):
    root, state = sandbox
    path = root / "data/state/tool-consumers.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"Original":{"codex@npm":{"tell_first":true}}}')
    preview = []

    def confirm(prompt):
        preview.append(capsys.readouterr().out)
        path.write_text('{"Later":{"codex@npm":{"tell_first":true}}}')
        return "y"

    monkeypatch.setattr("builtins.input", confirm)
    result = updater.run({"args": ["--manual", "--only", "codex"]})
    assert result["status"] == "failed"
    assert "Original" in preview[0] and "tell_first" in preview[0]
    assert state["codex"] == "0.179.0"
    assert not (root / "tool-catalog.v1.json").exists()


@pytest.mark.parametrize("args", [("--manual",), ("--only", "codex", "--manual"),
                                 ("--only", "codex", "--to", "0.180.0")])
def test_select_pin_and_restore(sandbox, monkeypatch, args):
    root, state = sandbox
    replies = iter(["codex", "y", "y"] if len(args) == 1 else ["y", "y"])
    monkeypatch.setattr("builtins.input", lambda _: next(replies))
    assert run(*args) == "success"
    assert state == {"codex": "0.180.0"}
    assert run("--rollback", "--only", "codex") == "success"
    assert state == {"codex": "0.179.0"}
    data = json.loads((root / "tool-catalog.v1.json").read_text())
    assert manual.entry(data, "codex")["source"]["discovery_provider"] == "manual"


def test_bad_scope_version_and_busy_peer(sandbox, monkeypatch):
    root, state = sandbox
    assert run("--manual", "--only", "python") == "failed"
    assert run("--only", "codex", "--to", "latest") == "failed"
    assert run("--rollback") == "failed"
    monkeypatch.setattr(manual.provisioner, "_is_component_in_use", lambda *a, **kw: True)
    monkeypatch.setattr("builtins.input", lambda _: "y")
    assert run("--manual", "--only", "codex") == "failed"
    assert not (root / "tool-catalog.v1.json").exists()


def test_scoped_npm_plan_updates_the_same_copy_when_approved(sandbox, capsys):
    from core import apps_cli, apps_store, provisioner

    root, state = sandbox
    package = provisioner.npm_global_dir(root) / "node_modules/@openai/codex/package.json"
    package.parent.mkdir(parents=True)
    package.write_text('{"name":"@openai/codex","version":"0.179.0"}', encoding="utf-8")
    consumers = root / "data/state/tool-consumers.json"
    consumers.parent.mkdir(parents=True)
    consumers.write_text('{"Example":{"codex@npm":{"pin":"0.179.0"}}}', encoding="utf-8")
    assert apps_cli._main(root, ["plan", "--update", "--add", "codex@npm=0.180.0", "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["body"]["key"] == "npm:@openai/codex@npm"
    assert apps_store.apply(root, plan, plan["digest"])["status"] == "success"
    assert state["codex"] == "0.180.0"


@pytest.mark.parametrize("name,previous,target", [
    ("codex", "0.179.0", "0.180.0"),
    ("claude", "2.1.354", "2.1.355"),
    ("agy", "1.6.2", None),
])
def test_independent_of_peerhub_even_with_stale_report(sandbox, monkeypatch, name, previous, target):
    root, state = sandbox
    report = root.parent / "stale.json"
    report.write_text('{"result":"FAIL"}', encoding="utf-8")
    monkeypatch.setenv("ENGRAM_PEER_PROBE", str(report))
    state[name] = previous
    if name == "agy":
        catalog = manual.provisioner._load_tool_catalog(root)
        target = manual.entry(catalog, name)["version"]
        assert target != previous
        manual.entry(catalog, name)["version"] = previous
        (root / "tool-catalog.v1.json").write_text(json.dumps(catalog), encoding="utf-8")
    monkeypatch.setattr(manual, "latest", lambda _: target)
    assert run("--only", name, "--manual", "-y") == "success"
    assert state[name] == target
    assert run("--rollback", "--only", name, "-y") == "success"
    assert state[name] == previous


def test_failed_install_restores_previous_pin(sandbox, monkeypatch):
    root, state = sandbox
    monkeypatch.setattr(manual.provisioner, "ensure_peer_cli", lambda *a, **k: {"status": "error"})
    monkeypatch.setattr("builtins.input", lambda _: "y")
    assert run("--only", "codex", "--manual") == "failed"
    assert not (root / "tool-catalog.v1.json").exists()
    assert state["codex"] == "0.179.0"


@pytest.mark.parametrize("verb,args", [
    ("update", ["--manual", "--check"]),
    ("update", ["--only", "codex", "--to", "0.179.0", "-y"]),
    ("rollback", ["--only", "codex"]),
])
def test_manual_dispatch_does_not_migrate_or_snapshot(monkeypatch, verb, args):
    from core import dispatcher
    calls = []
    monkeypatch.setattr(dispatcher, "_build_ctx", lambda cmd, argv: {"args": argv})
    monkeypatch.setattr(dispatcher, "_run_operation", lambda op, cfg, ctx: calls.append(op))
    dispatcher.run_pipeline(verb, args)
    assert calls == ["update.run"]


@pytest.mark.parametrize("name,metadata,expected", [
    ("exiftool", "exiftool-13.9_64.zip exiftool-13.69_64.zip", "13.69"),
    ("agy", '{"version":"1.6.1"}', "1.6.1"),
    ("codex", '{"version":"0.179.0"}', "0.179.0"),
    ("claude", '{"version":"2.1.354"}', "2.1.354"),
])
def test_vendor_metadata(monkeypatch, name, metadata, expected):
    monkeypatch.setattr(manual, "fetch", lambda url: metadata)
    assert manual.latest(name) == expected


def test_unreviewed_archive_refused(sandbox, monkeypatch):
    root, state = sandbox
    state["exiftool"] = "13.70"
    monkeypatch.setattr(manual, "latest", lambda name: "13.71")
    assert run("--manual", "--only", "exiftool", "--yes") == "failed"
    assert not (root / "runtimes.json").exists()


def test_portable_npm_manifest_follows_update_and_rollback(tmp_path, monkeypatch):
    """Use the real provisioner and receipts, replacing only external processes."""
    from types import SimpleNamespace
    from core import provisioner

    root = tmp_path / "_sys"
    defaults = root / "defaults"
    defaults.mkdir(parents=True)
    filename = provisioner.TOOL_CATALOG_FILENAME
    shutil.copy(Path(__file__).parents[2] / "defaults" / filename, defaults)
    prefix = provisioner.npm_global_dir(root)
    prefix.mkdir(parents=True)
    node = prefix.parent / "node.exe"
    node.touch()
    shim = prefix / "codex.cmd"
    shim.write_text("0.179.0")
    monkeypatch.setattr(updater, "_SYS_DIR", root)
    monkeypatch.setattr(provisioner, "_is_component_in_use", lambda *a, **kw: False)
    monkeypatch.setattr(provisioner, "_is_peer_leased", lambda *a: False)
    monkeypatch.delenv("ENGRAM_PEER_PROBE", raising=False)

    def npm(argv, **kwargs):
        assert argv[0] == str(node)
        if argv[2] == "view":
            return SimpleNamespace(stdout='"sha512-fixture"')
        assert argv[2:4] == ["install", "-g"]
        assert kwargs["env"]["NPM_CONFIG_PREFIX"] == str(prefix)
        assert argv[4].startswith("@openai/codex@")
        package, version = argv[4].rsplit("@", 1)
        shim.write_text(version)
        manifest = prefix / "node_modules" / package / "package.json"
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(json.dumps({"name": package, "version": version}))

    def canary(folder, config, **kwargs):
        assert folder == prefix
        assert config["argv"] == ["codex.cmd", "--version"]
        return True, "codex-cli " + shim.read_text()

    monkeypatch.setattr(provisioner.subprocess, "run", npm)
    monkeypatch.setattr(provisioner, "_run_canary", canary)
    for args, expected in [
        (("--only", "codex", "--to", "0.180.0", "-y"), "0.180.0"),
        (("--rollback", "--only", "codex", "-y"), "0.179.0"),
    ]:
        assert run(*args) == "success"
        receipt = json.loads((root / "tools/codex/.install_manifest.json").read_text())
        row = manual.entry(provisioner._load_tool_catalog(root), "codex")
        assert receipt["declared_version"] == row["version"] == shim.read_text() == expected
        assert receipt["source_config_hash"] == provisioner._canon_hash(row)


def test_sync_external_version_is_local_and_preserves_pin(sandbox, monkeypatch, capsys):
    root, state = sandbox
    state["agy"] = "1.6.1"
    receipt = root / "tools/agy/.install_manifest.json"
    receipt.parent.mkdir(parents=True)
    record = {"tool": "agy", "declared_version": "1.1.5", "observed_version": "1.5.30",
              "checksum_value": "original", "source_config_hash": "original"}
    receipt.write_text(json.dumps(record))
    monkeypatch.setattr(manual, "latest", lambda _: pytest.fail("unexpected network"))
    args = ("--manual", "--sync", "--only", "agy")
    assert run(*args, "--check") == "success"
    assert json.loads(receipt.read_text()) == record
    out = capsys.readouterr().out
    assert "installed 1.6.1" in out and "recorded 1.5.30" in out
    assert run(*args, "--yes") == "success"
    assert json.loads(receipt.read_text()) == {**record, "observed_version": "1.6.1"}
    assert not (root / "tool-catalog.v1.json").exists()
    assert not (root / "data/state/manual-agy.json").exists()


def test_sync_requires_one_explicit_manual_tool(sandbox):
    for args in [("--sync",), ("--manual", "--sync"), ("--manual", "--sync", "-o", "codex", "--to", "0.180.0"),
                 ("--manual", "--sync", "-o", "codex")]:
        assert run(*args, "-y") == "failed"
