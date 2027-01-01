"""Test/CI-only offline upgrade staging and helper handoff harness."""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
import zipfile
from collections.abc import Callable, Collection, Iterable, Mapping
from contextlib import suppress
from contextvars import ContextVar
from itertools import islice
from pathlib import Path
from typing import Any

# The embeddable guest interpreter leaves the script directory off sys.path.
# Resolve imports against this checkout or its staged copy before loading either package.
_REPO_ROOT = Path(__file__).resolve().parents[2]
_SYS_DIR_DEFAULT = _REPO_ROOT / "_sys"
_TERMINAL_STATUSES = ("COMPLETED", "REFUSED_UNSAFE_PLAN", "FAILED_ROLLED_BACK", "FAILED_ROLLBACK_FAILED")
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
if str(_SYS_DIR_DEFAULT) not in sys.path:
    sys.path.insert(0, str(_SYS_DIR_DEFAULT))
if str(_SYS_DIR_DEFAULT / "core") not in sys.path:
    sys.path.insert(0, str(_SYS_DIR_DEFAULT / "core"))

from core import env_manifest, pack_installed, provisioner, state_paths, venv_manager
from core.pack_launch import PACKS
from tools.release_gate.install_inventory import InventoryValue, ReparseError, interpreter_identity, tree_inventory
from tools.release_gate.version_utils import parse_version

# The earlier upgrade gate supports historical releases without a complete installation.
_WORKER = r"""
import os, sys
from pathlib import Path
code_sys, target, fault, scratch = map(Path, sys.argv[1:5])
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
import runpy, shutil, subprocess
original_launch = provisioner._launch_detached_powershell_helper
original_helper = code_sys / "core/core_update_helper.ps1"
def launch(helper, plan, workdir):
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
if fault.is_file():
    inventory = runpy.run_path(sys.argv[5])
    inventory["write_handoff"](fault.with_suffix(".inventory.json"), target, scratch)

"""

# The installed embeddable Python enables site during released setup. A one-shot
# .pth hook observes the installed update pipeline without editing released code.
_CONTINUITY_WORKER = r"""
import atexit, json, os, runpy, subprocess, sys
from pathlib import Path

hook = Path(os.environ.pop("ENGRAM_CONTINUITY_HOOK"))
request = json.loads(Path(os.environ.pop("ENGRAM_CONTINUITY_REQUEST")).read_bytes())
hook.unlink()
sys.dont_write_bytecode = True
target, scratch, fault = (Path(request[key]) for key in ("target", "scratch", "fault"))
code_sys = target / "_sys"
sys.path[:0] = [str(code_sys), str(code_sys / "core")]
from root import bootstrap_root_package
bootstrap_root_package(code_sys)
from core import provisioner, updater

original_launch = provisioner._launch_detached_powershell_helper
original_update = updater.run
launched = False

def launch(helper, plan, workdir):
    global launched
    stage = scratch
    if Path(plan).resolve() != scratch / "plan.json":
        attempt = json.loads(Path(plan).read_bytes())["attempt"]
        prefix, ident = attempt.split("-", 1)
        if prefix != "attempt" or len(ident) != 16 or any(c not in "0123456789abcdef" for c in ident):
            raise ValueError("invalid core update attempt")
        stage = scratch / ("stage-" + ident)
    if (Path(helper).resolve() != stage / "core_update_helper.ps1" or
            Path(plan).resolve() != stage / "plan.json" or
            Path(helper).read_bytes() != (code_sys / "core/core_update_helper.ps1").read_bytes()):
        raise ValueError("handoff did not copy the installed release helper")
    launched = True
    if fault.is_file():
        return subprocess.Popen(["powershell.exe", "-NoProfile", "-NonInteractive",
            "-ExecutionPolicy", "Bypass", "-File", str(fault),
            "-Helper", str(helper), "-PlanPath", str(plan)], cwd=workdir, env=os.environ.copy())
    return original_launch(helper, plan, workdir)

def snapshot_handoff():
    inventory = runpy.run_path(request["inventory_code"])
    interpreter = Path(request["interpreter"]) if request["interpreter"] else None
    inventory["write_handoff"](fault.with_suffix(".inventory.json"), target, scratch, interpreter)

def observe(ctx):
    result = original_update(ctx)
    if launched and result.get("status") == "success":
        (scratch / "updater-artifact.json").write_text(json.dumps({
            "invocation": request["invocation"],
            "artifact_dir": result["apply_result"]["artifact_dir"],
        }), encoding="utf-8")
        if fault.is_file():
            atexit.register(snapshot_handoff)
    return result

provisioner._launch_detached_powershell_helper = launch
updater.run = observe
"""

_FAULT = r"""
param($Helper, $PlanPath)
$global:payload = Get-Content -LiteralPath $PlanPath -Raw | ConvertFrom-Json
function Copy-Item {
    param($Path, $LiteralPath, $Destination, [switch]$Force, [switch]$Recurse)
    [string]$source = if ($LiteralPath) { $LiteralPath } else { $Path }
    $receipt = Get-Content -LiteralPath $global:payload.journal_path -Raw | ConvertFrom-Json
    $backup = if ($receipt.attempt) {
        Join-Path (Split-Path -LiteralPath $global:payload.journal_path) ($receipt.attempt + '\backup')
    } else { $global:payload.backup_dir }
    if ($source.StartsWith($backup + '\', [StringComparison]::OrdinalIgnoreCase)) {
        if ($receipt.status -ne 'ROLLBACK_IN_PROGRESS') { throw 'undo journal not in progress' }
        Microsoft.PowerShell.Management\Set-Content -LiteralPath ($global:payload.journal_path + '.undo') $receipt.status -ErrorAction Stop
    }
    if ($LiteralPath) {
        Microsoft.PowerShell.Management\Copy-Item -LiteralPath $LiteralPath -Destination $Destination -Force:$Force -Recurse:$Recurse -ErrorAction Stop
    } else {
        Microsoft.PowerShell.Management\Copy-Item -Path $Path -Destination $Destination -Force:$Force -Recurse:$Recurse -ErrorAction Stop
    }
    if (-not $receipt.attempt -and
        $source.StartsWith($global:payload.staged_dir + '\', [StringComparison]::OrdinalIgnoreCase)) {
        Microsoft.PowerShell.Management\Set-Content -LiteralPath ($global:payload.journal_path + '.replaced') 'INJECTED_AFTER_REPLACEMENT' -ErrorAction Stop
        throw 'deterministic failure after replacement'
    }
}
function Set-Content {
    param([Parameter(ValueFromPipeline=$true)]$Value, $LiteralPath, $Path, $Encoding)
    process {
        if ($LiteralPath -like '*\attempt-*\journal.json.tmp' -and
                ($Value | ConvertFrom-Json).status -eq 'COMPLETED') {
            Microsoft.PowerShell.Management\Set-Content -LiteralPath ($global:payload.journal_path + '.replaced') 'INJECTED_AFTER_REPLACEMENT'
            throw 'deterministic failure after replacement'
        }
        Microsoft.PowerShell.Management\Set-Content @PSBoundParameters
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


def _update_output_tail(output: str) -> str:
    safe_lines = []
    for line in [line.strip() for line in output.splitlines() if line.strip()][-4:]:
        line = re.sub(r"(?i)(?:file:|[a-z]:[\\/]|(?<!\S)[\\/]).*", "<path>", line)
        safe_lines.append("<path>" if re.search(r"[\\/]", line) else line[:160])
    return "\n".join(safe_lines) or "no output"


def _journal_diagnostics(path: Path, journal: dict, read_state: str) -> str:
    statuses = (*_TERMINAL_STATUSES, "PREPARING", "IN_PROGRESS", "REPLACING", "ROLLBACK_IN_PROGRESS")
    phases = ("validate", "backup", "inventory_journal", "launcher", "replace", "commit_journal")
    codes = (-2146233087, -2146232800, -2147024894, -2147024893, -2147024891, -2147024871, -2147024864)
    status, phase, code = (journal.get(key) for key in ("status", "failure_phase", "failure_code"))
    age = "unknown"
    with suppress(OSError):
        age = f"{max(0, time.time() - path.stat().st_mtime):.0f}s"
    detail = (f"journal_read={read_state} status={status if status in statuses else 'unknown'} "
              f"phase={phase if phase in phases else 'unknown'} "
              f"code={code if type(code) is int and code in codes else 'unknown'} age={age}")
    with suppress(ValueError):
        attempt, scratch = core_update_attempt_paths(path.parent, journal)
        for label, folder in (("backup", attempt / "backup"), ("scratch", scratch)):
            with suppress(OSError), os.scandir(folder) as entries:
                items = list(islice(entries, 257))
                if len(items) <= 256:
                    detail += f" {label}_files={sum(item.is_file(follow_symlinks=False) for item in items)}"
    return detail


def public_update(target: Path, code_sys: Path, fault: Path, env: dict, version: str, expected: str,
                  *, continuity: bool = False, interpreter: Path | None = None, scenario: str = "unknown") -> str | None:
    journal_path = target / "_sys/data/temp/core-update" / version / "journal.json"
    if journal_path.exists():
        raise RuntimeError("pre-existing upgrade journal")
    artifact_path = journal_path.with_name("updater-artifact.json")
    inventory_code = str(Path(__file__).resolve().with_name("install_inventory.py"))
    if continuity:
        if code_sys != target / "_sys" or journal_path.parent.exists():
            raise ValueError("continuity update requires the installed release and fresh update scratch")
        invocation = uuid.uuid4().hex
        worker = fault.with_suffix(".py")
        request = fault.with_suffix(".request.json")
        hook = code_sys / "env/python/Lib/site-packages/engram_continuity.pth"
        worker.write_text(_CONTINUITY_WORKER, encoding="utf-8")
        write_json(request, {"invocation": invocation, "target": str(target),
                             "scratch": str(journal_path.parent), "fault": str(fault),
                             "inventory_code": inventory_code,
                             "interpreter": str(interpreter) if interpreter is not None else None})
        hook_line = f"import runpy; runpy.run_path({ascii(str(worker))})\n"
        with hook.open("x", encoding="ascii") as stream:
            stream.write(hook_line)
        try:
            output = installed_command(target / "engram.cmd", ["update", "--only", "core", "--yes"],
                                       fault.parent, env | {"ENGRAM_CONTINUITY_HOOK": str(hook),
                                                            "ENGRAM_CONTINUITY_REQUEST": str(request)})
        finally:
            hook.unlink(missing_ok=True)
    else:
        result = subprocess.run([sys.executable, "-B", "-c", _WORKER, str(code_sys), str(target),
                                 str(fault), str(journal_path.parent), inventory_code],
                                env=build_subprocess_env(env),
                                cwd=target, timeout=120, capture_output=True, text=True,
                                encoding="utf-8", errors="replace")
        if result.returncode:
            raise RuntimeError(f"public updater failed: {result.returncode}")
        output = result.stdout + "\n" + result.stderr

    journal_start_wait = time.monotonic()
    while time.monotonic() - journal_start_wait < 3.0:
        if journal_path.exists():
            break
        time.sleep(0.1)
    if not journal_path.exists():
        detail = _journal_diagnostics(journal_path, {}, "missing")
        raise RuntimeError(f"updater did not start a core update: scenario={scenario} expected={expected} {detail}"
                           + "\n" + _update_output_tail(output))

    deadline = time.monotonic() + 120
    journal, read_state = {}, "missing"
    signature, read_after = None, float("inf")
    while time.monotonic() < deadline:
        try:
            stat = journal_path.stat()
            current_signature = (stat.st_mtime_ns, stat.st_size)
            if current_signature != signature:
                signature, read_after = current_signature, time.monotonic() + 2
            # Opening the legacy journal can block the helper's Set-Content.
            if time.monotonic() < read_after:
                time.sleep(.1)
                continue
            read_after = float("inf")
            current = json.loads(journal_path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            signature = None
            read_state = "missing"
        except OSError:
            read_state = "unreadable"
        except ValueError:
            read_state = "not_json"
        else:
            if not isinstance(current, dict):
                detail = _journal_diagnostics(journal_path, journal, "not_object")
                raise AttributeError(f"invalid helper journal: scenario={scenario} expected={expected} {detail}")
            journal, read_state = current, "read"
            if journal.get("status") in _TERMINAL_STATUSES:
                break
        time.sleep(.1)
    else:
        detail = _journal_diagnostics(journal_path, journal, read_state)
        raise RuntimeError(f"helper journal timed out: scenario={scenario} expected={expected} {detail}")
    if journal["status"] != expected:
        phase = journal.get("failure_phase")
        code = journal.get("failure_code")
        if phase not in ("backup", "inventory_journal", "launcher", "replace", "commit_journal"):
            phase = "unknown"
        if type(code) is not int:
            code = "unknown"
        detail = f"expected {expected}, got {journal['status']} phase={phase} code={code}"
        if isinstance(journal.get("created_files"), list):
            detail += f" created_files={len(journal['created_files'])}"
        if continuity and isinstance(journal.get("reason"), str):
            detail += "\n" + _update_output_tail(journal["reason"])
        detail += "\nUpdater console tail:\n" + _update_output_tail(output)
        raise RuntimeError(detail)
    if expected == "FAILED_ROLLED_BACK" and not continuity:
        undo = journal_path.with_suffix(".json.undo")
        if not undo.is_file() or undo.read_text(encoding="utf-8-sig").strip() != "ROLLBACK_IN_PROGRESS":
            phase = journal.get("failure_phase")
            phase = phase if phase in ("backup", "inventory_journal", "launcher", "replace", "commit_journal") else "unknown"
            raise RuntimeError(f"rollback did not expose in-progress journal (failure phase {phase})")
    if continuity:
        if not artifact_path.is_file():
            raise ValueError("missing updater-artifact.json for this invocation")
        transport = json.loads(artifact_path.read_bytes())
        if (not isinstance(transport, dict) or transport.get("invocation") != invocation
                or not isinstance(transport.get("artifact_dir"), str)):
            raise ValueError("invalid updater-artifact.json for this invocation")
        return transport["artifact_dir"]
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


def take_inventory(root_dir: Path) -> dict[str, InventoryValue]:
    """Capture file digests and links, omitting ordinary directories."""
    try:
        return {name: value for name, value in tree_inventory(root_dir).items() if value is not None}
    except FileNotFoundError:
        if os.path.lexists(root_dir):
            raise
        return {}


def assert_inventory_identical(before: Mapping[str, InventoryValue], after: Mapping[str, InventoryValue]) -> None:
    """Assert two inventories have zero additions, deletions, or hash mismatches."""
    verify_inventory(before, after, label="inventory")


def run_upgrade_gate(
    target_dir: Path,
    candidate_zip: Path,
    candidate_json_path: Path,
    previous_tag: str,
    out_evidence_path: Path | None = None,
    seed_if_missing: bool = False,
    *, baseline_zip: Path | None = None, baseline_sha: str | None = None,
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
    before = tree_inventory(target_dir)
    junctions = [name for name, value in before.items()
                 if isinstance(value, dict) and value["kind"] == "junction"]
    if junctions:
        raise InventoryMismatch("rollback clone cannot preserve junctions", junctions, [], [])
    declarations = baseline_declarations(target_dir)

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
        entries = list(candidate_root.iterdir())
        if len(entries) == 1 and entries[0].is_dir():
            candidate_root = entries[0]
        payload = {name: value for name, value in tree_inventory(candidate_root).items()
                   if isinstance(value, str)}
        if baseline_zip is None or not baseline_sha or digest_file(baseline_zip) != baseline_sha.lower():
            raise ValueError("HOLD: verified baseline archive required")
        with zipfile.ZipFile(baseline_zip) as bundle:
            baseline_members = {member.filename: "" for member in bundle.infolist() if not member.is_dir()}
            baseline_paths = windows_inventory(baseline_members)
            version_entry = baseline_paths.get("_sys/core/version.json")
            if version_entry is None or parse_version(json.loads(bundle.read(version_entry[0]))["version"]) != parse_version(previous_tag):
                raise ValueError("HOLD: baseline archive version differs from the previous tag")
        if not target_installed_version or parse_version(target_installed_version) != parse_version(previous_tag):
            raise ValueError("HOLD: installed version differs from the verified baseline archive")
        check_payload_overlap(before, payload, baseline_paths.keys())
        code_sys = previous_sys if previous_seam else candidate_root / "_sys"
        if not code_sys.is_dir():
            raise ValueError("candidate code root missing")
        rollback_root = work / "rollback"
        shutil.copytree(target_dir, rollback_root, symlinks=True)
        verify_inventory(before, tree_inventory(rollback_root), label="rollback clone")
        fault = work / "replacement-failure.ps1"
        fault.write_text(_FAULT, encoding="utf-8")
        rollback_code = rollback_root / "_sys" if previous_seam else code_sys
        inputs = {"baseline_version": target_installed_version, "candidate_version": cand_version,
                  "candidate_sha256": cand_sha}
        for scenario, root, code, marker, terminal in (
            ("rollback", rollback_root, rollback_code, fault, "FAILED_ROLLED_BACK"),
            ("upgrade", target_dir, code_sys, work / "no-fault", "COMPLETED"),
        ):
            helper_digest = digest_file(code / "core/core_update_helper.ps1")
            public_update(root, code, marker, env, cand_version, terminal, scenario=scenario)
            verify_standalone_tree(root, inputs, before, payload, declarations, terminal, marker, helper_digest)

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
_FIXTURE_TOOL = "fixture-tool"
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
    env_manifest._atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def seed_continuity_root(root: Path, *, custom: bool) -> None:
    if not custom:
        return
    sys_dir = root / "_sys"
    runtimes_path = sys_dir / "runtimes.json"
    runtimes = json.loads(provisioner.resolve_declared_config(sys_dir, runtimes_path.name).read_bytes())
    catalog_path = sys_dir / "tool-catalog.v1.json"
    catalog = json.loads(provisioner.resolve_declared_config(sys_dir, catalog_path.name).read_bytes())
    # Apps projects known catalog IDs. Model a local override of a skipped peer.
    tool = next(tool for tool in catalog["tools"] if tool.get("enabled", True))
    tool_dir = sys_dir / "tools" / tool["tool_id"]
    tool.update({
        "version": "1.0.0", "aliases": [*tool["aliases"], _FIXTURE_TOOL],
        "source": {"url": "https://continuity.invalid/fixture-tool.zip", "archive_type": "zip",
                   "discovery_provider": "manual", "discovery_id": _FIXTURE_TOOL},
        "install": {"mechanism": "zip_tool", "bin": "fixture-tool.cmd",
                    "install_subdir": tool_dir.relative_to(sys_dir).as_posix()},
        "canary": {"argv": ["fixture-tool.cmd"], "timeout_sec": 10, "expect_regex": "continuity-fixture"},
        "rollback_data": "",
    })
    tool.pop("digest", None)
    for path, declaration in ((runtimes_path, runtimes), (catalog_path, catalog)):
        path.write_text(json.dumps(declaration, ensure_ascii=False, separators=(",", ":")) + "\n",
                        encoding="utf-8")
    shutil.copyfile(catalog_path, catalog_path.with_suffix(".json.bak-fixture"))
    tool_dir.mkdir(parents=True, exist_ok=True)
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


def read_handoff(fault: Path, observations: dict | None = None) -> dict[str, InventoryValue]:
    snapshot = json.loads(fault.with_suffix(".inventory.json").read_bytes())
    if observations is not None:
        observations.update(snapshot["reparse_points"])
    if "error" in snapshot:
        raise ReparseError(snapshot["error"], snapshot["path"], snapshot["entry"])
    return snapshot["tree"]


def inventory_directories(paths: Iterable[str]) -> set[str]:
    return {parent.as_posix() for path in paths for parent in Path(path).parents if parent != Path(".")}


def windows_inventory(tree: Mapping[str, InventoryValue]) -> dict[str, tuple[str, InventoryValue]]:
    indexed = {}
    for name, digest in tree.items():
        key = name.casefold()
        if key in indexed:
            raise ValueError(f"duplicate Windows inventory path: {name}")
        indexed[key] = (name, digest)
    return indexed


def check_payload_overlap(before: Mapping[str, InventoryValue], payload: Mapping[str, str],
                          released_files: Collection[str]) -> None:
    installed = windows_inventory(before)
    collisions = [name for key, (name, _) in windows_inventory(payload).items()
                  if key in installed and (key not in released_files or not isinstance(installed[key][1], str))]
    collisions.extend(name for name in inventory_directories(payload)
                      if installed.get(name.casefold(), (name, None))[1] is not None)
    if collisions:
        raise ValueError(f"HOLD: candidate payload overlaps baseline-only path or directory: {sorted(collisions)[:12]}")


def overlay_payload(before: Mapping[str, InventoryValue], payload: Mapping[str, InventoryValue]) -> dict[str, InventoryValue]:
    indexed = windows_inventory(before)
    for name, value in payload.items():
        parts = Path(name).parts
        components = [indexed.get(Path(*parts[:index + 1]).as_posix().casefold(), (part, None))[0]
                      for index, part in enumerate(parts)]
        spelling = "/".join(Path(component).name for component in components)
        indexed[name.casefold()] = spelling, value
    return dict(indexed.values())


class InventoryMismatch(ValueError):
    def __init__(self, label: str, changed: list[str], unexpected: list[str],
                 found: list[str]) -> None:
        super().__init__(f"{label} differs at {len(changed)} paths: {changed[:12]}; "
                         f"found: {'; '.join(found[:3])}")
        self.unexpected = unexpected


def verify_inventory(before: Mapping[str, InventoryValue], after: Mapping[str, InventoryValue],
                     allowed_dirs: Iterable[str] = (), *, label: str) -> list[str]:
    expected = windows_inventory(before)
    actual = windows_inventory(after)
    allowed = {path.casefold() for path in allowed_dirs}
    leftovers = sorted(name for key, (name, digest) in actual.items()
                       if key not in expected and key in allowed and digest is None)
    expected.update(windows_inventory(dict.fromkeys(leftovers)))
    changed = sorted((expected.get(key) or actual[key])[0] for key in expected.keys() | actual.keys()
                     if expected.get(key) != actual.get(key))
    if changed:
        found = [" -> ".join(" ".join(str(part)[:12] for part in side.get(key, ("absent",)))
                            for side in (expected, actual)) for key in map(str.casefold, changed)]
        raise InventoryMismatch(label, changed, sorted(actual[key][0] for key in actual.keys() - expected.keys()), found)
    return leftovers


def verify_rollback_tree(before: Mapping[str, InventoryValue], after: Mapping[str, InventoryValue],
                         expected_leftovers: Iterable[str]) -> list[str]:
    return verify_inventory(before, after, expected_leftovers, label="rollback tree")


def verify_standalone_tree(root: Path, inputs: dict, before: Mapping[str, InventoryValue],
                           payload: Mapping[str, str], declarations: Mapping[str, bytes],
                           terminal: str, marker: Path, helper_digest: str) -> None:
    scratch = root / "_sys/data/temp/core-update" / inputs["candidate_version"]
    live = tree_inventory(root, scratch)
    proposals = state_paths.proposals_dir(Path("_sys"))
    artifacts = [Path(name).parent for name in live.keys() - before.keys()
                 if Path(name).name == "proposal.json" and Path(name).parent.parent == proposals]
    if len(artifacts) != 1:
        raise ValueError("expected one new standalone update proposal")
    record = json.loads((root / artifacts[0] / "proposal.json").read_bytes())
    artifact = record.get("artifact_dir")
    if not isinstance(artifact, str) or Path(artifact) != artifacts[0]:
        raise ValueError("standalone proposal identity differs from its path")
    bookkeeping = verify_update_bookkeeping(root, artifact, before, live, declarations, lambda *_: None)
    bookkeeping.update(verify_core_update_lock(root, scratch, before, live))
    # Older helpers leave the original launcher at this path after success.
    if terminal == "COMPLETED" and "Engram.exe.old" in live.keys() - before.keys():
        digest = before.get("Engram.exe")
        if not isinstance(digest, str) or "Engram.exe" not in payload:
            raise ValueError("invalid launcher backup")
        bookkeeping["Engram.exe.old"] = digest
    # Older provisioners prepare these empty folders even in a core-only invocation.
    layout = {"workspace", "_sys/common/scripts", "_sys/common/assets", "_sys/data/logs",
              "_sys/data/generated", "_sys/data/setup-files", "_sys/tools/apps",
              *(f"_sys/env/{name}" for name in ("python", "nodejs", "git", "vscode", "venv", "pwsh")),
              *(f"_sys/tools/{tool['tool_id']}"
                for tool in json.loads(declarations["tool-catalog.v1.json"]).get("tools", []))}
    layout |= inventory_directories(layout)
    directories = dict.fromkeys(inventory_directories(bookkeeping) |
                                inventory_directories([scratch.relative_to(root).as_posix()]))
    expected = directories | dict(before) | bookkeeping
    if terminal == "FAILED_ROLLED_BACK":
        handoff = read_handoff(marker)
        verify_inventory(expected, handoff, layout, label="standalone rollback handoff")
        leftovers = inventory_directories(payload)
    else:
        handoff = expected
        additions = dict.fromkeys(inventory_directories(payload) - before.keys()) | dict(payload)
        expected = overlay_payload(expected, additions)
        leftovers = set()
    verify_inventory(expected, live, layout | leftovers, label="standalone installed tree")
    verify_update_scratch(root, scratch, inputs, payload, handoff, terminal, lambda *_: None,
                          lambda: None, helper_digest=helper_digest)


_DECLARATIONS = (
    ("runtimes.json", "runtimes", "base_sha256"),
    ("tool-catalog.v1.json", "tool-catalog", "catalog_base_sha256"),
)


def baseline_declarations(root: Path) -> dict[str, bytes]:
    sys_dir = root / "_sys"
    return {filename: provisioner.resolve_declared_config(sys_dir, filename).read_bytes()
            for filename, _, _ in _DECLARATIONS}


def verify_update_bookkeeping(root: Path, artifact_dir: str | None, before: Mapping[str, InventoryValue],
                              live: Mapping[str, InventoryValue], declarations: Mapping[str, bytes],
                              verified: Callable[[str, str], None]) -> dict[str, str]:
    """Validate the core-only proposal bundle and receipt from this updater invocation."""
    archive = state_paths.proposals_dir(Path("_sys"))
    artifact = Path(artifact_dir) if artifact_dir else Path()
    if artifact.parent.as_posix() != archive.as_posix() or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}-[0-9]{2}-[0-9]{2}Z(?:-[1-9][0-9]*)?", artifact.name
    ):
        raise ValueError("invalid core update artifact directory")
    proposal = (artifact / "proposal.json").as_posix()
    receipt = (archive.parent / "receipts" / f"{artifact.name}.json").as_posix()
    source_hashes = {key: hashlib.sha256(declarations[filename]).hexdigest()
                     for filename, _, key in _DECLARATIONS}
    files: dict[str, str] = {}

    def accept(path: str, digest: InventoryValue, *, new: bool = True) -> None:
        if not isinstance(digest, str) or (new and path in before):
            raise ValueError(f"invalid core update bookkeeping path: {path}")
        files[path] = digest
        verified(path, digest)

    def json_matches(path: str, expected: Any) -> bool:
        try:
            contents = json.loads((root / path).read_bytes()) if isinstance(live.get(path), str) else None
        except (OSError, ValueError):
            return False
        return json.dumps(contents, sort_keys=True) == json.dumps(expected, sort_keys=True)

    # Core discovery is separate from declaration discovery. The core-only
    # proposal contains no declaration changes and its receipt confirms handoff.
    records = {
        proposal: {"artifact_dir": artifact_dir, **source_hashes,
                   **{key: [] for key in ("updates_discovered", "up_to_date", "rate_limited", "errors",
                                          "not_checked", "notices")}},
        receipt: {"artifact_dir": artifact_dir, "core_handoff": True,
                  **{key: [] for key in ("planned_changes", "applied", "reverted", "deferred", "errors")}},
    }
    for path, expected in records.items():
        # JSON equality also distinguishes a Boolean handoff from the number 1.
        if not json_matches(path, expected):
            raise ValueError(f"invalid core update {'proposal' if path == proposal else 'receipt'}: {path}")
        accept(path, live.get(path))

    empty = hashlib.sha256(b"").hexdigest()
    for filename, stem, key in _DECLARATIONS:
        for name, expected_digest in ((f"{filename}.bak", source_hashes[key]), (f"{stem}.diff", empty)):
            path = (artifact / name).as_posix()
            if live.get(path) != expected_digest:
                raise ValueError(f"invalid core update proposal artifact: {path}")
            accept(path, live.get(path))
        expected = json.loads(declarations[filename])
        proposed = (artifact / f"{stem}.proposed.json").as_posix()
        path = f"_sys/{filename}"
        if not json_matches(proposed, expected):
            raise ValueError(f"invalid core update proposal artifact: {proposed}")
        accept(proposed, live.get(proposed))
        if not json_matches(path, expected) or live.get(path) != live.get(proposed):
            raise ValueError(f"invalid core update live declaration: {path}")
        accept(path, live.get(path), new=False)
    return files


def core_update_attempt_paths(scratch: Path, journal: dict) -> tuple[Path, Path]:
    name = journal.get("attempt")
    if name is None:
        return scratch, scratch
    if not isinstance(name, str) or not re.fullmatch(r"attempt-[0-9a-f]{16}", name):
        raise ValueError("invalid core update attempt")
    return scratch / name, scratch / name.replace("attempt-", "stage-", 1)


def verify_core_update_lock(root: Path, scratch: Path, before: Mapping[str, InventoryValue],
                            live: Mapping[str, InventoryValue]) -> dict[str, InventoryValue]:
    journal = json.loads((scratch / "journal.json").read_text(encoding="utf-8-sig"))
    if "attempt" not in journal:
        return {}
    path = scratch.parent.with_suffix(".lock").relative_to(root).as_posix()
    empty = hashlib.sha256(b"").hexdigest()
    if live.get(path) != empty or (path in before and before[path] != empty):
        raise ValueError("invalid core update lock file")
    return {path: empty}


def verify_env_backup(root: Path, scratch: Path, original: bytes, candidate: bytes) -> dict:
    record = json.loads((scratch / "journal.json").read_text(encoding="utf-8-sig"))
    attempt, stage = core_update_attempt_paths(scratch, record)
    plan = json.loads((stage / "plan.json").read_bytes())
    backup_dir = (attempt / "backup") if attempt != scratch else Path(plan["backup_dir"]).resolve()
    journal = Path(plan["journal_path"]).resolve()
    if not backup_dir.is_relative_to(scratch) or journal != scratch / "journal.json":
        raise ValueError("env backup or journal points outside the expected update paths")
    status = record["status"]
    if status != "COMPLETED" or (root / "_sys/env.json").read_bytes() != candidate:
        raise ValueError("candidate env bytes or completion journal differ")
    backup = backup_dir / "_sys/env.json"
    # The helper backs up every overlapping file, even with unchanged bytes.
    if not backup.is_file():
        raise ValueError("env backup missing after replacement")
    if backup.read_bytes() != original:
        raise ValueError("env backup bytes differ from the installed original")
    return {"backup_path": backup.relative_to(root).as_posix(), "backup_sha256": digest_file(backup),
            "backup_bytes_equal": True,
            "candidate_bytes_equal": True, "journal_status": status}


def verify_update_scratch(root: Path, scratch: Path, inputs: dict, payload: Mapping[str, str],
                          handoff: Mapping[str, InventoryValue], terminal: str,
                          verified: Callable[[str, str], None],
                          checkpoint: Callable[[], None],
                          observed: dict | None = None, *,
                          helper_digest: str | None = None) -> dict[str, InventoryValue]:
    actual = tree_inventory(scratch, observed=observed)
    links = sorted(name for name, value in actual.items() if isinstance(value, dict))
    if links:
        raise ValueError(f"unexpected links in update scratch: {links[:12]}")
    journal_path = scratch / "journal.json"
    journal = json.loads(journal_path.read_text(encoding="utf-8-sig"))
    attempt, stage = core_update_attempt_paths(scratch, journal)
    plan = json.loads((stage / "plan.json").read_bytes())
    versions = (plan.get("current_version"), plan.get("target_version"))
    if versions != (inputs["baseline_version"], inputs["candidate_version"]) and (
        helper_digest is None or versions != (None, None)
    ):
        raise ValueError("core update plan version mismatch")
    plan_paths = {"target_dir": root, "staged_dir": stage / "staged",
                  "backup_dir": scratch / "backup", "journal_path": journal_path}
    if attempt != scratch:
        plan_paths["lock_path"] = scratch.parent.with_suffix(".lock")
        if plan.get("attempt") != attempt.name or (attempt / "journal.json").read_bytes() != journal_path.read_bytes():
            raise ValueError("core update attempt and handoff journal differ")
    for key, path in plan_paths.items():
        value = plan.get(key)
        if not isinstance(value, str) or not Path(value).is_absolute() or Path(value) != path:
            raise ValueError(f"core update plan has unexpected {key}")
    if plan.get("sys_dir_name") != "_sys" or type(plan.get("parent_pid")) is not int or plan["parent_pid"] <= 0:
        raise ValueError("core update plan has invalid system directory or parent")
    if "skip_process_wait" in plan:
        raise ValueError("released core update plan bypasses parent wait")

    original = windows_inventory(handoff)
    backups = {}
    original_hashes = {}
    created = set()
    for name in payload:
        if name.casefold() in original:
            _, digest = original[name.casefold()]
            if not isinstance(digest, str):
                raise ValueError(f"core update payload overlaps directory or link: {name}")
            backups[(attempt / "backup" / name).relative_to(scratch).as_posix()] = digest
            original_hashes[name.casefold()] = digest
        else:
            created.add(name.casefold())
    actual_paths = windows_inventory(actual)
    for path, digest in backups.items():
        if actual_paths.get(path.casefold(), (path, None))[1] != digest:
            raise ValueError(f"core update backup bytes differ: {path}")
        actual_name = actual_paths[path.casefold()][0]
        verified((scratch / actual_name).relative_to(root).as_posix(), digest)
    checkpoint()

    emitted = journal.get("created_files")
    if (journal.get("status") != terminal or not isinstance(emitted, list)
            or not all(isinstance(name, str) for name in emitted)
            or len(emitted) != len(created)
            or {name.replace("\\", "/").casefold() for name in emitted} != created):
        raise ValueError("released helper journal differs from the staged plan")
    if attempt != scratch:
        for field, hashes in (("original_hashes", original_hashes),
                              ("candidate_hashes", {name.casefold(): digest for name, digest in payload.items()})):
            recorded = journal.get(field)
            if (not isinstance(recorded, dict) or not all(isinstance(value, str) for value in recorded.values())
                    or {key.replace("\\", "/").casefold(): value.replace("-", "").lower()
                        for key, value in recorded.items()} != hashes):
                raise ValueError(f"core update attempt has invalid {field}")
    records = [(stage / "plan.json").relative_to(scratch).as_posix(), "journal.json"]
    if attempt != scratch:
        records.append((attempt / "journal.json").relative_to(scratch).as_posix())
    helper = helper_digest
    if helper is None:
        transport = json.loads((scratch / "updater-artifact.json").read_bytes())
        if not isinstance(transport, dict) or not isinstance(transport.get("artifact_dir"), str):
            raise ValueError("invalid released updater transport")
        records.append("updater-artifact.json")
        value = original.get("_sys/core/core_update_helper.ps1", ("", None))[1]
        if not isinstance(value, str):
            raise ValueError("released helper absent from the update inventory")
        helper = value
    expected = {
        (stage / "update.zip").relative_to(scratch).as_posix(): inputs["candidate_sha256"].lower(),
        (stage / "core_update_helper.ps1").relative_to(scratch).as_posix(): helper,
        **{name: actual[name] for name in records},
        **{(stage / "staged" / name).relative_to(scratch).as_posix(): digest for name, digest in payload.items()},
        **backups,
    }
    old_launcher = (attempt / "backup/Engram.exe").relative_to(scratch).as_posix()
    displaced = (attempt / "displaced-launcher").relative_to(scratch).as_posix()
    if attempt != scratch and displaced in actual and old_launcher in backups:
        expected[displaced] = backups[old_launcher]
    if terminal == "FAILED_ROLLED_BACK":
        markers = (
            ("journal.json.replaced", "INJECTED_AFTER_REPLACEMENT",
             "rollback did not reach the injected replacement failure"),
            ("journal.json.undo", "ROLLBACK_IN_PROGRESS", "released helper undo marker differs"),
        )
        for name, status, error in markers:
            if actual.get(name) is None or (scratch / name).read_text(encoding="utf-8-sig").strip() != status:
                raise ValueError(error)
            expected[name] = actual[name]
    dirs = inventory_directories(expected) | {(stage / "staged").relative_to(scratch).as_posix()}
    if attempt == scratch:
        dirs.add("backup")
    verify_inventory(expected | dict.fromkeys(dirs), actual, label="update scratch")
    for name, digest in expected.items():
        if name not in backups and isinstance(digest, str):
            verified((scratch / name).relative_to(root).as_posix(), digest)
    return actual


def stage_continuity_code(build: Path, kit: Path) -> None:
    """Copy the harness with its checkout imports, separately from either installation."""
    for name in ("tools/release_gate", "_sys/core"):
        shutil.copytree(build / name, kit / name)
    shutil.copyfile(build / "tools/__init__.py", kit / "tools/__init__.py")


_GUEST_VC_DLLS = ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll")


def continuity_system32() -> Path:
    return Path(os.environ["SystemRoot"]) / "System32"


def stage_guest_runtime(system32: Path, media: Path) -> dict[str, str]:
    runtime = media / "vc-runtime"
    runtime.mkdir()
    hashes = {}
    for name in _GUEST_VC_DLLS:
        source = system32 / name
        if not source.is_file():
            raise FileNotFoundError(f"hosted runner is missing the Visual C++ x64 runtime DLL {name}")
        hashes[name] = digest_file(source)
        shutil.copyfile(source, runtime / name)
    return hashes


def provision_guest_runtime(media: Path, system32: Path, hashes: dict[str, str]) -> dict:
    runtime = media / "vc-runtime"
    for name in _GUEST_VC_DLLS:
        if digest_file(runtime / name) != hashes.get(name):
            raise ValueError(f"guest Visual C++ runtime digest mismatch for {name}")

    files = {}
    for name in _GUEST_VC_DLLS:
        target = system32 / name
        copied = not target.exists()
        if copied:
            shutil.copyfile(runtime / name, target)
        digest = digest_file(target)
        if copied and digest != hashes[name]:
            raise ValueError(f"installed guest Visual C++ runtime digest mismatch for {name}")
        files[name] = {"source_sha256": hashes[name], "guest_sha256": digest, "copied": copied}
    return {"source": "hosted runner System32", "files": files}


def stage_continuity(base: Path, baseline_zip: Path, tag: str, baseline_sha: str) -> None:
    from tools.feasibility import windows_pack_recovery as recovery

    continuity_step("verify-baseline-media", "input verification")
    version = tag.removeprefix("v")
    numeric_version(version)
    verify_portable_zip(baseline_zip, version, baseline_sha)
    kit = base / "kit"
    kit.mkdir()
    shipped = kit / "baseline.zip"
    shutil.copyfile(baseline_zip, shipped)
    build = base / "export"
    archive = base / "checkout.zip"
    env = os.environ.copy()
    continuity_step("export-candidate", "input staging")
    commit = run_command(["git", "rev-parse", "HEAD"], _REPO_ROOT, env)
    run_command(["git", "archive", "--format=zip", "-o", str(archive), commit], _REPO_ROOT, env, timeout=120)
    provisioner._extract(archive, build)
    continuity_step("build-launcher", "input staging")
    run_command([sys.executable, "-B", str(build / "tools/winget/build_exe.py")], build, env, timeout=120)
    continuity_step("package-candidate", "input staging")
    package, candidate_version, candidate_sha = build_continuity_candidate(build, kit, version)

    continuity_step("stage-guest-code", "input staging")
    stage_continuity_code(build, kit)
    media = kit / "media"
    media.mkdir()
    continuity_step("stage-guest-vc-runtime", "setup unavailable")
    runtime_hashes = stage_guest_runtime(continuity_system32(), media)
    continuity_step("reviewed-media-pins", "input verification")
    with zipfile.ZipFile(shipped) as baseline:
        engine = json.loads(baseline.read("_sys/defaults/runtimes.json"))["runtimes"]["python"]
        pins = json.loads(baseline.read("_sys/defaults/python-offline-artifacts.json"))
    numeric_version(engine["version"])
    if not re.fullmatch(r"[0-9]+", pins["release"]):
        raise ValueError("baseline has no reviewed managed Python release")

    def download(url: str, target: Path, expected: str) -> None:
        continuity_step(f"download-{target.name}", "setup unavailable")
        run_command(["curl.exe", "-fsSL", "--retry", "2", url, "-o", str(target)], base, env, timeout=180)
        continuity_step(f"verify-{target.name}", "input verification", keep_output=True)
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
    continuity_step("assemble-guest-kit", "input staging")
    with zipfile.ZipFile(media / "engine.zip") as engine_zip:
        engine_zip.extractall(kit / "engine")
    write_json(kit / "inputs.json", {
        "commit": commit, "baseline_tag": tag, "baseline_version": version,
        "baseline_sha256": baseline_sha.lower(), "candidate_version": candidate_version,
        "candidate_sha256": candidate_sha, "candidate_zip": package.name,
        "pack_media_sha256": recovery.RELEASES_SHA256,
        "engine_sha256": engine["sha256"], "engine_version": engine["version"],
        "managed_python_sha256s": {p.name: digest_file(p) for p in managed.iterdir()},
        "guest_vc_runtime_sha256s": runtime_hashes,
    })


_ABSOLUTE_PATH = r"(?:file:/+|[A-Za-z]:[\\/]|\\\\|(?<![\w:/])/(?![\s/]))"
_QUOTED_PATH = re.compile(rf"""(?P<quote>["']){_ABSOLUTE_PATH}.*?(?P=quote)""", re.IGNORECASE)
_BARE_PATH = re.compile(rf"""(?<![\w:/]){_ABSOLUTE_PATH}[^"'\r\n]*""", re.IGNORECASE)
_TRANSFER_ERROR = re.compile(
    r"(?:http error|http status) [45]\d\d|getaddrinfo failed|"
    r"connection (?:refused|reset|timed out|broken)|temporary failure in name resolution|"
    r"could not resolve host|could not fetch url|(?:connect|read)timeout|certificate verify failed",
    re.IGNORECASE,
)
_PIP_COMMAND = re.compile(
    r"^(?:\[Fail\] venv creation failed: |subprocess\.CalledProcessError: )Command "
    r".*-m['\"]?,?\s+['\"]?pip['\"]?,?\s+['\"]?install\b"
)
_PYTHON_EXCEPTION = re.compile(r"^(?:[\w.]*Error|[\w.]*Exception): ")
_NATIVE_SOCKET_FAILURE = re.compile(
    r"^\[!\] \S+ failed: Download rejected/failed: "
    r"(?P<detail>.+)$",
    re.IGNORECASE,
)


def setup_transfer_failed(output: str) -> bool:
    """Use released bootstrap, provisioner and pip records in emission order."""
    last_failure = pip_retry = pip_failure = False
    for line in output.splitlines():
        line = line.strip()
        if line.startswith(("[Error] Operation 'provision.deploy' returned failure: [",
                            "RuntimeError: operation 'provision.deploy' failed: [")):
            # The dispatcher repeats the component failures in its final summary.
            continue
        if line == "[OK] Python is ready. Handing over to dispatcher...":
            last_failure = False
        if line.startswith((">>> ", "[i] ", "[OK] ", "Collecting ", "Installing collected packages",
                            "Successfully installed")):
            pip_retry = pip_failure = False
        elif line.startswith("WARNING: Retrying"):
            pip_retry |= bool(_TRANSFER_ERROR.search(line))
        elif line.startswith("ERROR:"):
            # pip can follow its exhausted network retries with a resolver error.
            resolver_error = line.startswith(("ERROR: Could not find a version that satisfies",
                                               "ERROR: No matching distribution found"))
            pip_download = line.startswith(("ERROR: Could not fetch URL ", "ERROR: HTTP error ",
                                            "ERROR: Could not install packages due to an OSError: HTTPSConnectionPool("))
            pip_failure = (pip_download and bool(_TRANSFER_ERROR.search(line))) or (resolver_error and pip_retry)
            pip_retry = pip_failure
            last_failure = pip_failure
        elif line.startswith(("[Fail] ", "[!] ", "[Error] ")) or _PYTHON_EXCEPTION.match(line):
            download = _NATIVE_SOCKET_FAILURE.match(line)
            detail = download["detail"] if download else ""
            last_failure = (
                line == "[Error] Failed to download Python."
                or re.match(r"\[WinError (?:10054|10060)\]", detail) is not None
                or detail.lower() in {"timed out", "<urlopen error timed out>", "the read operation timed out"}
                or (detail.lower().startswith(("http error ", "<urlopen error ")) and
                    bool(_TRANSFER_ERROR.search(detail)))
                or (bool(_PIP_COMMAND.match(line)) and pip_failure)
            )
            pip_retry = pip_failure = False
    return last_failure


def diagnostic_lines(output: str) -> list[str]:
    lines = [line.strip() for line in output.splitlines() if line.strip()][-6:]
    return [
        _BARE_PATH.sub("<path>", _QUOTED_PATH.sub("<path>", line))[:180]
        for line in lines
    ]


class ContinuityDiagnostics:
    def __init__(self, step: str, category: str) -> None:
        self.start(step, category)

    def start(self, step: str, category: str) -> None:
        self.step = step
        self.category = category
        self.output: list[str] = []

    def capture(self, stdout: str | bytes | None, stderr: str | bytes | None) -> None:
        for stream in (stdout, stderr):
            if isinstance(stream, bytes):
                stream = stream.decode("utf-8", errors="replace")
            if stream:
                self.output = (self.output + diagnostic_lines(stream))[-6:]

    def failure(self, exc: Exception) -> tuple[dict, str]:
        lines = diagnostic_lines(str(exc) or type(exc).__name__)
        category = self.category
        if self.step == "released-setup" and isinstance(exc, CommandFailure) and setup_transfer_failed(exc.stdout):
            category = "setup unavailable"
        failure = {"step": self.step, "category": category, "last_output": self.output or lines}
        if isinstance(exc, ReparseError):
            failure["reparse"] = {"path": exc.path, **exc.entry}
        return failure, f"{self.step} ({category}): " + "\n".join(lines)


_diagnostics: ContextVar[ContinuityDiagnostics | None] = ContextVar("continuity_diagnostics", default=None)


def continuity_step(step: str, category: str, *, keep_output: bool = False) -> None:
    diagnostics = _diagnostics.get()
    if diagnostics is not None:
        previous = diagnostics.output
        diagnostics.start(step, category)
        if keep_output:
            diagnostics.output = previous


class CommandFailure(ValueError):
    def __init__(self, executable: str, result: subprocess.CompletedProcess[str]) -> None:
        tail = "\n".join(diagnostic_lines(result.stderr or result.stdout))
        super().__init__(f"{executable} exited {result.returncode}: {tail}")
        self.stdout = result.stdout


def run_command(argv: list[str], cwd: Path, env: dict[str, str], timeout: int = 90, *,
                merge_output: bool = False) -> str:
    diagnostics = _diagnostics.get()
    try:
        result = subprocess.run(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT if merge_output else subprocess.PIPE,
                                encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        if diagnostics is not None:
            diagnostics.capture(exc.stdout, exc.stderr)
        raise ValueError(f"{Path(argv[0]).name} timed out after {timeout} seconds") from exc
    if diagnostics is not None:
        diagnostics.capture(result.stdout, result.stderr)
    if result.returncode:
        raise CommandFailure(Path(argv[0]).name, result)
    return result.stdout.strip()


def installed_command(script: Path, args: list[str], outside: Path, env: dict[str, str], *,
                      timeout: int = 180, merge_output: bool = False) -> str:
    argv = [str(script), *args]
    if script.suffix.lower() in {".cmd", ".bat"}:
        argv = ["cmd.exe", "/d", "/c", "call", *argv]
    return run_command(argv, outside, env, timeout=timeout, merge_output=merge_output)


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
print(json.dumps({key: env[key] for key in keys if key in env} |
                 {"workspace": str(launcher._resolve_default_target(root, root / "_sys"))}))
"""


def launcher_probe(root: Path, outside: Path, env: dict[str, str], *, custom: bool) -> dict:
    result = json.loads(run_command([sys.executable, "-B", "-c", _LAUNCHER_PROBE, str(root)], outside, env))
    expected = {"CLAUDE_CONFIG_DIR": ".engram/claude", "CODEX_HOME": ".engram/codex",
                "GH_CONFIG_DIR": ".engram/gh",
                "workspace": "workspace/overridden" if custom else "workspace" if (root / "workspace").is_dir() else "."}
    git_config = ".engram/git/.gitconfig"
    if (root / git_config).is_file():
        expected["GIT_CONFIG_GLOBAL"] = git_config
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


def continuity_doctor(root: Path, outside: Path, env: dict[str, str], receipt: dict | None = None) -> list[dict]:
    failure = None
    try:
        output = installed_command(root / "engram.cmd", ["doctor", "--json"], outside, env)
    except CommandFailure as exc:
        failure = exc
        output = exc.stdout
    try:
        doctor = json.loads(output)
    except ValueError:
        if failure is not None:
            raise failure from None
        raise
    checks = [{key: check[key] for key in ("name", "ok", "level")} |
              ({"missing": check["missing"]} if "missing" in check else {}) for check in doctor["checks"]]
    for check in checks:
        missing = check.get("missing", [])
        if (not isinstance(check["name"], str) or not re.fullmatch(r"[a-z][a-z0-9_]*", check["name"])
                or check["level"] not in ("ok", "info", "warning", "error") or type(check["ok"]) is not bool
                or not isinstance(missing, list) or not all(
                    isinstance(name, str) and re.fullmatch(r"(runtime|tool)/[A-Za-z0-9._+-]+", name)
                    for name in missing
                )):
            raise ValueError("doctor returned invalid check evidence")
    if receipt is not None:
        receipt["doctor_checks"] = checks
    if failure is not None or doctor["status"] != "success" or not checks or any(check["ok"] is not True for check in checks):
        failures = [f"{check['name']}: {check.get('detail', '')}" for check in doctor["checks"] if not check["ok"]]
        diagnostics = _diagnostics.get()
        if diagnostics is not None and failures:
            diagnostics.capture("\n".join(failures), None)
        raise ValueError(f"doctor reported failed checks: {[check['name'] for check in checks if not check['ok']]}")
    return checks


def continuity_smoke(root: Path, outside: Path, env: dict[str, str], version: str, pack: dict | None,
                     interpreter: Path | None = None) -> None:
    for launcher in ("Engram.exe", "engram.cmd"):
        continuity_step(f"version-{launcher}", "candidate smoke")
        output = installed_command(root / launcher, ["version"], outside, env)
        if not re.search(rf"(?<![\d.]){re.escape(version)}(?![\d.])", output):
            raise ValueError(f"{launcher} did not report the installed candidate version")
    continuity_step("candidate-doctor", "candidate smoke")
    continuity_doctor(root, outside, env)
    if pack is not None:
        continuity_step("apps-list", "candidate smoke")
        apps = json.loads(installed_command(root / "engram.cmd", ["apps", "list", "--json"], outside, env))
        if not isinstance(apps, list) or not any(
            _FIXTURE_TOOL in variant.get("aliases", []) for row in apps for variant in row["variants"]
        ):
            raise ValueError("installed apps list omitted the fixture tool")
        continuity_step("pack-list", "candidate smoke")
        if installed_pack(root, outside, env) != pack:
            raise ValueError("installed Lite pack identity changed")
        continuity_step("lite-preview", "candidate smoke")
        smoke = json.loads(installed_command(root / "bin/contentflow.cmd", ["brief", "preview", "--json"], outside, env))
        if not isinstance(smoke, dict) or "TEST_ONLY" not in smoke.get("disclosure", ""):
            raise ValueError("Lite pack shim did not return its synthetic preview")
        continuity_step("install-only-cli", "candidate smoke")
        if installed_command(root / _CLI_FIXTURE, [], outside, env) != "continuity-fixture":
            raise ValueError("install-only CLI fixture output changed")
    before = tree_inventory(root, interpreter=interpreter)
    continuity_step("migration-preview", "candidate smoke")
    preview = installed_command(root / "_sys/core/dispatch.bat", ["migrate-layout", "--dry-run"], outside, env)
    if "Layout Migration Summary" not in preview or "[DRY RUN]" not in preview:
        raise ValueError("layout preview summary missing")
    verify_inventory(before, tree_inventory(root, interpreter=interpreter), label="migration preview tree")


_SCENARIOS = ("customised", "unmodified", "rollback")
_SETUP_FLAGS = ("--skip-update", "--skip-ai", "--skip-vscode")


def setup_continuity(kit: Path, work: Path, out: Path, receipt: dict) -> None:
    continuity_step("setup-inputs", "setup verification")
    inputs = json.loads((kit / "inputs.json").read_bytes())
    receipt.update(inputs, setup="HOLD", setup_omissions=["AI CLIs", "VS Code"], doctor="NOT_RUN")
    baseline = kit / "baseline.zip"
    version = inputs["baseline_version"]
    verify_portable_zip(baseline, version, inputs["baseline_sha256"])
    engine_zip = kit / "media/engine.zip"
    with zipfile.ZipFile(baseline) as bundle:
        runtimes = json.loads(bundle.read("_sys/defaults/runtimes.json"))
        declared = runtimes["runtimes"]["python"]
        catalog = json.loads(bundle.read("_sys/defaults/tool-catalog.v1.json"))
    receipt["skipped_ai_cli_ids"] = [tool["tool_id"] for tool in catalog["tools"] if tool.get("enabled", True)]
    allowed_missing = {"runtime/vscode", *(f"tool/{name}" for name in receipt["skipped_ai_cli_ids"])}
    receipt["allowed_missing_components"] = sorted(allowed_missing)
    engine_sha = digest_file(engine_zip)
    if (engine_sha != inputs["engine_sha256"].lower() or engine_sha != declared["sha256"].lower()
            or inputs["engine_version"] != declared["version"]):
        raise ValueError("released Python engine media does not match the reviewed pin")

    continuity_step("guest-vc-runtime", "setup unavailable")
    receipt["guest_prerequisites"] = {"visual_cpp_runtime_x64": provision_guest_runtime(
        kit / "media", continuity_system32(), inputs["guest_vc_runtime_sha256s"],
    )}
    root = work / "installed"
    outside = work / "outside"
    outside.mkdir(parents=True)
    env = isolated_profile(work / "profile")
    env.pop("PIP_NO_INDEX")
    env.update(CI="1", PYTHONUNBUFFERED="1")
    provisioner._extract(baseline, root)
    sys_dir = root / "_sys"
    cache = sys_dir / "data/setup-files"
    cache.mkdir(parents=True, exist_ok=True)
    archive = cache / f"python-{declared['version']}-embed-amd64.zip"
    shutil.copyfile(engine_zip, archive)
    archive.with_suffix(".zip.sha256").write_text(engine_sha + "\n", encoding="ascii")
    continuity_step("released-setup", "setup execution")
    installed_command(sys_dir / "core/bootstrap.bat", list(_SETUP_FLAGS), outside, env,
                      timeout=720, merge_output=True)
    continuity_step("install-identity", "setup verification", keep_output=True)
    if digest_file(archive) != engine_sha:
        raise ValueError("released setup changed the pinned Python media")
    identity = env_manifest.read_manifest(sys_dir).data
    if (not identity or identity.get("engram_version") != version
            or identity.get("adopted_from_evidence") is not False
            or not (identity.get("venv") or {}).get("python_version")
            or not (sys_dir / "env/venv/Scripts/python.exe").is_file()
            or venv_manager.latest_snapshot(sys_dir) is None):
        raise ValueError("released setup did not produce install identity, core venv and snapshot")

    continuity_step("install-state", "setup verification", keep_output=True)
    state = json.loads((sys_dir / "data/state/install.state.json").read_bytes())
    installed = state.get("installed")
    deferred = state.get("deferred")
    if (not isinstance(installed, list) or not all(isinstance(name, str) for name in installed)
            or state.get("failed") != [] or not isinstance(deferred, list)
            or not all(isinstance(row, dict) and isinstance(row.get("component"), str)
                       and isinstance(row.get("status"), str) for row in deferred)
            or not isinstance(state.get("base_dir"), str) or Path(state["base_dir"]) != root
            or not isinstance(state.get("timestamp"), str) or not state["timestamp"]):
        raise ValueError("released install state is incomplete or records failures")
    native_tools = {name for name, cfg in runtimes.get("tools", {}).items()
                    if cfg.get("install_mechanism") != "npm_peer"}
    required = (runtimes["runtimes"].keys() - {"vscode"}) | native_tools | {"venv"}
    allowed_deferred = {entry.split("/", 1)[1] for entry in allowed_missing} - required
    unexpected_deferred = {row["component"] for row in deferred} - allowed_deferred
    if unexpected_deferred:
        raise ValueError(f"released install state deferred required components: {sorted(unexpected_deferred)}")
    if required - set(installed):
        raise ValueError(f"released install state omitted required components: {sorted(required - set(installed))}")
    receipt["install_state"] = {"status": "PASS", "installed": sorted(installed),
                                "deferred": sorted(row["component"] for row in deferred)}

    continuity_step("baseline-doctor", "setup verification")
    receipt["doctor"] = "HOLD"
    write_json(out, receipt)
    checks = continuity_doctor(root, outside, env, receipt)
    components, = [check for check in checks if check["name"] == "components"]
    missing = components.get("missing")
    if not isinstance(missing, list) or not all(isinstance(name, str) for name in missing):
        raise ValueError("released doctor did not report missing components")
    unexpected_missing = set(missing) - allowed_missing
    if unexpected_missing:
        raise ValueError(f"released doctor reported missing required components: {sorted(unexpected_missing)}")
    continuity_step("setup-idle", "setup verification", keep_output=True)
    require_idle_install(root)
    receipt.update(status="PASS", setup="PASS", doctor="PASS", install_identity="PASS",
                   core_venv="PASS", venv_snapshot="PASS")
    # Freeze the exact interpreter named by the freshly installed virtualenv.
    cfg = sys_dir / "env/venv/pyvenv.cfg"
    base = re.search(r"(?m)^base-executable\s*=\s*(.+)$", cfg.read_text(encoding="utf-8")) if cfg.is_file() else None
    base_executable = Path(base[1].strip()) if base else None
    external = (base_executable if base_executable and base_executable.is_absolute()
                and not base_executable.is_relative_to(root) else None)
    write_json(work / "setup.json", receipt | {
        "base_executable": str(external) if external else None,
        "base_executable_identity": interpreter_identity(external) if external else None,
    })


def prepare_continuity_pack(root: Path, outside: Path, env: dict[str, str], media: Path, packs: Path) -> dict:
    cli = root / "engram.cmd"
    continuity_step("released-pack-selection", "pack setup")
    rows = json.loads(installed_command(cli, ["pack", "list", "--json"], outside, env))
    lite, = [row for row in rows if row["package"] == "contentflow" and row["profile"] == "lite"]
    pack_version = lite["version"]
    numeric_version(pack_version)
    wheel_media = packs / f"contentflow-v{pack_version}" / f"contentflow-{pack_version}.zip"
    if not wheel_media.is_file():
        raise ValueError("no reviewed Lite media for the released selection")
    args = ["pack", "install", "contentflow", "--from", str(wheel_media)]
    continuity_step("lite-verify-media", "pack setup")
    installed_command(cli, [*args, "--verify-only"], outside, env)
    series = PACKS["contentflow"].python_series[0]
    continuity_step("managed-python-install", "pack setup")
    installed_command(cli, ["python", "install", series, "--offline", "--cache-dir",
                            str(media / "managed-python"), "--yes", "--json"], outside, env)
    continuity_step("lite-install", "pack setup")
    installed_command(cli, [*args, "--yes"], outside, env)
    pack = installed_pack(root, outside, env)
    if pack["installed_version"] != pack_version:
        raise ValueError("released client installed a different Lite pack version")
    pack_data = root / "_sys/ContentFlow/data/continuity-fixture.txt"
    pack_data.parent.mkdir(parents=True, exist_ok=True)
    pack_data.write_bytes(b"fixture pack data\n")
    return pack


def run_continuity(kit: Path, work: Path, out: Path, receipt: dict, name: str) -> None:
    continuity_step("scenario-inputs", "input verification")
    inputs = json.loads((kit / "inputs.json").read_bytes())
    receipt.update(inputs, scenario=name)
    baseline = inputs["baseline_version"]
    candidate = kit / inputs["candidate_zip"]
    version = inputs["candidate_version"]
    baseline_zip = kit / "baseline.zip"
    verify_portable_zip(baseline_zip, baseline, inputs["baseline_sha256"])
    with zipfile.ZipFile(baseline_zip) as bundle:
        released_files = {member.filename.casefold() for member in bundle.infolist() if not member.is_dir()}
    payload = verify_portable_zip(candidate, version, inputs["candidate_sha256"], manifest=True)
    with zipfile.ZipFile(candidate) as bundle:
        candidate_env = bundle.read("_sys/env.json")
    continuity_step("frozen-baseline", "setup verification")
    if not (work / "setup.json").is_file():
        raise ValueError("frozen guest is missing setup.json")
    setup = json.loads((work / "setup.json").read_bytes())
    if (setup["status"] != "PASS" or setup["doctor"] != "PASS"
            or any(setup.get(key) != inputs[key] for key in
                   ("baseline_version", "baseline_sha256", "engine_sha256", "commit"))):
        raise ValueError("frozen guest lacks matching released setup evidence")
    receipt["baseline_doctor"] = setup["doctor"]
    interpreter = Path(setup["base_executable"]) if setup.get("base_executable") else None
    if interpreter is not None and interpreter_identity(interpreter) != setup.get("base_executable_identity"):
        raise ValueError("frozen external interpreter identity or digest differs from setup")
    root, outside = work / "installed", work / "outside"
    env = isolated_profile(work / "profile")
    continuity_step("initial-isolation", "guest isolation")
    disconnected_check(env, outside)
    receipt["isolation"] = "PASS: no active non-loopback interface"
    write_json(out, receipt)
    continuity_step("released-updater-inputs", "input verification")
    sys_dir = root / "_sys"
    seam = [sys_dir / "core" / filename for filename in ("version_resolver.py", "provisioner.py")]
    if not all(file.is_file() and "ENGRAM_UPDATE_CANDIDATE_SHA256" in file.read_text(encoding="utf-8")
               for file in seam) or not (sys_dir / "core/core_update_helper.ps1").is_file():
        raise ValueError("released updater seam or helper unavailable")

    media = kit / "media"
    if digest_file(media / "releases.zip") != inputs["pack_media_sha256"]:
        raise ValueError("reviewed pack media digest mismatch inside guest")
    for filename, expected_sha in inputs["managed_python_sha256s"].items():
        if digest_file(media / "managed-python" / filename) != expected_sha.lower():
            raise ValueError(f"reviewed managed Python digest mismatch inside guest: {filename}")
    custom = name != "unmodified"
    pack = None
    if custom:
        continuity_step("customise-baseline", "fixture setup")
        seed_continuity_root(root, custom=True)
        packs = work / "pack-media"
        provisioner._extract(media / "releases.zip", packs)
        receipt["pack"] = "HOLD"
        pack = prepare_continuity_pack(root, outside, env, media, packs)
        shutil.rmtree(packs)
        receipt["pack"] = "PASS"
    # Each disconnected guest owns its media copy. The candidate ZIP stays as the update input.
    continuity_step("detach-media", "input verification")
    shutil.rmtree(media)
    require_idle_install(root)
    continuity_step("baseline-launcher", "baseline verification")
    probe_before = launcher_probe(root, outside, env, custom=custom)
    receipt.update(media_detached=True, updater_source="previous", helper_source="released")
    scenario = receipt[name] = {"status": "HOLD", "verified_files": {}, "reparse_points": {}}

    def observe_inventory(phase: str) -> dict:
        return scenario["reparse_points"].setdefault(phase, {})

    def verified(path: str, digest: str) -> None:
        scenario["verified_files"][path] = digest

    write_json(out, receipt)
    child_env = env | {"ENGRAM_UPDATE_CANDIDATE_ZIP": str(candidate),
                       "ENGRAM_UPDATE_CANDIDATE_SHA256": inputs["candidate_sha256"]}
    scratch = sys_dir / "data/temp/core-update" / version
    continuity_step("pre-update-inventory", "baseline verification")
    before = tree_inventory(root, interpreter=interpreter, observed=observe_inventory("pre-update-inventory"))
    original_env = (sys_dir / "env.json").read_bytes()
    declarations = baseline_declarations(root)
    check_payload_overlap(before, payload, released_files)
    fault = outside / f"{name}.ps1"
    rollback = name == "rollback"
    if rollback:
        fault.write_text(_FAULT, encoding="utf-8")
    terminal = "FAILED_ROLLED_BACK" if rollback else "COMPLETED"
    continuity_step("released-update", "update execution")
    artifact_dir = public_update(root, sys_dir, fault, child_env, version, terminal,
                                 continuity=True, interpreter=interpreter, scenario=name)
    continuity_step("update-scratch", "update verification", keep_output=True)
    live = tree_inventory(root, scratch, interpreter=interpreter, observed=observe_inventory("after-helper"))
    scenario["journal_status"] = terminal
    handoff = read_handoff(fault, observe_inventory("helper-handoff")) if rollback else before
    if any(parent not in live or live[parent] is not None
           for parent in inventory_directories([scratch.relative_to(root).as_posix()])):
        raise ValueError("active update scratch does not have ordinary parent directories")
    scratch_inventory = verify_update_scratch(root, scratch, inputs, payload, handoff, terminal,
                                              verified, lambda: write_json(out, receipt),
                                              observe_inventory("update-scratch"))
    write_json(out, receipt)
    helper_error = None
    stage_dirs = inventory_directories(payload)
    if rollback:
        continuity_step("helper-undo-inventory", "rollback verification", keep_output=True)
        try:
            leftovers = verify_rollback_tree(handoff, live, stage_dirs)
        except ValueError as exc:
            helper_error = str(exc)
            scenario["helper_undo"] = {"status": "HOLD", "error": " ".join(diagnostic_lines(helper_error))}
        else:
            scenario["helper_undo"] = {"status": "PASS", "leftover_empty_directories": leftovers}
        write_json(out, receipt)

    continuity_step("update-bookkeeping", "update verification", keep_output=True)
    bookkeeping = verify_update_bookkeeping(root, artifact_dir, before, live, declarations, verified)
    bookkeeping.update(verify_core_update_lock(root, scratch, before, live))
    write_json(out, receipt)
    update_paths = bookkeeping.keys() | {scratch.relative_to(root).as_posix()}
    expected_dirs = inventory_directories(update_paths)
    if rollback:
        continuity_step("pre-update-rollback-inventory", "rollback verification", keep_output=True)
        try:
            leftovers = verify_rollback_tree(before | bookkeeping, live, stage_dirs | expected_dirs)
        except ValueError as exc:
            scenario.update(pre_update_inventory="HOLD",
                            pre_update_inventory_error=" ".join(diagnostic_lines(str(exc))))
            raise
        else:
            scenario.update(pre_update_inventory="PASS", pre_update_leftover_empty_directories=leftovers)
        if helper_error is not None:
            continuity_step("helper-undo-inventory", "rollback verification", keep_output=True)
            raise ValueError(helper_error)
    else:
        continuity_step("installed-candidate-inventory", "update verification", keep_output=True)
        backups = _RELEASED_UPDATER_BACKUPS.get(baseline, {})
        released_residue = {}
        for path, original in backups.items():
            digest = before.get(original)
            if not isinstance(digest, str) or live.get(path) != digest or path in payload or path in before:
                raise ValueError(f"invalid released updater residue: {path}")
            verified(path, digest)
            released_residue[path] = digest
        # Windows names ignore case. A delivered file may arrive under another spelling; the receipt says so.
        expected_tree = overlay_payload(before, payload)
        delivered = {path.casefold() for path in payload}
        shipped = {path.casefold(): path for path in expected_tree if path.casefold() in delivered}
        respelled = {path: shipped[path.casefold()] for path in live
                     if shipped.get(path.casefold(), path) != path}
        scenario["respelled_paths"] = respelled
        installed = {respelled.get(path, path): value for path, value in live.items()}
        try:
            verify_inventory(expected_tree | bookkeeping | released_residue, installed,
                             expected_dirs | stage_dirs, label="installed candidate tree")
        except InventoryMismatch as exc:
            if exc.unexpected:
                scenario["unexpected_paths"] = exc.unexpected
                raise ValueError("unexpected paths created outside payload and update scratch\n" + str(exc)) from exc
            raise
        backup = verify_env_backup(root, scratch, original_env, candidate_env)
        scenario["env"] = backup
        verified(backup["backup_path"], backup["backup_sha256"])
        write_json(out, receipt)
        post_helper = live | {scratch.relative_to(root).as_posix(): None}
        post_helper.update({(scratch / path).relative_to(root).as_posix(): digest
                            for path, digest in scratch_inventory.items()})
        continuity_step("candidate-launcher", "candidate smoke")
        if launcher_probe(root, outside, env, custom=custom) != probe_before:
            raise ValueError("launcher environment changed")
        continuity_smoke(root, outside, env, version, pack, interpreter)
        continuity_step("post-smoke-inventory", "update verification", keep_output=True)
        after = tree_inventory(root, interpreter=interpreter, observed=observe_inventory("post-smoke-inventory"))
        verify_inventory(post_helper, after, label="post-smoke tree")
        scenario.update(launcher=probe_before, lite=pack, payload_files=len(payload), preview="PASS")
    continuity_step("final-isolation", "guest isolation")
    disconnected_check(env, outside)
    scenario["status"] = receipt["status"] = "PASS"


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
    run_p.add_argument("--baseline-zip", type=Path, help="Previous release portable zip")
    run_p.add_argument("--baseline-sha256", help="Published previous release zip SHA-256")
    run_p.add_argument("--out", required=False, default=None, help="Output evidence JSON path")
    run_p.add_argument("--seed", action="store_true", help="Seed user data if missing")

    select_p = subparsers.add_parser("select-baseline")
    select_p.add_argument("pages", type=Path)
    select_p.add_argument("--required-tag")
    stage_p = subparsers.add_parser("continuity-stage")
    stage_p.add_argument("base", type=Path)
    stage_p.add_argument("baseline_zip", type=Path)
    stage_p.add_argument("tag")
    stage_p.add_argument("baseline_sha")
    for command in ("continuity-setup", "continuity-run"):
        guest_p = subparsers.add_parser(command)
        guest_p.add_argument("kit", type=Path)
        guest_p.add_argument("work", type=Path)
        guest_p.add_argument("receipt", type=Path)
        if command == "continuity-run":
            guest_p.add_argument("scenario", choices=_SCENARIOS)

    parser.add_argument("--target-dir", help="Isolated target directory")
    parser.add_argument("--candidate-zip", help="Candidate portable zip")
    parser.add_argument("--candidate-json", help="Path to release/candidate.json")
    parser.add_argument("--prev-tag", help="Previous release tag")
    parser.add_argument("--out", default=None, help="Output evidence JSON path")
    parser.add_argument("--seed", action="store_true", help="Seed user data")

    args = parser.parse_args(argv)

    if args.command == "select-baseline":
        checkout = json.loads((_REPO_ROOT / _VERSION_FILE).read_bytes())["version"]
        pages = json.loads(args.pages.read_bytes())
        if args.required_tag:
            pages = [[release for release in page if release["tag_name"] == args.required_tag] for page in pages]
        release = select_baseline(pages, checkout)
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
        diagnostics = ContinuityDiagnostics("stage-inputs", "input staging")
        token = _diagnostics.set(diagnostics)
        try:
            stage_continuity(args.base.resolve(), args.baseline_zip.resolve(), args.tag, args.baseline_sha)
            return 0
        except Exception as exc:
            failure, error = diagnostics.failure(exc)
            write_json(args.base / "failure-staging-guest-kit.json", {"phase": "staging", **failure})
            print(f"HOLD: {error}", file=sys.stderr)
            return 1
        finally:
            _diagnostics.reset(token)
    if args.command in ("continuity-setup", "continuity-run"):
        import time

        start = time.monotonic()
        receipt = {
            "status": "HOLD", "pack": "NOT_RUN",
            "scenario": "setup" if args.command == "continuity-setup" else args.scenario,
            "commit": os.getenv("GITHUB_SHA"),
            "run_id": os.getenv("GITHUB_RUN_ID"), "run_attempt": os.getenv("GITHUB_RUN_ATTEMPT"),
        }
        diagnostics = ContinuityDiagnostics("guest-start", "guest execution")
        token = _diagnostics.set(diagnostics)
        try:
            paths = (args.kit.resolve(), args.work.resolve(), args.receipt.resolve())
            if args.command == "continuity-setup":
                setup_continuity(*paths, receipt)
            else:
                run_continuity(*paths, receipt, args.scenario)
        except Exception as exc:
            receipt["status"] = "HOLD"
            failure, receipt["error"] = diagnostics.failure(exc)
            if args.command == "continuity-setup":
                receipt.update(setup="HOLD", classification=failure["category"])
            receipt["failure"] = failure
            print(f"HOLD: {receipt['error']}", file=sys.stderr)
        finally:
            _diagnostics.reset(token)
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
            baseline_zip=args.baseline_zip, baseline_sha=args.baseline_sha256,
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
