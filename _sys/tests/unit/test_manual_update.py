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
    state = {"codex": "0.179.0"}
    monkeypatch.setattr(manual, "installed", lambda root, name: state.get(name))
    monkeypatch.setattr(manual.provisioner, "_is_component_in_use", lambda *a: False)
    def ensure(name, **kwargs):
        state[name] = manual.entry(manual.provisioner._load_tool_catalog(root), name)["version"]
        return {"status": "success"}
    monkeypatch.setattr(manual.provisioner, "ensure_peer_cli", ensure)
    return root, state


def run(*args):
    return updater.run({"args": list(args)})["status"]


def test_read_only_and_probe_refusal(sandbox, monkeypatch, capsys):
    root, state = sandbox
    assert run("--manual", "--check") == "success"
    assert "0.180.0" in capsys.readouterr().out
    monkeypatch.setattr("builtins.input", lambda _: "yes")
    assert run("--manual", "--only", "codex", "--yes") == "failed"
    assert not (root / "tool-catalog.v1.json").exists()
    assert state["codex"] == "0.179.0"


@pytest.mark.parametrize("args", [("--manual",), ("--only", "codex", "--manual"),
                                 ("--only", "codex", "--to", "0.180.0")])
def test_select_pin_and_restore(sandbox, monkeypatch, args):
    root, state = sandbox
    replies = iter(["codex", "codex@0.180.0", "y"] if len(args) == 1 else ["codex@0.180.0", "y"])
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
    monkeypatch.setattr(manual.provisioner, "_is_component_in_use", lambda *a: True)
    monkeypatch.setattr("builtins.input", lambda _: "codex@0.180.0")
    assert run("--manual", "--only", "codex") == "failed"
    assert not (root / "tool-catalog.v1.json").exists()
