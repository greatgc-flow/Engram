"""Extra CPython patches at the public unscoped update entry point."""

import json
from types import SimpleNamespace

import pytest

from checks import check_tool_updates
from core import env_lock, env_manifest, env_ops, layout_migration, python_install, python_registry, updater
from core.python_artifact import Artifact, ProviderError
from core.python_provider import asset_name
from test_default_pack_update import update_root  # noqa: F401


def unexpected(*args, **kwargs):
    pytest.fail("Reached an operation excluded by this test.")


@pytest.fixture
def extra_series(update_root, monkeypatch):
    """Register selected builds and offer deterministic patches for four series."""
    artifacts = {
        minor: Artifact("20260101", f"{minor}.2", number, "b" * 64, 1)
        for number, minor in enumerate(("3.11", "3.12", "3.13", "3.14"), start=1)
    }
    discover = python_install._candidates

    def candidates(offline):
        return discover(offline) if offline else list(artifacts.values())

    monkeypatch.setattr(python_install, "offline_artifacts", lambda: list(artifacts.values()))
    monkeypatch.setattr(python_install, "_candidates", candidates)
    monkeypatch.setattr(python_install, "_download", unexpected)
    monkeypatch.setattr(python_install, "_stage", unexpected)
    monkeypatch.setattr(python_install, "sys", SimpleNamespace(platform="win32"))

    def register(*series, uncached=()):
        env_manifest.write_manifest(update_root, {"schema_version": 1, "install_id": "fixture-install",
                                                 "root": str(update_root.parent)})
        doc = python_registry.new_document(update_root)
        doc["revision"] = 1
        cache = update_root / "data/setup-files/python-archives"
        for minor in series:
            artifact = artifacts[minor]
            build_id = f"old-{minor}"
            path = f"env/python-versions/{minor}/{build_id}/python.exe"
            executable = update_root / path
            executable.parent.mkdir(parents=True)
            executable.touch()
            doc["series"][minor] = {"channel": "stable", "active_build": build_id, "policy": "compatible_patch"}
            doc["builds"][build_id] = {**artifact.identity(), "version": f"{minor}.1", "series": minor,
                                      "owner": "engram", "state": "ACTIVE", "executable_rel": path}
            if minor not in uncached:
                cache.mkdir(parents=True, exist_ok=True)
                (cache / asset_name(artifact)).touch()
        assert python_registry.publish(update_root, 0, doc)["phase"] == "COMMITTED"

    return register


def check(code, *args):
    with pytest.raises(SystemExit) as result:
        updater.run({"args": ["--check", *args]})
    assert result.value.code == code


@pytest.mark.parametrize("args", [["--check"], ["--check", "--yes"], ["--dry-run", "--yes"]])
def test_preview_reports_only_registered_patch_without_install(update_root, extra_series, capsys, monkeypatch, args):
    extra_series("3.12")
    before = python_registry.registry_path(update_root).read_bytes()
    monkeypatch.setattr(check_tool_updates, "apply_proposal", unexpected)
    monkeypatch.setattr("builtins.input", unexpected)
    if "--check" in args:
        check(0, *args[1:])
    else:
        assert updater.run({"args": args})["status"] == "success"
    output = capsys.readouterr().out
    assert "Extra Python series:" in output
    assert "3.12: READY (3.12.1 -> 3.12.2)" in output
    assert "3.13" not in output and "3.14" not in output
    assert python_registry.registry_path(update_root).read_bytes() == before


@pytest.mark.parametrize("empty_registry", [False, True])
def test_no_extra_series_is_silent(update_root, extra_series, capsys, monkeypatch, empty_registry):
    if empty_registry:
        extra_series()
    registry = python_registry.registry_path(update_root)
    before = registry.read_bytes() if empty_registry else None
    monkeypatch.setattr(python_install, "_candidates", unexpected)
    check(0)
    output = capsys.readouterr().out
    assert "Extra Python series" not in output
    assert "Everything is up to date" in output
    assert (registry.read_bytes() if registry.exists() else None) == before


def test_opt_out_skips_extra_series_discovery(extra_series, capsys, monkeypatch):
    extra_series("3.12")
    monkeypatch.setattr(python_install, "plan_update", unexpected)
    check(0, "--without-python-versions")
    assert "Extra Python series" not in capsys.readouterr().out
    result = updater.run({"args": ["--only", "python-versions", "--without-python-versions"]})
    assert result["exit_code"] == 2
    assert "--without-python-versions applies to an unscoped update" in capsys.readouterr().out


@pytest.mark.parametrize("mixed_cache", [False, True])
def test_offline_missing_archive_is_unchecked(extra_series, capsys, monkeypatch, mixed_cache):
    series = ("3.12", "3.13") if mixed_cache else ("3.12",)
    extra_series(*series, uncached=("3.12",))
    check(1, "--offline")
    unchecked = capsys.readouterr().out.split("Not checked:", 1)[1]
    assert "Extra Python series 3.12" in unchecked and "MISSING_CACHE" in unchecked
    if mixed_cache:
        monkeypatch.setattr(python_install, "_stage", fake_stage)
    result = updater.run({"args": ["--offline", "--yes"]})
    assert result["status"] == "success"
    if mixed_cache:
        row, = result["python_version_results"]
        assert row["series"] == "3.13" and row["status"] == "UPDATED"
    assert "Everything is up to date" not in capsys.readouterr().out


def test_discovery_failure_is_unchecked(extra_series, capsys, monkeypatch):
    extra_series("3.12")

    def unavailable(offline):
        assert not offline
        raise ProviderError("Publisher metadata unavailable.")

    monkeypatch.setattr(python_install, "_candidates", unavailable)
    check(1)
    output = capsys.readouterr().out
    unchecked = output.split("Not checked:", 1)[1]
    assert "Extra Python series" in unchecked and "Publisher metadata unavailable" in unchecked
    assert "Everything is up to date" not in output


def fake_stage(root, destination, artifact, source, offline):
    assert env_lock.inspect(root)["state"] == "held"
    if offline:
        assert source.is_file()
    destination.mkdir(parents=True)
    (destination / "python.exe").touch()


@pytest.mark.parametrize("explicit_yes", [False, True])
def test_confirmed_update_applies_approved_patch_with_yes(update_root, extra_series, monkeypatch, explicit_yes):
    extra_series("3.12")
    monkeypatch.setattr(python_install, "_stage", fake_stage)
    prompts = []

    def approve(prompt):
        prompts.append(prompt.strip())
        return "y"

    execute = python_install.execute

    def confirmed(root, proposal, *, yes, environment_lock):
        assert yes and len(proposal.staged) == 1 and proposal.offline
        assert environment_lock.owns(root)
        return execute(root, proposal, yes=yes, environment_lock=environment_lock)

    monkeypatch.setattr("builtins.input", unexpected if explicit_yes else approve)
    monkeypatch.setattr(python_install, "execute", confirmed)
    result = updater.run({"args": ["--offline", "--yes"] if explicit_yes else ["--offline"]})
    assert prompts == ([] if explicit_yes else ["Apply 1 change? [y/N]"])
    assert result["status"] == "success"
    row, = result["python_version_results"]
    assert (row["series"], row["version"], row["status"]) == ("3.12", "3.12.2", "UPDATED")
    receipt = json.loads((update_root / "data/state/update/receipts/mock.json").read_bytes())
    assert receipt["python_version_results"] == result["python_version_results"]
    registry = python_registry.inventory(update_root)["registry"]
    assert registry["revision"] == 2 and list(registry["series"]) == ["3.12"]
    previous = registry["builds"]["old-3.12"]
    assert previous["state"] == "RETAINED" and (update_root / previous["executable_rel"]).is_file()


@pytest.mark.parametrize("interrupt", [False, True])
def test_update_prompt_blocks_second_command_and_releases_lock(update_root, extra_series, monkeypatch, interrupt):
    extra_series("3.12")

    def files():
        return {path: (path.read_bytes(), path.stat().st_mtime_ns)
                for path in update_root.rglob("*") if path.is_file()}

    def answer(prompt):
        assert prompt.strip() == "Apply 1 change? [y/N]"
        before = files()
        result = updater.run({"args": ["--offline", "--yes"]})
        assert result["exit_code"] == 11
        assert result["detail"].startswith("Another Engram command is open and may be waiting for an answer. "
                                           "Finish or close it first.")
        assert files() == before
        if interrupt:
            raise KeyboardInterrupt
        return "n"

    monkeypatch.setattr("builtins.input", answer)
    with pytest.raises(KeyboardInterrupt if interrupt else SystemExit) as result:
        updater.run({"args": ["--offline"]})
    if not interrupt:
        assert isinstance(result.value, SystemExit) and result.value.code == 3
    assert env_lock.inspect(update_root)["state"] == "free"


def plan_tool_update(update_root, monkeypatch, apply):
    proposal = update_root / "data/state/update/proposals/test"
    monkeypatch.setattr(check_tool_updates, "run", lambda **kwargs: {
        "artifact_dir": str(proposal),
        "updates_discovered": [{"tool": "jq", "section": "tools", "current_version": "1", "latest_version": "2"}],
        "python_status": {"checked": True, "installed": None, "commands": [], "report_lines": []},
    })
    monkeypatch.setattr(check_tool_updates, "apply_proposal", apply)
    monkeypatch.setattr(layout_migration, "update_layout", lambda ctx: {"status": "success"})
    monkeypatch.setattr(updater.provisioner, "deploy", lambda ctx: {"installed": ["jq"]})


def test_failed_series_keeps_other_applies_and_receipt(update_root, extra_series, monkeypatch, capsys):
    extra_series("3.11", "3.12", "3.13")
    order = []

    def approve(prompt):
        assert prompt.strip() == "Apply 5 changes? [y/N]"
        return "y"

    pack_plan = {"findings": [SimpleNamespace(state="PATCH_CANDIDATE")]}

    def apply_pack(root, plan, *, allow_download, environment_lock):
        assert plan is pack_plan and allow_download
        assert environment_lock.owns(root)
        order.append("pack")
        return ["fixture pack: APPLIED"], None, None

    def stage(root, destination, artifact, source, offline):
        order.append(artifact.version)
        if artifact.version == "3.12.2":
            raise ProviderError("Fixture stage failed.")
        fake_stage(root, destination, artifact, source, offline)

    def apply_tools(artifact_dir, *, yes):
        assert yes and env_lock.inspect(update_root)["state"] == "held"
        order.append("tools")
        return 0, {"planned_changes": ["jq"]}

    plan_tool_update(update_root, monkeypatch, apply_tools)
    monkeypatch.setattr(updater, "_managed_pack_report", lambda *args, **kwargs: ([], None, pack_plan))
    monkeypatch.setattr(updater, "_apply_managed_packs", apply_pack)
    monkeypatch.setattr(python_install, "_stage", stage)
    monkeypatch.setattr("builtins.input", approve)
    result = updater.run({"args": []})
    assert result["status"] == "failed" and result["exit_code"] == 1
    assert order == ["pack", "3.11.2", "3.12.2", "3.13.2", "tools"]
    assert [row["status"] for row in result["python_version_results"]] == ["UPDATED", "FAILED", "UPDATED"]
    assert "Fixture stage failed." in capsys.readouterr().out
    registry = python_registry.inventory(update_root)["registry"]
    assert registry["revision"] == 3
    assert [registry["builds"][f"old-{minor}"]["state"] for minor in registry["series"]] == [
        "RETAINED", "ACTIVE", "RETAINED",
    ]
    receipt = json.loads((update_root / "data/state/update/receipts/test.json").read_bytes())
    assert receipt["applied"] == ["jq"]
    assert receipt["managed_pack_results"] == ["fixture pack: APPLIED"]
    assert receipt["python_version_results"] == result["python_version_results"]


def test_pending_python_journal_stops_later_installs_and_tool_apply(update_root, extra_series, monkeypatch):
    extra_series("3.12", "3.13")
    plan_tool_update(update_root, monkeypatch, unexpected)
    monkeypatch.setattr(python_install, "_stage", fake_stage)
    acquire = env_lock.acquire
    locks = []

    def record_lock(*args, **kwargs):
        held = acquire(*args, **kwargs)
        locks.append(held)
        return held

    monkeypatch.setattr(env_lock, "acquire", record_lock)

    def fail(ctx):
        raise OSError("Fixture publication and rollback failed.")

    monkeypatch.setattr(python_registry, "publication_step", lambda: env_ops.Step(python_registry.STEP, fail, fail))
    result = updater.run({"args": ["--yes"]})
    assert result["status"] == "failed" and result["exit_code"] == 14
    assert [row["status"] for row in result["python_version_results"]] == ["FAILED", "NOT_ATTEMPTED"]
    assert env_ops.active_journal(update_root)["phase"] == "ROLLBACK_FAILED"
    assert len(locks) == 1
    assert not env_lock.lock_path(update_root).exists()
