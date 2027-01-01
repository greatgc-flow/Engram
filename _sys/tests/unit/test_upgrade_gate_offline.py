"""Offline upgrade gate unit tests exercising candidate transport seam and rollback.

Covers EN-GAP-P1-003 STEP 1 of 2:
- Local candidate release ZIP transport seam (version_resolver, _secure_download)
- Offline staging and validation of release archives
- Detached helper replacement handoff with process-wait stubbed
- Preservation of user data inventory (.engram files incl. binary/Unicode)
- Verification that installed version == candidate on success
- Deterministic replacement failure leading to FAILED_ROLLED_BACK with baseline bytes restored
"""
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import subprocess
import textwrap
import zipfile
import urllib.error
from io import BytesIO
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
import pytest

from _sys.core.root import find_root

_SYS_DIR = find_root(__file__)
if str(_SYS_DIR) not in sys.path:
    sys.path.insert(0, str(_SYS_DIR))
if str(_SYS_DIR / "core") not in sys.path:
    sys.path.insert(0, str(_SYS_DIR / "core"))

from core import env_manifest, provisioner, updater, version_resolver
from checks import check_tool_updates
from tools.release_gate import upgrade_harness
from tools.release_gate.install_inventory import write_handoff



def _fixture_handoff(core_update, sys_dir, target_dir, parent_pid=999999):
    """Helper-only fixture; public updater integration is tested separately below."""
    temp = sys_dir / "data/temp/core-update" / core_update["latest_version"]
    temp.mkdir(parents=True)
    staged = temp / "staged"
    updater._download_and_stage_core_update(core_update["url"], core_update["checksum_value"], temp / "update.zip", staged)
    helper = temp / "core_update_helper.ps1"
    shutil.copyfile(sys_dir / "core/core_update_helper.ps1", helper)
    journal = temp / "journal.json"
    plan = temp / "plan.json"
    plan.write_text(json.dumps({"target_dir": str(target_dir), "staged_dir": str(staged),
        "backup_dir": str(temp / "backup"), "journal_path": str(journal),
        "parent_pid": parent_pid, "sys_dir_name": sys_dir.name}), encoding="utf-8")
    return {"process": provisioner._launch_detached_powershell_helper(helper, plan, temp), "journal_path": journal}

_take_inventory = upgrade_harness.take_inventory
_assert_inventory_identical = upgrade_harness.assert_inventory_identical
_seed_user_data = upgrade_harness.seed_user_data


def test_public_update_reads_each_stable_journal_once(tmp_path, monkeypatch):
    journal = tmp_path / "_sys/data/temp/core-update/3.13.3/journal.json"
    journal.parent.mkdir(parents=True)
    clock = 0.0
    reads = []
    read_text = Path.read_text

    def publish(content, mtime):
        journal.write_text(content, encoding="utf-8")
        os.utime(journal, (mtime, mtime))

    def run(*args, **kwargs):
        publish('{"status": "PREPARING"}', 1_800_000_000)
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    def sleep(seconds):
        nonlocal clock
        clock = round(clock + seconds, 1)
        if clock == 1:
            # The size changes even though the timestamp does not.
            publish('{"status": "IN_PROGRESS"}', 1_800_000_000)
        elif clock == 6:
            # The timestamp changes but the padded journal has the same size.
            publish('{"status": "COMPLETED"}  ', 1_800_000_001)

    def read(path, *args, **kwargs):
        if path == journal:
            reads.append(clock)
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(upgrade_harness.subprocess, "run", run)
    monkeypatch.setattr(upgrade_harness.time, "monotonic", lambda: clock)
    monkeypatch.setattr(upgrade_harness.time, "sleep", sleep)
    monkeypatch.setattr(Path, "read_text", read)
    upgrade_harness.public_update(tmp_path, tmp_path / "_sys", tmp_path / "fault", {}, "3.13.3", "COMPLETED")
    assert reads == [3.0, 8.0]


def test_public_update_reports_bounded_legacy_rollback_evidence(tmp_path, monkeypatch):
    receipt = tmp_path / "_sys/data/temp/core-update/3.11.14/journal.json"
    receipt.parent.mkdir(parents=True)
    output = "stale line\n" * 20 + "handoff\n" + "x" * 5000 + "\nFile busy: C:\\Users\\Private Person\\Engram.exe"

    def run(*args, **kwargs):
        receipt.write_text(json.dumps({"status": "FAILED_ROLLED_BACK", "created_files": ["private/name"]}))
        return SimpleNamespace(stdout=output, stderr="Reported on stderr", returncode=0)
    monkeypatch.setattr(upgrade_harness.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="FAILED_ROLLED_BACK") as exc:
        upgrade_harness.public_update(tmp_path, tmp_path / "_sys", tmp_path / "fault", {}, "3.11.14", "COMPLETED")
    detail = str(exc.value)
    assert "created_files=1" in detail and "File busy: <path>" in detail and "Reported on stderr" in detail
    assert "Private Person" not in detail and "private/name" not in detail and "stale line" not in detail
    assert len(detail) < 1000


@pytest.mark.parametrize(("mode", "read_state", "last_state"), [
    ("missing", "missing", "status=unknown phase=unknown code=unknown"),
    ("unreadable", "unreadable", "status=unknown phase=unknown code=unknown"),
    ("not-json", "not_json", "status=unknown phase=unknown code=unknown"),
    ("array", "not_object", "status=unknown phase=unknown code=unknown"),
    ("legacy", "read", "status=IN_PROGRESS phase=unknown code=unknown"),
    ("later-unreadable", "unreadable", "status=ROLLBACK_IN_PROGRESS phase=replace code=-2147024864"),
    ("unknown-text", "read", "status=unknown phase=unknown code=unknown"),
    ("unknown-code", "read", "status=PREPARING phase=unknown code=unknown"),
])
def test_public_update_reports_journal_diagnostics(tmp_path, monkeypatch, mode, read_state, last_state):
    journal = tmp_path / "_sys/data/temp/core-update/3.13.3/journal.json"
    fault = tmp_path / "replacement.ps1"
    changed = 1_800_000_000
    clock = 0.0
    payloads = {
        "not-json": "{Example Person",
        "array": '["Example Person"]',
        "legacy": '{"status": "IN_PROGRESS"}',
        "later-unreadable": json.dumps({"status": "ROLLBACK_IN_PROGRESS", "failure_phase": "replace",
                                        "failure_code": -2147024864}),
        "unknown-text": json.dumps(dict.fromkeys(("status", "failure_phase", "failure_code"), "Example Person")),
        "unknown-code": '{"status": "PREPARING", "failure_code": 12345}',
    }

    def run(*args, **kwargs):
        if mode != "missing":
            journal.parent.mkdir(parents=True)
            journal.write_text(payloads.get(mode, "{}"), encoding="utf-8")
            os.utime(journal, (changed, changed))
        if mode == "legacy":
            backup = journal.parent / "backup"
            backup.mkdir()
            (backup / "old.file").touch()
            (journal.parent / "update.zip").touch()
        return SimpleNamespace(stdout="Example Person", stderr=str(fault), returncode=0)

    def sleep(seconds):
        nonlocal clock
        clock += seconds
        if mode == "array" and clock > 4:
            journal.write_text('{"status": "COMPLETED"}', encoding="utf-8")
        if mode == "later-unreadable" and 4 <= clock < 4.1:
            os.utime(journal, (changed + 4, changed + 4))

    read_text = Path.read_text

    def read(path, *args, **kwargs):
        if path == journal and (mode == "unreadable" or (mode == "later-unreadable" and clock >= 4)):
            raise PermissionError("Example Person")
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr("time.monotonic", lambda: clock)
    monkeypatch.setattr("time.sleep", sleep)
    monkeypatch.setattr("time.time", lambda: changed + clock)
    monkeypatch.setattr(upgrade_harness.subprocess, "run", run)
    monkeypatch.setattr(Path, "read_text", read)
    exception = AttributeError if mode == "array" else RuntimeError
    with pytest.raises(exception) as exc:
        upgrade_harness.public_update(tmp_path, tmp_path / "_sys", fault, {}, "3.13.3", "COMPLETED",
                                      scenario="customised")
    detail = str(exc.value)
    assert "scenario=customised expected=COMPLETED" in detail
    assert f"journal_read={read_state}" in detail
    assert last_state in detail
    # Only the updater's own last console lines are shown, and only when it started no update.
    assert ("Example Person" in detail) == (mode == "missing") and str(tmp_path) not in detail
    if mode == "legacy":
        assert "backup_files=1 scratch_files=2" in detail
    deadline = {"missing": 3, "array": 2}.get(mode, 120)
    assert deadline <= clock < deadline + 0.1
    age = deadline - 4 if mode == "later-unreadable" else deadline
    assert f"age={'unknown' if mode == 'missing' else f'{age}s'}" in detail


@pytest.mark.skipif(os.name != "nt", reason="native historical Windows updater")
def test_v31113_updater_accepts_pack_free_candidate_and_preserves_installed_packages(tmp_path):
    from tools.winget.build_package import create_portable_archive

    historical = "c10e71c173982d8aac3c0565b1b16a6ab513a782"
    check = subprocess.run(["git", "rev-parse", "v3.11.13^{commit}"], cwd=_SYS_DIR.parent,
                           capture_output=True, check=True, text=True)
    assert check.stdout.strip() == historical
    portable_paths = ("Engram.exe", "engram.cmd", "LICENSE", "README.md", "_sys/core", "_sys/checks",
                      "_sys/cli", "_sys/config", "_sys/defaults", "_sys/context_menu.json",
                      "_sys/dispatch.json", "_sys/env.json", "_sys/extensions", "_sys/git-config",
                      "_sys/limitations.json", "_sys/local.config.bat.template", "_sys/start.bat")
    target, source = tmp_path / "portable baseline", tmp_path / "candidate source"
    baseline = tmp_path / "baseline.zip"
    for root, revision in ((target, historical), (source, "HEAD")):
        archive = subprocess.check_output(["git", "archive", "--format=zip", revision, "--", *portable_paths],
                                          cwd=_SYS_DIR.parent, timeout=45)
        if root == target:
            baseline.write_bytes(archive)
        with zipfile.ZipFile(BytesIO(archive)) as tracked:
            tracked.extractall(root)
    version_path = source / "_sys/core/version.json"
    version = json.loads(version_path.read_text(encoding="utf-8"))
    version["version"] = "3.11.14"  # fixture version above the tagged baseline
    version_path.write_text(json.dumps(version), encoding="utf-8")
    markers = ("_sys/AI/data/config.json", "_sys/ContentFlow/workspaces/local.db",
               "_sys/packages/gamma/data/retained.txt", "_sys/env/python-versions/test/python.exe",
               "_sys/env/python/legacy.exe", "_sys/data/state/package-registry.json",
               "_sys/data/state/fixture-packs/gamma/package.json", ".engram/owner.txt", "workspace/notes.txt")
    for root, label in ((target, b"installed"), (source, b"source-only")):
        for name in markers:
            marker = root / name
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_bytes(label + b" " + name.encode("ascii"))

    candidate, digest, _, _ = create_portable_archive(source, tmp_path / "out", "3.11.14")
    needles = [b"source-only " + name.encode("ascii") for name in markers]
    with zipfile.ZipFile(candidate) as bundle:
        assert not set(markers).intersection(bundle.namelist())
        for member in bundle.namelist():
            payload = bundle.read(member)
            assert not any(needle in payload for needle in needles)
    identity = tmp_path / "candidate.json"
    identity.write_text(json.dumps({"tag": "fixture-3.11.14",
                                   "candidate_sha256s": {candidate.name: digest}}), encoding="utf-8")
    before = {name: hashlib.sha256((target / name).read_bytes()).hexdigest() for name in markers}
    receipt = upgrade_harness.run_upgrade_gate(
        target, candidate, identity, "v3.11.13", baseline_zip=baseline,
        baseline_sha=hashlib.sha256(baseline.read_bytes()).hexdigest())
    assert receipt["updater_source"] == "previous"
    assert receipt["scenarios"] == {"upgrade": "PASS", "rollback": "PASS"}
    after = {name: hashlib.sha256((target / name).read_bytes()).hexdigest() for name in markers}
    _assert_inventory_identical(before, after)
    assert hashlib.sha256((target / "_sys/core/core_update_helper.ps1").read_bytes()).hexdigest() == (
        hashlib.sha256((source / "_sys/core/core_update_helper.ps1").read_bytes()).hexdigest())
    print(json.dumps({"historical_commit": historical, "fixture_version": "3.11.14",
                      "candidate_sha256": digest, "preserved_files": len(after), **receipt["scenarios"]}))


def _build_fixture_zip(
    zip_path: Path,
    version: str,
    exe_bytes: bytes,
    app_bytes: bytes,
    extra_files: dict[str, bytes] | None = None,
) -> str:
    """Create a minimal release ZIP and return its SHA-256."""
    version_json = json.dumps({"version": version}, indent=2).encode("utf-8")
    readme_bytes = f"# Engram v{version}\n".encode("utf-8")

    manifest_map = {
        "_sys/core/version.json": hashlib.sha256(version_json).hexdigest().upper(),
        "_sys/core/app.py": hashlib.sha256(app_bytes).hexdigest().upper(),
    }
    if extra_files:
        for p, b in extra_files.items():
            manifest_map[p] = hashlib.sha256(b).hexdigest().upper()

    manifest_bytes = json.dumps({"files": manifest_map}, indent=2).encode("utf-8")

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Engram.exe", exe_bytes)
        zf.writestr("README.md", readme_bytes)
        zf.writestr("_sys/core/version.json", version_json)
        zf.writestr("_sys/core/app.py", app_bytes)
        zf.writestr("_sys/core/release-manifest.json", manifest_bytes)
        if extra_files:
            for rel_path, content in extra_files.items():
                zf.writestr(rel_path, content)

    return hashlib.sha256(zip_path.read_bytes()).hexdigest()


def _setup_baseline_install(
    target_dir: Path,
    version: str,
    exe_bytes: bytes,
    app_bytes: bytes,
) -> None:
    """Set up a baseline mock portable root matching layout requirements."""
    target_dir.mkdir(parents=True, exist_ok=True)
    (target_dir / "Engram.exe").write_bytes(exe_bytes)
    (target_dir / "README.md").write_text(f"# Engram v{version}\n", encoding="utf-8")

    sys_core = target_dir / "_sys" / "core"
    sys_core.mkdir(parents=True, exist_ok=True)
    (sys_core / "version.json").write_text(json.dumps({"version": version}, indent=2), encoding="utf-8")
    (sys_core / "app.py").write_bytes(app_bytes)

    # Provide real core_update_helper.ps1 so handoff can be copied
    real_helper = _SYS_DIR / "core" / "core_update_helper.ps1"
    shutil.copyfile(real_helper, sys_core / "core_update_helper.ps1")


def test_helper_offline_success(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """End-to-end offline upgrade gate: staging, validation, handoff, inventory preservation."""
    target_dir = tmp_path / "installed_app"
    prev_version = "1.0.0"
    candidate_version = "1.0.1"

    prev_exe_bytes = b"ENGRAM_EXE_BINARY_V1_0_0"
    candidate_exe_bytes = b"ENGRAM_EXE_BINARY_V1_0_1"
    prev_app_bytes = b"# Baseline app core v1.0.0"
    candidate_app_bytes = b"# Updated app core v1.0.1"

    # 1. Setup baseline installation & seed user data
    _setup_baseline_install(target_dir, prev_version, prev_exe_bytes, prev_app_bytes)
    user_data_dir = target_dir / ".engram"
    _seed_user_data(user_data_dir)
    before_user_inventory = _take_inventory(user_data_dir)
    assert len(before_user_inventory) >= 4

    # 2. Build candidate fixture ZIP
    candidate_zip = tmp_path / f"Engram-v{candidate_version}-portable-x64.zip"
    candidate_sha = _build_fixture_zip(
        candidate_zip, candidate_version, candidate_exe_bytes, candidate_app_bytes
    )

    # 3. Configure test transport seam
    monkeypatch.setenv("ENGRAM_UPDATE_CANDIDATE_ZIP", str(candidate_zip))
    monkeypatch.setenv("ENGRAM_UPDATE_CANDIDATE_SHA256", candidate_sha)
    monkeypatch.setenv("ENGRAM_UPDATE_SKIP_PROCESS_WAIT", "1")

    # 4. Resolve via version_resolver using test seam
    discovery = version_resolver.resolve_latest(
        tool_name="Engram core",
        provider="engram_release",
        current_version=prev_version,
        discovery_id="greatgc-flow/Engram",
    )
    assert discovery["status"] == "ok"
    assert discovery["latest_version"] == candidate_version
    assert discovery["checksum_value"] == candidate_sha
    assert discovery["url"] == candidate_zip.as_uri()

    # 5. Run real staging, validation, and helper handoff
    staged_res = _fixture_handoff(
        core_update={
            "latest_version": discovery["latest_version"],
            "url": discovery["url"],
            "checksum_value": discovery["checksum_value"],
        },
        sys_dir=target_dir / "_sys",
        target_dir=target_dir,
        parent_pid=999999,
    )

    proc = staged_res["process"]
    ret = proc.wait(timeout=20)
    assert ret == 0, f"Helper process failed with code {ret}"

    # 6. Verify journal record
    journal_path = staged_res["journal_path"]
    assert journal_path.exists()
    journal = json.loads(journal_path.read_text(encoding="utf-8-sig"))
    assert journal["status"] == "COMPLETED"

    # 7. Assert user data inventory is strictly byte-identical
    after_user_inventory = _take_inventory(user_data_dir)
    _assert_inventory_identical(before_user_inventory, after_user_inventory)

    # 8. Assert installed version == candidate
    installed_version_info = json.loads(
        (target_dir / "_sys" / "core" / "version.json").read_text(encoding="utf-8")
    )
    assert installed_version_info.get("version") == candidate_version

    # 9. Assert program binaries updated and baseline backup kept
    assert (target_dir / "Engram.exe").read_bytes() == candidate_exe_bytes
    assert not (target_dir / "Engram.exe.old").exists()
    assert (journal_path.parent / journal["attempt"] / "backup/Engram.exe").read_bytes() == prev_exe_bytes
    assert (target_dir / "_sys" / "core" / "app.py").read_bytes() == candidate_app_bytes


def test_helper_offline_failure_rollback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Injected replacement conflict yields FAILED_ROLLED_BACK with baseline program bytes restored."""
    target_dir = tmp_path / "installed_app"
    prev_version = "1.0.0"
    candidate_version = "1.0.1"

    prev_exe_bytes = b"ENGRAM_EXE_BASELINE_BYTES"
    candidate_exe_bytes = b"ENGRAM_EXE_NEW_BYTES"
    prev_app_bytes = b"# Baseline app core code"
    candidate_app_bytes = b"# Candidate app core code"

    # 1. Setup baseline installation & seed user data
    _setup_baseline_install(target_dir, prev_version, prev_exe_bytes, prev_app_bytes)
    user_data_dir = target_dir / ".engram"
    _seed_user_data(user_data_dir)
    before_user_inventory = _take_inventory(user_data_dir)

    # Baseline program bytes snapshot
    baseline_version_content = (target_dir / "_sys" / "core" / "version.json").read_text(encoding="utf-8")

    # 2. Build candidate fixture ZIP with an extra file under _sys/core
    extra_rel_file = "_sys/core/conflict_marker.txt"
    candidate_zip = tmp_path / f"Engram-v{candidate_version}-portable-x64.zip"
    candidate_sha = _build_fixture_zip(
        candidate_zip,
        candidate_version,
        candidate_exe_bytes,
        candidate_app_bytes,
        extra_files={extra_rel_file: b"candidate marker content"},
    )

    # 3. Deterministically inject replacement failure:
    # Create target _sys/core/conflict_marker.txt as a DIRECTORY containing an item.
    # Staging & validation will succeed, but Copy-Item will fail trying to copy a file over a directory.
    conflict_dir = target_dir / "_sys" / "core" / "conflict_marker.txt"
    conflict_dir.mkdir(parents=True, exist_ok=True)
    (conflict_dir / "blocking_entry").write_text("block", encoding="utf-8")

    # 4. Set test seam environment variables
    monkeypatch.setenv("ENGRAM_UPDATE_CANDIDATE_ZIP", str(candidate_zip))
    monkeypatch.setenv("ENGRAM_UPDATE_CANDIDATE_SHA256", candidate_sha)
    monkeypatch.setenv("ENGRAM_UPDATE_SKIP_PROCESS_WAIT", "1")

    staged_res = _fixture_handoff(
        core_update={
            "latest_version": candidate_version,
            "url": candidate_zip.as_uri(),
            "checksum_value": candidate_sha,
        },
        sys_dir=target_dir / "_sys",
        target_dir=target_dir,
        parent_pid=999999,
    )

    proc = staged_res["process"]
    ret = proc.wait(timeout=20)
    assert ret == 1, f"Expected helper to exit with code 1 upon rollback, got {ret}"

    # 5. Assert journal status is FAILED_ROLLED_BACK
    journal_path = staged_res["journal_path"]
    assert journal_path.exists()
    journal = json.loads(journal_path.read_text(encoding="utf-8-sig"))
    assert journal["status"] == "FAILED_ROLLED_BACK"

    # 6. Assert user data inventory remains strictly byte-identical
    after_user_inventory = _take_inventory(user_data_dir)
    _assert_inventory_identical(before_user_inventory, after_user_inventory)

    # 7. Assert baseline program bytes restored
    assert (target_dir / "Engram.exe").read_bytes() == prev_exe_bytes
    assert not (target_dir / "Engram.exe.old").exists()
    assert (target_dir / "_sys" / "core" / "version.json").read_text(encoding="utf-8") == baseline_version_content
    assert (target_dir / "_sys" / "core" / "app.py").read_bytes() == prev_app_bytes


def test_transport_seam_validation_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Transport seam enforces SHA256 checksum and production safety guards."""
    candidate_zip = tmp_path / "candidate.zip"
    valid_sha = _build_fixture_zip(candidate_zip, "1.0.1", b"EXE", b"APP")

    # 1. Tampered checksum is caught and rejected by staging
    monkeypatch.setenv("ENGRAM_UPDATE_CANDIDATE_ZIP", str(candidate_zip))
    monkeypatch.setenv("ENGRAM_UPDATE_CANDIDATE_SHA256", "0" * 64)

    staged_dir = tmp_path / "staged"
    dest_zip = tmp_path / "downloaded.zip"
    with pytest.raises(ValueError, match="Checksum mismatch"):
        updater._download_and_stage_core_update(
            candidate_zip.as_uri(), "0" * 64, dest_zip, staged_dir
        )

    # 2. Production safety guard: file:// URIs are rejected if candidate seam is unset
    monkeypatch.delenv("ENGRAM_UPDATE_CANDIDATE_ZIP", raising=False)
    dest_zip2 = tmp_path / "downloaded2.zip"
    with pytest.raises(urllib.error.URLError, match="Local file URLs only permitted"):
        provisioner._secure_download(candidate_zip.as_uri(), dest_zip2)


@pytest.mark.parametrize("sha", [None, "", "   ", "not-a-sha256"])
def test_candidate_requires_external_sha256(tmp_path, monkeypatch, sha):
    candidate = tmp_path / "candidate.zip"
    _build_fixture_zip(candidate, "1.0.1", b"EXE", b"APP")
    monkeypatch.setenv("ENGRAM_UPDATE_CANDIDATE_ZIP", str(candidate))
    monkeypatch.delenv("ENGRAM_UPDATE_CANDIDATE_SHA256", raising=False)
    if sha is not None:
        monkeypatch.setenv("ENGRAM_UPDATE_CANDIDATE_SHA256", sha)
    result = version_resolver._resolve_engram_release("fixture/repo")
    assert result["status"] == "error"
    assert result["error_type"] == "invalid_candidate_sha256"


@pytest.mark.parametrize("version", ["../escape", r"..\escape", "C:/escape", "1.0.1:stream", "1.0.1;exit", "1.0.1\n"])
def test_candidate_version_rejects_injection(tmp_path, monkeypatch, version):
    candidate = tmp_path / "candidate.zip"
    sha = _build_fixture_zip(candidate, "1.0.1", b"EXE", b"APP")
    monkeypatch.setenv("ENGRAM_UPDATE_CANDIDATE_ZIP", str(candidate))
    monkeypatch.setenv("ENGRAM_UPDATE_CANDIDATE_SHA256", sha)
    monkeypatch.setenv("ENGRAM_UPDATE_CANDIDATE_VERSION", version)
    result = version_resolver._resolve_engram_release("fixture/repo")
    assert result["status"] == "error"
    assert result["error_type"] == "invalid_candidate_version"


def test_bare_skip_environment_keeps_parent_wait(tmp_path, monkeypatch):
    # Exercise the helper's actual wait block with a mocked parent process.
    import subprocess
    helper = (_SYS_DIR / "core" / "core_update_helper.ps1").read_text()
    wait_block = helper[helper.index("try {"):helper.index("function Write-Journal")]
    monkeypatch.setenv("ENGRAM_UPDATE_SKIP_PROCESS_WAIT", "1")
    script = tmp_path / "wait.ps1"
    script.write_text("""$Plan = [pscustomobject]@{}
$ParentPID = 42
$script:waited = $false
function Get-Process {
    param($Id, $ErrorAction)
    $p = [pscustomobject]@{}
    $p | Add-Member ScriptMethod WaitForExit { $script:waited = $true }
    return $p
}
""" + wait_block + "if (-not $script:waited) { exit 17 }", encoding="utf-8")
    cp = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-File", str(script)], capture_output=True)
    assert cp.returncode == 0, cp.stderr


def test_candidate_transport_requires_external_digest(tmp_path, monkeypatch):
    candidate = tmp_path / "candidate.zip"
    _build_fixture_zip(candidate, "1.0.1", b"EXE", b"APP")
    monkeypatch.setenv("ENGRAM_UPDATE_CANDIDATE_ZIP", str(candidate))
    monkeypatch.delenv("ENGRAM_UPDATE_CANDIDATE_SHA256", raising=False)
    with pytest.raises(urllib.error.URLError, match="require ENGRAM_UPDATE_CANDIDATE_SHA256"):
        provisioner._secure_download(candidate.as_uri(), tmp_path / "download.zip")


@pytest.mark.parametrize("lock_core_file", [False, True])
def test_helper_launcher_lock_leaves_original_tree(tmp_path, lock_core_file):
    target = tmp_path / "installed"
    staged = tmp_path / "staged"
    _setup_baseline_install(target, "3.13.2", b"OLD EXE", b"OLD APP")
    _setup_baseline_install(staged, "3.13.3", b"NEW EXE", b"NEW APP")
    before = upgrade_harness.take_inventory(target)
    journal_path = tmp_path / "journal.json"
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps({
        "target_dir": str(target), "staged_dir": str(staged),
        "backup_dir": str(tmp_path / "backup"), "journal_path": str(journal_path),
        "skip_process_wait": True, "current_version": "3.13.2", "target_version": "3.13.3",
    }), encoding="utf-8")
    wrapper = tmp_path / "lock.ps1"
    wrapper.write_text(r"""
param($Helper, $PlanPath, $Target, $LockCoreFile)
$ErrorActionPreference = 'Stop'
$locks = @([IO.File]::Open((Join-Path $Target 'Engram.exe'), 'Open', 'Read', 'Read'))
try {
    if ($LockCoreFile -eq 'True') {
        $locks += [IO.File]::Open((Join-Path $Target '_sys/core/app.py'), 'Open', 'Read', 'Read')
    }
    & $Helper -PlanPath $PlanPath
    exit $LASTEXITCODE
} finally {
    foreach ($handle in $locks) { $handle.Dispose() }
}
""", encoding="utf-8")
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", str(wrapper), "-Helper", str(_SYS_DIR / "core/core_update_helper.ps1"),
         "-PlanPath", str(plan_path), "-Target", str(target), "-LockCoreFile", str(lock_core_file)],
        capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 1, (result.stdout, result.stderr)
    journal = json.loads(journal_path.read_text(encoding="utf-8-sig"))
    assert journal["failure_phase"] == "launcher"
    upgrade_harness.assert_inventory_identical(before, upgrade_harness.take_inventory(target))
    assert journal["status"] == "FAILED_ROLLED_BACK"


@pytest.mark.parametrize("locked_file", ["first", "middle", "last"])
@pytest.mark.parametrize("changed_before_lock", [False, True])
def test_helper_continues_rollback_past_locked_core_file(tmp_path, locked_file, changed_before_lock):
    target, staged = tmp_path / "installed", tmp_path / "staged"
    files = ["Engram.exe", *(f"_sys/core/{position}.txt" for position in ("first", "middle", "last"))]
    for root, content in ((target, "old"), (staged, "new")):
        (root / "_sys/core").mkdir(parents=True)
        for name in files:
            (root / name).write_text(content)
    locked_path = f"_sys/core/{locked_file}.txt"
    wrapper = r"""
param($Helper, $PlanPath, $LockedPath, $Changed)
$plan = Get-Content $PlanPath | ConvertFrom-Json
function Copy-Item {
    param($Path, $LiteralPath, $Destination, [switch]$Force, [switch]$Recurse)
    if ($LiteralPath -eq (Join-Path $plan.staged_dir ($LockedPath.Replace('/', '\')))) {
        $live = Join-Path $plan.target_dir $LockedPath
        if ($Changed -eq 'True') { [IO.File]::Copy($LiteralPath, $live, $true) }
        $script:lock = [IO.File]::Open($live, 'Open', 'Read', 'Read')
    }
    Microsoft.PowerShell.Management\Copy-Item -LiteralPath $LiteralPath -Destination $Destination -Force:$Force
}
try {
    & $Helper -PlanPath $PlanPath
    exit $LASTEXITCODE
} finally {
    if ($script:lock) { $script:lock.Dispose() }
}
"""
    run, journal, _ = _helper_fault_fixture(tmp_path, target, staged, wrapper)
    result = run(locked_path, str(changed_before_lock))
    assert result.returncode == 1, (result.stdout, result.stderr)
    state = json.loads(journal.read_text(encoding="utf-8-sig"))
    assert state["failure_phase"] == "replace"
    for name in files:
        assert (target / name).read_text() == ("new" if name == locked_path and changed_before_lock else "old")
    assert state["status"] == ("FAILED_ROLLBACK_FAILED" if changed_before_lock else "FAILED_ROLLED_BACK")
    assert state.get("rollback_failed_paths", []) == ([locked_path.replace("/", "\\")] if changed_before_lock else [])


def _helper_fault_fixture(tmp_path, target, staged, script, **plan_fields):
    journal, plan, backup = (tmp_path / name for name in ("journal.json", "plan.json", "backup"))
    plan.write_text(json.dumps(dict(target_dir=str(target), staged_dir=str(staged),
                                    backup_dir=str(backup), journal_path=str(journal),
                                    skip_process_wait=True, **plan_fields)), encoding="utf-8")
    wrapper = tmp_path / "fault.ps1"
    wrapper.write_text(script, encoding="utf-8")
    helper = _SYS_DIR / "core/core_update_helper.ps1"

    def run(*args):
        return subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                               "-File", str(wrapper), str(helper), str(plan), *args],
                              capture_output=True, text=True, timeout=20)

    return run, journal, backup


@pytest.mark.parametrize("kill_when", ["before_publish", "after_publish"])
def test_helper_rerun_after_kill_keeps_originals_for_rollback(tmp_path, kill_when):
    target, staged = tmp_path / "installed", tmp_path / "staged"
    _setup_baseline_install(target, "3.13.2", b"OLD EXE", b"OLD APP")
    _setup_baseline_install(staged, "3.13.3", b"NEW EXE", b"NEW APP")
    (staged / "_sys/new-dir").mkdir()
    (staged / "_sys/new-dir/new.txt").write_bytes(b"NEW FILE")
    before = upgrade_harness.take_inventory(target)
    wrapper = r"""
param($Helper, $PlanPath, $Fault)
$plan = Get-Content $PlanPath | ConvertFrom-Json
if ($Fault -eq 'rollback') {
    $previous = (Get-Content $plan.journal_path -Raw | ConvertFrom-Json).attempt
    $oldBackup = Join-Path (Split-Path $plan.journal_path) "$previous\backup"
}
function Copy-Item {
    param($Path, $LiteralPath, $Destination, [switch]$Force, [switch]$Recurse)
    if ($Fault -eq 'rollback' -and $Destination -like "$oldBackup\*") {
        throw 'attempted to rewrite an original'
    }
    $copyingLauncher = $LiteralPath -eq (Join-Path $plan.staged_dir 'Engram.exe')
    $copyingApp = $LiteralPath -eq (Join-Path $plan.staged_dir '_sys\core\app.py')
    if (($copyingLauncher -and $Fault -eq 'before_publish') -or
        ($copyingApp -and $Fault -eq 'after_publish')) {
        [Diagnostics.Process]::GetCurrentProcess().Kill()
    }
    if ($LiteralPath) {
        Microsoft.PowerShell.Management\Copy-Item -LiteralPath $LiteralPath -Destination $Destination -Force:$Force
    } else {
        Microsoft.PowerShell.Management\Copy-Item -Path $Path -Destination $Destination -Force:$Force -Recurse:$Recurse
    }
    if ($copyingApp -and $Fault -eq 'rollback') { throw 'force rollback after the fresh launcher replacement' }
}
& $Helper -PlanPath $PlanPath
exit $LASTEXITCODE
"""
    run, journal, _ = _helper_fault_fixture(tmp_path, target, staged, wrapper,
                                                 current_version="3.13.2", target_version="3.13.3")
    assert run(kill_when).returncode != 0
    previous = json.loads(journal.read_text(encoding="utf-8-sig"))
    assert previous["status"] == "REPLACING"
    previous_dir = journal.parent / previous["attempt"]
    backup = previous_dir / "backup"
    assert (target / "Engram.exe").read_bytes() == (
        b"OLD EXE" if kill_when == "before_publish" else b"NEW EXE")
    kept = upgrade_harness.take_inventory(backup)
    assert (backup / "Engram.exe").read_bytes() == b"OLD EXE"
    assert (backup / "_sys/core/app.py").read_bytes() == b"OLD APP"
    (target / "_sys/core/app.py").write_bytes(b"edited after interruption")
    (staged / "Engram.exe").write_bytes(b"restaged launcher")

    result = run("rollback")
    assert result.returncode == 1, (result.stdout, result.stderr)
    state = json.loads(journal.read_text(encoding="utf-8-sig"))
    assert state["status"] == "FAILED_ROLLED_BACK"
    assert state["failure_phase"] == "replace"
    assert state["attempt"] != previous["attempt"]
    recovered = json.loads((previous_dir / "journal.json").read_text(encoding="utf-8-sig"))
    assert recovered["status"] == "FAILED_ROLLED_BACK"
    assert [(previous_dir / path).read_bytes() for path in recovered["retained_paths"]] == [b"edited after interruption"]
    upgrade_harness.assert_inventory_identical(before, upgrade_harness.take_inventory(target))
    upgrade_harness.assert_inventory_identical(kept, upgrade_harness.take_inventory(backup))


@pytest.mark.parametrize("undo_fails", [False, True])
@pytest.mark.parametrize("sys_name", ["_sys", "custom_sys"])
def test_helper_verified_rollback_inventory(tmp_path, monkeypatch, undo_fails, sys_name):
    """Real handoff: fail after candidate copy, then optionally fail backup restore."""
    import subprocess
    target = tmp_path / "installed"
    _setup_baseline_install(target, "1.0.0", b"OLD EXE", b"OLD APP")
    if sys_name != "_sys":
        (target / "_sys").rename(target / sys_name)
    before = upgrade_harness.take_inventory(target)
    candidate = tmp_path / "candidate.zip"
    sha = _build_fixture_zip(candidate, "1.0.1", b"NEW EXE", b"NEW APP",
                             {"_sys/core/introduced.txt": b"NEW FILE"})
    monkeypatch.setenv("ENGRAM_UPDATE_CANDIDATE_ZIP", str(candidate))
    monkeypatch.setenv("ENGRAM_UPDATE_CANDIDATE_SHA256", sha)
    monkeypatch.setenv("ENGRAM_UPDATE_SKIP_PROCESS_WAIT", "1")
    observed = tmp_path / "undo-status.txt"

    def launch(helper, plan, workdir):
        wrapper = tmp_path / "fault.ps1"
        # Override only the filesystem boundary; execute the complete real helper.
        wrapper.write_text(r"""
param($Helper, $PlanPath, $Observed, $UndoFails)
$global:wavePayload = Get-Content -LiteralPath $PlanPath | ConvertFrom-Json
function Copy-Item {
    param($Path, $LiteralPath, $Destination, [switch]$Force, [switch]$Recurse)
    $source = if ($LiteralPath) { $LiteralPath } else { $Path }
    $receipt = Get-Content $global:wavePayload.journal_path -Raw | ConvertFrom-Json
    $backup = Join-Path (Split-Path $global:wavePayload.journal_path) ($receipt.attempt + '\backup')
    if ([string]$source -like "$backup\*") {
        $receipt.status | Microsoft.PowerShell.Management\Set-Content $Observed
        if ($UndoFails -eq 'True') { throw 'injected undo failure' }
    }
    if ($LiteralPath) {
        Microsoft.PowerShell.Management\Copy-Item -LiteralPath $LiteralPath -Destination $Destination -Force:$Force -Recurse:$Recurse
    } else {
        Microsoft.PowerShell.Management\Copy-Item -Path $Path -Destination $Destination -Force:$Force -Recurse:$Recurse
    }
}
function Set-Content {
    param([Parameter(ValueFromPipeline=$true)]$Value, $Path, $LiteralPath, $Encoding)
    process {
        if ($LiteralPath -and ($Value | ConvertFrom-Json).status -eq 'COMPLETED') {
            if (-not (Test-Path (Join-Path $global:wavePayload.target_dir '""" + sys_name + r"""/core/introduced.txt'))) {
                throw 'candidate file not published'
            }
            throw 'injected failure after candidate file creation'
        }
        Microsoft.PowerShell.Management\Set-Content @PSBoundParameters
    }
}
& $Helper -PlanPath $PlanPath
exit $LASTEXITCODE
""", encoding="utf-8")
        return subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(wrapper), "-Helper", str(helper), "-PlanPath", str(plan),
             "-Observed", str(observed), "-UndoFails", str(undo_fails)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    monkeypatch.setattr(provisioner, "_launch_detached_powershell_helper", launch)
    result = _fixture_handoff(
        {"latest_version": "1.0.1", "url": candidate.as_uri(), "checksum_value": sha},
        sys_dir=target / sys_name, target_dir=target, parent_pid=999999)
    assert result["process"].wait(timeout=20) == 1
    journal = json.loads(result["journal_path"].read_text(encoding="utf-8-sig"))
    assert observed.read_text(encoding="utf-8-sig").strip() == "ROLLBACK_IN_PROGRESS"
    assert journal["status"] == ("FAILED_ROLLBACK_FAILED" if undo_fails else "FAILED_ROLLED_BACK")
    assert f"{sys_name}\\core\\introduced.txt" in journal["created_files"]
    if not undo_fails:
        after = {k: v for k, v in upgrade_harness.take_inventory(target).items()
                 if not k.startswith(f"{sys_name}/data/temp/")}
        upgrade_harness.assert_inventory_identical(before, after)



import unittest
try:
    from evidence_fixtures import evidence_fixture, temporary_directory
except ModuleNotFoundError:
    from _sys.tests.unit.evidence_fixtures import evidence_fixture, temporary_directory
import tempfile


class UpgradeGateTests(unittest.TestCase):
    @pytest.fixture(autouse=True)
    def scratch_root(self, tmp_path):
        from functools import partial
        from unittest.mock import patch
        self.root = tmp_path
        self.temporary_directory = partial(temporary_directory, tmp_path)
        with patch.object(tempfile, 'TemporaryDirectory', self.temporary_directory):
            yield

    def fixture(self, root, previous_seam=True, prev_version="1.0.0", cand_version="1.0.1", cand_tag="v1.0.1"):
        target = root / "installed"
        target.mkdir()
        for name in ("core", "checks", "defaults"):
            shutil.copytree(_SYS_DIR / name, target / "_sys" / name,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        (target / "Engram.exe").write_bytes(b"OLD EXE")
        (target / "README.md").write_bytes(b"OLD README")
        (target / "_sys/core/version.json").write_text(json.dumps({"version": prev_version}), encoding="utf-8")
        upgrade_harness.seed_user_data(target / ".engram")
        baseline = root / "baseline.zip"
        with zipfile.ZipFile(baseline, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in target.rglob("*"):
                if path.is_file() and ".engram" not in path.parts:
                    archive.write(path, path.relative_to(target).as_posix())
        candidate = root / "candidate.zip"
        with zipfile.ZipFile(candidate, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in target.rglob("*"):
                if path.is_file() and ".engram" not in path.parts:
                    rel = path.relative_to(target).as_posix()
                    if rel.endswith("release-manifest.json"):
                        continue
                    content = path.read_bytes()
                    if rel == "_sys/core/version.json":
                        content = json.dumps({"version": cand_version}).encode("utf-8")
                    archive.writestr(rel, content)
            archive.writestr("_sys/core/introduced.txt", b"candidate-only file")
        if not previous_seam:
            (target / "_sys/core/version_resolver.py").write_text("# old resolver", encoding="utf-8")
        identity = root / "candidate.json"
        identity.write_text(json.dumps({"tag": cand_tag, "candidate_sha256s": {
            candidate.name: hashlib.sha256(candidate.read_bytes()).hexdigest()}}), encoding="utf-8")
        return target, candidate, identity

    def run_gate(self, target, candidate, identity, previous):
        baseline = candidate.with_name("baseline.zip")
        return upgrade_harness.run_upgrade_gate(
            target, candidate, identity, previous, baseline_zip=baseline,
            baseline_sha=hashlib.sha256(baseline.read_bytes()).hexdigest())

    def test_upgrade_gate_offline_success(self):
        with self.temporary_directory() as temp:
            target, candidate, identity = self.fixture(Path(temp))
            evidence = self.run_gate(target, candidate, identity, "v1.0.0")
            self.assertEqual(evidence["updater_source"], "previous")
            self.assertEqual(evidence["scenarios"], {"upgrade": "PASS", "rollback": "PASS"})

    def test_upgrade_gate_offline_failure_rollback(self):
        with self.temporary_directory() as temp:
            target, candidate, identity = self.fixture(Path(temp), previous_seam=False)
            evidence = self.run_gate(target, candidate, identity, "v1.0.0")
            self.assertEqual(evidence["updater_source"], "candidate")
            self.assertEqual(evidence["scenarios"]["rollback"], "PASS")

    def test_standalone_holds_when_success_replaces_link(self):
        from unittest.mock import patch

        target, candidate, identity = self.fixture(self.root)
        real_update = upgrade_harness.public_update
        venv = target / "_sys/env/venv"
        venv.mkdir(parents=True)
        (venv / "base.exe").write_bytes(b"interpreter")
        link = venv / "python.exe"
        make_test_link(link, "base.exe")

        def replace_link(root, *args, **kwargs):
            result = real_update(root, *args, **kwargs)
            if root == target:
                link.unlink()
                link.write_bytes(b"interpreter")
            return result

        with patch.object(upgrade_harness, "public_update", replace_link):
            with pytest.raises(ValueError, match="python.exe"):
                self.run_gate(target, candidate, identity, "v1.0.0")

    def test_standalone_holds_before_overwriting_installed_only_path(self):
        from unittest.mock import patch

        target, candidate, identity = self.fixture(self.root)
        local = target / "_sys/core/INTRODUCED.txt"
        local.write_bytes(b"local")
        with patch.object(upgrade_harness, "public_update") as update:
            with pytest.raises(ValueError, match="overlaps.*introduced.txt"):
                self.run_gate(target, candidate, identity, "v1.0.0")
        update.assert_not_called()
        assert local.read_bytes() == b"local"

    @pytest.mark.skipif(os.name != "nt", reason="Windows updater spelling")
    def test_standalone_keeps_installed_spelling(self):
        target, candidate, identity = self.fixture(self.root)
        readme = target / "README.md"
        readme.rename(target / "readme.tmp")
        (target / "readme.tmp").rename(target / "readme.md")
        receipt = self.run_gate(target, candidate, identity, "v1.0.0")
        assert receipt["scenarios"] == {"upgrade": "PASS", "rollback": "PASS"}
        assert "readme.md" in {entry.name for entry in target.iterdir()}

    @pytest.mark.skipif(os.name != "nt", reason="Windows junction")
    def test_standalone_holds_before_cloning_a_junction(self):
        import _winapi
        from unittest.mock import patch

        target, candidate, identity = self.fixture(self.root)
        (target / "data").mkdir()
        _winapi.CreateJunction(str(target / "data"), str(target / "data-link"))
        with patch.object(upgrade_harness, "public_update") as update:
            with pytest.raises(ValueError, match="data-link"):
                self.run_gate(target, candidate, identity, "v1.0.0")
        update.assert_not_called()

    def test_candidate_version_equal_previous_stable_holds(self):
        with self.temporary_directory() as temp:
            target, candidate, identity = self.fixture(
                Path(temp), prev_version="3.7.0", cand_version="3.7.0", cand_tag="candidate-3.7.0"
            )
            with self.assertRaises(ValueError) as ctx:
                self.run_gate(target, candidate, identity, "v3.7.0")
            self.assertIn("HOLD: candidate version 3.7.0 is not newer than previous v3.7.0", str(ctx.exception))

    def test_candidate_version_older_than_previous_holds(self):
        with self.temporary_directory() as temp:
            target, candidate, identity = self.fixture(
                Path(temp), prev_version="1.0.1", cand_version="1.0.0", cand_tag="v1.0.0"
            )
            with self.assertRaises(ValueError) as ctx:
                self.run_gate(target, candidate, identity, "v1.0.1")
            self.assertIn("HOLD: candidate version 1.0.0 is not newer than previous v1.0.1", str(ctx.exception))

    def test_candidate_version_precondition_cli_output(self):
        import io
        from unittest.mock import patch
        with self.temporary_directory() as temp:
            target, candidate, identity = self.fixture(
                Path(temp), prev_version="3.7.0", cand_version="3.7.0", cand_tag="candidate-3.7.0"
            )
            stderr_buf = io.StringIO()
            with patch("sys.stderr", stderr_buf):
                ret = upgrade_harness.main([
                    "run",
                    "--target-dir", str(target),
                    "--candidate-zip", str(candidate),
                    "--candidate-json", str(identity),
                    "--prev-tag", "v3.7.0",
                ])
            self.assertEqual(ret, 1)
            output_lines = [l.strip() for l in stderr_buf.getvalue().splitlines() if l.strip()]
            self.assertIn("HOLD: candidate version 3.7.0 is not newer than previous v3.7.0", output_lines)

    def test_updater_not_started_fails_fast(self):
        import subprocess
        from unittest.mock import patch
        with self.temporary_directory() as temp:
            target = Path(temp) / "installed"
            target.mkdir()
            (target / "_sys/data/temp").mkdir(parents=True)
            mock_proc = subprocess.CompletedProcess(
                args=[], returncode=0, stdout="Everything Engram can check is up to date.\n", stderr=""
            )
            with patch("subprocess.run", return_value=mock_proc):
                with self.assertRaises(RuntimeError) as ctx:
                    upgrade_harness.public_update(
                        target=target,
                        code_sys=target / "_sys",
                        fault=Path(temp) / "fault",
                        env={},
                        version="3.7.0",
                        expected="COMPLETED",
                        scenario="upgrade",
                    )
                detail = str(ctx.exception)
                self.assertIn("updater did not start a core update: scenario=upgrade expected=COMPLETED", detail)
                self.assertIn(mock_proc.stdout.strip(), detail)

    def test_missing_rollback_blocks_pass(self):
        from _sys.checks import release_evidence
        with self.temporary_directory() as temp:
            root = Path(temp)
            hashes = {"candidate.zip": "a" * 64}
            candidate = {"tag": "v2", "commit": "b" * 40, "candidate_sha256s": hashes}
            base = {"status": "PASS", "candidate_sha256s": hashes, "cancelled": False,
                    "skipped": False, "run_id": "1", "run_attempt": "1"}
            sandbox = dict(base, provider="hosted-ephemeral-vm", runner_environment="github-hosted",
                           workflow_run_id="1", image="Windows")
            upgrade = dict(base, previous_tag="v1", updater_source="previous", scenarios={"upgrade": "PASS"})
            for name, value in (("candidate", candidate), ("sandbox", sandbox), ("upgrade", upgrade)):
                (root / name).write_text(json.dumps(value), encoding="utf-8")
            with self.assertRaisesRegex(release_evidence.Hold, "rollback"):
                release_evidence.verify(root / "candidate", root / "sandbox", root / "upgrade",
                    winget_evidence_path=evidence_fixture(root / "candidate", "winget", "1"), run_id="1", run_attempt="1")


if __name__ == "__main__":
    unittest.main()




def test_unexpected_rollback_reports_only_safe_diagnostics(tmp_path, monkeypatch):
    journal = tmp_path / "_sys/data/temp/core-update/1.0.1/journal.json"

    def run(*args, **kwargs):
        journal.parent.mkdir(parents=True)
        journal.write_text(json.dumps({"status": "FAILED_ROLLED_BACK", "failure_phase": "replace",
                                       "failure_code": -2147024864, "reason": "private path"}))
        return subprocess.CompletedProcess([], 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(RuntimeError) as failure:
        upgrade_harness.public_update(tmp_path, tmp_path, tmp_path, {}, "1.0.1", "COMPLETED")
    assert "phase=replace code=-2147024864" in str(failure.value)
    assert "private path" not in str(failure.value)


_ROLLBACK_HELPER = "_sys/core/core_update_helper.ps1"
_EXACT_TREE_FAULT = r"""
param($Helper, $PlanPath)
$global:fixturePlan = Get-Content -LiteralPath $PlanPath -Raw | ConvertFrom-Json
function Copy-Item {
    param($Path, $LiteralPath, $Destination, [switch]$Force, [switch]$Recurse)
    if ($LiteralPath) {
        Microsoft.PowerShell.Management\Copy-Item -LiteralPath $LiteralPath -Destination $Destination -Force:$Force -Recurse:$Recurse
    } else {
        Microsoft.PowerShell.Management\Copy-Item -Path $Path -Destination $Destination -Force:$Force -Recurse:$Recurse
    }
    if ([string]$Path -eq (Join-Path $global:fixturePlan.staged_dir '*')) {
        $created = Join-Path $global:fixturePlan.target_dir '_sys\core\fixture-new\entry.txt'
        if (Test-Path -LiteralPath $created -PathType Leaf) {
            Microsoft.PowerShell.Management\Set-Content -LiteralPath ($PlanPath + '.fault') 'candidate file copied'
            throw 'injected replacement failure'
        }
    }
}
function Set-Content {
    param([Parameter(ValueFromPipeline=$true)]$Value, $Path, $LiteralPath, $Encoding)
    process {
        if ($LiteralPath -and ($Value | ConvertFrom-Json).status -eq 'COMPLETED') {
            $created = Join-Path $global:fixturePlan.target_dir '_sys\core\fixture-new\entry.txt'
            if (Test-Path -LiteralPath $created -PathType Leaf) {
                Microsoft.PowerShell.Management\Set-Content -LiteralPath ($PlanPath + '.fault') 'candidate file copied'
                throw 'injected replacement failure'
            }
        }
        Microsoft.PowerShell.Management\Set-Content @PSBoundParameters
    }
}
& $Helper -PlanPath $PlanPath
exit $LASTEXITCODE
"""


def _rollback_snapshot(root, update_scratch):
    return {
        path.relative_to(root).as_posix(): None if path.is_dir() else path.read_bytes()
        for path in root.rglob("*")
        if not path.is_relative_to(update_scratch)
    }


@pytest.mark.skipif(os.name != "nt", reason="native PowerShell helper")
@pytest.mark.parametrize("source", ["released", "checkout"], ids=["released-helper", "checkout-helper"])
def test_rollback_restores_directory_names_and_file_bytes(tmp_path, source):
    tags = subprocess.check_output(
        ["git", "tag", "--list", "v[0-9]*", "--sort=-version:refname"],
        cwd=_SYS_DIR.parent, text=True, timeout=10,
    ).splitlines()
    tag = next(tag for tag in tags if re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag))
    version = tag.removeprefix("v")
    major, minor, patch = map(int, version.split("."))
    next_version = f"{major}.{minor}.{patch + 1}"
    target = tmp_path / "installed"
    sys_dir = target / "_sys"
    core = sys_dir / "core"
    core.mkdir(parents=True)
    (core / "version.json").write_text(json.dumps({"version": version}), encoding="utf-8")
    (sys_dir / "env.json").write_bytes(b'{"env_vars":{"FIXTURE_LABEL":"custom"}}')
    (target / "Engram.exe").write_bytes(b"installed wrapper fixture")
    (target / "shell.cmd").write_bytes(b"@echo retained")
    (core / "fixture-existing").mkdir()
    update_scratch = sys_dir / "data/temp/core-update" / next_version
    staged = update_scratch / "staged"
    new_dir = staged / "_sys/core/fixture-new"
    new_dir.mkdir(parents=True)
    (new_dir / "entry.txt").write_bytes(b"candidate-only bytes")
    (new_dir / "nested-empty" / "deeper").mkdir(parents=True)
    (new_dir.parent / "fixture-existing" / "new-empty").mkdir(parents=True)
    (new_dir.parent / "version.json").write_text(
        json.dumps({"version": next_version}), encoding="utf-8"
    )
    (staged / "_sys/env.json").write_bytes(b'{"env_vars":{}}')
    (staged / "Engram.exe").write_bytes(b"candidate wrapper fixture")

    helper = update_scratch / "helper.ps1"
    if source == "released":
        helper.write_bytes(subprocess.check_output(
            ["git", "show", f"{tag}:{_ROLLBACK_HELPER}"], cwd=_SYS_DIR.parent, timeout=10
        ))
    else:
        helper.write_bytes((_SYS_DIR.parent / _ROLLBACK_HELPER).read_bytes())
    fault = update_scratch / "fault.ps1"
    fault.write_text(_EXACT_TREE_FAULT, encoding="utf-8")
    plan = update_scratch / "plan.json"
    journal = update_scratch / "journal.json"
    plan.write_text(json.dumps({
        "target_dir": str(target),
        "staged_dir": str(staged),
        "backup_dir": str(update_scratch / "backup"),
        "journal_path": str(journal),
        "current_version": version,
        "target_version": next_version,
        "sys_dir_name": "_sys",
        "skip_process_wait": True,
    }), encoding="utf-8")
    before = _rollback_snapshot(target, update_scratch)
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", str(fault), "-Helper", str(helper), "-PlanPath", str(plan)],
        cwd=tmp_path, capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 1, result.stderr
    assert plan.with_suffix(".json.fault").is_file(), result.stderr
    result_journal = json.loads(journal.read_text(encoding="utf-8-sig"))
    assert result_journal["status"] == "FAILED_ROLLED_BACK"
    after = _rollback_snapshot(target, update_scratch)
    assert {key: value for key, value in after.items() if value is not None} == {
        key: value for key, value in before.items() if value is not None
    }
    staged_dirs = {path.relative_to(staged).as_posix() for path in staged.rglob("*")
                   if path.is_dir()}
    expected_leftovers = staged_dirs - before.keys() if source == "released" else set()
    assert before.keys() <= after.keys()
    assert after.keys() - before.keys() == expected_leftovers
    for name in expected_leftovers:
        assert not any(path.is_file() for path in (target / name).rglob("*"))
    if source == "checkout":
        assert {Path(p).as_posix() for p in result_journal["created_directories"]} == staged_dirs - before.keys()


def test_continuity_workflow_selects_equal_stable_release():
    workflow = (_SYS_DIR.parent / ".github/workflows/sandbox-gate.yml").read_text(encoding="utf-8")
    selector = re.search(
        r"(?ms)^      - name: Select and download the pinned stable portable baseline\n(.*?)(?=^      - |\Z)",
        workflow,
    ).group(1)
    assert re.search(r"(?m)^        id: continuity-baseline$", selector)
    assert "releases?per_page=100" in selector
    assert "--paginate" in selector
    assert "select-baseline" in selector
    assert "'--required-tag', 'v3.13.2'" in selector
    assert "sameVersionTag" not in selector

    release = {"tag_name": "v7.2.3", "draft": False, "prerelease": False,
               "published_at": "2026-01-03T00:00:00Z"}
    assert upgrade_harness.select_baseline([
        [dict(release, tag_name="v8.0.0", draft=True),
         dict(release, tag_name="v7.3.0", prerelease=True)],
        [dict(release, tag_name="v7.2.2", published_at="2026-01-02T00:00:00Z"), release],
    ], checkout_version="7.2.3") == release


def test_continuity_workflow_baseline_requires_gate_success():
    workflow = (_SYS_DIR.parent / ".github/workflows/sandbox-gate.yml").read_text(encoding="utf-8")
    selector = re.search(
        r"(?ms)^      - name: Select and download the pinned stable portable baseline\n(.*?)(?=^      - |\Z)",
        workflow,
    ).group(1)
    receipt = re.search(
        r"(?ms)^      - name: Ensure continuity receipt on failure\n(.*?)(?=^      - |\Z)",
        workflow,
    ).group(1)
    assert re.search(r"(?m)^        if: \$\{\{ success\(\) && github\.ref_type != 'tag' \}\}$", selector)
    assert re.search(r"(?m)^        if: always\(\) && github\.ref_type != 'tag'$", receipt)


def test_continuity_workflow_freezes_connected_setup_before_offline_guests():
    workflow = (_SYS_DIR.parent / ".github/workflows/sandbox-gate.yml").read_text(encoding="utf-8")
    setup = workflow.index("'--network', 'nat'")
    freeze = workflow.index("docker @('commit'", setup)
    offline = workflow.index("'--network', 'none'", freeze)
    assert "continuity-setup" in workflow[setup:freeze]
    assert "'--user', 'ContainerAdministrator'" in workflow[setup:freeze]
    assert "setup unavailable" in workflow[setup:freeze]
    assert all(name in workflow[freeze:offline] for name in ("customised", "unmodified", "rollback"))


@pytest.mark.parametrize("wrong_field", [None, "scenario", "run_id", "run_attempt", "commit", "matching"])
def test_continuity_workflow_rejects_inherited_or_mismatched_receipt(tmp_path, wrong_field):
    pwsh = shutil.which("pwsh")
    if not pwsh:
        pytest.skip("workflow requires PowerShell 7")
    workflow = (_SYS_DIR.parent / ".github/workflows/sandbox-gate.yml").read_text(encoding="utf-8")
    diagnostics = textwrap.dedent(workflow.split("&continuity_diagnostics |\n")[1].split("\n        run: |", 1)[0])
    guest_start = workflow.index("          function ", workflow.index("          $guestPaths ="))
    guest = textwrap.dedent(workflow[guest_start:].split(
        "          $setup = $null", 1)[0])
    aggregate = textwrap.dedent(workflow.split("CONTINUITY_OUTCOME: ${{ steps.continuity.outcome }}\n")[1].split(
        "        run: |\n", 1)[1].split("\n      - name:", 1)[0])
    base = tmp_path / "continuity-123-2"
    base.mkdir()
    setup = {"status": "PASS", "scenario": "setup", "run_id": "123", "run_attempt": "2", "commit": "abc"}
    (base / "setup.json").write_text(json.dumps(setup), encoding="utf-8")
    if wrong_field:
        guest_receipt = setup | {"scenario": "rollback"}
        if wrong_field != "matching":
            guest_receipt[wrong_field] = "wrong"
        (base / "guest.json").write_text(json.dumps(guest_receipt), encoding="utf-8")
    script = tmp_path / "workflow.ps1"
    script.write_text(diagnostics + guest + r"""
$ErrorActionPreference = 'Stop'
$base = Join-Path $env:RUNNER_TEMP 'continuity-123-2'
function Invoke-ContinuityCommand($program, [string[]]$arguments, [switch]$AllowFailure) {
    if ($arguments[0] -eq 'start') {
        $script:commandExit = if ($env:TEST_WRONG_FIELD) { 0 } else { 125 }
        $script:lastOutput = @('fixture guest startup')
        return
    }
    if ($arguments[0] -ne 'cp') { throw 'unexpected command' }
    $source = switch ($arguments[1]) {
        'fixture:C:\continuity.json' { 'setup.json' }
        'fixture:C:\continuity-rollback.json' { 'guest.json' }
        default { throw 'unexpected guest receipt path' }
    }
    Copy-Item -LiteralPath (Join-Path $base $source) -Destination $arguments[2]
}
try { Invoke-ContinuityGuest 'rollback' 'fixture' 'guest infrastructure' }
catch { Save-ContinuityFailure 'rollback' $_.Exception.Message }
""" + aggregate, encoding="utf-8")
    result = subprocess.run([pwsh, "-NoProfile", "-NonInteractive", "-File", str(script)],
                            env=dict(os.environ, RUNNER_TEMP=str(tmp_path), GITHUB_RUN_ID="123",
                                     GITHUB_RUN_ATTEMPT="2", GITHUB_SHA="abc", CONTINUITY_OUTCOME="failure",
                                     TEST_WRONG_FIELD=wrong_field or ""),
                            capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stderr
    receipt = json.loads((base / "receipt.json").read_text(encoding="utf-8-sig"))
    assert receipt["setup"]["status"] == "PASS"
    if wrong_field == "matching":
        assert receipt["rollback"]["status"] == "PASS"
    else:
        assert not (base / "rollback.json").exists()
        assert receipt["rollback"]["status"] == "HOLD", receipt["rollback"]
        assert receipt["rollback"]["classification"] == "guest infrastructure"


def copy_embeddable_engine(engine, *, enable_site):
    interpreter = Path(getattr(sys, "_base_executable", sys.executable))
    path_files = list(interpreter.parent.glob("python3*._pth"))
    if len(path_files) != 1:
        pytest.skip("Windows embeddable Python is not available locally")
    path_file, = path_files
    engine.mkdir(parents=True, exist_ok=True)
    for pattern in ("python.exe", "*.dll", "*.pyd", "python3*.zip"):
        for runtime_file in interpreter.parent.glob(pattern):
            shutil.copyfile(runtime_file, engine / runtime_file.name)
    site_line = b"import site" if enable_site else b"#import site"
    (engine / path_file.name).write_bytes(
        re.sub(rb"(?m)^#?import site(?=\r?$)", site_line, path_file.read_bytes())
    )
    return engine / interpreter.name


@pytest.mark.parametrize("embeddable", (False, True), ids=("isolated", "embeddable"))
def test_continuity_guest_start(tmp_path, embeddable):
    # sandbox-gate.yml runs the full continuity check in a network-disconnected Windows guest.
    checkout = _SYS_DIR.parent
    workflow = (checkout / ".github/workflows/sandbox-gate.yml").read_text(encoding="utf-8")
    guest = re.search(
        r"(?m)^\s*\$guest = @\('C:\\kit\\engine\\python\.exe', "
        r"(?P<flags>.*?), 'C:\\kit\\(?P<script>\S+\.py)'\)$",
        workflow,
    )
    assert guest, "missing continuity guest command"
    kit = tmp_path / "kit"
    upgrade_harness.stage_continuity_code(checkout, kit)
    script = kit.joinpath(*guest["script"].split("\\"))
    env = {key: value for key, value in os.environ.items() if key.upper() != "PYTHONPATH"}
    interpreter = Path(sys.executable)
    flags = ["-I", "-S"]
    if embeddable:
        interpreter = copy_embeddable_engine(kit / "engine", enable_site=False)
        flags = []

    from tools.winget.build_package import create_portable_archive

    source = tmp_path / "source"
    metadata = source / "_sys/core/version.json"
    metadata.parent.mkdir(parents=True)
    (source / "_sys/env.json").write_text("{}", encoding="utf-8")
    packages = []
    for version in ("7.2.3", "7.2.4"):
        metadata.write_text(json.dumps({"version": version}), encoding="utf-8")
        package, digest, _, _ = create_portable_archive(source, kit, version)
        packages.append((package, digest))
    (baseline, baseline_sha), (candidate, candidate_sha) = packages
    baseline.rename(kit / "baseline.zip")
    (kit / "inputs.json").write_text(json.dumps({
        "baseline_version": "7.2.3", "baseline_sha256": baseline_sha,
        "candidate_version": "7.2.4", "candidate_zip": candidate.name,
        "candidate_sha256": candidate_sha,
    }), encoding="utf-8")

    # A disconnected startup must reject a guest with no frozen setup receipt.
    work = tmp_path / "existing-work"
    work.mkdir()
    receipt_path = tmp_path / "continuity.json"
    result = subprocess.run(
        [str(interpreter), *flags, *re.findall(r"'([^']+)'", guest["flags"]), str(script),
         "continuity-run", str(kit), str(work), str(receipt_path), "unmodified"],
        cwd=tmp_path, env=env, capture_output=True, text=True, encoding="utf-8", timeout=30,
    )
    assert result.returncode == 1, result.stderr
    assert receipt_path.is_file(), result.stderr
    receipt = json.loads(receipt_path.read_bytes())
    assert "setup.json" in receipt["error"]
    assert receipt["status"] == "HOLD"
    assert receipt["pack"] == "NOT_RUN"
    assert receipt["candidate_sha256"] == candidate_sha


def test_continuity_baseline_ignores_noncanonical_tags():
    release = {"tag_name": "v0.2.3", "draft": False, "prerelease": False,
               "published_at": "2026-01-03T00:00:00Z"}
    invalid = dict(release, tag_name="v00.02.03", published_at="2026-01-04T00:00:00Z")
    assert upgrade_harness.select_baseline([[release, invalid]], "0.2.3") == release


@pytest.mark.parametrize("assets", [[], [{"name": "Engram-v7.2.3-portable-x64.zip"}] * 2],
                         ids=["missing", "duplicate"])
def test_continuity_baseline_requires_one_portable_asset(tmp_path, assets):
    pages = tmp_path / "releases.json"
    pages.write_text(json.dumps([[
        {"tag_name": "v7.2.3", "draft": False, "prerelease": False,
         "published_at": "2026-01-03T00:00:00Z", "assets": assets}
    ]]), encoding="utf-8")
    with pytest.raises(ValueError, match=r"expected one published portable asset Engram-v7\.2\.3-portable-x64\.zip"):
        upgrade_harness.main(["select-baseline", str(pages)])


@pytest.fixture
def continuity_guest(tmp_path, monkeypatch):
    kit = tmp_path / "kit"
    media = kit / "media"
    managed = media / "managed-python"
    managed.mkdir(parents=True)
    runner_system = tmp_path / "runner-system32"
    guest_system = tmp_path / "guest-system32"
    runner_system.mkdir()
    guest_system.mkdir()
    for name in ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
        (runner_system / name).write_bytes(name.encode("ascii"))
    runtime_hashes = upgrade_harness.stage_guest_runtime(runner_system, media)
    monkeypatch.setattr(upgrade_harness, "continuity_system32", lambda: guest_system)
    archive = managed / "python-fixture.tar.gz"
    archive.write_bytes(b"reviewed managed Python")
    engine = media / "engine.zip"
    releases = media / "releases.zip"
    baseline = kit / "baseline.zip"
    candidate = kit / "candidate.zip"
    with zipfile.ZipFile(engine, "w") as bundle:
        bundle.writestr("python399._pth", "#import site")
    with zipfile.ZipFile(releases, "w") as bundle:
        bundle.writestr("contentflow-v7.2.3/contentflow-7.2.3.zip", "Lite media")
    with zipfile.ZipFile(baseline, "w") as bundle:
        bundle.writestr("Engram.exe", b"baseline launcher")
        bundle.writestr("_sys/env.json", b"baseline")
        bundle.writestr("_sys/core/version.json", '{"version": "7.2.3"}')
        bundle.writestr("_sys/defaults/runtimes.json", json.dumps({
            "runtimes": {"python": {"version": "3.99.1", "sha256": upgrade_harness.digest_file(engine)}}
        }))
        bundle.writestr("_sys/defaults/tool-catalog.v1.json", '{"tools":[{"tool_id":"fixture-ai"}]}')
        for filename in ("version_resolver.py", "provisioner.py", "core_update_helper.ps1"):
            bundle.writestr(f"_sys/core/{filename}", "ENGRAM_UPDATE_CANDIDATE_SHA256")
    payload = {"_sys/env.json": b"candidate", "_sys/new/payload.txt": b"new payload"}
    with zipfile.ZipFile(candidate, "w") as bundle:
        for filename, content in payload.items():
            bundle.writestr(filename, content)
    inputs = {
        "commit": "fixture",
        "baseline_version": "7.2.3", "baseline_sha256": upgrade_harness.digest_file(baseline),
        "candidate_version": "7.2.4", "candidate_zip": candidate.name,
        "candidate_sha256": upgrade_harness.digest_file(candidate),
        "pack_media_sha256": upgrade_harness.digest_file(releases),
        "engine_sha256": upgrade_harness.digest_file(engine), "engine_version": "3.99.1",
        "managed_python_sha256s": {archive.name: upgrade_harness.digest_file(archive).upper()},
        "guest_vc_runtime_sha256s": runtime_hashes,
    }
    upgrade_harness.write_json(kit / "inputs.json", inputs)

    pack = {"package": "contentflow", "profile": "lite", "version": "7.2.3",
            "installed_version": "7.2.3", "state": "installed"}
    monkeypatch.setattr(upgrade_harness, "verify_portable_zip", lambda *args, **kwargs: {
        name: hashlib.sha256(content).hexdigest() for name, content in payload.items()
    } if kwargs.get("manifest") else {})
    monkeypatch.setattr(upgrade_harness, "disconnected_check", lambda *args: None)
    monkeypatch.setattr(upgrade_harness, "seed_continuity_root", lambda *args, **kwargs: None)
    monkeypatch.setattr(upgrade_harness, "installed_command", lambda *args: json.dumps([pack]))
    monkeypatch.setattr(upgrade_harness, "require_idle_install", lambda *args: None)
    monkeypatch.setattr(upgrade_harness, "launcher_probe", lambda *args, **kwargs: {})
    return kit, archive, payload


def freeze_fixture(kit, work):
    upgrade_harness.provisioner._extract(kit / "baseline.zip", work / "installed")
    (work / "outside").mkdir()
    inputs = json.loads((kit / "inputs.json").read_bytes())
    upgrade_harness.write_json(work / "setup.json", inputs | {"status": "PASS", "doctor": "PASS"})


@pytest.mark.parametrize(("detail", "later_failure", "transfer"), [
    ("<urlopen error timed out>", "", True),
    ("The read operation timed out", "", True),
    ("[WinError 10054] An existing connection was forcibly closed by the remote host", "", True),
    ("[Errno 28] No space left on device", "", False),
    ("<urlopen error timed out>", "\n[!] bat failed: Canary failed: bad version", False),
    ("<urlopen error timed out>", "\n[!] bat failed: Canary failed: connection reset", False),
    ("<urlopen error timed out>", "\n[!] bat failed: checksum error: connection reset", False),
])
def test_setup_classifies_terminal_native_download_failure(detail, later_failure, transfer):
    output = (
        f">>> CLI Tools\n  [!] ouch failed: Download rejected/failed: {detail}{later_failure}\n"
        "[Error] Operation 'provision.deploy' returned failure: [{'component': 'ouch'}]\n"
        "RuntimeError: operation 'provision.deploy' failed: [{'component': 'ouch'}]\n"
        "[FATAL] Setup failed."
    )
    assert upgrade_harness.setup_transfer_failed(output) is transfer


@pytest.mark.parametrize("problem", [None, "download", "pip dns", "warning then product failure",
                                     "execution", "deferred", "missing", "identity", "runtime digest"])
def test_connected_setup_uses_released_bootstrap_and_records_doctor(tmp_path, monkeypatch,
                                                                  continuity_guest, problem):
    kit, _, _ = continuity_guest
    work = tmp_path / "work"
    out = tmp_path / "receipt.json"
    calls = []
    runtime = "msvcp140.dll"
    guest_system = tmp_path / "guest-system32"
    (guest_system / "vcruntime140.dll").write_bytes(b"existing guest copy")
    if problem == "runtime digest":
        (kit / "media/vc-runtime" / runtime).write_bytes(b"altered media")

    def installed_command(script, args, outside, env, **kwargs):
        calls.append(script.name)
        root = work / "installed"
        sys_dir = root / "_sys"
        if script.name == "bootstrap.bat":
            assert script == sys_dir / "core/bootstrap.bat"
            assert args == ["--skip-update", "--skip-ai", "--skip-vscode"]
            assert env["CI"] == "1" and "PIP_NO_INDEX" not in env
            archive = sys_dir / "data/setup-files/python-3.99.1-embed-amd64.zip"
            assert archive.with_suffix(".zip.sha256").read_text().strip() == upgrade_harness.digest_file(archive)
            if problem in {"download", "pip dns", "warning then product failure"}:
                pip_warning = ("WARNING: Retrying after connection broken by "
                               "NewConnectionError: [Errno 11001] getaddrinfo failed")
                wrapper = "[FATAL] Setup failed."
                stdout, stderr = {
                    "download": ("[Error] Failed to download Python.", "curl: (6) Could not resolve host"),
                    "pip dns": ("  [Fail] venv creation failed: Command "
                                "'['python.exe', '-m', 'pip', 'install', 'virtualenv']' "
                                "returned non-zero exit status 1.\n"
                                "  [Error] Operation 'provision.deploy' returned failure: [{'component': 'venv'}]\n"
                                "RuntimeError: operation 'provision.deploy' failed: [{'component': 'venv'}]\n"
                                + wrapper,
                                pip_warning + "\nERROR: No matching distribution found for virtualenv"),
                    "warning then product failure": ("[OK] Python is ready. Handing over to dispatcher...\n"
                                                     "[Error] Operation 'commit' returned failure: bad state\n"
                                                     + wrapper, "WARNING: could not fetch URL"),
                }[problem]
                # Emit child diagnostics before the batch or dispatcher reports the outcome.
                return upgrade_harness.run_command(
                    [sys.executable, "-u", "-B", "-c", "import sys; print('>>> Python venv'); "
                     f"print({stderr!r}, file=sys.stderr); print({stdout!r}); sys.exit(1)"], outside, env,
                    merge_output=kwargs.get("merge_output", False),
                )
            if problem == "execution":
                return upgrade_harness.run_command(
                    [sys.executable, "-B", "-c",
                     "import sys; print('earlier line'); "
                     "print('failure under C:/invented host/private.txt', file=sys.stderr); sys.exit(9)"],
                    outside, env,
                )
            venv = sys_dir / "env/venv"
            (venv / "Scripts").mkdir(parents=True)
            (venv / "Scripts/python.exe").touch()
            (venv / "pyvenv.cfg").write_text("version = 3.99.1\n", encoding="utf-8")
            state = sys_dir / "data/state"
            if problem != "identity":
                assert env_manifest.commit_install({"sys_dir": sys_dir, "base_dir": root,
                                                    "paths": {"state": state}})["status"] == "success"
            upgrade_harness.write_json(state / "install.state.json", {
                "base_dir": str(root), "timestamp": "2026-01-01T00:00:00", "installed": ["python", "venv"],
                "failed": [], "deferred": [
                    {"component": "git", "status": "in_use_deferred", "detail": "fixture lock"}
                ] if problem == "deferred" else [],
            })
            return ""
        assert args == ["doctor", "--json"]
        return json.dumps({"status": "success", "checks": [
            {"name": "venv_interpreter", "ok": True, "level": "ok"},
            {"name": "components", "ok": True, "level": "warning",
             "missing": ["runtime/vscode", "tool/fixture-ai"] + (["runtime/git"] if problem == "missing" else [])},
        ]})

    monkeypatch.setattr(upgrade_harness, "installed_command", installed_command)
    monkeypatch.setattr(upgrade_harness.venv_manager, "latest_snapshot", lambda *_: {})
    result = upgrade_harness.main(["continuity-setup", str(kit), str(work), str(out)])
    receipt = json.loads(out.read_bytes())
    assert receipt["scenario"] == "setup"
    assert receipt["setup_omissions"] == ["AI CLIs", "VS Code"]
    assert receipt["skipped_ai_cli_ids"] == ["fixture-ai"]
    if problem == "runtime digest":
        assert result == 1 and not calls
        assert receipt["failure"]["step"] == "guest-vc-runtime"
        assert not (guest_system / runtime).exists()
        return
    prereq = receipt["guest_prerequisites"]["visual_cpp_runtime_x64"]
    assert prereq["source"] == "hosted runner System32"
    assert prereq["files"][runtime] == {
        "source_sha256": hashlib.sha256(runtime.encode("ascii")).hexdigest(),
        "guest_sha256": upgrade_harness.digest_file(guest_system / runtime),
        "copied": True,
    }
    assert not prereq["files"]["vcruntime140.dll"]["copied"]
    assert (guest_system / "vcruntime140.dll").read_bytes() == b"existing guest copy"
    if problem:
        assert result == 1 and receipt["status"] == "HOLD"
        expected = {
            "download": ("released-setup", "setup unavailable", "exited 1"),
            "pip dns": ("released-setup", "setup unavailable", "exited 1"),
            "warning then product failure": ("released-setup", "setup execution", "exited 1"),
            "execution": ("released-setup", "setup execution", "exited 9"),
            "identity": ("install-identity", "setup verification", "install identity"),
            "deferred": ("install-state", "setup verification", "git"),
            "missing": ("baseline-doctor", "setup verification", "runtime/git"),
        }
        step, category, detail = expected[problem]
        assert (receipt["failure"]["step"], receipt["failure"]["category"]) == (step, category)
        assert detail in receipt["error"]
        assert "fixture lock" not in receipt["error"]
        if problem == "execution":
            assert receipt["failure"]["last_output"] == ["earlier line", "failure under <path>"]
            assert "private.txt" not in out.read_text(encoding="utf-8")
        assert not (work / "setup.json").exists()
    else:
        assert result == 0, receipt
        assert calls == ["bootstrap.bat", "engram.cmd"]
        assert receipt["doctor"] == "PASS"
        assert receipt["doctor_checks"][0]["name"] == "venv_interpreter"
        assert json.loads((work / "setup.json").read_bytes())["status"] == "PASS"


def make_test_link(path, target, *, directory=False):
    try:
        path.symlink_to(target, target_is_directory=directory)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        pytest.skip("account cannot create symlinks")


def test_inventory_records_links_without_reading_their_targets(tmp_path):
    root = tmp_path / "installed"
    root.mkdir()
    (root / "data").mkdir()
    (root / "data/file").write_bytes(b"same bytes")
    make_test_link(root / "directory-link", "data", directory=True)
    make_test_link(root / "file-link", "data/file")
    before = upgrade_harness.tree_inventory(root)
    assert before["directory-link"]["target"] == "data"
    assert before["file-link"]["target"] == "data/file"
    assert "directory-link/file" not in before
    (root / "file-link").unlink()
    make_test_link(root / "file-link", "data/../data/file")
    with pytest.raises(ValueError, match="file-link"):
        upgrade_harness.verify_inventory(before, upgrade_harness.tree_inventory(root), label="installed tree")
    (root / "file-link").unlink()
    (root / "file-link").write_bytes(b"same bytes")
    after = upgrade_harness.tree_inventory(root)
    for expected, actual in ((before, after), (after, before)):
        with pytest.raises(ValueError, match="file-link"):
            upgrade_harness.verify_inventory(expected, actual, label="installed tree")


def test_inventory_allows_only_the_recorded_external_interpreter(tmp_path):
    root = tmp_path / "installed"
    root.mkdir()
    interpreter = tmp_path / "python.exe"
    interpreter.write_bytes(b"original")
    make_test_link(root / "python.exe", "../python.exe")
    before = upgrade_harness.tree_inventory(root, interpreter=interpreter)
    assert before["python.exe"]["target"] == "../python.exe"
    with pytest.raises(ValueError, match="link leaves installation"):
        upgrade_harness.tree_inventory(root, interpreter=tmp_path / "other.exe")
    interpreter.write_bytes(b"modified")
    with pytest.raises(ValueError, match="python.exe"):
        upgrade_harness.verify_inventory(
            before, upgrade_harness.tree_inventory(root, interpreter=interpreter), label="installed tree",
        )
    replacement = tmp_path / "replacement.exe"
    replacement.write_bytes(b"original")
    os.replace(replacement, interpreter)
    with pytest.raises(ValueError, match="python.exe"):
        upgrade_harness.verify_inventory(
            before, upgrade_harness.tree_inventory(root, interpreter=interpreter), label="installed tree",
        )


@pytest.mark.parametrize("tag", [0x80000018, 0x90001018, 0x8000FFFF])
def test_inventory_distinguishes_layer_storage_from_unknown_tags(tmp_path, monkeypatch, tag):
    file = tmp_path / "projected.bin"
    file.write_bytes(b"file exposed by the layer")
    scandir = os.scandir

    @contextmanager
    def with_projected_file(path):
        with scandir(path) as entries:
            if path != tmp_path:
                yield entries
                return
            metadata = SimpleNamespace(st_mode=stat.S_IFREG, st_reparse_tag=tag,
                                       st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            yield [SimpleNamespace(path=str(file), stat=lambda **kwargs: metadata)]

    observed = {}
    with monkeypatch.context() as patch:
        patch.setattr(os, "scandir", with_projected_file)
        if tag == 0x8000FFFF:
            with pytest.raises(ValueError, match="unexpected reparse point"):
                upgrade_harness.tree_inventory(tmp_path, observed=observed)
        else:
            assert upgrade_harness.tree_inventory(tmp_path, observed=observed) == {
                file.name: upgrade_harness.digest_file(file),
            }
    assert observed[file.name]["tag"] == f"0x{tag:08x}"
    assert observed[file.name]["target"] is None


@pytest.mark.parametrize("fault_kind, diagnostic", [
    (None, None),
    ("released launcher", None),
    ("missing released launcher", "invalid released updater residue"),
    ("wrong released launcher", "invalid released updater residue"),
    ("another old file", "unexpected paths created outside payload and update scratch"),
    ("neighbor", "unexpected paths created outside payload and update scratch"),
    ("directory", "unexpected paths created outside payload and update scratch"),
    ("old launcher", "unexpected paths created outside payload and update scratch"),
    ("malformed receipt", "invalid core update receipt"),
    ("wrong baseline", "core update plan version mismatch"),
    ("wrong candidate", "core update plan version mismatch"),
    ("wrong run", "invalid core update receipt"),
    ("missing proposal", "invalid core update proposal"),
    ("declaration change", "invalid core update live declaration"),
    ("proposed declaration change", "invalid core update proposal artifact"),
    ("candidate collision", "candidate payload overlaps baseline-only path"),
    ("pre-handoff loss", "rollback tree differs"),
    ("loss on both sides of handoff", "rollback tree differs"),
    ("pre-handoff file replaced by directory", "candidate payload overlaps baseline-only path"),
    ("pre-handoff file replaced with different case", "candidate payload overlaps baseline-only path"),
    ("scratch sibling", "unexpected.txt"),
    ("rollback backup changed", "core update backup bytes differ"),
    ("rollback before replacement", "rollback did not reach the injected replacement failure"),
    ("smoke mutation", "user-file.txt"),
    ("rollback", None),
    ("pre-handoff directory", None),
    ("pre-handoff directory with helper loss", "rollback tree differs"),
    ("untouched setup", None),
    ("respelled payload", None),
    ("linked customised", None),
    ("linked unmodified", None),
    ("linked rollback", None),
    ("escaping link", "link leaves installation"),
    ("late smoke failure", "fixture smoke failure"),
])
def test_continuity_success_accounts_for_all_paths(tmp_path, monkeypatch, continuity_guest,
                                                  fault_kind, diagnostic):
    kit, _, payload = continuity_guest
    released = fault_kind in {"released launcher", "missing released launcher",
                              "wrong released launcher", "another old file", "late smoke failure"}
    inputs_path = kit / "inputs.json"
    inputs = json.loads(inputs_path.read_bytes())
    if released:
        inputs["baseline_version"] = "3.13.2"
        inputs["candidate_version"] = "3.13.3"
        upgrade_harness.write_json(inputs_path, inputs)
    launcher = b"baseline launcher"
    collision = {"pre-handoff file replaced by directory": "_sys/new",
                 "pre-handoff file replaced with different case": "_sys/NEW"}.get(fault_kind)
    if fault_kind == "candidate collision":
        local_backup = "_sys/tool-catalog.v1.json.bak-fixture"
        payload[local_backup] = b"newly shipped file"
        with zipfile.ZipFile(kit / "candidate.zip", "a") as bundle:
            bundle.writestr(local_backup, payload[local_backup])
        inputs["candidate_sha256"] = upgrade_harness.digest_file(kit / "candidate.zip")
        upgrade_harness.write_json(inputs_path, inputs)

    def seed_declarations(root, *, custom):
        assert custom
        (root / "user-file.txt").write_bytes(b"user data")
        if fault_kind == "candidate collision":
            (root / next(reversed(payload))).write_bytes(b"local declaration backup")
        if collision:
            (root / collision).write_bytes(b"protected file")
        engine_sha = upgrade_harness.digest_file(kit / "media/engine.zip")
        (root / "_sys/runtimes.json").write_bytes(json.dumps(
            {"runtimes": {"python": {"sha256": engine_sha}}}, separators=(",", ":"),
        ).encode("utf-8"))
        (root / "_sys/tool-catalog.v1.json").write_bytes(b'{"tools":[]}')

    def update(root, sys_dir, fault, env, version, expected, *, continuity, interpreter, scenario):
        scratch = sys_dir / "data/temp/core-update" / version
        if fault_kind == "untouched setup":
            assert not (root / "user-file.txt").exists()
            assert not (sys_dir / "runtimes.json").exists()
            assert not (sys_dir / "tool-catalog.v1.json").exists()
        scratch.mkdir(parents=True)
        backup = scratch / "backup"
        journal = scratch / "journal.json"
        plan = {"current_version": inputs["baseline_version"], "target_version": version,
                "backup_dir": str(backup), "journal_path": str(journal), "target_dir": str(root),
                "staged_dir": str(scratch / "staged"), "parent_pid": os.getpid(), "sys_dir_name": "_sys"}
        if fault_kind == "wrong baseline":
            plan["current_version"] = "7.1.0"
        if fault_kind == "wrong candidate":
            plan["target_version"] = "7.2.5"
        upgrade_harness.write_json(scratch / "plan.json", plan)
        archive = sys_dir / "data/state/update/proposals"
        monkeypatch.setattr(check_tool_updates, "_SYS_DIR", sys_dir)
        monkeypatch.setattr(check_tool_updates, "_PORTABLE_ROOT", root)
        monkeypatch.setattr(check_tool_updates, "RUNTIMES_PATH", sys_dir / "runtimes.json")
        monkeypatch.setattr(check_tool_updates, "CATALOG_PATH", sys_dir / "tool-catalog.v1.json")
        monkeypatch.setattr(check_tool_updates, "ARCHIVE_ROOT", archive)
        proposal = check_tool_updates.run(propose_diff=True, only=["core"])
        artifact = root / proposal["artifact_dir"]
        code, applied = check_tool_updates.apply_proposal(artifact, yes=True)
        assert code == 0, applied
        receipt = {"artifact_dir": proposal["artifact_dir"], "planned_changes": applied["planned_changes"],
                   "applied": [], "reverted": [], "deferred": [], "errors": []}
        receipt_path = updater._write_update_receipt(sys_dir, receipt)
        receipt["core_handoff"] = True
        if fault_kind == "wrong run":
            receipt["artifact_dir"] += "-1"
        if fault_kind == "malformed receipt":
            receipt["errors"] = {}
        check_tool_updates._atomic_write_json(receipt_path, receipt)
        if fault_kind == "neighbor":
            (artifact / "unexpected.txt").touch()
        if fault_kind == "directory":
            (artifact / "unexpected-directory").mkdir()
        if fault_kind == "old launcher" or (released and fault_kind != "missing released launcher"):
            (root / "Engram.exe.old").write_bytes(b"wrong" if fault_kind == "wrong released launcher" else launcher)
        if fault_kind == "another old file":
            (root / "another.exe.old").write_bytes(launcher)
        if fault_kind == "missing proposal":
            (artifact / "proposal.json").unlink()
        if fault_kind == "declaration change":
            upgrade_harness.write_json(sys_dir / "tool-catalog.v1.json", {"tools": [{"tool_id": "changed"}]})
        if fault_kind == "proposed declaration change":
            upgrade_harness.write_json(artifact / "tool-catalog.proposed.json", {"tools": [{"tool_id": "changed"}]})
        shutil.copyfile(kit / "candidate.zip", scratch / "update.zip")
        shutil.copyfile(sys_dir / "core/core_update_helper.ps1", scratch / "core_update_helper.ps1")
        upgrade_harness.provisioner._extract(kit / "candidate.zip", scratch / "staged")
        upgrade_harness.write_json(scratch / "updater-artifact.json", {"artifact_dir": applied["artifact_dir"]})
        created = []
        for path in payload:
            if (root / path).is_file():
                (backup / path).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(root / path, backup / path)
            else:
                created.append(path.replace("/", "\\"))
        upgrade_harness.write_json(journal, {"status": expected, "created_files": created})
        if expected == "FAILED_ROLLED_BACK":
            pre_handoff_dir = fault_kind in {"pre-handoff directory", "pre-handoff directory with helper loss"}
            if pre_handoff_dir:
                (sys_dir / "new").mkdir()
            if fault_kind == "pre-handoff directory with helper loss":
                (root / "pre-handoff-only.txt").touch()
            if fault_kind in {"pre-handoff loss", "loss on both sides of handoff"}:
                (root / "user-file.txt").unlink()
            if collision:
                (root / collision).unlink()
            write_handoff(fault.with_suffix(".inventory.json"), root, scratch, interpreter)
            if fault_kind == "pre-handoff directory with helper loss":
                (root / "pre-handoff-only.txt").unlink()
            if fault_kind == "loss on both sides of handoff":
                (sys_dir / "defaults/runtimes.json").unlink()
            (sys_dir / "new").mkdir(exist_ok=True)
            (scratch / "journal.json.undo").write_text("ROLLBACK_IN_PROGRESS\n", encoding="utf-8")
            if fault_kind != "rollback before replacement":
                (scratch / "journal.json.replaced").write_bytes(b"INJECTED_AFTER_REPLACEMENT\n")
            if fault_kind == "scratch sibling":
                (scratch / "unexpected.txt").touch()
            if fault_kind == "rollback backup changed":
                (backup / "_sys/env.json").write_bytes(b"changed by helper")
            return applied["artifact_dir"]
        for path, content in payload.items():
            dest = root / (path.replace("payload.txt", "PAYLOAD.txt") if fault_kind == "respelled payload" else path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)
        return applied["artifact_dir"]

    monkeypatch.setattr(upgrade_harness, "seed_continuity_root", seed_declarations)
    monkeypatch.setattr(upgrade_harness, "public_update", update)
    if fault_kind == "late smoke failure":
        def fail_smoke(*args, **kwargs):
            raise ValueError("fixture smoke failure")
        monkeypatch.setattr(upgrade_harness, "continuity_smoke", fail_smoke)
    elif fault_kind in ("smoke mutation", "linked customised", "linked unmodified"):
        original_command = upgrade_harness.installed_command

        def smoke_command(script, args, outside, env):
            match args:
                case ["version"]:
                    return inputs["candidate_version"]
                case ["doctor", "--json"]:
                    if fault_kind == "smoke mutation":
                        (outside.parent / "installed/user-file.txt").unlink()
                    return '{"status":"success","checks":[{"name":"root_path","ok":true,"level":"ok"}]}'
                case ["apps", "list", "--json"]:
                    return '[{"variants":[{"aliases":["fixture-tool"]}]}]'
                case ["brief", "preview", "--json"]:
                    return '{"disclosure":"TEST_ONLY"}'
                case ["migrate-layout", "--dry-run"]:
                    return "Layout Migration Summary [DRY RUN]"
                case []:
                    return "continuity-fixture"
                case _:
                    return original_command(script, args, outside, env)

        monkeypatch.setattr(upgrade_harness, "installed_command", smoke_command)
    else:
        monkeypatch.setattr(upgrade_harness, "continuity_smoke", lambda *args: None)
    out = tmp_path / "receipt.json"
    work = tmp_path / "work"
    freeze_fixture(kit, work)
    if fault_kind and (fault_kind.startswith("linked ") or fault_kind == "escaping link"):
        root = work / "installed"
        (root / "fixture-data").mkdir()
        (root / "fixture-data/file.txt").write_bytes(b"fixture data")
        make_test_link(root / "fixture-link", "fixture-data", directory=True)
        if fault_kind == "escaping link":
            make_test_link(root / "escape", "../outside", directory=True)
        else:
            interpreter = work / "outside/python.exe"
            interpreter.write_bytes(b"fixture interpreter")
            make_test_link(root / "interpreter-link", "../outside/python.exe")
            setup = work / "setup.json"
            upgrade_harness.write_json(setup, json.loads(setup.read_bytes()) | {
                "base_executable": str(interpreter),
                "base_executable_identity": upgrade_harness.interpreter_identity(interpreter),
            })
    scenario = {"pre-handoff loss": "rollback", "pre-handoff file replaced by directory": "rollback",
                "pre-handoff file replaced with different case": "rollback",
                "loss on both sides of handoff": "rollback",
                "rollback before replacement": "rollback", "pre-handoff directory": "rollback",
                "pre-handoff directory with helper loss": "rollback",
                "scratch sibling": "rollback", "rollback backup changed": "rollback", "rollback": "rollback",
                 "untouched setup": "unmodified", "linked unmodified": "unmodified",
                 "linked rollback": "rollback"}.get(fault_kind, "customised")
    result = upgrade_harness.main(["continuity-run", str(kit), str(work), str(out), scenario])
    receipt = json.loads(out.read_bytes())
    if fault_kind == "escaping link":
        assert receipt["failure"]["reparse"]["target"] == "../outside"
        assert receipt["failure"]["reparse"]["tag"]
    if fault_kind and fault_kind.startswith("linked "):
        observed = receipt[scenario]["reparse_points"]["pre-update-inventory"]["fixture-link"]
        assert observed["kind"] == "symlink" and observed["target"] == "fixture-data"
    if diagnostic:
        assert result == 1, receipt
        assert receipt["status"] == "HOLD"
        assert diagnostic in receipt["error"], receipt
        if fault_kind == "late smoke failure":
            verified = receipt["customised"]["verified_files"]
            assert len(verified) == 19
            assert verified["Engram.exe.old"] == hashlib.sha256(launcher).hexdigest()
            assert all(re.fullmatch(r"[a-f0-9]{64}", digest) for digest in verified.values())
        if fault_kind == "pre-handoff loss":
            assert receipt["rollback"]["helper_undo"]["status"] == "PASS"
        if fault_kind == "loss on both sides of handoff":
            evidence = receipt["rollback"]
            assert "defaults/runtimes.json" in evidence["helper_undo"]["error"]
            assert "user-file.txt" in evidence["pre_update_inventory_error"]
        if fault_kind == "pre-handoff directory with helper loss":
            assert "_sys/new" in receipt["rollback"]["pre_update_leftover_empty_directories"]
        if fault_kind == "scratch sibling":
            backup = "_sys/data/temp/core-update/7.2.4/backup/_sys/env.json"
            assert receipt["rollback"]["verified_files"][backup] == hashlib.sha256(b"baseline").hexdigest()
        if fault_kind == "smoke mutation":
            assert receipt["failure"]["step"] == "post-smoke-inventory"
        extra_name = {"neighbor": "unexpected.txt", "directory": "unexpected-directory",
                      "another old file": "another.exe.old",
                      "old launcher": "Engram.exe.old"}.get(fault_kind)
        if extra_name:
            unexpected, = receipt["customised"]["unexpected_paths"]
            assert Path(unexpected).name == extra_name
    else:
        assert result == 0, receipt
        assert receipt["status"] == "PASS"
        if scenario == "rollback":
            assert receipt[scenario]["pre_update_inventory"] == "PASS"
            if fault_kind == "pre-handoff directory":
                assert receipt[scenario]["helper_undo"]["leftover_empty_directories"] == []
                assert "_sys/new" in receipt[scenario]["pre_update_leftover_empty_directories"]
            else:
                assert receipt[scenario]["helper_undo"]["leftover_empty_directories"] == ["_sys/new"]
            backup = "_sys/data/temp/core-update/7.2.4/backup/_sys/env.json"
            assert receipt[scenario]["verified_files"][backup] == hashlib.sha256(b"baseline").hexdigest()
            marker = "_sys/data/temp/core-update/7.2.4/journal.json.replaced"
            assert receipt[scenario]["verified_files"][marker] == hashlib.sha256(
                b"INJECTED_AFTER_REPLACEMENT\n").hexdigest()
        if scenario == "unmodified":
            assert receipt["pack"] == "NOT_RUN"
            assert receipt[scenario]["lite"] is None
        if fault_kind == "respelled payload":
            assert receipt[scenario]["respelled_paths"] == {"_sys/new/PAYLOAD.txt": "_sys/new/payload.txt"}
        if released:
            assert receipt[scenario]["verified_files"]["Engram.exe.old"] == hashlib.sha256(launcher).hexdigest()


def test_continuity_verifies_managed_python_before_provisioning(tmp_path, monkeypatch, continuity_guest):
    kit, archive, _ = continuity_guest
    archive.write_bytes(b"tampered managed Python")
    work = tmp_path / "work"
    freeze_fixture(kit, work)

    def extract(package, destination):
        pytest.fail(f"provisioning started before managed Python was verified: {package.name}")

    monkeypatch.setattr(upgrade_harness.provisioner, "_extract", extract)
    out = tmp_path / "receipt.json"
    assert upgrade_harness.main(["continuity-run", str(kit), str(work), str(out), "customised"]) == 1
    receipt = json.loads(out.read_bytes())
    assert receipt["pack"] == "NOT_RUN"
    assert receipt["failure"] == {
        "step": "released-updater-inputs", "category": "input verification",
        "last_output": [f"reviewed managed Python digest mismatch inside guest: {archive.name}"],
    }


@pytest.mark.skipif(os.name != "nt", reason="the public release command is a Windows batch file")
@pytest.mark.parametrize(("mode", "embeddable"), [
    ("matching", False), ("missing", False), ("wrong invocation", False), ("matching", True),
    ("linked handoff", False),
])
def test_public_update_transports_artifact_from_installed_command(tmp_path, mode, embeddable):
    root = tmp_path / "installed"
    sys_dir = root / "_sys"
    core = sys_dir / "core"
    site_packages = sys_dir / "env/python/Lib/site-packages"
    site_packages.mkdir(parents=True)
    if embeddable:
        interpreter = copy_embeddable_engine(sys_dir / "env/python", enable_site=True)
        flags = "-B -X utf8"
        load_hook = ""
    else:
        interpreter = Path(sys.executable)
        flags = "-I -S -B"
        load_hook = f"site.addsitedir({str(site_packages)!r})"
    core.mkdir()
    (core / "__init__.py").touch()
    (core / "root.py").write_text("def bootstrap_root_package(path): pass\n", encoding="utf-8")
    helper = core / "core_update_helper.ps1"
    helper.write_bytes(b"fixture released helper")
    (core / "provisioner.py").write_text(
        "def _launch_detached_powershell_helper(helper, plan, workdir): pass\n", encoding="utf-8",
    )
    artifact_dir = "_sys/data/state/update/proposals/2026-01-01T00-00-00Z"
    (core / "updater.py").write_text(
        f"""from pathlib import Path
import json, shutil
from core import provisioner

def run(ctx):
    assert ctx["migration"] == "completed"
    root = Path(__file__).resolve().parent
    scratch = root.parent / "data/temp/core-update/7.2.4"
    scratch.mkdir(parents=True)
    helper = scratch / "core_update_helper.ps1"
    shutil.copyfile(root / helper.name, helper)
    plan = scratch / "plan.json"
    plan.touch()
    provisioner._launch_detached_powershell_helper(helper, plan, scratch)
    (scratch / "journal.json").write_text(json.dumps({{"status": "COMPLETED"}}))
    return {{"status": "success", "apply_result": {{"artifact_dir": {artifact_dir!r}}}}}
""", encoding="utf-8",
    )
    dispatcher = root / "test_dispatcher.py"
    dispatcher.write_text(
        f"""import json, site, sys
from pathlib import Path
assert sys.argv[1:] == ["update", "--only", "core", "--yes"]
{load_hook}
from core import updater
assert updater.run({{"migration": "completed"}})["status"] == "success"
scratch = Path({str(sys_dir / "data/temp/core-update/7.2.4")!r})
transport = scratch / "updater-artifact.json"
if {mode!r} == "missing":
    transport.unlink(missing_ok=True)
elif {mode!r} == "wrong invocation":
    transport.write_text(json.dumps({{"invocation": "another-run", "artifact_dir": {artifact_dir!r}}}))
(scratch / "snapshot-ran").touch()
""", encoding="utf-8",
    )
    (root / "engram.cmd").write_text(
        f'@echo off\n"{interpreter}" {flags} "%~dp0test_dispatcher.py" %*\nexit /b %errorlevel%\n',
        encoding="utf-8",
    )
    update_args = (root, sys_dir, tmp_path / "unused.ps1", dict(os.environ), "7.2.4", "COMPLETED")
    if mode == "linked handoff":
        update_args[2].write_text("exit 0\n", encoding="ascii")
        make_test_link(root / "dispatcher-link", "test_dispatcher.py")
    if mode in ("matching", "linked handoff"):
        assert upgrade_harness.public_update(*update_args, continuity=True) == artifact_dir
        if mode == "linked handoff":
            handoff = upgrade_harness.read_handoff(update_args[2])
            assert handoff["dispatcher-link"]["target"] == "test_dispatcher.py"
    else:
        with pytest.raises(ValueError, match="updater-artifact.json for this invocation"):
            upgrade_harness.public_update(*update_args, continuity=True)
    assert (sys_dir / "data/temp/core-update/7.2.4/snapshot-ran").is_file()
    assert not list(site_packages.iterdir())


@pytest.mark.parametrize("relation", (-1, 0, 1))
def test_continuity_candidate_preserves_branch_version_or_holds(tmp_path, relation):
    build = tmp_path / "source"
    metadata = build / "_sys/core/version.json"
    metadata.parent.mkdir(parents=True)
    original = b'{"version":"7.2.3","fixture":true}'
    metadata.write_bytes(original)
    (build / "Engram.exe").write_bytes(b"wrapper fixture")
    output = tmp_path / "output"
    baseline = f"7.2.{3 + relation}"
    if relation >= 0:
        with pytest.raises(ValueError, match="^HOLD:"):
            upgrade_harness.build_continuity_candidate(build, output, baseline)
        assert not output.exists()
    else:
        package, version, digest = upgrade_harness.build_continuity_candidate(build, output, baseline)
        assert version == "7.2.3"
        assert hashlib.sha256(package.read_bytes()).hexdigest() == digest
        assert upgrade_harness.verify_portable_zip(package, version, digest, manifest=True)
        with zipfile.ZipFile(package) as archive:
            assert archive.read("_sys/core/version.json") == original
    assert metadata.read_bytes() == original


def test_continuity_checkout_declares_reviewed_version():
    from _sys.core.version import VERSION

    assert json.loads((_SYS_DIR / "core/version.json").read_bytes())["version"] == VERSION


@pytest.mark.parametrize("custom", [True, False])
def test_continuity_seed_and_receipt(tmp_path, custom):
    root = tmp_path / "installed"
    sys_dir = root / "_sys"
    for filename in ("env.json", "defaults/runtimes.json", "defaults/tool-catalog.v1.json"):
        dest = sys_dir / filename
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(_SYS_DIR / filename, dest)
    stock_env = (sys_dir / "env.json").read_bytes()
    stock_tree = upgrade_harness.tree_inventory(root)
    upgrade_harness.seed_continuity_root(root, custom=custom)
    if not custom:
        assert upgrade_harness.tree_inventory(root) == stock_tree
        return
    seeded_env = (sys_dir / "env.json").read_bytes()
    scripts = sorted(p.name for p in (sys_dir / "cli").glob("*.cmd"))
    assert len(scripts) == (2 if custom else 1)
    assert root.joinpath("shell.cmd").is_file() == custom
    assert root.joinpath(".peerhub").is_dir()
    assert root.joinpath(".engram/codex/sessions/fixture.jsonl").is_file()
    assert (seeded_env != stock_env) == custom
    tools = json.loads((sys_dir / "tool-catalog.v1.json").read_bytes())["tools"]
    tool, = [tool for tool in tools if "fixture-tool" in tool["aliases"]]
    assert (sys_dir / "tool-catalog.v1.json.bak-fixture").read_bytes() == (
        sys_dir / "tool-catalog.v1.json").read_bytes()
    assert (sys_dir / "tools" / tool["tool_id"] / ".install_manifest.json").is_file()
    assert (sys_dir / "local.config.bat").is_file() == custom

    for filename in ("runtimes.json", "tool-catalog.v1.json"):
        live = sys_dir / filename
        proposed = tmp_path / filename
        check_tool_updates._write_json(proposed, json.loads(live.read_bytes()))
        assert live.read_bytes() != proposed.read_bytes(), filename

    scratch = sys_dir / "data/temp/core-update/7.2.4"
    backup = scratch / "backup"
    backup_env = backup / "_sys/env.json"
    backup_env.parent.mkdir(parents=True)
    backup_env.write_bytes(seeded_env)
    journal = scratch / "journal.json"
    journal.write_text('{"status":"COMPLETED"}', encoding="utf-8")
    (scratch / "plan.json").write_text(json.dumps({
        "backup_dir": str(backup), "journal_path": str(journal)
    }), encoding="utf-8")
    (sys_dir / "env.json").write_bytes(stock_env)
    receipt = upgrade_harness.verify_env_backup(root, scratch, seeded_env, stock_env)
    assert receipt == {
        "backup_path": backup_env.relative_to(root).as_posix(),
        "backup_sha256": hashlib.sha256(seeded_env).hexdigest(),
        "backup_bytes_equal": True,
        "candidate_bytes_equal": True,
        "journal_status": "COMPLETED",
    }
    backup_env.write_bytes(b"changed")
    with pytest.raises(ValueError, match="backup"):
        upgrade_harness.verify_env_backup(root, scratch, seeded_env, stock_env)


def test_continuity_custom_catalog_is_visible_to_apps(tmp_path):
    from core import apps_catalog

    sys_dir = tmp_path / "_sys"
    shutil.copytree(_SYS_DIR / "defaults", sys_dir / "defaults")
    shutil.copyfile(_SYS_DIR / "env.json", sys_dir / "env.json")
    upgrade_harness.seed_continuity_root(tmp_path, custom=True)
    inventory = apps_catalog.load(sys_dir)
    tool = inventory["aliases"]["fixture-tool"]
    assert tool in inventory["overrides"]
    assert "fixture-tool" in inventory["items"][tool]["variants"][0]["aliases"]


def test_continuity_rejects_mutated_seeded_user_file(tmp_path):
    user_file = tmp_path / ".engram/codex/sessions/fixture.jsonl"
    user_file.parent.mkdir(parents=True)
    user_file.write_bytes(b"before")
    before = upgrade_harness.tree_inventory(tmp_path)
    user_file.write_bytes(b"after")
    with pytest.raises(ValueError, match="fixture.jsonl"):
        upgrade_harness.verify_rollback_tree(before, upgrade_harness.tree_inventory(tmp_path), set())


@pytest.mark.parametrize("git_config", [False, True])
def test_continuity_real_launcher_probe(tmp_path, git_config):
    root = tmp_path / "installed"
    upgrade_harness.stage_continuity_code(_SYS_DIR.parent, root)
    shutil.copyfile(_SYS_DIR / "env.json", root / "_sys/env.json")
    (root / "workspace").mkdir()
    if git_config:
        config = root / ".engram/git/.gitconfig"
        config.parent.mkdir(parents=True)
        config.write_text("[user]\n    name = Fixture\n", encoding="utf-8")
    env = upgrade_harness.isolated_profile(tmp_path / "profile")
    result = upgrade_harness.launcher_probe(root, tmp_path, env, custom=False)
    assert result.get("GIT_CONFIG_GLOBAL") == (".engram/git/.gitconfig" if git_config else None)


def test_continuity_rollback_receipt_lists_only_expected_empty_directories(tmp_path):
    before = upgrade_harness.tree_inventory(tmp_path)
    (tmp_path / "candidate-only").mkdir()
    assert upgrade_harness.verify_rollback_tree(
        before, upgrade_harness.tree_inventory(tmp_path), {"candidate-only"}
    ) == ["candidate-only"]
    (tmp_path / "candidate-only/extra.txt").touch()
    with pytest.raises(ValueError, match="extra.txt"):
        upgrade_harness.verify_rollback_tree(
            before, upgrade_harness.tree_inventory(tmp_path), {"candidate-only"}
        )
