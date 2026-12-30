"""Test/CI-only offline upgrade staging and helper handoff harness."""
import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

# The embeddable guest interpreter leaves the script directory off sys.path.
# Resolve imports against this checkout or its staged copy before loading either package.
_REPO_ROOT = Path(__file__).resolve().parents[2]
_SYS_DIR_DEFAULT = _REPO_ROOT / "_sys"
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
if str(_SYS_DIR_DEFAULT) not in sys.path:
    sys.path.insert(0, str(_SYS_DIR_DEFAULT))
if str(_SYS_DIR_DEFAULT / "core") not in sys.path:
    sys.path.insert(0, str(_SYS_DIR_DEFAULT / "core"))

from core import pack_installed, provisioner, state_paths
from core.pack_launch import PACKS
from tools.release_gate.version_utils import parse_version

# Run the actual public updater in a child process so its helper can wait for exit.
_WORKER = r"""
import os, sys
from pathlib import Path
code_sys, target, fault, scratch = map(Path, sys.argv[1:5])
continuity = sys.argv[5] == "continuity"
sys.path[:0] = [str(code_sys), str(code_sys / "core")]
from core import updater, provisioner
# Candidate fallback uses candidate code, with installation paths bound to the previous tree.
for module in list(sys.modules.values()):
    filename = getattr(module, "__file__", None)
    if not filename or not Path(filename).resolve().is_relative_to(code_sys):
        continue
    for key, value in list(vars(module).items()):
        if isinstance(value, Path) and value.is_relative_to(code_sys.parent):
            setattr(module, key, target / value.relative_to(code_sys.parent))
import subprocess, hashlib, json, shutil
original_launch = provisioner._launch_detached_powershell_helper
original_helper = code_sys / "core/core_update_helper.ps1"
def launch(helper, plan, workdir):
    if continuity and (code_sys != target / "_sys" or
                       Path(helper).resolve() != scratch / "core_update_helper.ps1" or
                       Path(helper).read_bytes() != original_helper.read_bytes()):
        raise ValueError("handoff did not copy the installed release helper")
    if code_sys != target / "_sys":
        shutil.copyfile(original_helper, helper)
    if fault.is_file():
        return subprocess.Popen(["powershell.exe", "-NoProfile", "-NonInteractive",
            "-ExecutionPolicy", "Bypass", "-File", str(fault),
            "-Helper", str(helper), "-PlanPath", str(plan)], cwd=workdir, env=os.environ.copy())
    return original_launch(helper, plan, workdir)
provisioner._launch_detached_powershell_helper = launch
provisioner._default_sys_dir = lambda: target / "_sys"
result = updater.run({"args": ["--only", "core", "--yes"],
                      "sys_dir": target / "_sys", "base_dir": target, "state": {}})
if result.get("status") != "success":
    raise SystemExit(str(result))
if continuity and not fault.is_file():
    (scratch / "updater-artifact.json").write_text(
        json.dumps(result["apply_result"]["artifact_dir"]), encoding="utf-8")
if fault.is_file():
    def digest(path):
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    inventory = {p.relative_to(target).as_posix(): None if p.is_dir() else digest(p)
                 for p in target.rglob("*") if not p.is_relative_to(scratch)}
    fault.with_suffix(".inventory.json").write_text(json.dumps(inventory), encoding="utf-8")

"""

_FAULT = r"""
param($Helper, $PlanPath)
$global:payload = Get-Content -LiteralPath $PlanPath -Raw | ConvertFrom-Json
function Copy-Item {
    param($Path, $LiteralPath, $Destination, [switch]$Force, [switch]$Recurse)
    $source = if ($LiteralPath) { $LiteralPath } else { $Path }
    if ([string]$source -like "$($global:payload.backup_dir)*") {
        $status = (Get-Content $global:payload.journal_path -Raw | ConvertFrom-Json).status
        if ($status -ne 'ROLLBACK_IN_PROGRESS') { throw 'undo journal not in progress' }
        Set-Content ($global:payload.journal_path + '.undo') $status
    }
    if ($LiteralPath) {
        Microsoft.PowerShell.Management\Copy-Item -LiteralPath $LiteralPath -Destination $Destination -Force:$Force -Recurse:$Recurse
    } else {
        Microsoft.PowerShell.Management\Copy-Item -Path $Path -Destination $Destination -Force:$Force -Recurse:$Recurse
    }
    if ([string]$source -like "$($global:payload.staged_dir)*") {
        throw 'deterministic failure after replacement'
    }
}
& $Helper -PlanPath $PlanPath
exit $LASTEXITCODE
"""


def build_subprocess_env(overrides: dict) -> dict:
    """Use the launcher's static environment manifest for all harness children."""
    manifest = json.loads((_SYS_DIR_DEFAULT / "env.json").read_text(encoding="utf-8"))
    env = dict(os.environ, **overrides)
    env.update({key: str(value) for key, value in manifest["env_vars"].items()})
    return env


def public_update(target: Path, code_sys: Path, fault: Path, env: dict, version: str, expected: str,
                  *, continuity: bool = False) -> str | None:
    import time
    journal_path = target / "_sys/data/temp/core-update" / version / "journal.json"
    if journal_path.exists():
        raise RuntimeError("pre-existing upgrade journal")
    child_env = env if continuity else build_subprocess_env(env)
    result = subprocess.run([sys.executable, "-B", "-c", _WORKER, str(code_sys), str(target),
                             str(fault), str(journal_path.parent), "continuity" if continuity else "release"],
                            env=child_env, cwd=target, timeout=120, capture_output=True, text=True,
                            encoding="utf-8", errors="replace")
    if result.stdout:
        sys.stdout.write(result.stdout)
    if result.stderr:
        sys.stderr.write(result.stderr)
    if result.returncode:
        raise RuntimeError(f"public updater failed: {result.returncode}")

    journal_start_wait = time.monotonic()
    while time.monotonic() - journal_start_wait < 3.0:
        if journal_path.exists():
            break
        time.sleep(0.1)
    if not journal_path.exists():
        output = (result.stdout or "") + ("\n" + result.stderr if result.stderr else "")
        lines = [line.strip() for line in output.splitlines() if line.strip()]
        last_line = lines[-1] if lines else "no output"
        raise RuntimeError(f"updater did not start a core update: {last_line}")

    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        try:
            journal = json.loads(journal_path.read_text(encoding="utf-8-sig"))
            if journal.get("status") in (
                "COMPLETED", "REFUSED_UNSAFE_PLAN", "FAILED_ROLLED_BACK", "FAILED_ROLLBACK_FAILED"
            ):
                break
        except (OSError, ValueError):
            pass
        time.sleep(.1)
    else:
        raise RuntimeError("helper journal timed out")
    if journal["status"] != expected:
        phase = journal.get("failure_phase")
        code = journal.get("failure_code")
        if phase not in ("backup", "inventory_journal", "launcher", "replace", "commit_journal"):
            phase = "unknown"
        if type(code) is not int:
            code = "unknown"
        raise RuntimeError(f"expected {expected}, got {journal['status']} phase={phase} code={code}")
    if expected == "FAILED_ROLLED_BACK":
        if Path(str(journal_path) + ".undo").read_text(encoding="utf-8-sig").strip() != "ROLLBACK_IN_PROGRESS":
            raise RuntimeError("rollback did not expose in-progress journal")
    if continuity and expected == "COMPLETED":
        artifact_dir = json.loads(journal_path.with_name("updater-artifact.json").read_bytes())
        if not isinstance(artifact_dir, str):
            raise ValueError("invalid core update artifact directory")
        return artifact_dir
    return None



def seed_user_data(engram_dir: Path) -> None:
    """Seed user data under .engram/ including structured, binary, and Unicode content."""
    engram_dir = Path(engram_dir)
    engram_dir.mkdir(parents=True, exist_ok=True)

    # 1. Structured JSON
    (engram_dir / "user_config.json").write_text(
        json.dumps({"theme": "midnight", "user_id": "u-42", "active": True}, indent=2),
        encoding="utf-8",
    )

    # 2. Multilingual Unicode text
    unicode_text = (
        "Engram Memory Vault 🧠\n"
        "Japanese: 日本語テストノート (ひらがな・カタカナ・漢字)\n"
        "Spanish: ¿Cómo estás niño? ¡Mañana café!\n"
        "Russian: Привет, как дела? Тестовый файл.\n"
        "Symbols: €100 + £50 = ¥20,000 | 🚀 ⚡ 🔒\n"
    )
    (engram_dir / "unicode_notes.md").write_text(unicode_text, encoding="utf-8")

    # 3. Raw arbitrary binary with all byte values 0x00-0xFF
    full_byte_range = bytes(range(256)) * 4 + b"\x00\xff\xfe\x00\x1a\x04\x00"
    (engram_dir / "binary_store.dat").write_bytes(full_byte_range)

    # 4. Nested subfolder with binary payload and Unicode path
    sub_dir = engram_dir / "vault_sub" / "데이터_data"
    sub_dir.mkdir(parents=True, exist_ok=True)
    (sub_dir / "random_entropy.bin").write_bytes(bytes([b ^ 0x5C for b in full_byte_range]))
    (sub_dir / "accented_filename_é_ü.txt").write_text("accented file payload", encoding="utf-8")


def take_inventory(root_dir: Path) -> dict[str, str]:
    """Capture file inventory mapping relative POSIX path to SHA-256 digest."""
    inventory: dict[str, str] = {}
    if not root_dir.exists():
        return inventory
    for path in sorted(root_dir.rglob("*")):
        if path.is_file():
            rel = path.relative_to(root_dir).as_posix()
            inventory[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return inventory


def assert_inventory_identical(before: Mapping[str, str | None], after: Mapping[str, str | None]) -> None:
    """Assert two inventories have zero additions, deletions, or hash mismatches."""
    added = set(after.keys()) - set(before.keys())
    deleted = set(before.keys()) - set(after.keys())
    mismatched = sorted(k for k in before.keys() & after.keys() if before[k] != after[k])
    if added or deleted or mismatched:
        raise ValueError(
            f"user data altered during upgrade: added={sorted(added)[:12]}, deleted={sorted(deleted)[:12]}, "
            f"mismatched={mismatched[:12]}"
        )


def run_upgrade_gate(
    target_dir: Path,
    candidate_zip: Path,
    candidate_json_path: Path,
    previous_tag: str,
    out_evidence_path: Path | None = None,
    seed_if_missing: bool = False,
) -> dict[str, Any]:
    """Run offline upgrade check of target_dir against candidate_zip and record evidence."""
    target_dir = Path(target_dir).resolve()
    candidate_zip = Path(candidate_zip).resolve()
    candidate_json_path = Path(candidate_json_path).resolve()
    previous_tag = str(previous_tag).strip()

    if not target_dir.is_dir():
        raise ValueError(f"isolated target dir does not exist: {target_dir}")
    if not candidate_zip.is_file():
        raise ValueError(f"candidate zip does not exist: {candidate_zip}")
    if not candidate_json_path.is_file():
        raise ValueError(f"candidate json does not exist: {candidate_json_path}")
    if not previous_tag:
        raise ValueError("previous tag must not be empty")

    candidate_data = json.loads(candidate_json_path.read_text(encoding="utf-8"))
    candidate_tag = candidate_data.get("tag")
    if candidate_tag and previous_tag == candidate_tag:
        raise ValueError(f"previous tag '{previous_tag}' matches candidate tag '{candidate_tag}'")

    candidate_sha256s = candidate_data.get("candidate_sha256s", {})
    if not candidate_sha256s:
        raise ValueError("candidate json has no candidate_sha256s")

    cand_sha = candidate_sha256s.get(candidate_zip.name)
    if not cand_sha:
        for k, v in candidate_sha256s.items():
            if k.endswith(candidate_zip.name) or Path(k).name == candidate_zip.name:
                cand_sha = v
                break
    if not cand_sha:
        zip_entries = [v for k, v in candidate_sha256s.items() if k.endswith(".zip")]
        if len(zip_entries) == 1:
            cand_sha = zip_entries[0]
    if not cand_sha:
        raise ValueError(f"could not find hash for candidate zip {candidate_zip.name} in candidate.json")

    actual_zip_sha = hashlib.sha256(candidate_zip.read_bytes()).hexdigest()
    if actual_zip_sha.lower() != cand_sha.lower():
        raise ValueError(
            f"candidate zip actual hash {actual_zip_sha} does not match candidate.json hash {cand_sha}"
        )

    cand_version = None
    with zipfile.ZipFile(candidate_zip, "r") as zf:
        for name in zf.namelist():
            norm = name.replace("\\", "/")
            if norm.endswith("_sys/core/version.json"):
                vdata = json.loads(zf.read(name).decode("utf-8"))
                cand_version = vdata.get("version")
                break
    if not cand_version:
        cand_version = candidate_data.get("version") or candidate_data.get("tag")
    if not cand_version:
        raise ValueError("candidate zip missing _sys/core/version.json")

    target_version_file = target_dir / "_sys" / "core" / "version.json"
    target_installed_version = None
    if target_version_file.is_file():
        try:
            target_installed_version = json.loads(target_version_file.read_text(encoding="utf-8")).get("version")
        except Exception:
            pass

    cand_v_tuple = parse_version(cand_version)
    if target_installed_version and not (cand_v_tuple > parse_version(target_installed_version)):
        disp_prev = previous_tag if (previous_tag and parse_version(previous_tag) == parse_version(target_installed_version)) else target_installed_version
        raise ValueError(f"HOLD: candidate version {cand_version} is not newer than previous {disp_prev}")
    if previous_tag and not (cand_v_tuple > parse_version(previous_tag)):
        raise ValueError(f"HOLD: candidate version {cand_version} is not newer than previous {previous_tag}")


    engram_dir = target_dir / ".engram"
    if not engram_dir.exists() or not any(engram_dir.iterdir()):
        if seed_if_missing:
            seed_user_data(engram_dir)
        else:
            raise ValueError(f"user data missing in {engram_dir}; seed user data before upgrade")

    before_inventory = take_inventory(engram_dir)
    if not before_inventory:
        raise ValueError("user data inventory is empty before upgrade")

    import tempfile
    env = dict(os.environ, ENGRAM_UPDATE_CANDIDATE_ZIP=str(candidate_zip),
               ENGRAM_UPDATE_CANDIDATE_SHA256=cand_sha)
    previous_sys = target_dir / "_sys"
    seam_files = (previous_sys / "core/version_resolver.py", previous_sys / "core/provisioner.py")
    previous_seam = all(p.is_file() and "ENGRAM_UPDATE_CANDIDATE_SHA256" in p.read_text(encoding="utf-8")
                        for p in seam_files)
    updater_source = "previous" if previous_seam else "candidate"
    with tempfile.TemporaryDirectory(prefix="engram-upgrade-", dir=target_dir.parent) as temp:
        work = Path(temp)
        candidate_root = work / "candidate"
        provisioner._extract(candidate_zip, candidate_root)
        code_sys = previous_sys if previous_seam else candidate_root / "_sys"
        if not code_sys.is_dir():
            raise ValueError("candidate code root missing")
        rollback_root = work / "rollback"
        shutil.copytree(target_dir, rollback_root)
        fault = work / "replacement-failure.ps1"
        fault.write_text(_FAULT, encoding="utf-8")
        # Compare every installed file at handoff; exclude only helper artifacts.
        def installed_inventory(root):
            return {k: v for k, v in take_inventory(root).items()
                    if not k.startswith("_sys/data/temp/")}
        rollback_code = rollback_root / "_sys" if previous_seam else code_sys
        public_update(rollback_root, rollback_code, fault, env, cand_version, "FAILED_ROLLED_BACK")
        handoff_tree = json.loads(fault.with_suffix(".inventory.json").read_text(encoding="utf-8"))
        before_tree = {k: v for k, v in handoff_tree.items()
                       if v is not None and not k.startswith("_sys/data/temp/")}
        assert_inventory_identical(before_tree, installed_inventory(rollback_root))
        public_update(target_dir, code_sys, work / "no-fault", env, cand_version, "COMPLETED")

    after_inventory = take_inventory(engram_dir)
    assert_inventory_identical(before_inventory, after_inventory)

    installed_version_file = target_dir / "_sys" / "core" / "version.json"
    if not installed_version_file.exists():
        raise RuntimeError("target _sys/core/version.json missing after upgrade")
    installed_version = json.loads(installed_version_file.read_text(encoding="utf-8")).get("version")
    if installed_version != cand_version:
        raise RuntimeError(
            f"installed version '{installed_version}' does not match candidate version '{cand_version}'"
        )

    evidence = {
        "status": "PASS",
        "candidate_sha256s": candidate_sha256s,
        "previous_tag": previous_tag,
        "updater_source": updater_source,
        "scenarios": {"upgrade": "PASS", "rollback": "PASS"},
        "cancelled": False,
        "skipped": False,
    }
    if os.environ.get("GITHUB_RUN_ID"):
        evidence["run_id"] = os.environ["GITHUB_RUN_ID"]
    if os.environ.get("GITHUB_RUN_ATTEMPT"):
        evidence["run_attempt"] = os.environ["GITHUB_RUN_ATTEMPT"]

    if out_evidence_path:
        out_path = Path(out_evidence_path).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    return evidence


_VERSION_FILE = "_sys/core/version.json"
_MANIFEST_FILE = "_sys/core/release-manifest.json"
_CLI_FIXTURE = "_sys/cli/continuity-fixture.cmd"
_RELEASED_UPDATER_BACKUPS = {"3.13.2": {"Engram.exe.old": "Engram.exe"}}
_SCRIPT_BYTES = b"@echo off\r\necho continuity-fixture\r\n"
_NUMERIC_VERSION_PATTERN = r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"


def numeric_version(version: str) -> tuple[int, ...]:
    if not re.fullmatch(_NUMERIC_VERSION_PATTERN, version):
        raise ValueError("expected a numeric release version")
    return parse_version(version)


def select_baseline(pages: list[list[dict]], checkout_version: str) -> dict:
    numeric_version(checkout_version)
    stable = [release for page in pages for release in page
              if not release["draft"] and not release["prerelease"]
              and release["published_at"] and re.fullmatch(f"v{_NUMERIC_VERSION_PATTERN}", release["tag_name"])]
    if not stable:
        raise ValueError("no published stable baseline")
    return max(stable, key=lambda r: (r["published_at"], numeric_version(r["tag_name"][1:])))


def digest_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_portable_zip(package: Path, version: str, digest: str, *,
                        manifest: bool = False) -> dict[str, str]:
    if not re.fullmatch(r"[a-fA-F0-9]{64}", digest) or digest_file(package) != digest.lower():
        raise ValueError("portable ZIP digest mismatch")
    with zipfile.ZipFile(package) as archive:
        if json.loads(archive.read(_VERSION_FILE))["version"] != version:
            raise ValueError("portable ZIP version differs from the expected version")
        if not manifest:
            return {}
        declared = json.loads(archive.read(_MANIFEST_FILE))
        if declared["version"] != version:
            raise ValueError("portable manifest version mismatch")
        hashes = {}
        for member in archive.infolist():
            if not member.is_dir():
                if member.filename in hashes:
                    raise ValueError("duplicate path in portable ZIP")
                with archive.open(member) as stream:
                    hashes[member.filename] = hashlib.file_digest(stream, "sha256").hexdigest()
        expected = {path: value.lower() for path, value in declared["files"].items()}
        if {k: v for k, v in hashes.items() if k != _MANIFEST_FILE} != expected:
            raise ValueError("portable ZIP files differ from the manifest")
        return hashes


def build_continuity_candidate(build: Path, output: Path, baseline: str) -> tuple[Path, str, str]:
    from tools.winget.build_package import create_portable_archive

    version = json.loads((build / _VERSION_FILE).read_bytes())["version"]
    if numeric_version(version) <= numeric_version(baseline):
        raise ValueError(f"HOLD: candidate version {version} is not newer than baseline {baseline}")
    package, digest, _, _ = create_portable_archive(build, output, version)
    verify_portable_zip(package, version, digest, manifest=True)
    return package, version, digest.lower()


def write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def seed_continuity_root(root: Path, *, custom: bool) -> None:
    sys_dir = root / "_sys"
    runtimes_path = sys_dir / "runtimes.json"
    runtimes = json.loads((sys_dir / "defaults" / runtimes_path.name).read_bytes())
    tool = {
        "tool_id": "fixture-tool", "version": "1.0.0", "aliases": ["fixture-tool"], "enabled": True,
        "source": {"url": "https://continuity.invalid/fixture-tool.zip", "archive_type": "zip",
                   "discovery_provider": "manual", "discovery_id": "fixture-tool"},
        "install": {"mechanism": "zip_tool", "bin": "fixture-tool.cmd", "install_subdir": "tools/fixture-tool"},
        "canary": {"argv": ["fixture-tool.cmd"], "timeout_sec": 10, "expect_regex": "continuity-fixture"},
        "rollback_data": "",
    }
    catalog_path = sys_dir / "tool-catalog.v1.json"
    catalog = json.loads((sys_dir / "defaults" / catalog_path.name).read_bytes())
    catalog["tools"].append(tool)
    # Seed declarations in the released proposal writer's format for a core-only update.
    for path, declaration in ((runtimes_path, runtimes), (catalog_path, catalog)):
        path.write_text(json.dumps(declaration, ensure_ascii=False, indent=4) + "\n", encoding="utf-8")
    shutil.copyfile(catalog_path, catalog_path.with_suffix(".json.bak-fixture"))
    tool_dir = sys_dir / "tools/fixture-tool"
    tool_dir.mkdir(parents=True)
    (tool_dir / "fixture-tool.cmd").write_bytes(_SCRIPT_BYTES)
    write_json(tool_dir / ".install_manifest.json", {
        "tool": tool["tool_id"], "declared_version": tool["version"],
        "url": tool["source"]["url"], "source_config_hash": provisioner._canon_hash(tool),
        "canary_command": tool["canary"]["argv"], "canary_output": "continuity-fixture",
    })

    seed_user_data(root / ".engram")
    fixtures = {
        ".engram/claude/settings.json": b"{}\n",
        ".engram/codex/sessions/fixture.jsonl": b'{"type":"fixture"}\n',
        ".engram/gh/config.yml": b"version: '1'\n",
        ".engram/git/.gitconfig": b"[user]\n    name = Continuity Fixture\n",
        "workspace/fixture.txt": b"default workspace\n",
        "workspace/overridden/fixture.txt": b"overridden workspace\n",
        ".peerhub/fixture.json": b'{"fixture":true}\n',
        _CLI_FIXTURE: _SCRIPT_BYTES,
    }
    if custom:
        env_path = sys_dir / "env.json"
        config = json.loads(env_path.read_bytes())
        config["env_vars"]["ENGRAM_CONTINUITY_FIXTURE"] = "customised"
        write_json(env_path, config)
        fixtures.update({
            "shell.cmd": _SCRIPT_BYTES,
            "_sys/cli/continuity-extra.cmd": _SCRIPT_BYTES,
            "_sys/local.config.bat": f'set "BASE_DIR_WORKSPACE={root / "workspace/overridden"}"\r\n'.encode(),
        })
    for name, data in fixtures.items():
        file = root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        with file.open("xb") as stream:
            stream.write(data)


def tree_inventory(root: Path, exclude: Path | None = None) -> dict[str, str | None]:
    tree: dict[str, str | None] = {}
    for path in root.rglob("*"):
        if exclude is not None and path.is_relative_to(exclude):
            continue
        attrs = getattr(path.lstat(), "st_file_attributes", 0)
        if path.is_symlink() or attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"unexpected reparse point: {path.relative_to(root).as_posix()}")
        tree[path.relative_to(root).as_posix()] = None if path.is_dir() else digest_file(path)
    return tree


def verify_rollback_tree(before: dict[str, str | None], after: dict[str, str | None],
                         expected_leftovers: set[str]) -> list[str]:
    expected = before | dict.fromkeys(expected_leftovers)
    changed = sorted(name for name in expected.keys() | after.keys()
                     if name not in expected or name not in after or expected[name] != after[name])
    if changed:
        raise ValueError(f"rollback tree differs at {len(changed)} paths: {changed[:12]}")
    return sorted(expected_leftovers)


def verify_update_bookkeeping(root: Path, scratch: Path, artifact_dir: str | None,
                              baseline: str, version: str, before: Mapping[str, str | None],
                              live: Mapping[str, str | None]) -> set[str]:
    """Validate the core-only proposal bundle and receipt from this updater invocation."""
    plan = json.loads((scratch / "plan.json").read_bytes())
    if not isinstance(plan, dict) or (plan.get("current_version"), plan.get("target_version")) != (baseline, version):
        raise ValueError("core update plan version mismatch")

    archive = state_paths.proposals_dir(Path("_sys"))
    artifact = Path(artifact_dir) if artifact_dir else Path()
    if artifact.parent.as_posix() != archive.as_posix() or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}-[0-9]{2}-[0-9]{2}Z(?:-[1-9][0-9]*)?", artifact.name
    ):
        raise ValueError("invalid core update artifact directory")
    proposal = (artifact / "proposal.json").as_posix()
    receipt = (archive.parent / "receipts" / f"{artifact.name}.json").as_posix()
    runtimes = before.get("_sys/runtimes.json")
    catalog = before.get("_sys/tool-catalog.v1.json")
    if runtimes is None or catalog is None:
        raise ValueError("core update baseline declarations missing")

    # Core discovery is separate from declaration discovery. The core-only
    # proposal contains no declaration changes and its receipt confirms handoff.
    records = {
        proposal: {"artifact_dir": artifact_dir, "base_sha256": runtimes, "catalog_base_sha256": catalog,
                   **{key: [] for key in ("updates_discovered", "up_to_date", "rate_limited", "errors",
                                          "not_checked", "notices")}},
        receipt: {"artifact_dir": artifact_dir, "core_handoff": True,
                  **{key: [] for key in ("planned_changes", "applied", "reverted", "deferred", "errors")}},
    }
    for path, expected in records.items():
        try:
            contents = json.loads((root / path).read_bytes()) if live.get(path) is not None else None
        except (OSError, ValueError):
            contents = None
        # JSON equality also distinguishes a Boolean handoff from the number 1.
        if json.dumps(contents, sort_keys=True) != json.dumps(expected, sort_keys=True):
            raise ValueError(f"invalid core update {'proposal' if path == proposal else 'receipt'}: {path}")

    empty = hashlib.sha256(b"").hexdigest()
    artifacts = {
        "runtimes.proposed.json": runtimes, "runtimes.json.bak": runtimes, "runtimes.diff": empty,
        "tool-catalog.proposed.json": catalog, "tool-catalog.v1.json.bak": catalog, "tool-catalog.diff": empty,
    }
    files = set(records)
    for name, expected_digest in artifacts.items():
        path = (artifact / name).as_posix()
        if live.get(path) != expected_digest:
            raise ValueError(f"invalid core update proposal artifact: {path}")
        files.add(path)
    if files & before.keys():
        raise ValueError("core update bookkeeping overlaps the baseline inventory")
    return files


def verify_env_backup(root: Path, scratch: Path, original: bytes, candidate: bytes) -> dict:
    plan = json.loads((scratch / "plan.json").read_bytes())
    backup_dir = Path(plan["backup_dir"]).resolve()
    journal = Path(plan["journal_path"]).resolve()
    if not backup_dir.is_relative_to(scratch) or journal != scratch / "journal.json":
        raise ValueError("env backup or journal points outside the expected update paths")
    status = json.loads(journal.read_text(encoding="utf-8-sig"))["status"]
    if status != "COMPLETED" or (root / "_sys/env.json").read_bytes() != candidate:
        raise ValueError("candidate env bytes or completion journal differ")
    backup = backup_dir / "_sys/env.json"
    # The helper backs up every overlapping file, even with unchanged bytes.
    if not backup.is_file():
        raise ValueError("env backup missing after replacement")
    if backup.read_bytes() != original:
        raise ValueError("env backup bytes differ from the installed original")
    return {"backup_path": backup.relative_to(root).as_posix(), "backup_bytes_equal": True,
            "candidate_bytes_equal": True, "journal_status": status}


def stage_continuity_code(build: Path, kit: Path) -> None:
    """Copy the harness with its checkout imports, separately from either installation."""
    for name in ("tools/release_gate", "_sys/core"):
        shutil.copytree(build / name, kit / name)
    shutil.copyfile(build / "tools/__init__.py", kit / "tools/__init__.py")


def stage_continuity(base: Path, baseline_zip: Path, tag: str, baseline_sha: str) -> None:
    from tools.feasibility import windows_pack_recovery as recovery

    version = tag.removeprefix("v")
    numeric_version(version)
    verify_portable_zip(baseline_zip, version, baseline_sha)
    kit = base / "kit"
    kit.mkdir()
    shipped = kit / "baseline.zip"
    shutil.copyfile(baseline_zip, shipped)
    build = base / "export"
    archive = base / "checkout.zip"
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=_REPO_ROOT, text=True).strip()
    subprocess.run(["git", "archive", "--format=zip", "-o", str(archive), commit],
                   cwd=_REPO_ROOT, check=True, timeout=120)
    provisioner._extract(archive, build)
    subprocess.run([sys.executable, "-B", str(build / "tools/winget/build_exe.py")],
                   cwd=build, check=True, timeout=120)
    package, candidate_version, candidate_sha = build_continuity_candidate(build, kit, version)

    stage_continuity_code(build, kit)
    media = kit / "media"
    media.mkdir()
    with zipfile.ZipFile(shipped) as baseline:
        engine = json.loads(baseline.read("_sys/defaults/runtimes.json"))["runtimes"]["python"]
        pins = json.loads(baseline.read("_sys/defaults/python-offline-artifacts.json"))
    numeric_version(engine["version"])
    if not re.fullmatch(r"[0-9]+", pins["release"]):
        raise ValueError("baseline has no reviewed managed Python release")

    def download(url: str, target: Path, expected: str) -> None:
        subprocess.run(["curl.exe", "-fsSL", "--retry", "2", url, "-o", str(target)],
                       check=True, timeout=180)
        if digest_file(target) != expected.lower():
            raise ValueError(f"reviewed media digest mismatch: {target.name}")

    download(engine["url"], media / "engine.zip", engine["sha256"])
    managed = media / "managed-python"
    managed.mkdir()
    for item in pins["artifacts"]:
        runtime_version = item["version"]
        numeric_version(runtime_version)
        filename = f"cpython-{runtime_version}+{pins['release']}-x86_64-pc-windows-msvc-install_only.tar.gz"
        url = ("https://github.com/astral-sh/python-build-standalone/releases/download/"
               f"{pins['release']}/{filename.replace('+', '%2B')}")
        download(url, managed / filename, item["sha256"])

    download(recovery.RELEASES_URL, media / "releases.zip", recovery.RELEASES_SHA256)
    with zipfile.ZipFile(media / "engine.zip") as engine_zip:
        engine_zip.extractall(kit / "engine")
    write_json(kit / "inputs.json", {
        "commit": commit, "baseline_tag": tag, "baseline_version": version,
        "baseline_sha256": baseline_sha.lower(), "candidate_version": candidate_version,
        "candidate_sha256": candidate_sha, "candidate_zip": package.name,
        "pack_media_sha256": recovery.RELEASES_SHA256,
        "engine_sha256": engine["sha256"], "engine_version": engine["version"],
        "managed_python_sha256s": {p.name: digest_file(p) for p in managed.iterdir()},
    })


def run_command(argv: list[str], cwd: Path, env: dict[str, str], timeout: int = 90) -> str:
    result = subprocess.run(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                            encoding="utf-8", errors="replace", timeout=timeout)
    if result.returncode:
        diagnostic = (result.stderr.strip() or result.stdout.strip())[-700:]
        raise ValueError(f"{Path(argv[0]).name} exited {result.returncode}: {diagnostic}")
    return result.stdout.strip()


def installed_command(script: Path, args: list[str], outside: Path, env: dict[str, str]) -> str:
    argv = [str(script), *args]
    if script.suffix.lower() in {".cmd", ".bat"}:
        argv = ["cmd.exe", "/d", "/c", "call", *argv]
    return run_command(argv, outside, env, timeout=180)


# Use the released fresh-install operation after staging the verified launcher offline.
_COMMIT_BASELINE_INSTALL = r"""
import sys
from pathlib import Path
root = Path(sys.argv[1])
sys_dir = root / "_sys"
sys.path.insert(0, str(sys_dir))
from core import env_manifest
result = env_manifest.commit_install({"base_dir": root, "sys_dir": sys_dir,
                                      "paths": {"state": sys_dir / "data/state"}})
if result["status"] != "success" or result.get("skipped"):
    raise SystemExit("released installer did not commit a fresh environment manifest")
"""


def isolated_profile(profile: Path) -> dict[str, str]:
    keep = ("SystemRoot", "SystemDrive", "ComSpec", "Path", "PATHEXT", "WINDIR",
            "ProgramFiles", "ProgramFiles(x86)", "ProgramData", "NUMBER_OF_PROCESSORS")
    env = {key: os.environ[key] for key in keep if key in os.environ}
    for key, directory in (("HOME", profile), ("USERPROFILE", profile), ("APPDATA", profile / "roaming"),
                           ("LOCALAPPDATA", profile / "local"), ("TEMP", profile / "temp"),
                           ("TMP", profile / "temp"), ("PEERHUB_CONFIG_HOME", profile / "peerhub")):
        directory.mkdir(parents=True, exist_ok=True)
        env[key] = str(directory)
    env.update(HOMEDRIVE=profile.drive, HOMEPATH=str(profile)[len(profile.drive):],
               PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", PIP_NO_INDEX="1",
               PIP_CONFIG_FILE=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    return env


_LAUNCHER_PROBE = r"""
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
sys.path[:0] = [str(root / "_sys"), str(root / "_sys/core")]
from core import launcher
env = launcher.build_env(root, root / "_sys")
keys = ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "GH_CONFIG_DIR", "GIT_CONFIG_GLOBAL")
print(json.dumps({key: env[key] for key in keys} |
                 {"workspace": str(launcher._resolve_default_target(root, root / "_sys"))}))
"""


def launcher_probe(root: Path, outside: Path, env: dict[str, str], *, custom: bool) -> dict:
    result = json.loads(run_command([sys.executable, "-B", "-c", _LAUNCHER_PROBE, str(root)], outside, env))
    expected = {"CLAUDE_CONFIG_DIR": ".engram/claude", "CODEX_HOME": ".engram/codex",
                "GH_CONFIG_DIR": ".engram/gh", "GIT_CONFIG_GLOBAL": ".engram/git/.gitconfig",
                "workspace": "workspace/overridden" if custom else "workspace"}
    resolved = {key: Path(value).resolve().relative_to(root).as_posix() for key, value in result.items()}
    if resolved != expected:
        raise ValueError("launcher profile paths or workspace differ from the seeded layout")
    return resolved


def installed_pack(root: Path, outside: Path, env: dict[str, str]) -> dict:
    rows = json.loads(installed_command(root / "engram.cmd", ["pack", "list", "--json"], outside, env))
    pack, = [row for row in rows if row["package"] == "contentflow" and row["profile"] == "lite"
             and row["state"] == "installed" and row["installed_version"]]
    return {key: pack[key] for key in ("package", "profile", "installed_version")}


def require_idle_install(root: Path) -> None:
    temp = root / "_sys/data/temp/core-update"
    if any(temp.glob("*/journal.json")) or any(temp.glob("*.lock")):
        raise ValueError("pre-existing core update journal or lock")
    pack_installed._idle(root / "_sys")


def disconnected_check(env: dict[str, str], outside: Path) -> None:
    run_command(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                 "if ([Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces() | "
                 "Where-Object { $_.OperationalStatus -eq 'Up' -and "
                 "$_.NetworkInterfaceType -ne 'Loopback' }) { exit 1 }"], outside, env)


def continuity_smoke(root: Path, outside: Path, env: dict[str, str], version: str, pack: dict) -> None:
    for launcher in ("Engram.exe", "engram.cmd"):
        output = installed_command(root / launcher, ["version"], outside, env)
        if not re.search(rf"(?<![\d.]){re.escape(version)}(?![\d.])", output):
            raise ValueError(f"{launcher} did not report the installed candidate version")
    doctor = json.loads(installed_command(root / "engram.cmd", ["doctor", "--json"], outside, env))
    if doctor["status"] != "success" or any(not check["ok"] for check in doctor["checks"]):
        raise ValueError("installed doctor reported failed checks")
    apps = json.loads(installed_command(root / "engram.cmd", ["apps", "list", "--json"], outside, env))
    if not isinstance(apps, list) or not any(row["id"] == "fixture-tool" for row in apps):
        raise ValueError("installed apps list omitted the fixture tool")
    if installed_pack(root, outside, env) != pack:
        raise ValueError("installed Lite pack identity changed")
    smoke = json.loads(installed_command(root / "bin/contentflow.cmd", ["brief", "preview", "--json"], outside, env))
    if not isinstance(smoke, dict) or "TEST_ONLY" not in smoke.get("disclosure", ""):
        raise ValueError("Lite pack shim did not return its synthetic preview")
    if installed_command(root / _CLI_FIXTURE, [], outside, env) != "continuity-fixture":
        raise ValueError("install-only CLI fixture output changed")
    before = tree_inventory(root)
    preview = installed_command(root / "_sys/core/dispatch.bat", ["migrate-layout", "--dry-run"], outside, env)
    if "Layout Migration Summary" not in preview or "[DRY RUN]" not in preview:
        raise ValueError("layout preview summary missing")
    verify_rollback_tree(before, tree_inventory(root), set())


def run_continuity(kit: Path, work: Path, out: Path, receipt: dict) -> None:
    inputs = json.loads((kit / "inputs.json").read_bytes())
    receipt.update(inputs)
    baseline = kit / "baseline.zip"
    candidate = kit / inputs["candidate_zip"]
    version = inputs["candidate_version"]
    verify_portable_zip(baseline, inputs["baseline_version"], inputs["baseline_sha256"])
    payload = verify_portable_zip(candidate, version, inputs["candidate_sha256"], manifest=True)
    payload_dirs = {parent.as_posix() for path in payload for parent in Path(path).parents
                    if parent != Path(".")}
    with zipfile.ZipFile(candidate) as bundle:
        candidate_env = bundle.read("_sys/env.json")
    work.mkdir()
    outside = work / "outside"
    outside.mkdir()
    host_env = isolated_profile(work / "probe-profile")
    disconnected_check(host_env, outside)
    receipt["isolation"] = "PASS: no active non-loopback interface"
    media = kit / "media"
    if digest_file(media / "releases.zip") != inputs["pack_media_sha256"]:
        raise ValueError("reviewed pack media digest mismatch inside guest")
    for filename, expected_sha in inputs["managed_python_sha256s"].items():
        if digest_file(media / "managed-python" / filename) != expected_sha.lower():
            raise ValueError(f"reviewed managed Python digest mismatch inside guest: {filename}")
    packs = work / "pack-media"
    provisioner._extract(media / "releases.zip", packs)
    scenarios = (("customised", True), ("unmodified", False), ("rollback", True))
    seeded = {}
    for name, custom in scenarios:
        root = work / name
        provisioner._extract(baseline, root)
        tree_inventory(root)
        sys_dir = root / "_sys"
        seam = [sys_dir / "core" / filename for filename in ("version_resolver.py", "provisioner.py")]
        if not all(file.is_file() and "ENGRAM_UPDATE_CANDIDATE_SHA256" in file.read_text(encoding="utf-8")
                   for file in seam) or not (sys_dir / "core/core_update_helper.ps1").is_file():
            raise ValueError("released updater seam or helper unavailable")
        seed_continuity_root(root, custom=custom)
        declared = json.loads((sys_dir / "runtimes.json").read_bytes())["runtimes"]["python"]
        if digest_file(media / "engine.zip") != declared["sha256"].lower():
            raise ValueError("installed runtime declaration differs from offline engine media")
        engine = sys_dir / "env/python"
        provisioner._extract(media / "engine.zip", engine)
        pth, = engine.glob("python3*._pth")
        pth.write_text(pth.read_text().replace("#import site", "import site"))
        (engine / "sitecustomize.py").write_text("import sys\nsys.dont_write_bytecode = True\n", encoding="utf-8")
        env = isolated_profile(work / (name + "-profile"))
        run_command([str(engine / "python.exe"), "-B", "-c", _COMMIT_BASELINE_INSTALL, str(root)], outside, env)
        cli = root / "engram.cmd"
        rows = json.loads(installed_command(cli, ["pack", "list", "--json"], outside, env))
        lite, = [row for row in rows if row["package"] == "contentflow" and row["profile"] == "lite"]
        pack_version = lite["version"]
        numeric_version(pack_version)
        wheel_media = packs / f"contentflow-v{pack_version}" / f"contentflow-{pack_version}.zip"
        if not wheel_media.is_file():
            raise ValueError("no reviewed Lite media for the released selection")
        args = ["pack", "install", "contentflow", "--from", str(wheel_media)]
        installed_command(cli, [*args, "--verify-only"], outside, env)
        receipt["pack"] = "HOLD"
        series = PACKS["contentflow"].python_series[0]
        installed_command(cli, ["python", "install", series, "--offline", "--cache-dir",
                                str(media / "managed-python"), "--yes", "--json"], outside, env)
        installed_command(cli, [*args, "--yes"], outside, env)
        pack = installed_pack(root, outside, env)
        if pack["installed_version"] != pack_version:
            raise ValueError("released client installed a different Lite pack version")
        pack_data = sys_dir / "ContentFlow/data/continuity-fixture.txt"
        pack_data.parent.mkdir(parents=True, exist_ok=True)
        pack_data.write_bytes(b"fixture pack data\n")
        require_idle_install(root)
        seeded[name] = (root, env, pack, launcher_probe(root, outside, env, custom=custom))

    # The guest owns these copies. Remove the input media before any handoff.
    shutil.rmtree(media)
    shutil.rmtree(packs)
    receipt.update(pack="PASS", media_detached=True, updater_source="previous", helper_source="released")
    write_json(out, receipt)
    for name, custom in scenarios:
        root, env, pack, probe_before = seeded[name]
        child_env = env | {"ENGRAM_UPDATE_CANDIDATE_ZIP": str(candidate),
                           "ENGRAM_UPDATE_CANDIDATE_SHA256": inputs["candidate_sha256"]}
        scratch = root / "_sys/data/temp/core-update" / version
        original_env = (root / "_sys/env.json").read_bytes()
        before = tree_inventory(root)
        fault = outside / (name + ".ps1")
        if name == "rollback":
            fault.write_text(_FAULT, encoding="utf-8")
            public_update(root, root / "_sys", fault, child_env, version, "FAILED_ROLLED_BACK", continuity=True)
            handoff = json.loads(fault.with_suffix(".inventory.json").read_bytes())
            staged = scratch / "staged"
            created = {path.relative_to(staged).as_posix() for path in staged.rglob("*") if path.is_dir()}
            existing = {path.casefold() for path in handoff}
            leftovers = {path for path in created if path.casefold() not in existing}
            receipt["rollback"] = {
                "status": "PASS",
                "journal_status": "FAILED_ROLLED_BACK",
                "leftover_empty_directories": verify_rollback_tree(handoff, tree_inventory(root, scratch), leftovers),
            }
        else:
            artifact_dir = public_update(root, root / "_sys", fault, child_env, version, "COMPLETED", continuity=True)
            live = tree_inventory(root, scratch)
            bookkeeping = verify_update_bookkeeping(root, scratch, artifact_dir, inputs["baseline_version"], version,
                                                    before, live)
            backups = _RELEASED_UPDATER_BACKUPS.get(inputs["baseline_version"], {})
            for path, original in backups.items():
                digest = before.get(original)
                if digest is None or live.get(path) != digest or path in payload:
                    raise ValueError(f"invalid released updater residue: {path}")
            update_paths = bookkeeping | {scratch.relative_to(root).as_posix()}
            expected_dirs = payload_dirs | {parent.as_posix() for path in update_paths for parent in Path(path).parents}
            extra_paths = sorted(path for path in live.keys() - before.keys() - payload.keys() - bookkeeping - backups.keys()
                                 if live[path] is not None or path not in expected_dirs)
            if extra_paths:
                receipt[name] = {"status": "HOLD", "unexpected_paths": extra_paths}
                raise ValueError(f"unexpected paths created outside payload and update scratch: {extra_paths[:12]}")
            assert_inventory_identical(payload, {path: live.get(path) for path in payload})
            preserved = {path: digest for path, digest in before.items() if path not in payload}
            actual = {path: live[path] for path in preserved if path in live}
            assert_inventory_identical(preserved, actual)
            backup = verify_env_backup(root, scratch, original_env, candidate_env)
            if launcher_probe(root, outside, env, custom=custom) != probe_before:
                raise ValueError("launcher environment changed")
            continuity_smoke(root, outside, env, version, pack)
            receipt[name] = {"status": "PASS", "env": backup, "launcher": probe_before, "lite": pack,
                             "payload_files": len(payload), "preview": "PASS"}
            if backups:
                receipt[name]["released_updater_residue"] = sorted(backups)
        write_json(out, receipt)
    disconnected_check(host_env, outside)
    receipt["status"] = "PASS"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command")

    seed_p = subparsers.add_parser("seed", help="Seed user data into target directory")
    seed_p.add_argument("--target-dir", required=True, help="Isolated target directory")

    run_p = subparsers.add_parser("run", help="Run upgrade harness against candidate")
    run_p.add_argument("--target-dir", required=True, help="Isolated target directory")
    run_p.add_argument("--candidate-zip", required=True, help="Candidate portable zip")
    run_p.add_argument("--candidate-json", required=True, help="Path to release/candidate.json")
    run_p.add_argument("--prev-tag", required=True, help="Previous release tag")
    run_p.add_argument("--out", required=False, default=None, help="Output evidence JSON path")
    run_p.add_argument("--seed", action="store_true", help="Seed user data if missing")

    select_p = subparsers.add_parser("select-baseline")
    select_p.add_argument("pages", type=Path)
    stage_p = subparsers.add_parser("continuity-stage")
    stage_p.add_argument("base", type=Path)
    stage_p.add_argument("baseline_zip", type=Path)
    stage_p.add_argument("tag")
    stage_p.add_argument("baseline_sha")
    guest_p = subparsers.add_parser("continuity-run")
    guest_p.add_argument("kit", type=Path)
    guest_p.add_argument("work", type=Path)
    guest_p.add_argument("receipt", type=Path)

    parser.add_argument("--target-dir", help="Isolated target directory")
    parser.add_argument("--candidate-zip", help="Candidate portable zip")
    parser.add_argument("--candidate-json", help="Path to release/candidate.json")
    parser.add_argument("--prev-tag", help="Previous release tag")
    parser.add_argument("--out", default=None, help="Output evidence JSON path")
    parser.add_argument("--seed", action="store_true", help="Seed user data")

    args = parser.parse_args(argv)

    if args.command == "select-baseline":
        checkout = json.loads((_REPO_ROOT / _VERSION_FILE).read_bytes())["version"]
        release = select_baseline(json.loads(args.pages.read_bytes()), checkout)
        tag = release["tag_name"]
        asset_name = f"Engram-{tag}-portable-x64.zip"
        assets = [item for item in release.get("assets", []) if item["name"] == asset_name]
        if len(assets) != 1:
            raise ValueError(f"expected one published portable asset {asset_name}, found {len(assets)}")
        asset = assets[0]
        digest = asset.get("digest") or ""
        if not re.fullmatch(r"sha256:[a-fA-F0-9]{64}", digest):
            raise ValueError("published portable asset lacks an independent SHA-256")
        print(json.dumps({"tag": tag, "asset": asset["name"], "sha256": digest.removeprefix("sha256:")}))
        return 0
    if args.command == "continuity-stage":
        stage_continuity(args.base.resolve(), args.baseline_zip.resolve(), args.tag, args.baseline_sha)
        return 0
    if args.command == "continuity-run":
        import time

        start = time.monotonic()
        receipt = {
            "status": "HOLD", "pack": "NOT_RUN",
            "run_id": os.getenv("GITHUB_RUN_ID"), "run_attempt": os.getenv("GITHUB_RUN_ATTEMPT"),
        }
        try:
            run_continuity(args.kit.resolve(), args.work.resolve(), args.receipt.resolve(), receipt)
        except Exception as exc:
            receipt["error"] = str(exc)[-900:]
            print(f"HOLD: {receipt['error']}", file=sys.stderr)
        finally:
            receipt["elapsed_seconds"] = round(time.monotonic() - start, 2)
            write_json(args.receipt, receipt)
        return 0 if receipt["status"] == "PASS" else 1

    if args.command == "seed":
        target = Path(args.target_dir)
        seed_user_data(target / ".engram" if target.name != ".engram" else target)
        print(f"PASS: user data seeded under {target / '.engram'}")
        return 0

    target_dir = args.target_dir
    candidate_zip = args.candidate_zip
    candidate_json = args.candidate_json
    prev_tag = args.prev_tag
    out_evidence = args.out
    seed_flag = args.seed

    if not (target_dir and candidate_zip and candidate_json and prev_tag):
        parser.print_help()
        return 2

    try:
        run_upgrade_gate(
            target_dir=Path(target_dir),
            candidate_zip=Path(candidate_zip),
            candidate_json_path=Path(candidate_json),
            previous_tag=prev_tag,
            out_evidence_path=Path(out_evidence) if out_evidence else None,
            seed_if_missing=seed_flag,
        )
        print(f"PASS: upgrade verified and evidence emitted to {out_evidence}")
        return 0
    except Exception as exc:
        msg = str(exc)
        if msg.startswith("HOLD:"):
            print(msg, file=sys.stderr)
        else:
            print(f"HOLD: upgrade harness error: {exc}", file=sys.stderr)
        if out_evidence:
            try:
                cand_data = json.loads(Path(candidate_json).read_text(encoding="utf-8")) if Path(candidate_json).is_file() else {}
                fail_evidence = {
                    "status": "HOLD",
                    "candidate_sha256s": cand_data.get("candidate_sha256s", {}),
                    "previous_tag": prev_tag,
                    "cancelled": False,
                    "skipped": False,
                    "error": str(exc),
                }
                if os.environ.get("GITHUB_RUN_ID"):
                    fail_evidence["run_id"] = os.environ["GITHUB_RUN_ID"]
                if os.environ.get("GITHUB_RUN_ATTEMPT"):
                    fail_evidence["run_attempt"] = os.environ["GITHUB_RUN_ATTEMPT"]
                out_p = Path(out_evidence)
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_text(json.dumps(fail_evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            except Exception:
                pass
        return 1


if __name__ == "__main__":
    sys.exit(main())
