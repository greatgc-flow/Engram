"""Contract tests for durable environment settings and the external import."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
from contextlib import nullcontext
from pathlib import Path
from zipfile import ZipFile

import pytest

from core import dispatcher, launcher, layout, layout_migration, updater, version_resolver
from tools.winget import build_package

FIXTURES = Path(__file__).with_name("fixtures") / "env_overrides"


def _json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def _read(path):
    return json.loads(path.read_bytes())


def _spec(base, sub):
    return {"base": base, "sub": sub}


def _tree(root, alias="_sys"):
    sys_dir = root / alias
    (sys_dir / "core").mkdir(parents=True)
    (sys_dir / "core/dispatch.bat").touch()
    _json(sys_dir / "config/environment.json", {"env_vars": {"DEMO_DISPATCH": "loaded"}})
    _json(sys_dir / "env.json", {})
    return sys_dir, sys_dir / "data/state/env-overrides.json"


@pytest.mark.parametrize("alias", ["_sys", "mapped-system"])
def test_both_consumers_keep_local_path(tmp_path, monkeypatch, alias):
    sys_dir, override = _tree(tmp_path, alias)
    cli = sys_dir / "cli"
    tools = sys_dir / "tools/first"
    cli.mkdir()
    tools.mkdir(parents=True)
    _json(sys_dir / "env.json", {"path_entries": [_spec("sys", "cli")]})
    _json(override, {"schema": 1, "path_entries": [
        _spec("tools", "first"), _spec("root", "bin"),
        _spec("sys", "cli"), _spec("tools", "missing"),
    ]})
    inherited = [str(cli).upper().replace("\\", "/") + "/", "custom-tail", "CUSTOM-TAIL"]
    expected = [str(tools), str(tmp_path / "bin"), str(cli), "custom-tail"]
    monkeypatch.setenv("PATH", ";".join(inherited))
    monkeypatch.setenv("DEMO_DISPATCH", "parent")
    assert launcher.build_env(tmp_path, sys_dir)["PATH"].split(";") == expected
    monkeypatch.setenv("PATH", os.pathsep.join(inherited))
    dispatcher._resolve_paths(tmp_path, sys_dir)
    assert os.environ["PATH"].split(os.pathsep) == expected
    from core.env_overrides import load_effective

    assert len(load_effective(tmp_path).path_entries) == 4
    assert not (tmp_path / "bin").exists()
    _json(override, {"schema": 1, "path_entries": []})
    monkeypatch.setenv("PATH", "custom-tail")
    assert launcher.build_env(tmp_path, sys_dir)["PATH"] == "custom-tail"
    dispatcher._resolve_paths(tmp_path, sys_dir)
    assert os.environ["PATH"] == "custom-tail"


def test_launcher_override_precedence(tmp_path, monkeypatch):
    sys_dir, override = _tree(tmp_path)
    _json(sys_dir / "env.json", {
        "env_vars": {"DEMO_REPLACE": "shipped", "DEMO_DELETE": "shipped",
                     "ENGRAM_STARTUP": "shipped", "BASE_DIR_WORKSPACE": "shipped"},
        "tool_env_vars": {"NPM_CONFIG_PREFIX": _spec("tools", "shipped")},
    })
    _json(override, {"schema": 1, "env_vars": {
        "demo_replace": {"op": "replace", "value": "saved"},
        "DEMO_ADD": {"op": "add", "value": "saved"},
        "DEMO_DELETE": {"op": "delete"},
        "ENGRAM_STARTUP": {"op": "replace", "value": "saved"},
    }, "tool_env_vars": {
        "NPM_CONFIG_PREFIX": {"op": "replace", "value": _spec("tools", "saved")},
    }})
    (sys_dir / "local.config.bat").write_text(
        'set "NPM_CONFIG_PREFIX=local-npm"\nset "BASE_DIR_WORKSPACE=local-work"\n'
        'set "DEMO_REPLACE=ignored"\n', encoding="utf-8",
    )
    for key in ("DEMO_REPLACE", "DEMO_DELETE", "DEMO_ADD", "NPM_CONFIG_PREFIX", "ENGRAM_STARTUP"):
        monkeypatch.setenv(key, "parent")
    env = launcher.build_env(tmp_path, sys_dir)
    assert {key: env[key] for key in (
        "DEMO_REPLACE", "DEMO_DELETE", "DEMO_ADD", "ENGRAM_STARTUP",
        "NPM_CONFIG_PREFIX", "BASE_DIR_WORKSPACE",
    )} == {
        "DEMO_REPLACE": "saved", "DEMO_DELETE": "parent", "DEMO_ADD": "saved",
        "ENGRAM_STARTUP": "parent", "NPM_CONFIG_PREFIX": "local-npm",
        "BASE_DIR_WORKSPACE": "local-work",
    }
    assert launcher._resolve_default_target(tmp_path, sys_dir) == Path("local-work")


def test_without_override_preserves_legacy_settings(tmp_path, monkeypatch):
    sys_dir, _ = _tree(tmp_path)
    _json(sys_dir / "env.json", {
        "env_vars": {"DEMO_NUMBER": 7},
        "path_entries": [_spec("root", "bin")],
    })
    (sys_dir / "local.config.bat").write_text('set "NPM_CONFIG_PREFIX=local-npm"\n', encoding="utf-8")
    bin_dir = str(tmp_path / "bin")
    inherited = [bin_dir, "custom-tail", "custom-tail"]
    monkeypatch.setenv("PATH", ";".join(inherited))
    monkeypatch.setenv("NPM_CONFIG_PREFIX", "parent")
    env = launcher.build_env(tmp_path, sys_dir)
    assert env["DEMO_NUMBER"] == "7"
    assert env["NPM_CONFIG_PREFIX"] == "parent"
    assert env["PATH"].split(";") == [bin_dir, *inherited]
    monkeypatch.setenv("PATH", os.pathsep.join(inherited))
    monkeypatch.setenv("DEMO_DISPATCH", "parent")
    dispatcher._resolve_paths(tmp_path, sys_dir)
    assert os.environ["PATH"].split(os.pathsep) == inherited


@pytest.mark.parametrize("with_override", [False, True], ids=["legacy", "strict"])
def test_malformed_shipped_settings(tmp_path, monkeypatch, with_override):
    from core.env_overrides import load_effective

    sys_dir, override = _tree(tmp_path)
    (sys_dir / "env.json").write_text("{", encoding="utf-8")
    monkeypatch.setenv("PATH", "custom-tail")
    monkeypatch.setenv("DEMO_DISPATCH", "parent")
    if with_override:
        _json(override, {"schema": 1})
        with pytest.raises(ValueError, match="^INVALID_SCHEMA$"):
            dispatcher._resolve_paths(tmp_path, sys_dir)
        assert os.environ["DEMO_DISPATCH"] == "parent"
        with pytest.raises(ValueError, match="^INVALID_SCHEMA$"):
            load_effective(tmp_path)
        with pytest.raises(ValueError, match="^INVALID_SCHEMA$"):
            launcher.build_env(tmp_path, sys_dir)
        assert not (sys_dir / "data/temp").exists()
    else:
        dispatcher._resolve_paths(tmp_path, sys_dir)
        assert os.environ["DEMO_DISPATCH"] == "loaded"
        assert os.environ["PATH"] == "custom-tail"
        assert launcher.build_env(tmp_path, sys_dir)["PATH"] == ";custom-tail"
        assert load_effective(tmp_path).path_entries == ()


def test_load_effective_refuses_competing_sys_directories(tmp_path):
    from core.env_overrides import load_effective

    _tree(tmp_path)
    _tree(tmp_path, "mapped-system")
    with pytest.raises(ValueError, match="^UNSAFE_SETTING$"):
        load_effective(tmp_path)


@pytest.mark.parametrize("tombstone_map", ["env_vars", "tool_env_vars"])
def test_delete_tombstone_does_not_cross_maps(tmp_path, tombstone_map):
    from core.env_overrides import PathSpec, load_effective

    sys_dir, override = _tree(tmp_path)
    if tombstone_map == "env_vars":
        shipped_map, value, expected = "tool_env_vars", _spec("tools", "demo"), PathSpec("tools", "demo")
    else:
        shipped_map, value, expected = "env_vars", "shipped", "shipped"
    _json(sys_dir / "env.json", {shipped_map: {"DEMO_MOVED": value}})
    _json(override, {"schema": 1, tombstone_map: {"demo_moved": {"op": "delete"}}})
    effective = load_effective(tmp_path)
    assert getattr(effective, shipped_map) == {"DEMO_MOVED": expected}
    assert getattr(effective, tombstone_map) == {}


@pytest.mark.parametrize(("document", "code"), [
    ('{"schema":1,"schema":1}', "INVALID_SCHEMA"),
    ('{"schema":true}', "INVALID_SCHEMA"),
    ('{"schema":1,"ignored":{}}', "INVALID_SCHEMA"),
    ('{"schema":1,"env_vars":{"DEMO":{"op":"delete","value":"synthetic"}}}', "INVALID_SCHEMA"),
    ('{"schema":1,"env_vars":{"DEMO":{"op":"add","value":2}}}', "INVALID_SCHEMA"),
    ('{"schema":1,"env_vars":{"demo":{"op":"delete"},"DEMO":{"op":"delete"}}}', "UNSAFE_SETTING"),
    ('{"schema":1,"env_vars":{"demo":{"op":"delete"}},"tool_env_vars":{"DEMO":{"op":"delete"}}}', "UNSAFE_SETTING"),
    ('{"schema":1,"env_vars":{"PATH":{"op":"delete"}}}', "UNSAFE_SETTING"),
    ('{"schema":1,"env_vars":{"DEMO":{"op":"add","value":"a\\u000ab"}}}', "UNSAFE_SETTING"),
    ('{"schema":1,"path_entries":[{"base":"sys","sub":"../escape"}]}', "UNSAFE_SETTING"),
    ('{"schema":1,"path_entries":[{"base":"sys","sub":"one;two"}]}', "UNSAFE_SETTING"),
    ('{"schema":1,"path_entries":[{"base":"sys","sub":"aUX.txt"}]}', "UNSAFE_SETTING"),
    ('{"schema":1,"path_entries":[{"base":"sys","sub":"alias"},{"base":"sys","sub":"ALIAS"}]}', "UNSAFE_SETTING"),
    ('{"schema":1,"path_entries":[{"base":"sys","sub":"env/demo"},{"base":"env","sub":"demo"}]}', "UNSAFE_SETTING"),
], ids=[
    "duplicate-field", "noninteger-schema", "unknown-field", "delete-with-value",
    "untyped-scalar", "case-collision", "cross-map-collision", "reserved-key",
    "control-character", "traversal", "path-separator", "device-name",
    "case-path-alias", "base-path-alias",
])
def test_schema_and_removed_key(tmp_path, monkeypatch, document, code):
    sys_dir, override = _tree(tmp_path)
    override.parent.mkdir(parents=True)
    override.write_text(document, encoding="utf-8")
    def unexpected_side_effect(*args, **kwargs):
        pytest.fail("Invalid settings reached a launch side effect")

    monkeypatch.setattr(launcher, "_note_root_drift", unexpected_side_effect)
    monkeypatch.setattr(launcher.os, "chdir", unexpected_side_effect)
    monkeypatch.setattr(launcher.subprocess, "Popen", unexpected_side_effect)
    monkeypatch.setenv("ENGRAM_HIDDEN_LAUNCH", "0")
    before = dict(os.environ)
    with pytest.raises(ValueError, match=f"^{code}$"):
        launcher.main({"base_dir": tmp_path, "sys_dir": sys_dir, "args": []})
    monkeypatch.setenv("DEMO_DISPATCH", "parent")
    before_dispatch = dict(os.environ)
    with pytest.raises(ValueError, match=f"^{code}$"):
        dispatcher._resolve_paths(tmp_path, sys_dir)
    assert dict(os.environ) == before_dispatch
    assert before.get("ENGRAM_HIDDEN_LAUNCH") == os.environ.get("ENGRAM_HIDDEN_LAUNCH")
    assert not (sys_dir / "data/temp").exists()
    assert not (sys_dir / "data/logs").exists()


def test_dormant_replace_key(tmp_path):
    from core.env_overrides import load_effective

    _, override = _tree(tmp_path)
    _json(override, {"schema": 1, "env_vars": {"DEMO_DORMANT": {"op": "replace", "value": "saved"}}})
    assert "DEMO_DORMANT" not in load_effective(tmp_path).env_vars


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_import_three_way_and_repeat(tmp_path):
    from tools.in_place_update.settings_import import review_import

    baseline, live, candidate, saved = (FIXTURES / f"{name}.json" for name in (
        "baseline", "live", "candidate", "saved",
    ))
    review = tmp_path / "settings-review.json"
    result = review_import(baseline, live, candidate, saved, review)
    assert result.status == "review_required"
    assert result.actions is None
    assert result.unresolved_codes == ("REVIEW_REQUIRED",)
    assert result.review_digest == _digest(review)
    approved = _read(FIXTURES / "review.json")
    approved["inputs"] = {key: _digest(path) for key, path in zip(
        approved["inputs"], (baseline, live, candidate, saved), strict=True,
    )}
    proposal = _read(review)
    assert proposal["inputs"] == approved["inputs"]
    assert [{**row, "decision": None} for row in approved["rows"]] == proposal["rows"]
    _json(review, approved)
    ready = review_import(baseline, live, candidate, saved, review)
    assert ready.status == "ready"
    assert ready.unresolved_codes == ()
    assert ready.actions == {
        "schema": 1, "env_vars": {
            **_read(saved)["env_vars"],
            "DEMO_DELETE": {"op": "delete"},
            "DEMO_EDIT": {"op": "replace", "value": "local"},
            "DEMO_NEW": {"op": "add", "value": "new"},
            "DEMO_RETAIN": {"op": "add", "value": "local"},
        }, "path_entries": approved["rows"][-1]["decision"]["value"],
    }
    assert ready.counts == {"add": 2, "replace": 3, "delete": 1, "path_replacement": 1, "dormant": 1}
    assert ready.review_digest == _digest(review)
    assert ready == review_import(baseline, live, candidate, saved, review)
    assert review_import(baseline, baseline, candidate, saved, review).unresolved_codes == ("STALE_REVIEW",)
    assert review_import(tmp_path / "absent", live, candidate, saved, review).unresolved_codes == (
        "UNTRUSTED_BASELINE",
    )

    result_path = tmp_path / "saved.json"
    _json(result_path, ready.actions)
    no_review = tmp_path / "no-review.json"
    repeat = review_import(candidate, candidate, candidate, result_path, no_review)
    assert repeat.status == "ready"
    assert repeat.actions is None
    assert not no_review.exists()

    following_defaults = _read(candidate)
    following_defaults["path_entries"].append(_spec("tools", "following"))
    following = tmp_path / "following.json"
    _json(following, following_defaults)
    future = review_import(candidate, candidate, following, result_path, no_review)
    assert future.unresolved_codes == ("REVIEW_REQUIRED",)
    assert [row["map"] for row in _read(no_review)["rows"]] == ["path_entries"]


@pytest.mark.parametrize("scenario", ["dormant-match", "redundant-path", "explicit-candidate-path"])
def test_review_reuses_only_effective_actions(tmp_path, scenario):
    from tools.in_place_update.settings_import import review_import

    baseline, candidate, review = (tmp_path / f"{name}.json" for name in ("baseline", "candidate", "review"))
    sys_dir, saved = _tree(tmp_path / "install")
    live = sys_dir / "env.json"
    decision = {"take": "live"}
    if scenario == "dormant-match":
        _json(baseline, {})
        _json(live, {"env_vars": {"DEMO": "local"}})
        _json(candidate, {})
        _json(saved, {"schema": 1, "env_vars": {"DEMO": {"op": "replace", "value": "local"}}})
        expected = {"schema": 1, "env_vars": {"DEMO": {"op": "add", "value": "local"}}}
    else:
        old_path = [_spec("sys", "cli")]
        new_path = [_spec("root", "bin")]
        _json(baseline, {"path_entries": old_path})
        _json(live, {"path_entries": new_path})
        _json(candidate, {"path_entries": new_path})
        _json(saved, {"schema": 1, "path_entries": old_path})
        expected = {"schema": 1}
        if scenario == "explicit-candidate-path":
            decision = {"take": "value", "value": new_path}
    assert review_import(baseline, live, candidate, saved, review).status == "review_required"
    document = _read(review)
    document["rows"][0]["decision"] = decision
    _json(review, document)
    result = review_import(baseline, live, candidate, saved, review)
    assert result.status == "ready"
    assert result.actions == expected


def test_review_refuses_target_write(tmp_path):
    from tools.in_place_update.settings_import import review_import

    root = tmp_path / "install"
    sys_dir, saved = _tree(root, "mapped-system")
    baseline, candidate = (tmp_path / f"{name}.json" for name in ("baseline", "candidate"))
    _json(baseline, {})
    _json(candidate, {})
    live = sys_dir / "env.json"
    _json(live, {"env_vars": {"DEMO": "local"}})
    review = root / "settings-review.json"

    result = review_import(baseline, live, candidate, saved, review)

    assert result.unresolved_codes == ("REVIEW_WRITE_FAILED",)
    assert result.status == "refused"
    assert result.actions is None
    assert not review.exists()


@pytest.mark.parametrize("matches_candidate", [False, True], ids=["conflict", "same-value"])
def test_import_reviews_dormant_replace_reactivation(tmp_path, matches_candidate):
    from tools.in_place_update.settings_import import review_import

    sys_dir, saved = _tree(tmp_path / "install")
    live = sys_dir / "env.json"
    baseline, candidate, review = (tmp_path / f"{name}.json" for name in ("baseline", "candidate", "review"))
    _json(baseline, {})
    _json(candidate, {"env_vars": {"DEMO_DORMANT": "saved" if matches_candidate else "shipped"}})
    _json(saved, {"schema": 1, "env_vars": {"DEMO_DORMANT": {"op": "replace", "value": "saved"}}})

    result = review_import(baseline, live, candidate, saved, review)
    assert result.status == "review_required"
    assert result.actions is None
    assert result.unresolved_codes == ("REVIEW_REQUIRED",)
    assert result.review_digest == _digest(review)
    proposal = _read(review)
    assert [row["key"] for row in proposal["rows"]] == ["DEMO_DORMANT"]
    assert proposal["rows"][0]["decision"] is None
    proposal["rows"][0]["decision"] = {"take": "candidate"}
    _json(review, proposal)
    approved = review_import(baseline, live, candidate, saved, review)
    assert approved.status == "ready"
    assert approved.actions == {"schema": 1}


@pytest.mark.parametrize("operation", ["add", "replace", "delete"])
def test_import_reviews_any_dormant_override_reactivation(tmp_path, operation):
    from tools.in_place_update.settings_import import _Comparison, _Saved, _Setting

    saved_action = {"op": operation}
    if operation != "delete":
        saved_action["value"] = "saved"
    comparison = _Comparison(
        identity="DEMO_DORMANT",
        baseline=None,
        live=None,
        candidate=_Setting("env_vars", "DEMO_DORMANT", "candidate"),
        saved=_Saved("env_vars", "DEMO_DORMANT", saved_action),
    )

    assert comparison.needs_review()


@pytest.mark.parametrize("contents", ["[]", "null", '"text"'])
def test_read_legacy_defaults_rejects_non_object_json(tmp_path, contents):
    from _sys.core.env_overrides import read_legacy_defaults

    (tmp_path / "env.json").write_text(contents, encoding="utf-8")

    assert read_legacy_defaults(tmp_path) == {}


def _stage_core_update(monkeypatch, staged_dir, physical_sys, artifacts, handoffs):
    _json(physical_sys / "core/version.json", {"version": "1.0.0"})
    (physical_sys / "core/core_update_helper.ps1").touch()
    _json(staged_dir / "_sys/core/version.json", {"version": "2.0.0"})
    (staged_dir / "Engram.exe").touch()
    with monkeypatch.context() as patch:
        patch.setattr(updater, "_PORTABLE_ROOT", physical_sys.parent)
        patch.setattr(updater, "_SYS_DIR", physical_sys)
        # Let both names reach the state-path guard, past the root entry check.
        patch.setattr(layout, "INSTALL_ROOT_ENTRIES", set(layout.INSTALL_ROOT_ENTRIES) | {"_sys", physical_sys.name})
        patch.setattr(layout_migration, "supported_layout", lambda *_: True)
        patch.setattr(layout_migration, "update_layout", lambda *_: {"status": "success"})
        patch.setattr(updater.env_lock, "guard", lambda *_: nullcontext())
        patch.setattr(updater.env_ops, "active_journal", lambda *_: None)
        patch.setattr(updater.check_tool_updates, "run", lambda **_: {"artifact_dir": str(artifacts)})
        patch.setattr(updater.check_tool_updates, "apply_proposal", lambda *_, **__: (0, {}))
        patch.setattr(updater.provisioner, "deploy", lambda *_: {"status": "success"})
        patch.setattr(version_resolver, "resolve_latest", lambda **_: {
            "status": "ok", "latest_version": "2.0.0", "url": "synthetic-release", "checksum_value": "synthetic",
        })
        patch.setattr(updater, "_download_and_stage_core_update",
                      lambda _url, _hash, _zip, target: shutil.copytree(staged_dir, target, dirs_exist_ok=True))
        patch.setattr(updater.provisioner, "_launch_detached_powershell_helper",
                      lambda _helper, plan, _work: handoffs.append(_read(plan)))
        return updater.run({"args": ["--only", "core", "--yes"]})


def _retirement_manifests(sys_dir, protected_rel, override):
    _json(sys_dir / "core/release-manifest.json", {"files": {}})
    _json(sys_dir / "core/release-manifests/1.0.0.json", {
        "files": {protected_rel: _digest(override).upper()},
    })


@pytest.mark.parametrize("alias", ["_sys", "mapped-system"])
def test_existing_state_path_protection(tmp_path, monkeypatch, capsys, alias):
    physical, override = _tree(tmp_path / "install", alias)
    _json(override, {"schema": 1})
    archive_root = tmp_path / "build"
    _, archive_override = _tree(archive_root)
    _json(archive_override, {"schema": 1})
    canonical = "_sys/data/state/env-overrides.json"
    names = {name for _, name in build_package.collect_package_files(archive_root)}
    assert "_sys/env.json" in names
    assert canonical not in names
    for prefix in sorted({"_sys", alias}):
        staged = tmp_path / ("staged-" + prefix)
        staging_sys, _ = _tree(tmp_path / ("install-for-" + prefix), alias)
        _json(staged / prefix / "data/state/env-overrides.json", {"schema": 1})
        handoffs = []
        with pytest.raises(SystemExit) as stopped:
            _stage_core_update(monkeypatch, staged, staging_sys, tmp_path, handoffs)
        assert stopped.value.code == 1
        assert f"falls under protected area '{prefix}/data/state'" in capsys.readouterr().out
        assert handoffs == []
    _retirement_manifests(physical, canonical, override)
    before = override.read_bytes()
    canonical_path = physical.parent / canonical
    if canonical_path != override:
        _json(canonical_path, {"schema": 1})
        assert canonical_path.read_bytes() == before
    ok, report = layout_migration.m1_retire_shipped_files(physical.parent, physical)
    assert canonical_path.read_bytes() == before
    assert ok and report["retired"] == []
    assert override.read_bytes() == before


@pytest.mark.parametrize("alias", ["_sys", "mapped-system"])
def test_override_survives_overlay_retirement(tmp_path, monkeypatch, alias):
    root = tmp_path / "install"
    physical, override = _tree(root, alias)
    source = tmp_path / "build"
    build_sys, build_override = _tree(source)
    _json(build_sys / "env.json", {
        "env_vars": {"DEMO_NEW": "shipped"}, "path_entries": [_spec("sys", "cli")],
    })
    delta = {"schema": 1, "env_vars": {"DEMO_LOCAL": {"op": "add", "value": "saved"}},
             "path_entries": [_spec("root", "bin")]}
    _json(override, delta)
    _json(build_override, delta)
    before = override.read_bytes()
    archive = tmp_path / "candidate.zip"
    with ZipFile(archive, "w") as zipped:
        for file_path, name in build_package.collect_package_files(source):
            zipped.write(file_path, name)
    staged = tmp_path / "staged"
    with ZipFile(archive) as zipped:
        zipped.extractall(staged)
    handoffs = []
    assert _stage_core_update(monkeypatch, staged, physical, tmp_path, handoffs)["status"] == "success"
    assert [plan["sys_dir_name"] for plan in handoffs] == [alias]
    # Model the helper's canonical-to-physical mapping with ordinary file copies.
    for entry in (staged / "_sys").rglob("*"):
        if entry.is_file():
            destination = physical / entry.relative_to(staged / "_sys")
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(entry, destination)
    _retirement_manifests(physical, "_sys/data/state/env-overrides.json", override)
    assert layout_migration.m1_retire_shipped_files(root, physical)[0]
    assert override.read_bytes() == before

    monkeypatch.setenv("PATH", "custom-tail")
    monkeypatch.setenv("DEMO_DISPATCH", "parent")
    env = launcher.build_env(root, physical)
    assert env.get("DEMO_LOCAL") == "saved"
    assert env.get("DEMO_NEW") == "shipped"
    assert env["PATH"].split(";") == [str(root / "bin"), "custom-tail"]
    dispatcher._resolve_paths(root, physical)
    assert os.environ["PATH"].split(os.pathsep) == [str(root / "bin"), "custom-tail"]
