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
import sys
import subprocess
import zipfile
import urllib.error
from io import BytesIO
from pathlib import Path
import pytest

from _sys.core.root import find_root

_SYS_DIR = find_root(__file__)
if str(_SYS_DIR) not in sys.path:
    sys.path.insert(0, str(_SYS_DIR))
if str(_SYS_DIR / "core") not in sys.path:
    sys.path.insert(0, str(_SYS_DIR / "core"))

from core import env_manifest, provisioner, python_registry, updater, version_resolver
from checks import check_tool_updates
from tools.release_gate import upgrade_harness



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
    for root, revision in ((target, historical), (source, "HEAD")):
        archive = subprocess.check_output(["git", "archive", "--format=zip", revision, "--", *portable_paths],
                                          cwd=_SYS_DIR.parent, timeout=45)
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
    receipt = upgrade_harness.run_upgrade_gate(target, candidate, identity, "v3.11.13")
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
    assert (target_dir / "Engram.exe.old").read_bytes() == prev_exe_bytes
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
    if ([string]$source -like "$($global:wavePayload.backup_dir)*") {
        (Get-Content $global:wavePayload.journal_path | ConvertFrom-Json).status |
            Set-Content $Observed
        if ($UndoFails -eq 'True') { throw 'injected undo failure' }
    }
    if ($LiteralPath) {
        Microsoft.PowerShell.Management\Copy-Item -LiteralPath $LiteralPath -Destination $Destination -Force:$Force -Recurse:$Recurse
    } else {
        Microsoft.PowerShell.Management\Copy-Item -Path $Path -Destination $Destination -Force:$Force -Recurse:$Recurse
    }
    if ([string]$source -like "$($global:wavePayload.staged_dir)*" -and
        (Test-Path (Join-Path $global:wavePayload.target_dir '""" + sys_name + r"""/core/introduced.txt'))) {
        throw 'injected failure after candidate file creation'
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

    def test_upgrade_gate_offline_success(self):
        with self.temporary_directory() as temp:
            target, candidate, identity = self.fixture(Path(temp))
            evidence = upgrade_harness.run_upgrade_gate(target, candidate, identity, "v1.0.0")
            self.assertEqual(evidence["updater_source"], "previous")
            self.assertEqual(evidence["scenarios"], {"upgrade": "PASS", "rollback": "PASS"})

    def test_upgrade_gate_offline_failure_rollback(self):
        with self.temporary_directory() as temp:
            target, candidate, identity = self.fixture(Path(temp), previous_seam=False)
            evidence = upgrade_harness.run_upgrade_gate(target, candidate, identity, "v1.0.0")
            self.assertEqual(evidence["updater_source"], "candidate")
            self.assertEqual(evidence["scenarios"]["rollback"], "PASS")

    def test_candidate_version_equal_previous_stable_holds(self):
        with self.temporary_directory() as temp:
            target, candidate, identity = self.fixture(
                Path(temp), prev_version="3.7.0", cand_version="3.7.0", cand_tag="candidate-3.7.0"
            )
            with self.assertRaises(ValueError) as ctx:
                upgrade_harness.run_upgrade_gate(target, candidate, identity, "v3.7.0")
            self.assertIn("HOLD: candidate version 3.7.0 is not newer than previous v3.7.0", str(ctx.exception))

    def test_candidate_version_older_than_previous_holds(self):
        with self.temporary_directory() as temp:
            target, candidate, identity = self.fixture(
                Path(temp), prev_version="1.0.1", cand_version="1.0.0", cand_tag="v1.0.0"
            )
            with self.assertRaises(ValueError) as ctx:
                upgrade_harness.run_upgrade_gate(target, candidate, identity, "v1.0.1")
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
                    )
                self.assertIn("updater did not start a core update: Everything Engram can check is up to date.", str(ctx.exception))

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
            Set-Content -LiteralPath ($PlanPath + '.fault') 'candidate file copied'
            throw 'injected replacement failure'
        }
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
        r"(?ms)^      - name: Select and download the latest published stable portable baseline\n(.*?)(?=^      - |\Z)",
        workflow,
    ).group(1)
    assert re.search(r"(?m)^        id: continuity-baseline$", selector)
    assert "releases?per_page=100" in selector
    assert "--paginate" in selector
    assert "select-baseline" in selector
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
        r"(?ms)^      - name: Select and download the latest published stable portable baseline\n(.*?)(?=^      - |\Z)",
        workflow,
    ).group(1)
    receipt = re.search(
        r"(?ms)^      - name: Ensure continuity receipt on failure\n(.*?)(?=^      - |\Z)",
        workflow,
    ).group(1)
    assert re.search(r"(?m)^        if: \$\{\{ success\(\) && github\.ref_type != 'tag' \}\}$", selector)
    assert re.search(r"(?m)^        if: always\(\) && github\.ref_type != 'tag'$", receipt)


@pytest.mark.parametrize("embeddable", (False, True), ids=("isolated", "embeddable"))
def test_continuity_guest_start(tmp_path, embeddable):
    checkout = _SYS_DIR.parent
    workflow = (checkout / ".github/workflows/sandbox-gate.yml").read_text(encoding="utf-8")
    guest = re.search(
        r"(?m)^\s*\$container = docker create .* C:\\kit\\engine\\python\.exe "
        r"(?P<flags>.*?) C:\\kit\\(?P<script>\S+\.py) (?P<command>continuity-run) ",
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
        interpreter = Path(getattr(sys, "_base_executable", sys.executable))
        path_files = list(interpreter.parent.glob("python3*._pth"))
        if len(path_files) != 1:
            pytest.skip("Windows embeddable Python is not available locally")
        path_file, = path_files
        engine = kit / "engine"
        engine.mkdir()
        for pattern in ("python.exe", "*.dll", "*.pyd", "python3*.zip"):
            for runtime_file in interpreter.parent.glob(pattern):
                shutil.copyfile(runtime_file, engine / runtime_file.name)
        # Reuse the distribution's path file with site left disabled as in the guest.
        (engine / path_file.name).write_bytes(
            re.sub(rb"(?m)^import site(?=\r?$)", b"#import site", path_file.read_bytes())
        )
        interpreter = engine / interpreter.name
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

    # The real command verifies both archives before it creates the work path.
    # Block that creation to stop just before the guest network check.
    work = tmp_path / "existing-work"
    work.mkdir()
    receipt_path = tmp_path / "continuity.json"
    result = subprocess.run(
        [str(interpreter), *flags, *guest["flags"].split(), str(script),
         guest["command"], str(kit), str(work), str(receipt_path)],
        cwd=tmp_path, env=env, capture_output=True, text=True, encoding="utf-8", timeout=30,
    )
    assert result.returncode == 1, result.stderr
    assert receipt_path.is_file(), result.stderr
    receipt = json.loads(receipt_path.read_bytes())
    with pytest.raises(FileExistsError) as error:
        work.mkdir()
    assert receipt["error"] == str(error.value)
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
        bundle.writestr("_sys/env.json", b"baseline")
        bundle.writestr("_sys/core/version.json", '{"version": "7.2.3"}')
        bundle.write(_SYS_DIR / "core/env_manifest.py", "_sys/core/env_manifest.py")
        bundle.writestr("_sys/runtimes.json", json.dumps({
            "runtimes": {"python": {"sha256": upgrade_harness.digest_file(engine)}}
        }))
        for filename in ("version_resolver.py", "provisioner.py", "core_update_helper.ps1"):
            bundle.writestr(f"_sys/core/{filename}", "ENGRAM_UPDATE_CANDIDATE_SHA256")
    payload = {"_sys/env.json": b"candidate", "_sys/new/payload.txt": b"new payload"}
    with zipfile.ZipFile(candidate, "w") as bundle:
        for filename, content in payload.items():
            bundle.writestr(filename, content)
    (kit / "inputs.json").write_text(json.dumps({
        "baseline_version": "7.2.3", "baseline_sha256": upgrade_harness.digest_file(baseline),
        "candidate_version": "7.2.4", "candidate_zip": candidate.name,
        "candidate_sha256": upgrade_harness.digest_file(candidate),
        "pack_media_sha256": upgrade_harness.digest_file(releases),
        "managed_python_sha256s": {archive.name: upgrade_harness.digest_file(archive).upper()},
    }), encoding="utf-8")

    pack = {"package": "contentflow", "profile": "lite", "version": "7.2.3",
            "installed_version": "7.2.3", "state": "installed"}
    monkeypatch.setattr(upgrade_harness, "verify_portable_zip", lambda *args, **kwargs: {
        name: hashlib.sha256(content).hexdigest() for name, content in payload.items()
    } if kwargs.get("manifest") else {})
    monkeypatch.setattr(upgrade_harness, "disconnected_check", lambda *args: None)
    monkeypatch.setattr(upgrade_harness, "seed_continuity_root", lambda *args, **kwargs: None)
    run_command = upgrade_harness.run_command

    def run_fixture_engine(argv, cwd, env, **kwargs):
        # The engine ZIP is a fixture. Run the same script with local Python.
        assert Path(argv[0]).relative_to(tmp_path).parts[2:] == ("_sys", "env", "python", "python.exe")
        return run_command([sys.executable, *argv[1:]], cwd, env, **kwargs)

    monkeypatch.setattr(upgrade_harness, "run_command", run_fixture_engine)
    monkeypatch.setattr(upgrade_harness, "installed_command", lambda *args: json.dumps([pack]))
    monkeypatch.setattr(upgrade_harness, "require_idle_install", lambda *args: None)
    monkeypatch.setattr(upgrade_harness, "launcher_probe", lambda *args, **kwargs: {})
    monkeypatch.setattr(upgrade_harness, "verify_env_backup", lambda *args: {})
    monkeypatch.setattr(upgrade_harness, "continuity_smoke", lambda *args: None)
    return kit, archive, payload


def test_continuity_commits_baseline_identity_before_managed_python(tmp_path, monkeypatch, continuity_guest):
    kit, _, _ = continuity_guest
    installed_command = upgrade_harness.installed_command
    owners = set()

    def check_owner(script, args, outside, env):
        if args[:2] == ["python", "install"]:
            sys_dir = script.parent / "_sys"
            # The same registry ownership check used by the real install command.
            owners.add(python_registry.new_document(sys_dir)["installation_id"])
            manifest = env_manifest.read_manifest(sys_dir).data
            assert manifest["engram_version"] == "7.2.3"
            assert manifest["adopted_from_evidence"] is False
            assert (sys_dir / "data/last_base_dir.txt").read_text(encoding="utf-8") == str(script.parent)
        return installed_command(script, args, outside, env)

    monkeypatch.setattr(upgrade_harness, "installed_command", check_owner)

    def stop_at_handoff(*args, **kwargs):
        raise ValueError("fixture reached update handoff")

    monkeypatch.setattr(upgrade_harness, "public_update", stop_at_handoff)
    out = tmp_path / "receipt.json"
    assert upgrade_harness.main(["continuity-run", str(kit), str(tmp_path / "work"), str(out)]) == 1
    receipt = json.loads(out.read_bytes())
    assert receipt["error"] == "fixture reached update handoff", receipt
    assert len(owners) == 3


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
])
def test_continuity_success_accounts_for_all_paths(tmp_path, monkeypatch, continuity_guest,
                                                  fault_kind, diagnostic):
    kit, _, payload = continuity_guest
    released = fault_kind in {"released launcher", "missing released launcher",
                              "wrong released launcher", "another old file"}
    inputs_path = kit / "inputs.json"
    inputs = json.loads(inputs_path.read_bytes())
    if released:
        inputs["baseline_version"] = "3.13.2"
        inputs["candidate_version"] = "3.13.3"
        upgrade_harness.write_json(inputs_path, inputs)
    launcher = b"baseline launcher"

    def seed_declarations(root, *, custom):
        (root / "Engram.exe").write_bytes(launcher)
        engine_sha = upgrade_harness.digest_file(kit / "media/engine.zip")
        check_tool_updates._write_json(root / "_sys/runtimes.json", {"runtimes": {"python": {"sha256": engine_sha}}})
        check_tool_updates._write_json(root / "_sys/tool-catalog.v1.json", {"tools": []})

    def update(root, sys_dir, fault, env, version, expected, *, continuity):
        scratch = sys_dir / "data/temp/core-update" / version
        if expected == "FAILED_ROLLED_BACK":
            handoff = upgrade_harness.tree_inventory(root)
            for parent in scratch.relative_to(root).parents:
                if parent != Path("."):
                    handoff[parent.as_posix()] = None
            fault.with_suffix(".inventory.json").write_text(json.dumps(handoff), encoding="utf-8")
            (scratch / "staged").mkdir(parents=True)
            return
        scratch.mkdir(parents=True)
        plan = {"current_version": inputs["baseline_version"], "target_version": version}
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
        for path, content in payload.items():
            dest = root / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)
        return applied["artifact_dir"]

    monkeypatch.setattr(upgrade_harness, "seed_continuity_root", seed_declarations)
    monkeypatch.setattr(upgrade_harness, "public_update", update)
    out = tmp_path / "receipt.json"
    result = upgrade_harness.main(["continuity-run", str(kit), str(tmp_path / "work"), str(out)])
    receipt = json.loads(out.read_bytes())
    if diagnostic:
        assert result == 1, receipt
        assert receipt["status"] == "HOLD"
        assert diagnostic in receipt["error"], receipt
        extra_name = {"neighbor": "unexpected.txt", "directory": "unexpected-directory",
                      "another old file": "another.exe.old",
                      "old launcher": "Engram.exe.old"}.get(fault_kind)
        if extra_name:
            unexpected, = receipt["customised"]["unexpected_paths"]
            assert Path(unexpected).name == extra_name
    else:
        assert result == 0, receipt
        assert receipt["status"] == "PASS"
        if released:
            for name in ("customised", "unmodified"):
                assert receipt[name]["released_updater_residue"] == ["Engram.exe.old"]


def test_continuity_verifies_managed_python_before_provisioning(tmp_path, monkeypatch, continuity_guest):
    kit, archive, _ = continuity_guest
    archive.write_bytes(b"tampered managed Python")

    def extract(package, destination):
        pytest.fail(f"provisioning started before managed Python was verified: {package.name}")

    monkeypatch.setattr(upgrade_harness.provisioner, "_extract", extract)
    out = tmp_path / "receipt.json"
    assert upgrade_harness.main(["continuity-run", str(kit), str(tmp_path / "work"), str(out)]) == 1
    receipt = json.loads(out.read_bytes())
    assert receipt["pack"] == "NOT_RUN"
    assert receipt["error"] == f"reviewed managed Python digest mismatch inside guest: {archive.name}"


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
    upgrade_harness.seed_continuity_root(root, custom=custom)
    seeded_env = (sys_dir / "env.json").read_bytes()
    scripts = sorted(p.name for p in (sys_dir / "cli").glob("*.cmd"))
    assert len(scripts) == (2 if custom else 1)
    assert root.joinpath("shell.cmd").is_file() == custom
    assert root.joinpath(".peerhub").is_dir()
    assert root.joinpath(".engram/codex/sessions/fixture.jsonl").is_file()
    assert (seeded_env != stock_env) == custom
    assert json.loads((sys_dir / "tool-catalog.v1.json").read_bytes())["tools"][-1]["tool_id"] == "fixture-tool"
    assert (sys_dir / "tool-catalog.v1.json.bak-fixture").read_bytes() == (
        sys_dir / "tool-catalog.v1.json").read_bytes()
    assert (sys_dir / "tools/fixture-tool/.install_manifest.json").is_file()
    assert (sys_dir / "local.config.bat").is_file() == custom

    for filename in ("runtimes.json", "tool-catalog.v1.json"):
        live = sys_dir / filename
        proposed = tmp_path / filename
        check_tool_updates._write_json(proposed, json.loads(live.read_bytes()))
        assert live.read_bytes() == proposed.read_bytes(), filename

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
        "backup_bytes_equal": True,
        "candidate_bytes_equal": True,
        "journal_status": "COMPLETED",
    }
    backup_env.write_bytes(b"changed")
    with pytest.raises(ValueError, match="backup"):
        upgrade_harness.verify_env_backup(root, scratch, seeded_env, stock_env)


def test_continuity_rejects_mutated_seeded_user_file(tmp_path):
    user_file = tmp_path / ".engram/codex/sessions/fixture.jsonl"
    user_file.parent.mkdir(parents=True)
    user_file.write_bytes(b"before")
    before = upgrade_harness.tree_inventory(tmp_path)
    user_file.write_bytes(b"after")
    with pytest.raises(ValueError, match="fixture.jsonl"):
        upgrade_harness.verify_rollback_tree(before, upgrade_harness.tree_inventory(tmp_path), set())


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
