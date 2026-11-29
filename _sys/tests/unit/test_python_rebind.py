"""T67 app binding transitions and immutable generation recovery."""
import hashlib
import json

import pytest

from core import env_ops, python_cli, python_env_restore, python_registry
from test_python_env_restore import fixture


@pytest.fixture
def app(fixture, monkeypatch):
    from core import python_app_rollback, python_rebind

    windows = type("Platform", (), {"platform": "win32"})
    monkeypatch.setattr(python_rebind, "sys", windows)
    monkeypatch.setattr(python_app_rollback, "sys", windows)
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


def test_rebind_refuses_different_wheel_set_without_changes(app):
    root, _, _, ref = app
    path = python_env_restore._lock_path(root, ref)
    doc = json.loads(path.read_bytes())
    doc["wheels"] = []
    raw = json.dumps(doc).encode()
    bad_ref = "sha256-" + hashlib.sha256(raw).hexdigest()
    python_env_restore._lock_path(root, bad_ref).write_bytes(raw)
    before = python_registry.registry_path(root).read_bytes()
    result = invoke(app, "rebind", "--app", "demo", "--lock", bad_ref, "--probe", "demo", "--apply")
    assert result["exit_code"] and "same approved wheel set" in result["detail"]
    assert python_registry.registry_path(root).read_bytes() == before
    assert env_ops.active_journal(root) is None


@pytest.mark.parametrize("mode", ["resume", "rollback"])
def test_interrupted_registry_publication_preserves_or_completes_app_transition(app, monkeypatch, mode):
    import os

    from core import env_manifest, python_rebind

    root, old, _, _ = app
    before = python_registry.registry_path(root).read_bytes()
    preview = apply(app)
    candidate_path = root / preview["destination"]
    monkeypatch.setattr(python_env_restore, "_rebuild", fake_rebuild)
    monkeypatch.setattr(python_env_restore, "probe_module", lambda *args: None)
    write = env_manifest._atomic_write_text

    def crash(path, content, **kwargs):
        write(path, content, **kwargs)
        if path == python_registry.registry_path(root):
            raise env_ops.SimulatedCrash()

    with monkeypatch.context() as patch:
        patch.setattr(env_manifest, "_atomic_write_text", crash)
        with pytest.raises(env_ops.SimulatedCrash):
            apply(app, "--apply")
    assert (candidate_path / "Scripts/python.exe").is_file()
    assert invoke(app, "where", "--app", "demo")["exit_code"] == 14
    if os.name == "nt":
        from core import repair

        result = repair.repair_main({"sys_dir": root, "base_dir": root.parent, "args": ["--" + mode, "--json"]})
        assert result["exit_code"] == 0, result
    else:
        result = getattr(env_ops, mode)(root, lambda active: python_rebind.recovery_steps(root, active, mode))
        assert result["phase"] == ("COMMITTED" if mode == "resume" else "ROLLED_BACK")
    assert env_ops.active_journal(root) is None
    assert (old / "Scripts/python.exe").read_bytes() == b"old env"
    if mode == "rollback":
        assert python_registry.registry_path(root).read_bytes() == before
        assert not candidate_path.exists()
    else:
        assert invoke(app, "where", "--app", "demo")["executable"] == str(candidate_path / "Scripts/python.exe")


@pytest.fixture
def switched(app, monkeypatch):
    monkeypatch.setattr(python_env_restore, "_rebuild", fake_rebuild)
    monkeypatch.setattr(python_env_restore, "probe_module", lambda *args: None)
    result = apply(app, "--apply")
    assert result["exit_code"] == 0
    return app


def rollback(app, *flags):
    return invoke(app, "rollback-app", "--app", "demo", "--to-env", "env-a",
                  "--probe", "demo.native", *flags)


def test_committed_app_rollback_keeps_both_registered_environments(switched, monkeypatch):
    from core import python_app_rollback

    root, previous, _, _ = switched
    before = python_registry.inventory(root)["registry"]
    active = invoke(switched, "where", "--app", "demo")
    assert active["env_id"] == before["bindings"]["demo"]["env_id"]
    assert active["retained_generations"] == [{"env_id": "env-a", "generation": 1, "build_id": "build-a"}]
    verified = []
    monkeypatch.setattr(python_app_rollback, "_verify_target",
                        lambda root, doc, env, module: verified.append((env["root_rel"], module)))
    result = rollback(switched)
    assert result["preview"] and result["env_id"] == "env-a"
    assert python_registry.inventory(root)["registry"] == before and not verified
    result = rollback(switched, "--apply")
    after = python_registry.inventory(root)["registry"]
    assert result["exit_code"] == 0 and result["changed"]
    assert after["revision"] == before["revision"] + 1
    assert after["series"] == before["series"] and after["environments"] == before["environments"]
    assert invoke(switched, "where", "--app", "demo")["executable"] == str(previous / "Scripts/python.exe")
    assert len(verified) == 1
    assert rollback(switched, "--apply")["changed"] is False
    assert len(verified) == 1


def test_committed_app_rollback_failed_probe_keeps_active_binding(switched, monkeypatch):
    from core import python_app_rollback

    root, previous, _, _ = switched
    before = python_registry.registry_path(root).read_bytes()

    def fail(*args):
        raise ValueError("previous app probe failed")

    monkeypatch.setattr(python_app_rollback, "_verify_target", fail)
    result = rollback(switched, "--apply")
    assert result["exit_code"] and result["phase"] == "ROLLED_BACK"
    assert python_registry.registry_path(root).read_bytes() == before
    assert (previous / "Scripts/python.exe").read_bytes() == b"old env"


def test_committed_app_rollback_disallows_missing_or_relocated_generation(switched):
    root, previous, _, _ = switched
    before = python_registry.registry_path(root).read_bytes()
    (previous / "pyvenv.cfg").write_text("home = unavailable\n", encoding="utf-8")
    result = rollback(switched, "--apply")
    assert result["exit_code"] and "relocate" in result["detail"]
    assert python_registry.registry_path(root).read_bytes() == before


def test_committed_rollback_recovers_when_current_app_executable_is_missing(switched, monkeypatch):
    from pathlib import Path
    from core import python_app_rollback

    active = Path(invoke(switched, "where", "--app", "demo")["executable"])
    active.rename(active.with_suffix(".held"))
    selection = invoke(switched, "where", "--app", "demo")
    assert selection["exit_code"] == 1 and selection["retained_generations"][0]["env_id"] == "env-a"
    monkeypatch.setattr(python_app_rollback, "_verify_target", lambda *args: None)
    assert rollback(switched, "--apply")["changed"]
    rebound = apply(switched, "--apply")
    assert rebound["changed"] and rebound["destination"] != active.parents[1].relative_to(switched[0]).as_posix()
    assert python_registry.inventory(switched[0])["registry"]["environments"]["env-a"]["generation"] == 1


@pytest.mark.parametrize("mode", ["resume", "rollback"])
def test_committed_app_rollback_journal_recovers_after_publication(switched, monkeypatch, mode):
    import os
    from core import env_manifest, python_app_rollback

    root, previous, *_ = switched
    before = python_registry.registry_path(root).read_bytes()
    monkeypatch.setattr(python_app_rollback, "_verify_target", lambda *args: None)
    write = env_manifest._atomic_write_text

    def crash(path, data, **kwargs):
        write(path, data, **kwargs)
        if path == python_registry.registry_path(root):
            raise env_ops.SimulatedCrash()

    with monkeypatch.context() as patch:
        patch.setattr(env_manifest, "_atomic_write_text", crash)
        with pytest.raises(env_ops.SimulatedCrash):
            rollback(switched, "--apply")
    assert invoke(switched, "where", "--app", "demo")["exit_code"] == 14
    if os.name == "nt":
        from core import repair
        result = repair.repair_main({"sys_dir": root, "base_dir": root.parent, "args": ["--" + mode, "--json"]})
        assert result["exit_code"] == 0, result
    else:
        result = getattr(env_ops, mode)(root, lambda active: python_app_rollback.recovery_steps(root, active, mode))
        assert result["phase"] == ("COMMITTED" if mode == "resume" else "ROLLED_BACK")
    assert env_ops.active_journal(root) is None
    if mode == "rollback":
        assert python_registry.registry_path(root).read_bytes() == before
    else:
        assert invoke(switched, "where", "--app", "demo")["executable"] == str(previous / "Scripts/python.exe")
