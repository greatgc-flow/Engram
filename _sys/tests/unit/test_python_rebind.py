"""T67 app binding transitions and immutable generation recovery."""
import hashlib
import json
import os

import pytest

from core import env_ops, python_cli, python_env_restore, python_registry
from test_python_env_restore import fixture


@pytest.fixture
def app(fixture, monkeypatch):
    root, current, wheel, payload, lock = fixture
    wheel.parent.mkdir(parents=True)
    wheel.write_bytes(payload)
    registry = python_registry.inventory(root)["registry"]
    old = registry["builds"]["build-a"]
    base = root / old["executable_rel"]
    (current / "Scripts").mkdir(parents=True)
    (current / "Scripts/python.exe").write_bytes(b"old env")
    (current / "pyvenv.cfg").write_text(f"home = {base.parent}\n", encoding="utf-8")
    registry["builds"]["build-b"] = {**old, "version": "3.14.11", "sha256": "b" * 64,
                                      "executable_rel": "env/python-versions/3.14/build-b/python.exe"}
    new_exe = root / registry["builds"]["build-b"]["executable_rel"]
    new_exe.parent.mkdir(parents=True)
    new_exe.touch()
    old["state"] = "RETAINED"
    registry["series"]["3.14"]["active_build"] = "build-b"
    registry["bindings"]["demo"]["constraint_ref"] = "compatible-patch-v1"
    registry["revision"] += 1
    assert python_registry.publish(root, 1, registry)["phase"] == "COMMITTED"
    locked = json.loads(lock.read_bytes())
    locked["build_sha256"] = "b" * 64
    raw = json.dumps(locked).encode()
    ref = "sha256-" + hashlib.sha256(raw).hexdigest()
    lock.with_name(ref + ".json").write_bytes(raw)
    monkeypatch.setenv("ENGRAM_CALLER_CWD", str(root.parent))
    return root, current, new_exe, ref


def invoke(app, *args):
    root, *_ = app
    return python_cli.run({"sys_dir": root, "args": [*args, "--json"]})


def apply(app, *flags):
    return invoke(app, "rebind", "--app", "demo", "--lock", app[3],
                  "--probe", "demo.native", *flags)


def fake_rebuild(base, destination, work, lock):
    (destination / "Scripts").mkdir(exist_ok=True)
    (destination / "Scripts/python.exe").write_bytes(b"new env")
    (destination / "pyvenv.cfg").write_text(f"home = {base.parent}\n", encoding="utf-8")


def test_preview_apply_and_retry_rebind_only_selected_app(app, monkeypatch):
    root, old, base, _ = app
    before = python_registry.inventory(root)["registry"]
    preview = apply(app)
    assert preview["exit_code"] == 0 and preview["preview"]
    assert not (root / preview["destination"]).exists()
    assert python_registry.inventory(root)["registry"] == before
    assert invoke(app, "where", "--app", "demo")["executable"] == str(old / "Scripts/python.exe")
    monkeypatch.setattr(python_env_restore, "_rebuild", fake_rebuild)
    probed = []
    monkeypatch.setattr(python_env_restore, "probe_module", lambda exe, path, module: probed.append((exe, module)))
    result = apply(app, "--apply")
    assert result["exit_code"] == 0
    selected = invoke(app, "where", "--app", "demo")["executable"]
    assert selected.endswith("python.exe") and selected != str(old / "Scripts/python.exe")
    assert probed == [(root / result["destination"] / "Scripts/python.exe", "demo.native")]
    after = python_registry.inventory(root)["registry"]
    assert after["revision"] == before["revision"] + 1
    assert after["environments"]["env-a"] == before["environments"]["env-a"]
    assert (old / "Scripts/python.exe").read_bytes() == b"old env"
    assert apply(app, "--apply")["exit_code"] == 0
    assert python_registry.inventory(root)["revision"] == after["revision"] and len(probed) == 1


def test_failed_app_probe_leaves_old_binding_and_discards_only_candidate(app, monkeypatch):
    root, old, _, _ = app
    before = python_registry.registry_path(root).read_bytes()
    preview = apply(app)
    monkeypatch.setattr(python_env_restore, "_rebuild", fake_rebuild)

    def fail(*args):
        raise ValueError("test probe failure")

    monkeypatch.setattr(python_env_restore, "probe_module", fail)
    result = apply(app, "--apply")
    assert result["exit_code"] and result["phase"] == "ROLLED_BACK"
    assert not (root / preview["destination"]).exists()
    assert (old / "Scripts/python.exe").is_file()
    assert python_registry.registry_path(root).read_bytes() == before


def test_existing_app_without_explicit_compatible_patch_policy_is_refused(app):
    root, _, _, _ = app
    doc = python_registry.inventory(root)["registry"]
    doc["bindings"]["demo"]["constraint_ref"] = "opaque-vendor-pin"
    doc["revision"] += 1
    assert python_registry.publish(root, 2, doc)["phase"] == "COMMITTED"
    result = apply(app, "--apply")
    assert result["exit_code"] and "opted in" in result["detail"]
    assert python_registry.inventory(root)["revision"] == 3
