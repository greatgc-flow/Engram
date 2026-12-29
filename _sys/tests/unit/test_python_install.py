"""Selective install publishes verified series as a single registry generation."""
from pathlib import Path

import pytest

from core import env_manifest, python_registry


@pytest.fixture
def root(tmp_path):
    system = tmp_path / "portable system"
    env_manifest.write_manifest(system, {"schema_version": 1, "install_id": "fixture-install",
                                        "root": {"physical": str(tmp_path), "logical": str(tmp_path)}})
    return system


def test_preview_and_cancel_have_no_effect(root, tmp_path, monkeypatch):
    from core import python_install
    cache = tmp_path / "cache"
    selected = ["3.14"]
    before = set(root.rglob("*"))
    plan = python_install.plan(root, selected, False, True, cache)
    assert [row["series"] for row in plan.rows] == selected
    assert plan.rows[0]["status"] == "MISSING_CACHE"
    assert set(root.rglob("*")) == before and not cache.exists()
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert python_install.run(root, selected, all_supported=False, offline=True,
                              cache=cache, preview=True, yes=False)["exit_code"] == 1


def test_batch_publishes_only_selected_builds_once(root, tmp_path, monkeypatch):
    from core import python_install
    cache = tmp_path / "cache"
    cache.mkdir()
    for artifact in python_install.offline_artifacts():
        (cache / python_install.python_provider.asset_name(artifact)).touch()
    plan = python_install.plan(root, ["3.14", "3.13"], False, True, cache)
    observed = []
    def stage(root, destination, artifact, source, offline):
        assert source.is_file() and offline
        destination.mkdir(parents=True)
        (destination / "python.exe").touch()
        observed.append(artifact.version)
    monkeypatch.setattr(python_install, "_stage", stage)
    result = python_install.apply(root, plan)
    assert result["exit_code"] == 0 and len(observed) == 2
    registry = python_registry.inventory(root)["registry"]
    assert registry["revision"] == 1 and set(registry["series"]) == {"3.14", "3.13"}
    assert registry["default_binding"] == "legacy-default"
    assert python_install.apply(root, python_install.plan(root, ["3.14"], False, True, cache))["status"] == "success"
    pins = {a.version.rsplit(".", 1)[0]: a.version for a in python_install.offline_artifacts()}
    assert observed == [pins["3.14"], pins["3.13"]]
    assert python_registry.inventory(root)["revision"] == 1


def test_failed_second_stage_keeps_registry_and_removes_own_first_stage(root, tmp_path, monkeypatch):
    from core import python_install
    cache = tmp_path / "cache"
    cache.mkdir()
    for artifact in python_install.offline_artifacts():
        (cache / python_install.python_provider.asset_name(artifact)).touch()
    parent = root / "env/python-versions/3.14"
    parent.mkdir(parents=True)
    other = parent / "unowned"
    other.mkdir()
    plan = python_install.plan(root, ["3.14", "3.13"], False, True, cache)
    def stage(root, destination, artifact, source, offline):
        if artifact.version.startswith("3.13"):
            raise ValueError("fixture failure")
        destination.mkdir(parents=True)
        (destination / "python.exe").touch()
    monkeypatch.setattr(python_install, "_stage", stage)
    with pytest.raises(ValueError, match="fixture failure"):
        python_install.apply(root, plan)
    assert python_registry.inventory(root)["revision"] == 0
    assert list(parent.iterdir()) == [other]


def test_cli_offline_dry_run_is_one_json_object(root, tmp_path, capsys):
    import json
    from core import python_cli
    result = python_cli.run({"sys_dir": root, "args": ["install", "3.14", "--offline", "--dry-run",
                                                         "--cache-dir", str(tmp_path / "empty"), "--json"]})
    data = json.loads(capsys.readouterr().out)
    assert result["exit_code"] == 1 and data["plan"][0]["status"] == "MISSING_CACHE"
    assert not (root / "env").exists()


def test_cancel_and_eof_do_not_stage(root, tmp_path, monkeypatch):
    from core import python_install
    import sys
    cache = tmp_path / "cache"
    cache.mkdir()
    artifact = python_install.offline_artifacts()[0]
    (cache / python_install.python_provider.asset_name(artifact)).touch()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda: "no")
    kwargs = {"all_supported": False, "offline": True, "cache": cache, "preview": False, "yes": False}
    assert python_install.run(root, ["3.14"], **kwargs)["exit_code"] == 10
    def eof():
        raise EOFError
    monkeypatch.setattr("builtins.input", eof)
    assert python_install.run(root, ["3.14"], **kwargs)["exit_code"] == 10
    assert python_registry.inventory(root)["revision"] == 0 and not (root / "env").exists()


def test_stale_plan_refuses_before_staging(root, tmp_path, monkeypatch):
    from core import python_install
    from test_python_registry import candidate

    cache = tmp_path / "cache"
    cache.mkdir()
    artifact = python_install.offline_artifacts()[0]
    (cache / python_install.python_provider.asset_name(artifact)).touch()
    stale = python_install.plan(root, ["3.14"], False, True, cache)
    assert python_registry.publish(root, 0, candidate())["phase"] == "COMMITTED"
    def unexpected(*args):
        pytest.fail("stale plans must not materialize build paths")
    monkeypatch.setattr(python_install, "_stage", unexpected)
    assert python_install.apply(root, stale)["exit_code"] == 1
    assert not (root / "env").exists()


def test_T099_offline_install_names_missing_archive_and_retry(root, tmp_path, capsys, monkeypatch):
    from core import python_cli, python_install, python_provider

    monkeypatch.setattr(python_install, "_download", lambda *args: pytest.fail("online fallback"))
    cache = tmp_path / "offline media"
    pin = next(item for item in python_install.offline_artifacts() if item.version.startswith("3.12."))
    archive = python_provider.asset_name(pin)
    before = set(root.rglob("*"))
    args = ["install", "3.12", "--offline", "--cache-dir", str(cache), "--yes"]
    result = python_cli.run({"sys_dir": root, "args": args})
    out, err = capsys.readouterr()
    assert result["exit_code"] == 1 and "MISSING_CACHE" in out
    assert archive in err and "--cache-dir" in err and "--offline" in err
    assert set(root.rglob("*")) == before and not cache.exists()
    cache.mkdir()
    (cache / archive).touch()
    preview = python_cli.run({"sys_dir": root, "args": [*args, "--dry-run"]})
    out, err = capsys.readouterr()
    assert preview["exit_code"] == 0 and "READY" in out and not err
    assert set(root.rglob("*")) == before
