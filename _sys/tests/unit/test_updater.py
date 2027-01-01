import pytest
from pathlib import Path
import hashlib
import json
import sys

from _sys.core.root import find_root

_SYS_DIR = find_root(__file__)
if str(_SYS_DIR) not in sys.path:
    sys.path.insert(0, str(_SYS_DIR))

from core import env_lock, env_ops, updater
from checks import check_tool_updates


@pytest.fixture(autouse=True)
def current_python_report(monkeypatch):
    """Keep legacy tool pipeline tests independent of Python/network discovery."""
    from core import repair
    monkeypatch.setattr(repair, "python_update_status", lambda *a, **k: {
        "installed": "3.14.8", "checked": True, "commands": [],
        "report_lines": ["Python: 3.14.8 is up to date."],
    })


@pytest.fixture
def latest_node(tmp_path, monkeypatch):
    from core import layout_migration, version_resolver
    runtimes = {"runtimes": {"nodejs": {
        "version": "22.14.0", "discovery_provider": "nodejs_lts", "discovery_id": "lts"}}}
    runtimes_path = tmp_path / "runtimes.json"
    runtimes_path.write_text(json.dumps(runtimes), encoding="utf-8")
    monkeypatch.setattr(check_tool_updates, "RUNTIMES_PATH", runtimes_path)
    monkeypatch.setattr(check_tool_updates, "CATALOG_PATH", tmp_path / "absent.json")
    monkeypatch.setattr(updater, "_SYS_DIR", tmp_path)
    monkeypatch.setattr(updater, "_PORTABLE_ROOT", tmp_path)
    monkeypatch.setattr(layout_migration, "supported_layout", lambda *a, **k: True)
    monkeypatch.setattr(updater.provisioner, "load_json_with_fallback", lambda path: runtimes)
    monkeypatch.setattr(updater, "check_components", lambda *a: {})
    fake_latest = lambda *a, **k: {
        "status": "ok", "latest_version": "24.21.0", "url": "https://example.test/node.zip",
        "checksum_algo": "sha256", "checksum_value": "abc"}
    monkeypatch.setattr(version_resolver, "resolve_latest", fake_latest)
    # check_tool_updates imports the top-level module, a distinct object from core.version_resolver.
    monkeypatch.setattr(check_tool_updates.version_resolver, "resolve_latest", fake_latest)
    calls = []
    def discover(**kwargs):
        calls.append(kwargs)
        payload, *_ = check_tool_updates.discover_updates(
            only=kwargs.get("only"),
            allow_major_runtime_upgrade=kwargs.get("allow_major_runtime_upgrade", False))
        payload["artifact_dir"] = "mock-proposal"
        return payload
    monkeypatch.setattr(check_tool_updates, "run", discover)
    monkeypatch.setattr("builtins.input", lambda *a: pytest.fail("latest must preview without prompting"))
    monkeypatch.setattr(check_tool_updates, "apply_proposal", lambda *a, **k: pytest.fail("must preview"))
    return calls


@pytest.mark.parametrize("allow", [False, True])
def test_latest_node_retains_major_guard_and_previews_by_default(latest_node, capsys, allow):
    flags = ["--allow-major-runtime-upgrade"] if allow else []
    result = updater.run({"args": ["-o", "nodejs", "--latest", *flags]})
    assert result["status"] == "success"
    assert latest_node[0]["only"] == ["nodejs"]
    assert latest_node[0].get("allow_major_runtime_upgrade", False) == allow
    output = capsys.readouterr().out
    assert ("nodejs: 22.14.0 -> 24.21.0" if allow else "requires explicit opt-in") in output
    if allow:
        assert result["detail"] == "Dry run complete"


def test_latest_node_short_yes_applies_but_dry_run_wins(latest_node, monkeypatch):
    applied = []
    monkeypatch.setattr(check_tool_updates, "apply_proposal", lambda *a, **k:
                        (applied.append((a, k)) or (1, {})))
    flags = ["-o", "nodejs", "--latest", "--allow-major-runtime-upgrade", "-y"]
    result = updater.run({"args": [*flags, "--dry-run"]})
    assert result["status"] == "success" and applied == []
    result = updater.run({"args": flags})
    assert len(applied) == 1 and applied[0][1]["yes"] is True
    assert result["detail"] == "Apply failed or proposal invalid/stale"


@pytest.mark.parametrize("failure", ["offline", "exception", "errors", "rate_limited",
                                   "could_not_check", "not_checked"])
def test_latest_node_unavailable_fails_even_with_yes(latest_node, monkeypatch, failure):
    def discover(**kwargs):
        if failure == "offline":
            pytest.fail("offline must not discover")
        if failure == "exception":
            raise OSError("network unavailable")
        return {failure: ["nodejs"], "artifact_dir": "mock-proposal"}
    monkeypatch.setattr(check_tool_updates, "run", discover)
    flags = ["--offline"] if failure == "offline" else []
    result = updater.run({"args": ["--latest", "-o", "nodejs", "-y", *flags]})
    assert result["status"] == "failed" and "latest unavailable" in result["detail"]

def test_updater_not_checked_in_discover_payload(tmp_path, monkeypatch):
    """not_checked appears in discover payload for the provider-less runtimes."""
    # Create a mock runtimes.json
    mock_runtimes = {
        "runtimes": {
            "node": {
                "version": "18.0.0"
            },
            "python": {
                "version": "3.10",
                "discovery_provider": "manual"
            },
            "tool1": {
                "version": "1.0",
                "discovery_provider": "github_release",
                "discovery_id": "owner/repo"
            }
        }
    }
    runtimes_file = tmp_path / "runtimes.json"
    runtimes_file.write_text(json.dumps(mock_runtimes))
    
    monkeypatch.setattr(check_tool_updates, "RUNTIMES_PATH", runtimes_file)
    monkeypatch.setattr(check_tool_updates, "DISCOVERY_CACHE_PATH", tmp_path / "cache.json")
    
    # Mock version_resolver.resolve_latest to avoid network
    def mock_resolve(*args, **kwargs):
        return {"status": "ok", "latest_version": "1.1"}
    
    import core.version_resolver as version_resolver
    monkeypatch.setattr(version_resolver, "resolve_latest", mock_resolve)
    
    payload, runtimes, proposed, catalog, proposed_catalog = check_tool_updates.discover_updates()
    not_checked = payload.get("not_checked", [])
    
    # Should contain node (no provider) and python (manual)
    components = {x["component"] for x in not_checked}
    assert "node" in components
    assert "python" in components
    assert "tool1" not in components

def test_updater_run_zero_updates(monkeypatch, capsys, tmp_path):
    """updater run() with zero updates returns success + prints up-to-date."""
    def mock_run(propose_diff=False):
        return {
            "artifact_dir": "mock_dir",
            "updates_discovered": [],
            "not_checked": []
        }
    monkeypatch.setattr(check_tool_updates, "run", mock_run)
    monkeypatch.setattr("core.updater.check_components", lambda sys_dir: {})
    monkeypatch.setattr(
        "core.version_resolver.resolve_latest",
        lambda **kwargs: {"status": "ok", "latest_version": "3.4.2"},
    )
    sys_dir = tmp_path / "_sys"
    (sys_dir / "core").mkdir(parents=True)
    (sys_dir / "core" / "version.json").write_text(
        '{"version": "3.4.3"}', encoding="utf-8"
    )
    monkeypatch.setattr(updater, "_SYS_DIR", sys_dir)
    
    res = updater.run({"args": []})
    assert res == {"status": "success", "detail": "No updates discovered"}
    out = capsys.readouterr().out
    assert "up to date" in out

@pytest.mark.parametrize("blocked", [False, True])
def test_updater_run_dry_run(monkeypatch, capsys, blocked):
    """run() --dry-run shows proposal but calls apply_proposal ZERO times."""
    def mock_run(propose_diff=False):
        return {
            "artifact_dir": "mock_dir",
            "updates_discovered": [{"tool": "A", "section": "tools", "current_version": "1", "latest_version": "2"}],
            "proposal_digest": "f" * 64,
            "writer_review": {"consumers": [["provisioner:A@shared", "Example",
                                              {"hold": "rehearsal"} if blocked else {"tell_first": True}]]},
            "not_checked": []
        }
    monkeypatch.setattr(check_tool_updates, "run", mock_run)
    monkeypatch.setattr("core.updater.check_components", lambda sys_dir: {})
    
    apply_called = False
    def mock_apply(*args, **kwargs):
        nonlocal apply_called
        apply_called = True
        return 0, {}
    monkeypatch.setattr(check_tool_updates, "apply_proposal", mock_apply)
    
    res = updater.run({"args": ["--dry-run"]})
    assert res == {"status": "success", "detail": "Dry run complete"}
    assert not apply_called
    out = capsys.readouterr().out
    assert "Dry run complete" in out
    assert 'provisioner:A@shared: Example ' in out
    assert ("engram update -y" in out) is not blocked

def test_updater_run_yes_calls_apply(monkeypatch):
    """run() with --yes calls apply_proposal(artifact_dir_exactly_from_payload, yes=True) and maps exit 0->success."""
    def mock_run(propose_diff=False):
        return {
            "artifact_dir": "mock_dir_123",
            "proposal_digest": "f" * 64,
            "updates_discovered": [{"tool": "A", "section": "tools", "current_version": "1", "latest_version": "2"}],
            "not_checked": []
        }
    monkeypatch.setattr(check_tool_updates, "run", mock_run)
    monkeypatch.setattr("core.updater.check_components", lambda sys_dir: {})
    
    apply_args = None
    def mock_apply(artifact_dir, yes, reconcile, approved_digest):
        nonlocal apply_args
        apply_args = (artifact_dir, yes, approved_digest)
        reconcile()
        return 0, {"applied": True}
    monkeypatch.setattr(check_tool_updates, "apply_proposal", mock_apply)
    
    # We also need to mock provisioner.deploy for this test so it doesn't fail
    import core.provisioner as provisioner
    monkeypatch.setattr(provisioner, "deploy", lambda ctx: {"status": "success"})
    
    res = updater.run({"args": ["--yes"]})
    assert res == {"status": "success", "apply_result": {"applied": True}}
    assert apply_args == ("mock_dir_123", True, "f" * 64)

@pytest.mark.parametrize("late_change", [False, True])
def test_delegated_update_tell_first_is_in_confirmation(monkeypatch, tmp_path, capsys, late_change):
    from core import provisioner

    root = tmp_path / "_sys"
    monkeypatch.setattr(updater, "_SYS_DIR", root)
    monkeypatch.setattr(updater, "_PORTABLE_ROOT", tmp_path)
    monkeypatch.setattr(updater, "check_components", lambda root: {})
    entry = {"tool_id": "demo", "version": "1", "install": {"mechanism": "exe_tool"},
             "update": {"mechanism": "self_update"}}
    launcher = root / "tools/demo/demo.exe"
    launcher.parent.mkdir(parents=True)
    launcher.touch()
    (root / "tool-catalog.v1.json").write_text(json.dumps({"tools": [entry]}))
    consumer = root / "data/state/tool-consumers.json"
    consumer.parent.mkdir(parents=True)
    consumer.write_text('{"Example":{"demo@shared":{"tell_first":true}}}')
    monkeypatch.setattr(check_tool_updates, "run", lambda **kwargs: {"artifact_dir": "mock"})
    monkeypatch.setattr(check_tool_updates, "apply_proposal",
                        lambda *a, reconcile, **kw: (0, {"reverted": sorted(reconcile())}))
    monkeypatch.setattr(provisioner, "deploy", lambda ctx: {"status": "success"})
    monkeypatch.setattr(provisioner, "_is_component_in_use", lambda *a, **kw: False)
    commands = []

    def run(argv, **kwargs):
        commands.append(argv)
        return provisioner.subprocess.CompletedProcess(argv, 0, "1", "")

    def confirm(prompt):
        assert "from proposal" in prompt
        assert "Example" in capsys.readouterr().out
        if late_change:
            consumer.write_text('{"Other":{"demo@shared":{"tell_first":true}}}')
        return "y"

    monkeypatch.setattr(provisioner.subprocess, "run", run)
    monkeypatch.setattr("builtins.input", confirm)
    updater.run({"args": ["--only", "demo", "--offline"]})
    assert any(argv[-1] == "update" for argv in commands) is not late_change


def test_updater_run_deploy_failure(monkeypatch):
    """deploy error -> status 'incomplete'."""
    def mock_run(propose_diff=False):
        return {
            "artifact_dir": "mock_dir",
            "updates_discovered": [{"tool": "A", "section": "tools", "current_version": "1", "latest_version": "2"}],
            "not_checked": []
        }
    monkeypatch.setattr(check_tool_updates, "run", mock_run)
    monkeypatch.setattr("core.updater.check_components", lambda sys_dir: {})
    
    def mock_apply(*args, **kwargs):
        kwargs["reconcile"]()
        return 0, {"applied": True, "backup_path": "some_backup_path"}
    monkeypatch.setattr(check_tool_updates, "apply_proposal", mock_apply)

    import core.provisioner as provisioner
    monkeypatch.setattr(provisioner, "deploy", lambda ctx: {"status": "error", "detail": "simulated deploy failure"})
    
    res = updater.run({"args": ["--yes"]})
    assert res == {"status": "incomplete", "detail": "applied but deploy failed"}


@pytest.fixture
def bare_update(tmp_path, monkeypatch):
    from core import layout_migration, version_resolver

    sys_dir = tmp_path / "_sys"
    monkeypatch.setattr(updater, "_SYS_DIR", sys_dir)
    monkeypatch.setattr(updater, "_PORTABLE_ROOT", tmp_path)
    monkeypatch.setattr(layout_migration, "supported_layout", lambda *a: True)
    monkeypatch.setattr(updater.provisioner, "load_json_with_fallback", lambda *a: {})
    monkeypatch.setattr(updater, "check_components", lambda *a: {})
    monkeypatch.setattr(version_resolver, "resolve_latest", lambda **k: {"status": "discovery_unavailable"})
    monkeypatch.setattr(check_tool_updates, "run", lambda **k: {
        "artifact_dir": str(tmp_path / "proposal"),
        "updates_discovered": [{"tool": "A", "section": "tools", "current_version": "1", "latest_version": "2"}],
    })
    return sys_dir


def test_bare_update_keeps_preview_available_and_refuses_apply_with_live_lease(bare_update, monkeypatch):
    def unexpected_apply(*args, **kwargs):
        pytest.fail("a conflicting operation must prevent declaration writes")

    monkeypatch.setattr(check_tool_updates, "apply_proposal", unexpected_apply)
    with env_lock.guard(bare_update, "runtime-install"):
        assert updater.run({"args": ["--dry-run"]})["status"] == "success"
        result = updater.run({"args": ["--yes"]})
        assert result["exit_code"] == 14
        assert "runtime-install" in result["detail"]


def test_bare_update_preserves_a_pending_runtime_journal(bare_update, monkeypatch):
    def unexpected_apply(*args, **kwargs):
        pytest.fail("a pending journal must prevent declaration writes")

    monkeypatch.setattr(check_tool_updates, "apply_proposal", unexpected_apply)
    with pytest.raises(env_ops.SimulatedCrash):
        env_ops.execute(bare_update, "runtime-install", [env_ops.Step("test-step", lambda ctx: None)],
                        crash_after="test-step")
    journal = env_ops.journal_path(bare_update)
    before = journal.read_bytes()
    assert env_lock.inspect(bare_update)["state"] == "free"
    result = updater.run({"args": ["--yes"]})
    assert result["exit_code"] == 14
    assert 'dispatch.bat" repair --resume' in result["detail"]
    assert journal.read_bytes() == before
    assert env_lock.inspect(bare_update)["state"] == "free"


def test_bare_update_holds_runtime_lease_until_deploy_returns(bare_update, monkeypatch):
    from core import layout_migration

    observed = []

    def under_lease(phase):
        assert env_lock.inspect(bare_update)["state"] == "held"
        with pytest.raises(env_lock.EnvLockBusy):
            env_lock.acquire(bare_update, "interleaving-runtime-install")
        observed.append(phase)

    def apply(*args, **kwargs):
        under_lease("declarations")
        kwargs["reconcile"]()
        return 0, {}

    def deploy(ctx):
        under_lease("deploy")
        return {"status": "error", "detail": "fixture failure"}

    monkeypatch.setattr(check_tool_updates, "apply_proposal", apply)
    monkeypatch.setattr(layout_migration, "update_layout", lambda ctx: {"status": "success"})
    monkeypatch.setattr(updater.provisioner, "deploy", deploy)
    result = updater.run({"args": ["--yes"]})
    assert result["status"] == "incomplete"
    assert observed == ["declarations", "deploy"]
    assert env_lock.inspect(bare_update)["state"] == "free"


def test_updater_run_declined_prompt(monkeypatch):
    """a declined prompt (monkeypatch input to 'n') does NOT call apply_proposal and returns success."""
    def mock_run(propose_diff=False):
        return {
            "artifact_dir": "mock_dir",
            "updates_discovered": [{"tool": "A", "section": "tools", "current_version": "1", "latest_version": "2"}],
            "not_checked": []
        }
    monkeypatch.setattr(check_tool_updates, "run", mock_run)
    monkeypatch.setattr("core.updater.check_components", lambda sys_dir: {})
    
    # Mock input
    monkeypatch.setattr('builtins.input', lambda prompt: 'n')
    
    apply_called = False
    def mock_apply(*args, **kwargs):
        nonlocal apply_called
        apply_called = True
        return 0, {}
    monkeypatch.setattr(check_tool_updates, "apply_proposal", mock_apply)
    
    with pytest.raises(SystemExit) as exc:
        updater.run({"args": []})
    assert exc.value.code == 3
    assert not apply_called

def test_updater_core_channel_git(monkeypatch, capsys, tmp_path):
    import core.updater as updater
    monkeypatch.setattr(updater, '_PORTABLE_ROOT', tmp_path)
    monkeypatch.setattr(updater, '_SYS_DIR', tmp_path / '_sys')
    (tmp_path / '.git').mkdir()
    def mock_run(propose_diff=False):
        return {'artifact_dir': 'mock_dir', 'updates_discovered': [], 'not_checked': [], 'could_not_check': []}
    monkeypatch.setattr(updater.check_tool_updates, 'run', mock_run)
    monkeypatch.setattr(updater, 'check_components', lambda sys_dir: {})
    updater.run({'args': []})
    out = capsys.readouterr().out
    assert 'Engram core (git checkout' in out

def test_updater_core_discovery_error(monkeypatch, capsys, tmp_path):
    import core.updater as updater
    import core.version_resolver as version_resolver
    monkeypatch.setattr(updater, '_PORTABLE_ROOT', tmp_path)
    monkeypatch.setattr(updater, '_SYS_DIR', tmp_path / '_sys')
    def mock_run(propose_diff=False):
        return {'artifact_dir': 'mock_dir', 'updates_discovered': [], 'not_checked': [], 'could_not_check': []}
    monkeypatch.setattr(updater.check_tool_updates, 'run', mock_run)
    monkeypatch.setattr(updater, 'check_components', lambda sys_dir: {})
    def mock_resolve(*args, **kwargs):
        return {'status': 'error', 'error_type': 'missing_digest', 'detail': 'release has no digest; refusing'}
    monkeypatch.setattr(version_resolver, 'resolve_latest', mock_resolve)
    updater.run({'args': []})
    out = capsys.readouterr().out
    assert 'Engram core (missing_digest: release has no digest; refusing)' in out

def test_updater_core_staging_hash_mismatch(monkeypatch, capsys, tmp_path):
    import core.updater as updater
    import core.version_resolver as version_resolver
    monkeypatch.setattr(updater, '_PORTABLE_ROOT', tmp_path)
    monkeypatch.setattr(updater, '_SYS_DIR', tmp_path / '_sys')
    (tmp_path / '_sys' / 'core').mkdir(parents=True)
    (tmp_path / '_sys' / 'core' / 'version.json').write_text('{"version": "1.0.0"}')
    def mock_run(propose_diff=False):
        return {'artifact_dir': 'mock_dir', 'updates_discovered': [], 'not_checked': [], 'could_not_check': []}
    monkeypatch.setattr(updater.check_tool_updates, 'run', mock_run)
    monkeypatch.setattr(updater, 'check_components', lambda sys_dir: {})
    def mock_resolve(*args, **kwargs):
        return {'status': 'ok', 'latest_version': '9.9.9', 'url': 'http://fake', 'checksum_algo': 'sha256', 'checksum_value': 'expectedhash'}
    monkeypatch.setattr(version_resolver, 'resolve_latest', mock_resolve)
    monkeypatch.setattr('builtins.input', lambda prompt: 'y')
    monkeypatch.setattr(updater.check_tool_updates, 'apply_proposal', lambda *args, **kwargs: (0, {'applied': True, 'backup_path': 'fake'}))
    import core.provisioner as provisioner
    monkeypatch.setattr(provisioner, 'deploy', lambda ctx: {'status': 'success', 'installed': [], 'failed': [], 'deferred': []})
    def mock_secure_download(url, dest_path):
        with open(dest_path, 'wb') as f:
            f.write(b'badcontent')
        return {}
    monkeypatch.setattr(provisioner, '_secure_download', mock_secure_download)
    monkeypatch.setattr(updater.check_tool_updates, '_atomic_write_json', lambda *args: None)
    with pytest.raises(SystemExit) as exc:
        updater.run({'args': []})
    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert 'Checksum mismatch' in out
@pytest.mark.parametrize("protected", ["_sys/env", "_sys/aI", "_sys/ContentFlow", "_sys/Packages"])
def test_updater_core_staged_path_escape(monkeypatch, capsys, tmp_path, protected):
    import core.updater as updater
    import core.version_resolver as version_resolver
    import zipfile
    import shutil
    
    monkeypatch.setattr(updater, '_PORTABLE_ROOT', tmp_path)
    monkeypatch.setattr(updater, '_SYS_DIR', tmp_path / '_sys')
    (tmp_path / '_sys' / 'core').mkdir(parents=True)
    (tmp_path / '_sys' / 'core' / 'version.json').write_text('{"version": "1.0.0"}')
    
    prebuilt_zip = tmp_path / "prebuilt.zip"
    with zipfile.ZipFile(prebuilt_zip, 'w') as zf:
        zf.writestr('_sys/core/version.json', '{"version": "9.9.9"}')
        zf.writestr('README.md', 'dummy')
        zf.writestr(protected + '/candidate.txt', 'unexpected protected bytes')
        
    import hashlib
    h = hashlib.sha256()
    with open(prebuilt_zip, 'rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    zip_hash = h.hexdigest()
    
    def mock_run(propose_diff=False):
        return {'artifact_dir': 'mock_dir', 'updates_discovered': [], 'not_checked': [], 'could_not_check': []}
    monkeypatch.setattr(updater.check_tool_updates, 'run', mock_run)
    monkeypatch.setattr(updater, 'check_components', lambda sys_dir: {})
    
    def mock_resolve(*args, **kwargs):
        return {'status': 'ok', 'latest_version': '9.9.9', 'url': 'http://fake', 'checksum_algo': 'sha256', 'checksum_value': zip_hash}
    monkeypatch.setattr(version_resolver, 'resolve_latest', mock_resolve)
    
    monkeypatch.setattr('builtins.input', lambda prompt: 'y')
    monkeypatch.setattr(updater.check_tool_updates, 'apply_proposal', lambda *args, **kwargs: (0, {'applied': True, 'backup_path': 'fake'}))
    import core.provisioner as provisioner
    monkeypatch.setattr(provisioner, 'deploy', lambda ctx: {'status': 'success', 'installed': [], 'failed': [], 'deferred': []})
    
    def mock_secure_download(url, dest_path):
        shutil.copyfile(prebuilt_zip, dest_path)
        return {}
    monkeypatch.setattr(provisioner, '_secure_download', mock_secure_download)
    monkeypatch.setattr(updater.check_tool_updates, '_atomic_write_json', lambda *args: None)
    
    with pytest.raises(SystemExit) as exc:
        updater.run({'args': []})

    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "falls under protected area" in out


def test_updater_core_update_rejects_zip_slip_traversal(monkeypatch, capsys, tmp_path):
    """Regression test for the real zip-slip vulnerability this session
    found and fixed: _download_and_stage_core_update() must reject an
    archive member whose relative path escapes the staging directory
    (e.g. '../evil.txt') during extraction itself -- not merely flag it
    after the fact via the '_sys/env'-style protected-area walk above,
    which only ever inspects staged_dir's own contents and would never
    see a file that a zip-slip write placed OUTSIDE staged_dir in the
    first place. Before the fix, this called zipfile.ZipFile.extractall()
    directly with no path validation; now it calls provisioner._extract(),
    which raises ValueError via _validate_archive_members()."""

    import core.updater as updater
    import core.version_resolver as version_resolver
    import zipfile
    import shutil

    monkeypatch.setattr(updater, '_PORTABLE_ROOT', tmp_path)
    monkeypatch.setattr(updater, '_SYS_DIR', tmp_path / '_sys')
    (tmp_path / '_sys' / 'core').mkdir(parents=True)
    (tmp_path / '_sys' / 'core' / 'version.json').write_text('{"version": "1.0.0"}')

    malicious_zip = tmp_path / "malicious.zip"
    with zipfile.ZipFile(malicious_zip, 'w') as zf:
        zf.writestr('_sys/core/version.json', '{"version": "9.9.9"}')
        # A real zip-slip entry: escapes the staging directory entirely.
        zf.writestr('../../escaped_evil.txt', 'malicious payload')

    import hashlib
    h = hashlib.sha256()
    with open(malicious_zip, 'rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    zip_hash = h.hexdigest()

    def mock_run(propose_diff=False):
        return {'artifact_dir': 'mock_dir', 'updates_discovered': [], 'not_checked': [], 'could_not_check': []}
    monkeypatch.setattr(updater.check_tool_updates, 'run', mock_run)
    monkeypatch.setattr(updater, 'check_components', lambda sys_dir: {})

    def mock_resolve(*args, **kwargs):
        return {'status': 'ok', 'latest_version': '9.9.9', 'url': 'http://fake', 'checksum_algo': 'sha256', 'checksum_value': zip_hash}
    monkeypatch.setattr(version_resolver, 'resolve_latest', mock_resolve)

    monkeypatch.setattr('builtins.input', lambda prompt: 'y')
    monkeypatch.setattr(updater.check_tool_updates, 'apply_proposal', lambda *args, **kwargs: (0, {'applied': True, 'backup_path': 'fake'}))
    import core.provisioner as provisioner
    monkeypatch.setattr(provisioner, 'deploy', lambda ctx: {'status': 'success', 'installed': [], 'failed': [], 'deferred': []})

    def mock_secure_download(url, dest_path):
        shutil.copyfile(malicious_zip, dest_path)
        return {}
    monkeypatch.setattr(provisioner, '_secure_download', mock_secure_download)
    monkeypatch.setattr(updater.check_tool_updates, '_atomic_write_json', lambda *args: None)

    with pytest.raises(SystemExit) as exc:
        updater.run({'args': []})

    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "escapes extraction root" in out
    # The critical assertion: the malicious entry must never have been
    # written to disk anywhere outside the staging directory.
    assert not (tmp_path.parent / "escaped_evil.txt").exists()
    assert not (tmp_path / "escaped_evil.txt").exists()


def test_updater_core_staging_a_and_b_bang_root(monkeypatch, capsys, tmp_path):
    import core.updater as updater
    import core.version_resolver as version_resolver
    import zipfile
    import subprocess
    import shutil
    
    special_root = tmp_path / "a&b!"
    special_root.mkdir()
    
    monkeypatch.setattr(updater, '_PORTABLE_ROOT', special_root)
    monkeypatch.setattr(updater, '_SYS_DIR', special_root / '_sys')
    (special_root / '_sys' / 'core').mkdir(parents=True)
    (special_root / '_sys' / 'core' / 'version.json').write_text('{"version": "1.0.0"}')
    (special_root / '_sys' / 'core' / 'core_update_helper.ps1').write_text('# dummy ps1')
    
    prebuilt_zip = tmp_path / "prebuilt2.zip"
    with zipfile.ZipFile(prebuilt_zip, 'w') as zf:
        zf.writestr('_sys/core/version.json', '{"version": "9.9.9"}')
        zf.writestr('Engram.exe', 'dummy exe')
        
    import hashlib
    h = hashlib.sha256()
    with open(prebuilt_zip, 'rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    zip_hash = h.hexdigest()

    def mock_run(propose_diff=False):
        return {'artifact_dir': 'mock_dir', 'updates_discovered': [], 'not_checked': [], 'could_not_check': []}
    monkeypatch.setattr(updater.check_tool_updates, 'run', mock_run)
    monkeypatch.setattr(updater, 'check_components', lambda sys_dir: {})
    
    def mock_resolve(*args, **kwargs):
        return {'status': 'ok', 'latest_version': '9.9.9', 'url': 'http://fake', 'checksum_algo': 'sha256', 'checksum_value': zip_hash}
    monkeypatch.setattr(version_resolver, 'resolve_latest', mock_resolve)
    
    monkeypatch.setattr('builtins.input', lambda prompt: 'y')
    monkeypatch.setattr(updater.check_tool_updates, 'apply_proposal', lambda *args, **kwargs: (0, {'applied': True, 'backup_path': 'fake'}))
    
    import core.provisioner as provisioner
    monkeypatch.setattr(provisioner, 'deploy', lambda ctx: {'status': 'success', 'installed': [], 'failed': [], 'deferred': []})
    
    def mock_secure_download(url, dest_path):
        shutil.copyfile(prebuilt_zip, dest_path)
        return {}
    monkeypatch.setattr(provisioner, '_secure_download', mock_secure_download)
    monkeypatch.setattr(updater.check_tool_updates, '_atomic_write_json', lambda *args: None)
    
    popen_called_with = []
    class DummyPopen:
        def __init__(self, args, **kwargs):
            popen_called_with.append(args)
    monkeypatch.setattr(subprocess, 'Popen', DummyPopen)
    
    import core.layout
    monkeypatch.setattr(core.layout, 'INSTALL_ROOT_ENTRIES', ['_sys', 'Engram.exe'])
    
    res = updater.run({'args': []})
    
    assert res['status'] == 'success'
    assert len(popen_called_with) == 1
    args = popen_called_with[0]
    assert "powershell.exe" in args
    assert "-File" in args
    plan = next((special_root / "_sys/data/temp/core-update").glob("*/stage-*/plan.json"))
    payload = json.loads(plan.read_text(encoding="utf-8"))
    assert payload["current_version"] == "1.0.0"
    assert payload["target_version"] == "9.9.9"
def test_updater_core_channel_winget(monkeypatch, capsys, tmp_path):
    import core.updater as updater
    import os
    
    local_appdata = tmp_path / "LocalAppData"
    winget_packages = local_appdata / "Microsoft" / "WinGet" / "Packages"
    engram_root = winget_packages / "greatgc-flow.Engram_1.0.0"
    engram_root.mkdir(parents=True)
    
    monkeypatch.setattr(updater, '_PORTABLE_ROOT', engram_root)
    monkeypatch.setattr(updater, '_SYS_DIR', tmp_path / '_sys')
    monkeypatch.setattr(os, 'environ', {'LOCALAPPDATA': str(local_appdata)})
    
    def mock_run(propose_diff=False):
        return {'artifact_dir': 'mock_dir', 'updates_discovered': [], 'not_checked': [], 'could_not_check': []}
    monkeypatch.setattr(updater.check_tool_updates, 'run', mock_run)
    monkeypatch.setattr(updater, 'check_components', lambda sys_dir: {})
    
    updater.run({'args': []})
    out = capsys.readouterr().out
    assert 'Engram core (managed by WinGet — run winget upgrade greatgc-flow.Engram)' in out


@pytest.mark.parametrize("interruption", [None, "replacing", "mid-copy", "undo-copy",
                                         "end-update", "end-maintenance"])
def test_updater_core_staging_renamed_sys_dir(monkeypatch, capsys, tmp_path, interruption):
    """Core update staging correctly passes sys_dir_name in plan.json for renamed installations."""
    import core.updater as updater
    import core.version_resolver as version_resolver
    import zipfile
    import subprocess
    import shutil

    special_root = tmp_path / "custom_install"
    special_root.mkdir()
    renamed_sys = special_root / "my_runtime"
    version_dir = renamed_sys / "data/temp/core-update/2.0.0"

    monkeypatch.setattr(updater, '_PORTABLE_ROOT', special_root)
    monkeypatch.setattr(updater, '_SYS_DIR', renamed_sys)
    (renamed_sys / 'core').mkdir(parents=True)
    (renamed_sys / 'core' / 'version.json').write_text('{"version": "1.0.0"}')
    installed_helper = renamed_sys / 'core/core_update_helper.ps1'
    installed_helper.write_text('# dummy ps1')
    attempt = version_dir / ("attempt-" + "a" * 16)
    previous_stage = version_dir / attempt.name.replace("attempt-", "stage-", 1)
    previous_helper = previous_stage / installed_helper.name
    pointer = version_dir / "journal.json"
    if interruption == "replacing":
        original = attempt / "backup/my_runtime/core/version.json"
        original.parent.mkdir(parents=True)
        original.write_text('{"version": "1.0.0"}')
        (renamed_sys / "core/version.json").write_text('{"version": "2.0.0"}')
        pending = json.dumps({"status": "REPLACING", "attempt": attempt.name})
        (attempt / "journal.json").write_text(pending)
        pointer.write_text(pending)
        previous_stage.mkdir()
        previous_helper.write_bytes(installed_helper.read_bytes())
    elif interruption:
        import os
        if os.name != "nt":
            pytest.skip("native Windows PowerShell interruption")
        installed_helper.write_bytes((_SYS_DIR / "core" / installed_helper.name).read_bytes())
        initial_helper = installed_helper.read_bytes()
        previous_payload = previous_stage / "staged/_sys/core"
        previous_payload.mkdir(parents=True)
        (previous_payload / "version.json").write_text('{"version": "2.0.0"}')
        candidate_helper = b"# updated helper"
        (previous_payload / installed_helper.name).write_bytes(candidate_helper)
        previous_helper.write_bytes(initial_helper)
        previous_plan = previous_stage / "plan.json"
        previous_plan.write_text(json.dumps({
            "target_dir": str(special_root), "staged_dir": str(previous_stage / "staged"),
            "journal_path": str(pointer), "skip_process_wait": True, "attempt": attempt.name,
            "sys_dir_name": renamed_sys.name, "current_version": "1.0.0", "target_version": "2.0.0",
        }))
        wrapper = previous_stage / "interrupt.ps1"
        wrapper.write_text(r"""
param($Helper, $PlanPath, $Fault)
$plan = Get-Content -LiteralPath $PlanPath -Raw | ConvertFrom-Json
function Copy-Item {
    param($LiteralPath, $Destination, [switch]$Force)
    if (($Fault -eq 'mid-copy' -and $LiteralPath -eq (Join-Path $plan.staged_dir '_sys\core\core_update_helper.ps1')) -or
        ($Fault -eq 'undo-copy' -and $LiteralPath -like '*\backup\*\core\core_update_helper.ps1')) {
        [IO.File]::WriteAllText($Destination, '{')
        [Diagnostics.Process]::GetCurrentProcess().Kill()
    }
    Microsoft.PowerShell.Management\Copy-Item @PSBoundParameters
}
function Set-Content {
    param([Parameter(ValueFromPipeline=$true)]$Value, $LiteralPath, $Encoding)
    process {
        if (($Value | ConvertFrom-Json).status -eq 'COMPLETED') {
            if ($Fault -eq 'undo-copy') { throw 'force rollback after publication' }
            if ($Fault -like 'end-*' -and $LiteralPath -eq "$($plan.journal_path).tmp") {
                [Diagnostics.Process]::GetCurrentProcess().Kill()
            }
        }
        Microsoft.PowerShell.Management\Set-Content -LiteralPath $LiteralPath -Value $Value -Encoding $Encoding
    }
}
& $Helper -PlanPath $PlanPath
""")
        powershell = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File"]
        killed = subprocess.run([*powershell, str(wrapper), str(previous_helper), str(previous_plan),
                                 interruption], capture_output=True, timeout=25)
        assert killed.returncode != 0, killed.stdout + killed.stderr
        assert json.loads(pointer.read_text(encoding="utf-8-sig"))["status"] == (
            "ROLLBACK_IN_PROGRESS" if interruption == "undo-copy" else "REPLACING")
        if interruption == "mid-copy":
            bytes_at_interruption = installed_helper.read_bytes()
            # Also exercise a partial installed helper left by an older publisher.
            installed_helper.write_bytes(b"{")
        elif interruption == "undo-copy":
            assert installed_helper.read_bytes() == candidate_helper
        else:
            assert json.loads((attempt / "journal.json").read_text(encoding="utf-8-sig"))["status"] == "COMPLETED"

    # Release zip has standard _sys internal naming per packaging convention
    prebuilt_zip = tmp_path / "release_v2.zip"
    with zipfile.ZipFile(prebuilt_zip, 'w') as zf:
        zf.writestr('_sys/core/version.json', '{"version": "2.0.0"}')
        zf.writestr('Engram.exe', 'dummy exe')
        if interruption in {"mid-copy", "undo-copy"}:
            zf.writestr('_sys/core/core_update_helper.ps1', candidate_helper)

    import hashlib
    h = hashlib.sha256()
    with open(prebuilt_zip, 'rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    zip_hash = h.hexdigest()

    monkeypatch.setattr(updater.check_tool_updates, 'run', lambda propose_diff=False: {
        'artifact_dir': 'mock_dir', 'updates_discovered': [], 'not_checked': [], 'could_not_check': []
    })
    monkeypatch.setattr(updater, 'check_components', lambda sys_dir: {})
    monkeypatch.setattr(version_resolver, 'resolve_latest', lambda *args, **kwargs: {
        'status': 'ok', 'latest_version': '2.0.0', 'url': 'http://fake/v2.zip',
        'checksum_algo': 'sha256', 'checksum_value': zip_hash
    })
    monkeypatch.setattr('builtins.input', lambda prompt: 'y')
    monkeypatch.setattr(updater.check_tool_updates, 'apply_proposal', lambda *args, **kwargs: (0, {'applied': True}))

    import core.provisioner as provisioner
    monkeypatch.setattr(provisioner, 'deploy', lambda ctx: {'status': 'success', 'installed': [], 'failed': [], 'deferred': []})
    monkeypatch.setattr(provisioner, '_secure_download', lambda url, dest_path: shutil.copyfile(prebuilt_zip, dest_path))
    monkeypatch.setattr(updater.check_tool_updates, '_atomic_write_json', lambda *args: None)

    popen_args = []
    class DummyPopen:
        def __init__(self, args, **kwargs):
            popen_args.append((args, kwargs))

    import core.layout
    monkeypatch.setattr(core.layout, 'INSTALL_ROOT_ENTRIES', ['_sys', 'Engram.exe', 'my_runtime'])

    from core import backups, layout_migration
    if interruption == "end-maintenance":
        layout_migration._cleanup_core_update_staging(renamed_sys, version_dir.parent)
        retained, = [ref for ref in backups.scan(renamed_sys).valid if ref.kind == "core-update"]
        assert json.loads((retained.path / backups.PAYLOAD / "journal.json").read_text(
            encoding="utf-8-sig"))["status"] == "COMPLETED"
        assert not version_dir.exists()
        return

    with monkeypatch.context() as launch:
        launch.setattr(subprocess, 'Popen', DummyPopen)
        res = updater.run({'args': []})
    assert res['status'] == 'success'
    if interruption == "end-update":
        assert not popen_args
        assert json.loads(pointer.read_text(encoding="utf-8-sig"))["status"] == "COMPLETED"
        layout_migration._cleanup_core_update_staging(renamed_sys, version_dir.parent)
        assert not version_dir.exists()
        return
    assert len(popen_args) == 1

    # Verify plan.json contains the custom sys_dir_name
    argv = popen_args[0][0]
    plan_file = Path(argv[argv.index("-PlanPath") + 1])
    assert plan_file.exists()
    plan_data = json.loads(plan_file.read_text(encoding="utf-8"))
    assert plan_data["sys_dir_name"] == "my_runtime"
    assert plan_data["target_dir"] == str(special_root)
    assert plan_data["current_version"] == "1.0.0"
    if interruption == "replacing":
        assert plan_data["attempt"] != attempt.name
        assert (attempt / "journal.json").read_text() == pending
        assert original.read_text() == '{"version": "1.0.0"}'
    elif interruption in {"mid-copy", "undo-copy"}:
        plan_data["skip_process_wait"] = True
        plan_file.write_text(json.dumps(plan_data))
        retry = subprocess.run(argv, capture_output=True, timeout=25)
        assert retry.returncode == 0, retry.stdout + retry.stderr
        if interruption == "mid-copy":
            assert bytes_at_interruption == initial_helper
        assert installed_helper.read_bytes() == candidate_helper
        assert not list(installed_helper.parent.glob(".engram-update-*.tmp"))
        assert json.loads(pointer.read_text(encoding="utf-8-sig"))["status"] == "COMPLETED"


def test_updater_core_staging_renamed_sys_dir_protected_guard(monkeypatch, capsys, tmp_path):
    """Core update staging rejects archives attempting to overwrite protected paths under either _sys or renamed sys."""
    import core.updater as updater
    import core.version_resolver as version_resolver
    import zipfile
    import shutil

    special_root = tmp_path / "custom_install2"
    special_root.mkdir()
    renamed_sys = special_root / "my_runtime"

    monkeypatch.setattr(updater, '_PORTABLE_ROOT', special_root)
    monkeypatch.setattr(updater, '_SYS_DIR', renamed_sys)
    (renamed_sys / 'core').mkdir(parents=True)
    (renamed_sys / 'core' / 'version.json').write_text('{"version": "1.0.0"}')

    # Malicious archive containing a file under my_runtime/env
    malicious_zip = tmp_path / "malicious.zip"
    with zipfile.ZipFile(malicious_zip, 'w') as zf:
        zf.writestr('_sys/core/version.json', '{"version": "2.0.0"}')
        zf.writestr('my_runtime/env/evil.txt', 'evil')
        zf.writestr('Engram.exe', 'dummy exe')

    import hashlib
    h = hashlib.sha256()
    with open(malicious_zip, 'rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    zip_hash = h.hexdigest()

    monkeypatch.setattr(updater.check_tool_updates, 'run', lambda propose_diff=False: {
        'artifact_dir': 'mock_dir', 'updates_discovered': [], 'not_checked': [], 'could_not_check': []
    })
    monkeypatch.setattr(updater, 'check_components', lambda sys_dir: {})
    monkeypatch.setattr(version_resolver, 'resolve_latest', lambda *args, **kwargs: {
        'status': 'ok', 'latest_version': '2.0.0', 'url': 'http://fake/malicious.zip',
        'checksum_algo': 'sha256', 'checksum_value': zip_hash
    })
    monkeypatch.setattr('builtins.input', lambda prompt: 'y')
    monkeypatch.setattr(updater.check_tool_updates, 'apply_proposal', lambda *args, **kwargs: (0, {'applied': True}))

    import core.provisioner as provisioner
    monkeypatch.setattr(provisioner, 'deploy', lambda ctx: {'status': 'success', 'installed': [], 'failed': [], 'deferred': []})
    monkeypatch.setattr(provisioner, '_secure_download', lambda url, dest_path: shutil.copyfile(malicious_zip, dest_path))
    monkeypatch.setattr(updater.check_tool_updates, '_atomic_write_json', lambda *args: None)

    import core.layout
    monkeypatch.setattr(core.layout, 'INSTALL_ROOT_ENTRIES', ['_sys', 'Engram.exe', 'my_runtime'])

    with pytest.raises(SystemExit) as exc:
        updater.run({'args': []})

    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "falls under protected area" in out


def test_updater_fallback_when_section_missing(monkeypatch, capsys):
    """When updates_discovered entries lack 'section', updater falls back to runtimes.json inspection."""
    def mock_run(propose_diff=False, only=None):
        return {
            "artifact_dir": "mock_dir",
            "updates_discovered": [
                {"tool": "ripgrep", "current_version": "1.0", "latest_version": "2.0"}  # NO section key!
            ],
            "not_checked": [],
            "could_not_check": []
        }
    monkeypatch.setattr(check_tool_updates, "run", mock_run)
    monkeypatch.setattr("core.updater.check_components", lambda sys_dir: {})

    res = updater.run({"args": ["--dry-run"]})
    # Must NOT report "Everything Engram can check is up to date."
    assert res.get("status") == "success"
    out = capsys.readouterr().out
    assert "Tools:" in out
    assert "ripgrep" in out


def test_updater_accepts_only_flag(monkeypatch):
    """updater parses --only and passes it down to check_tool_updates.run."""
    captured_only = None
    def mock_run(propose_diff=False, only=None):
        nonlocal captured_only
        captured_only = only
        return {
            "artifact_dir": "mock_dir",
            "updates_discovered": [],
            "not_checked": [],
            "could_not_check": []
        }
    monkeypatch.setattr(check_tool_updates, "run", mock_run)
    monkeypatch.setattr("core.updater.check_components", lambda sys_dir: {})

    res = updater.run({"args": ["--only", "ripgrep", "bat"]})
    assert res.get("status") == "success"
    assert captured_only == ["ripgrep", "bat"]


def test_updater_only_comma_separated_normalization(monkeypatch):
    """updater normalizes comma-separated --only arguments."""
    captured_only = None
    def mock_run(propose_diff=False, only=None):
        nonlocal captured_only
        captured_only = only
        return {"artifact_dir": "mock_dir", "updates_discovered": []}
    monkeypatch.setattr(check_tool_updates, "run", mock_run)
    monkeypatch.setattr("core.updater.check_components", lambda sys_dir: {})

    res = updater.run({"args": ["--only", "ripgrep,bat", "fd"]})
    assert res.get("status") == "success"
    assert captured_only == ["ripgrep", "bat", "fd"]


def test_updater_only_unknown_name_exits_2(capsys):
    """An unknown component name in --only fails with exit_code 2 before any network calls."""
    res = updater.run({"args": ["--only", "completely_unknown_xyz"]})
    assert res.get("status") == "failed"
    assert res.get("exit_code") == 2
    assert "Unknown component in --only" in res.get("detail", "")
    out = capsys.readouterr().out
    assert "[Error] Unknown component: completely_unknown_xyz" in out


def test_updater_only_excludes_core_when_not_requested(monkeypatch, capsys):
    """When --only is passed and does NOT contain engram/core, core discovery is skipped."""
    mock_run = lambda propose_diff=False, only=None: {
        "artifact_dir": "mock_dir",
        "updates_discovered": [{"tool": "ripgrep", "section": "tools", "current_version": "1.0", "latest_version": "2.0"}],
    }
    monkeypatch.setattr(check_tool_updates, "run", mock_run)
    monkeypatch.setattr("core.updater.check_components", lambda sys_dir: {})

    core_resolved = False
    import core.version_resolver as vr
    def mock_resolve(tool_name, **kwargs):
        nonlocal core_resolved
        if tool_name == "Engram core":
            core_resolved = True
        return {"status": "ok", "latest_version": "99.0"}
    monkeypatch.setattr(vr, "resolve_latest", mock_resolve)

    res = updater.run({"args": ["--only", "ripgrep", "--dry-run"]})
    assert res.get("status") == "success"
    assert core_resolved is False
    out = capsys.readouterr().out
    assert "Engram core" not in out


def test_updater_only_filters_repairs_needed(monkeypatch, capsys):
    """When --only is passed, repairs_needed only keeps components that were requested."""
    mock_run = lambda propose_diff=False, only=None: {
        "artifact_dir": "mock_dir",
        "updates_discovered": [],
    }
    monkeypatch.setattr(check_tool_updates, "run", mock_run)
    # Simulate missing components
    monkeypatch.setattr("core.updater.check_components", lambda sys_dir: {"missing": ["tool/ripgrep", "tool/bat", "runtime/python"]})

    res = updater.run({"args": ["--only", "ripgrep", "--dry-run"]})
    assert res.get("status") == "success"
    out = capsys.readouterr().out
    assert "Repairs" in out
    assert "tool/ripgrep" in out
    assert "tool/bat" not in out
    assert "runtime/python" not in out


def test_updater_unknown_category_fallback_skipped(monkeypatch, capsys):
    """Updates with missing section and unknown name are warned and skipped."""
    mock_run = lambda propose_diff=False, only=None: {
        "artifact_dir": "mock_dir",
        "updates_discovered": [{"tool": "mysterious_mystery_tool", "current_version": "1.0", "latest_version": "2.0"}],
    }
    monkeypatch.setattr(check_tool_updates, "run", mock_run)
    monkeypatch.setattr("core.updater.check_components", lambda sys_dir: {})

    res = updater.run({"args": ["--dry-run"]})
    assert res.get("status") == "success"
    out = capsys.readouterr().out
    assert "Unknown component section" in out
    assert "mysterious_mystery_tool" in out


def test_updater_only_alias_repair_codex(monkeypatch, capsys):
    """When --only cx is passed, missing tool/codex is recognized and retained as a repair target."""
    mock_run = lambda propose_diff=False, only=None: {
        "artifact_dir": "mock_dir",
        "updates_discovered": [],
    }
    monkeypatch.setattr(check_tool_updates, "run", mock_run)
    monkeypatch.setattr("core.updater.check_components", lambda sys_dir: {"missing": ["tool/codex", "tool/bat"]})

    res = updater.run({"args": ["--only", "cx", "--dry-run"]})
    assert res.get("status") == "success"
    out = capsys.readouterr().out
    assert "Repairs" in out
    assert "tool/codex" in out
    assert "tool/bat" not in out


def test_updater_core_update_display_renders_engram_core_not_none(tmp_path, monkeypatch, capsys):
    """Core update display rendering must show 'Engram core:' and never 'None:'."""
    mock_run = lambda propose_diff=False, only=None: {
        "artifact_dir": "mock_dir",
        "updates_discovered": [],
    }
    monkeypatch.setattr(check_tool_updates, "run", mock_run)
    monkeypatch.setattr("core.updater.check_components", lambda sys_dir: {})

    # Mock core discovery returning a newer version in a non-git installation
    from core import version_resolver
    monkeypatch.setattr("core.updater._PORTABLE_ROOT", tmp_path / "mock_install")
    monkeypatch.setattr(
        version_resolver,
        "resolve_latest",
        lambda **kwargs: {
            "status": "ok",
            "latest_version": "99.0.0",
            "url": "https://example.com/Engram.zip",
            "checksum_algo": "sha256",
            "checksum_value": "abc"
        }
    )

    res = updater.run({"args": ["--dry-run"]})
    assert res.get("status") == "success"
    out = capsys.readouterr().out
    assert "Engram core:" in out
    assert "Engram core: 3." in out or "Engram core:" in out
    assert "None:" not in out


def test_updater_invalid_section_and_non_dict_update_handling(monkeypatch, capsys):
    """Updates with explicit invalid section or non-dict items are cleanly handled without crashing."""
    mock_run = lambda propose_diff=False, only=None: {
        "artifact_dir": "mock_dir",
        "updates_discovered": [
            "not-a-dict-string",
            {"tool": "ripgrep", "section": "invalid_section_foo", "current_version": "1.0", "latest_version": "2.0"},
            {"tool": "completely_bogus", "section": "invalid_section_bar", "current_version": "1.0", "latest_version": "2.0"},
        ],
    }
    monkeypatch.setattr(check_tool_updates, "run", mock_run)
    monkeypatch.setattr("core.updater.check_components", lambda sys_dir: {})

    res = updater.run({"args": ["--dry-run"]})
    assert res.get("status") == "success"
    out = capsys.readouterr().out
    assert "Malformed update item in payload" in out
    assert "Unknown component section 'invalid_section_bar'" in out
    # ripgrep was recognized via tools fallback despite invalid section
    assert "ripgrep: 1.0 -> 2.0" in out


def test_updater_reverts_failed_and_deferred_dict_components(tmp_path, monkeypatch, capsys):
    """When deploy returns failed/deferred items as dicts, updater safely parses component names
    and reverts runtimes.json without raising TypeError (unhashable type: 'dict')."""
    sys_dir = tmp_path / "_sys"
    sys_dir.mkdir(parents=True)
    monkeypatch.setattr(updater, "_SYS_DIR", sys_dir)

    backup_runtimes = {
        "tools": {"gh": {"version": "2.96.0"}}
    }
    live_runtimes = {
        "tools": {"gh": {"version": "2.101.0"}, "ripgrep": {"version": "14.1.0"}}
    }
    live_file = sys_dir / "runtimes.json"
    live_file.write_text(json.dumps(backup_runtimes), encoding="utf-8")
    monkeypatch.setattr(check_tool_updates, "RUNTIMES_PATH", live_file)
    monkeypatch.setattr(check_tool_updates, "CATALOG_PATH", sys_dir / "tool-catalog.v1.json")
    monkeypatch.setattr(check_tool_updates, "ARCHIVE_ROOT", tmp_path / "archive")

    payload = {
        "base_sha256": hashlib.sha256(live_file.read_bytes()).hexdigest(),
        "updates_discovered": [{"tool": "gh", "section": "tools", "current_version": "2.96.0", "latest_version": "2.101.0"}],
        "not_checked": [],
    }
    artifact = check_tool_updates.write_proposal_artifacts(payload, backup_runtimes, live_runtimes, {}, {})
    monkeypatch.setattr(check_tool_updates, "run", lambda **kwargs: {**payload, "artifact_dir": str(artifact)})
    monkeypatch.setattr("core.updater.check_components", lambda s: {})

    import core.provisioner as provisioner
    deploy_result = {
        "status": "incomplete",
        "installed": [],
        "failed": [{"component": "gh", "status": "error", "detail": "Swap to active failed"}],
        "deferred": [],
    }
    monkeypatch.setattr(provisioner, "deploy", lambda ctx: deploy_result)

    with pytest.raises(SystemExit) as exc:
        updater.run({"args": ["--yes"]})
    assert exc.value.code == 1

    # Verify runtimes.json was reverted back to 2.96.0 for gh
    reverted_runtimes = json.loads(live_file.read_text(encoding="utf-8"))
    assert reverted_runtimes["tools"]["gh"]["version"] == "2.96.0"
    assert reverted_runtimes["tools"]["ripgrep"]["version"] == "14.1.0"

    out = capsys.readouterr().out
    assert "Reverting 1 failed/deferred component(s)..." in out
    assert "Failed to revert runtimes.json: cannot use 'dict'" not in out


@pytest.mark.parametrize("flag", ["--help", "-h", "/?"])
def test_updater_help_flag_prints_help_and_returns_success(flag, capsys):
    """--help/-h/-? must show full usage without failing the dispatch pipeline
    (argparse's own exit(0) was previously swallowed into status='failed')."""
    res = updater.run({"args": [flag]})
    assert res.get("status") == "success"
    out = capsys.readouterr().out
    assert "--allow-major-runtime-upgrade" in out
    assert "--only" in out
    assert "Examples:" in out





@pytest.mark.parametrize("source,latest,checked_at", [
    ("cache_ttl", "1.0.0", "2026-10-31T00:00:00Z"),
    ("cache_ttl", "99.0.0", "2026-10-31T00:00:00Z"),
    ("github_api", "99.0.0", None),
    ("cache_ttl", "1.0.0", None),
])
def test_core_discovery_cache_visibility(latest_node, monkeypatch, capsys, source, latest, checked_at):
    from core import version_resolver
    from core import version
    monkeypatch.setattr(version, "load_version_info", lambda *a: {"version": "1.0.0"})
    real = version_resolver.resolve_latest

    def fake(*args, **kwargs):
        if kwargs.get("provider") == "engram_release":
            result = {"status": "ok", "provider": "engram_release", "latest_version": latest,
                    "url": "https://example.test/e.zip", "checksum_algo": "sha256",
                    "checksum_value": "abc", "source": source}
            if checked_at is not None:
                result["checked_at"] = checked_at
            return result
        return real(*args, **kwargs)

    monkeypatch.setattr(version_resolver, "resolve_latest", fake)
    result = updater.run({"args": ["--dry-run", "--only", "core"]})
    assert result["status"] == "success"
    out = capsys.readouterr().out
    assert ("-> 99.0.0" in out) is (latest == "99.0.0")
    expected = (f"Core discovery: cached ({checked_at or 'unknown'}); "
                "run 'engram update --refresh' to check for newer.")
    if source == "cache_ttl":
        assert out.splitlines().count(expected) == 1
        assert out.count("engram update --refresh") == 1
    else:
        assert "Core discovery: cached" not in out
        assert "engram update --refresh" not in out
    assert "cached result, up to 4 h old" not in out


def test_reconcile_old_live_declaration_adds_managed_tools(tmp_path):
    from core import layout_migration
    shipped = json.loads((_SYS_DIR / "defaults/runtimes.json").read_text(encoding="utf-8"))
    names = {"exiftool", "yq", "sd", "hyperfine", "dust", "ouch"}
    assert names <= shipped["tools"].keys()
    import copy
    old = copy.deepcopy(shipped)
    for name in names:
        old["tools"].pop(name)
    sd = tmp_path / "_sys"
    (sd / "defaults").mkdir(parents=True)
    (sd / "data/state/defaults-base").mkdir(parents=True)
    (sd / "defaults/runtimes.json").write_text(json.dumps(shipped), encoding="utf-8")
    (sd / "data/state/defaults-base/runtimes.json").write_text(json.dumps(old), encoding="utf-8")
    old["tools"]["jq"]["version"] = "local-pin"
    (sd / "runtimes.json").write_text(json.dumps(old), encoding="utf-8")
    # Exercise the actual migrate-layout reconciliation entrypoint, not a merge mock.
    assert layout_migration.run_pipeline({"base_dir": tmp_path, "sys_dir": sd, "args": []})["status"] == "ok"
    live = json.loads((sd / "runtimes.json").read_text(encoding="utf-8"))
    assert names <= live["tools"].keys()
    for name in names:
        assert live["tools"][name] == shipped["tools"][name]
    assert live["tools"]["jq"]["version"] == "local-pin"
    assert layout_migration.run_pipeline({"base_dir": tmp_path, "sys_dir": sd, "args": []})["status"] == "ok"
    assert json.loads((sd / "runtimes.json").read_text(encoding="utf-8")) == live


@pytest.mark.parametrize("reason,exit_code", [("manual", 0), ("rate limited", 1)])
def test_update_check_manual_pin_is_advisory(tmp_path, monkeypatch, capsys, reason, exit_code):
    sd = tmp_path / "_sys"
    sd.mkdir()
    (sd / "runtimes.json").write_text(json.dumps({"tools": {"exiftool": {
        "version": "13.59", "discovery_provider": "manual"}}}), encoding="utf-8")
    monkeypatch.setattr(updater, "_SYS_DIR", sd)
    monkeypatch.setattr(updater, "check_components", lambda *a: {})
    monkeypatch.setattr(check_tool_updates, "run", lambda **kw: {
        "artifact_dir": "mock", "updates_discovered": [],
        "not_checked": [{"component": "exiftool", "reason": reason}]})
    with pytest.raises(SystemExit) as exc:
        updater.run({"args": ["--check", "--only", "exiftool"]})
    assert exc.value.code == exit_code
    assert "exiftool" in capsys.readouterr().out


@pytest.fixture
def default_tools_advisory_env(tmp_path, monkeypatch):
    from core import version_resolver
    sd = tmp_path / "_sys"
    (sd / "defaults").mkdir(parents=True)
    (sd / "core").mkdir()
    (sd / "core/version.json").write_text('{"version": "1.0.0"}', encoding="utf-8")
    live = {"tools": {"jq": {"version": "1.0.0", "url": "https://example.test/jq.exe",
        "discovery_provider": "github_releases", "discovery_id": "org/jq"}}}
    (sd / "runtimes.json").write_text(json.dumps(live), encoding="utf-8")
    monkeypatch.setattr(updater, "_SYS_DIR", sd)
    monkeypatch.setattr(updater, "_PORTABLE_ROOT", tmp_path)
    monkeypatch.setattr(updater, "check_components", lambda *a: {})
    monkeypatch.setattr(check_tool_updates, "RUNTIMES_PATH", sd / "runtimes.json")
    monkeypatch.setattr(check_tool_updates, "CATALOG_PATH", sd / "tool-catalog.v1.json")
    monkeypatch.setattr(check_tool_updates, "ARCHIVE_ROOT", sd / "data/tool-updates")
    monkeypatch.setattr(check_tool_updates, "DISCOVERY_CACHE_PATH", sd / "data/cache.json")
    def current_release(**kwargs):
        return {"status": "ok", "latest_version": kwargs["current_version"],
                "url": "https://example.test/jq.exe"}
    monkeypatch.setattr(version_resolver, "resolve_latest", current_release)
    monkeypatch.setattr(check_tool_updates.version_resolver, "resolve_latest", current_release)
    monkeypatch.setattr(check_tool_updates, "apply_proposal", lambda *a, **kw:
                        pytest.fail("advisory must not apply a proposal"))
    return sd, live


@pytest.mark.parametrize("flags", [[], ["--check"], ["--dry-run"]])
def test_new_default_tools_advisory_preserves_results_and_proposals(default_tools_advisory_env, capsys, flags):
    sd, live = default_tools_advisory_env
    def invoke():
        try:
            return updater.run({"args": flags})
        except SystemExit as exc:
            return {"exit_code": exc.code}
    before = (sd / "runtimes.json").read_bytes()
    baseline = invoke()
    capsys.readouterr()
    shipped = {"tools": {"zeta": {}, "jq": {}, "alpha": {}}}
    defaults_path = sd / "defaults/runtimes.json"
    defaults_path.write_text(json.dumps(shipped), encoding="utf-8")
    defaults_before = defaults_path.read_bytes()
    assert invoke() == baseline
    assert ("2 default tool(s) not in your declaration: alpha, zeta. "
            f"Run '{updater._MIGRATE_LAYOUT_COMMAND}', then 'engram update' to adopt them."
            in capsys.readouterr().out)
    assert (sd / "runtimes.json").read_bytes() == before
    assert defaults_path.read_bytes() == defaults_before
    proposals = list((sd / "data/tool-updates").rglob("runtimes.proposed.json"))
    assert proposals
    assert all(json.loads(p.read_text(encoding="utf-8")) == live for p in proposals)


def test_unchanged_repair_confirmation_shows_and_rechecks_consumer(default_tools_advisory_env, monkeypatch, capsys):
    root, _ = default_tools_advisory_env
    monkeypatch.setattr(updater, "check_components", lambda *a: {"missing": ["tool/jq"]})
    path = root / "data/state/tool-consumers.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"Original":{"jq@shared":{"tell_first":true}}}')
    preview = []

    def confirm(prompt):
        preview.append(capsys.readouterr().out)
        path.write_text('{"Later":{"jq@shared":{"tell_first":true}}}')
        return "y"

    monkeypatch.setattr("builtins.input", confirm)
    result = updater.run({"args": ["--only", "jq"]})
    assert result["status"] == "failed"
    assert "Original" in preview[0] and "tell_first" in preview[0]


def test_advised_migration_command_is_dispatchable():
    import importlib
    import re

    entrypoint, verb = updater._MIGRATE_LAYOUT_COMMAND.split()
    root = _SYS_DIR.parent
    batch = root.joinpath(*entrypoint.split("\\")).read_text(encoding="utf-8")
    assert '"%PY%" "%SYS_DIR%\\core\\dispatcher.py" %*' in batch
    registry = json.loads((_SYS_DIR / "dispatch.json").read_text(encoding="utf-8"))
    pipeline = registry["pipelines"][verb]
    assert pipeline
    for op_id in pipeline:
        operation = registry["operations"][op_id]
        module = importlib.import_module(operation["module"])
        assert callable(getattr(module, operation.get("method", "main")))

    # engram.cmd accepts only explicit SUBCMD routes before cmd_unknown.
    cli = (root / "engram.cmd").read_text(encoding="utf-8")
    routes = re.findall(r'if /i "%SUBCMD%"=="([^"]+)" goto :', cli)
    assert "update" in routes
    assert verb not in routes
    assert 'goto :cmd_unknown' in cli


@pytest.mark.parametrize("filename", ["README.md", "CHANGELOG.md"])
def test_documented_migration_command(filename):
    text = (_SYS_DIR.parent / filename).read_text(encoding="utf-8")
    assert "engram migrate-layout" not in text
    assert updater._MIGRATE_LAYOUT_COMMAND in text


@pytest.mark.parametrize("case", ["equal", "fallback", "only", "missing", "invalid", "unreadable", "wrong_shape"])
def test_new_default_tools_advisory_suppression(default_tools_advisory_env, monkeypatch, capsys, case):
    sd, live = default_tools_advisory_env
    path = sd / "defaults/runtimes.json"
    path.write_text(json.dumps(live if case in {"equal", "fallback"} else
                               {"tools": {"jq": {}, "alpha": {}}}), encoding="utf-8")
    flags = []
    if case == "fallback":
        (sd / "runtimes.json").unlink()
    elif case == "only":
        flags = ["--only", "jq"]
    elif case == "missing":
        path.unlink()
    elif case == "invalid":
        path.write_text("{invalid", encoding="utf-8")
    elif case == "wrong_shape":
        path.write_text("[]", encoding="utf-8")
    elif case == "unreadable":
        real_read = Path.read_text
        def read_text(p, *a, **kw):
            if p == path:
                raise PermissionError("test unreadable shipped defaults")
            return real_read(p, *a, **kw)
        monkeypatch.setattr(Path, "read_text", read_text)
    assert updater.run({"args": flags}) == {"status": "success", "detail": "No updates discovered"}
    assert "not in your declaration" not in capsys.readouterr().out


def test_new_default_tools_advisory_in_actionable_dry_run(default_tools_advisory_env, monkeypatch, capsys):
    sd, _ = default_tools_advisory_env
    (sd / "defaults/runtimes.json").write_text(json.dumps({"tools": {"new-tool": {}}}), encoding="utf-8")
    original = check_tool_updates.version_resolver.resolve_latest
    def latest(**kwargs):
        if kwargs["tool_name"] == "jq":
            return {"status": "ok", "latest_version": "2.0.0", "url": "https://example.test/new.exe"}
        return original(**kwargs)
    monkeypatch.setattr(check_tool_updates.version_resolver, "resolve_latest", latest)
    assert updater.run({"args": ["--dry-run"]}) == {"status": "success", "detail": "Dry run complete"}
    output = capsys.readouterr().out
    assert "1 default tool(s) not in your declaration: new-tool." in output
    assert "Dry run complete" in output


def test_update_discovery_internal_typeerror_is_not_retried(monkeypatch, tmp_path):
    """An exception inside discovery must not silently remove requested guards."""
    monkeypatch.setattr(updater, "_SYS_DIR", tmp_path)
    calls = []

    def broken_discovery(**kwargs):
        calls.append(dict(kwargs))
        raise TypeError("internal parser defect")

    monkeypatch.setattr(check_tool_updates, "run", broken_discovery)
    result = updater.run({"args": ["--only", "core", "--refresh",
                                   "--allow-major-runtime-upgrade", "--dry-run"]})
    assert result["status"] == "failed"
    assert "internal parser defect" in result["detail"]
    assert len(calls) == 1
    assert calls[0]["force_refresh"] is True
    assert calls[0]["allow_major_runtime_upgrade"] is True
    assert calls[0]["only"] == ["core"]


def test_update_discovery_unsupported_requested_flag_fails_before_invocation(
    monkeypatch, tmp_path
):
    """Legacy discoverers may omit default-false flags, not user-requested flags."""
    monkeypatch.setattr(updater, "_SYS_DIR", tmp_path)
    calls = []

    def old_discovery(propose_diff=False):
        calls.append(propose_diff)
        return {"artifact_dir": "mock", "updates_discovered": []}

    monkeypatch.setattr(check_tool_updates, "run", old_discovery)
    result = updater.run({"args": ["--refresh", "--dry-run"]})
    assert result["status"] == "failed"
    assert "force_refresh" in result["detail"]
    assert calls == []


def test_update_discovery_old_default_signature_is_supported(monkeypatch, tmp_path):
    """Do not break older injected no-option discoverers when no guard requested."""
    monkeypatch.setattr(updater, "_SYS_DIR", tmp_path)
    monkeypatch.setattr(updater, "check_components", lambda *args: {})
    calls = []

    def old_discovery(propose_diff=False):
        calls.append(propose_diff)
        return {"artifact_dir": "mock", "updates_discovered": [], "not_checked": []}

    monkeypatch.setattr(check_tool_updates, "run", old_discovery)
    result = updater.run({"args": ["--dry-run"]})
    assert result["status"] == "success"
    assert calls == [True]
