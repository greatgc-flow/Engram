import json
import logging
import os
import re
import shutil
import sys
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Any, Dict, List

try:
    from _sys.checks.check_tool_updates import _atomic_write_json
    from _sys.core import provisioner
except ModuleNotFoundError:
    from checks.check_tool_updates import _atomic_write_json
    from core import provisioner
try:
    from _sys.core import backups
except ModuleNotFoundError:
    from core import backups

logger = logging.getLogger(__name__)

def _load_json(path: Path) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)

def _merge_component_maps(
    ours: Dict[str, Any], 
    base: Dict[str, Any], 
    theirs: Dict[str, Any], 
    reports: List[str], 
    path_name: str
) -> Dict[str, Any]:
    merged = {}
    all_keys = set(ours.keys()) | set(base.keys()) | set(theirs.keys())
    
    for key in all_keys:
        our_val = ours.get(key)
        base_val = base.get(key)
        their_val = theirs.get(key)
        
        if key in theirs:
            if key not in ours:
                # Component only in theirs -> add
                merged[key] = their_val
            else:
                if our_val == base_val:
                    # ours == base -> take theirs
                    merged[key] = their_val
                else:
                    # ours != base -> keep ours (locally updated) and report it
                    if our_val != their_val:
                        reports.append(f"{path_name} component {key} kept local modifications instead of taking upstream update.")
                    merged[key] = our_val
        else:
            # Not in theirs
            if key in base:
                # Component only in base
                if our_val == base_val:
                    # remove if ours == base
                    pass
                else:
                    # else keep and report
                    reports.append(f"{path_name} component {key} kept local modifications despite upstream removal.")
                    merged[key] = our_val
            else:
                # Not in theirs, not in base -> local addition
                # ours != base (since base is None)
                merged[key] = our_val
                
    # To ensure stable ordering based on 'ours' then 'theirs'
    ordered_merged = {}
    for k in ours:
        if k in merged:
            ordered_merged[k] = merged[k]
    for k in theirs:
        if k in merged and k not in ordered_merged:
            ordered_merged[k] = merged[k]
    for k in merged:
        if k not in ordered_merged:
            ordered_merged[k] = merged[k]
            
    return ordered_merged

# WIRING-EXEMPT: DYNAMIC_ENTRYPOINT reason="Called dynamically by P1-6 layout migration."
def merge_declarations(dry_run: bool = False, sys_dir: Path | None = None) -> List[str]:
    files = ["runtimes.json", "tool-catalog.v1.json"]
    
    effective_sys = sys_dir if sys_dir is not None else Path("_sys")
    defaults_dir = effective_sys / "defaults"
    live_dir = effective_sys
    base_state_dir = effective_sys / "data" / "state" / "defaults-base"
    manifest_base_dir = effective_sys / "core" / "release-manifests" / "3.2.6-defaults"
    
    return merge_declarations_impl(defaults_dir, live_dir, base_state_dir, manifest_base_dir, files, dry_run=dry_run, sys_dir=effective_sys)

def merge_declarations_impl(defaults_dir: Path, live_dir: Path, base_state_dir: Path, manifest_base_dir: Path, files: List[str], dry_run: bool = False, sys_dir: Path | None = None) -> List[str]:
    # <sys>/data/state/defaults-base -> <sys>
    registry_sys = Path(sys_dir) if sys_dir is not None else Path(base_state_dir).parents[2]
    
    all_reports = []
    
    for filename in files:
        live_path = live_dir / filename
        default_path = defaults_dir / filename
        base_path = base_state_dir / filename
        manifest_path = manifest_base_dir / filename

        if not live_path.exists():
            if default_path.exists():
                all_reports.append(f"{filename}: adopted defaults")
                if not dry_run:
                    base_state_dir.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(default_path, live_path)
                    shutil.copy2(default_path, base_path)
            continue

        try:
            ours = _load_json(live_path)
            theirs = _load_json(default_path) if default_path.exists() else {}

            if base_path.exists():
                base = _load_json(base_path)
            elif manifest_path.exists():
                base = _load_json(manifest_path)
            else:
                base = {}

            reports = []
            merged = {}

            if filename == "runtimes.json":
                def flatten(d):
                    flat = {}
                    for section in ["runtimes", "tools"]:
                        if section in d:
                            for name, val in d[section].items():
                                flat[f"{section}/{name}"] = val
                    return flat

                our_flat = flatten(ours)
                base_flat = flatten(base)
                their_flat = flatten(theirs)

                merged_flat = _merge_component_maps(our_flat, base_flat, their_flat, reports, filename)

                for k, v in theirs.items():
                    if k not in ["runtimes", "tools"]:
                        merged[k] = v

                for comp_key, val in merged_flat.items():
                    section, name = comp_key.split("/", 1)
                    if section not in merged:
                        merged[section] = {}
                    merged[section][name] = val

            elif filename == "tool-catalog.v1.json":
                def flatten(d):
                    flat = {}
                    for tool in d.get("tools", []):
                        flat[tool["tool_id"]] = tool
                    return flat

                our_flat = flatten(ours)
                base_flat = flatten(base)
                their_flat = flatten(theirs)

                merged_flat = _merge_component_maps(our_flat, base_flat, their_flat, reports, filename)

                for k, v in theirs.items():
                    if k != "tools":
                        merged[k] = v

                merged["tools"] = list(merged_flat.values())

            base_changed = default_path.exists() and base != theirs
            if merged != ours and not reports:
                reports.append(f"{filename}: merged declarations")
            if base_changed:
                reports.append(f"{filename}: updated defaults base")
            if reports and (merged != ours or base_changed):
                for r in reports:
                    logger.info(r)
                all_reports.extend(reports)

            if not dry_run and (merged != ours or base_changed):
                base_state_dir.mkdir(parents=True, exist_ok=True)
                if merged != ours:
                    # design section 8.2: the pre-merge copy lives in the backup registry (copy: the live file is rewritten next)
                    backups.create_file(registry_sys, "state", live_path, reason="pre-merge copy of declarations",
                                        op_id="merge-declarations", label=f"{Path(filename).stem}-pre-merge", copy=True)
                    _atomic_write_json(live_path, merged)

                if default_path.exists():
                    shutil.copy2(default_path, base_path)
                
        except Exception as e:
            logger.error(f"Failed to merge {filename}: {e}")
            sys.exit(1)
            
    return all_reports

_CORE_UPDATE_ENDED = {"COMPLETED", "FAILED_ROLLED_BACK", "REFUSED_UNSAFE_PLAN"}
_CORE_UPDATE_RECOVERY = {"IN_PROGRESS", "REPLACING", "ROLLBACK_IN_PROGRESS", "FAILED_ROLLBACK_FAILED"}


def _core_update_journal(path: Path) -> dict:
    try:
        journal = json.loads(path.read_text(encoding="utf-8-sig"))
        return journal if isinstance(journal, dict) and isinstance(journal.get("status"), str) else {}
    except (OSError, ValueError):
        return {}


@contextmanager
def core_update_guard(temp_update_dir: Path):
    # The helper opens this file with FileShare.None while it can change the installation.
    with temp_update_dir.with_suffix(".lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _current_core_update_attempt(pointer: Path, *, reconcile: bool = True) -> tuple[dict, Path]:
    """Resolve the referenced attempt and refresh its compatibility pointer under the update lock."""
    current = _core_update_journal(pointer)
    name = current.get("attempt")
    if isinstance(name, str) and re.fullmatch(r"attempt-[0-9a-f]{16}", name):
        folder = pointer.parent / name
        journal = _core_update_journal(folder / "journal.json")
        if journal.get("attempt") == name:
            if reconcile and journal != current:
                _atomic_write_json(pointer, journal)
            return journal, folder
        return current, folder
    return current, pointer.parent


def core_update_version_file(sys_dir: Path, *, reconcile: bool = True) -> Path:
    """Use the original version when a partial replacement has already copied version.json."""
    relative = Path(sys_dir.name) / "core/version.json"
    update_root = sys_dir / "data/temp/core-update"
    guard = core_update_guard(update_root) if reconcile and update_root.is_dir() else nullcontext()
    original_version = None
    with guard:
        for pointer in sorted(update_root.glob("*/journal.json")):
            current, folder = _current_core_update_attempt(pointer, reconcile=reconcile)
            if current.get("status") in _CORE_UPDATE_RECOVERY:
                original = folder / "backup" / relative
                if original.is_file() and original_version is None:
                    original_version = original
    if original_version is not None:
        return original_version
    return sys_dir / "core/version.json"


def core_update_helper_file(sys_dir: Path, update_root: Path) -> Path:
    """Choose the helper staged for the active attempt while holding the update lock."""
    helper = sys_dir / "core/core_update_helper.ps1"
    for pointer in sorted(update_root.glob("*/journal.json")):
        current, folder = _current_core_update_attempt(pointer)
        status = current.get("status")
        if folder == pointer.parent:
            continue
        staged = folder.with_name(folder.name.replace("attempt-", "stage-", 1)) / helper.name
        if status in _CORE_UPDATE_RECOVERY:
            return staged
        if status == "PREPARING":
            helper = staged
    return helper


def _cleanup_core_update_staging(sys_dir: Path, temp_update_dir: Path) -> None:
    try:
        with core_update_guard(temp_update_dir):
            _cleanup_core_update_versions(sys_dir, temp_update_dir)
    except OSError:
        return


def _cleanup_core_update_versions(sys_dir: Path, temp_update_dir: Path) -> None:
    archived_attempts = {
        ref.meta.get("source_path") for ref in backups.scan(sys_dir).valid
        if ref.kind == "core-update" and ref.meta.get("state") == "committed"
    }
    for version_dir in sorted(p for p in temp_update_dir.iterdir() if p.is_dir()):
        journal_path = version_dir / "journal.json"
        current, _ = _current_core_update_attempt(journal_path)
        safe_to_remove = current.get("status") in _CORE_UPDATE_ENDED or (
            not journal_path.exists() and not (version_dir / "plan.json").exists())
        label = "core-" + "".join(c if (c.isalnum() or c in "._-") else "-" for c in version_dir.name)[:50]
        reason = f"files replaced by core update {version_dir.name}"
        for attempt in sorted(version_dir.glob("attempt-*")):
            if _core_update_journal(attempt / "journal.json").get("status") not in _CORE_UPDATE_ENDED:
                safe_to_remove = False
                continue
            try:
                backups.commit(backups.create(sys_dir, "core-update", attempt, reason=reason,
                                              op_id="layout-migration", label=label))
                archived_attempts.add(str(attempt))
            except (OSError, ValueError) as exc:
                logger.warning(f"could not register core-update attempt {attempt}: {exc}")
                safe_to_remove = False

        for staged in version_dir.glob("stage-*"):
            attempt = version_dir / staged.name.replace("stage-", "attempt-", 1)
            if not attempt.exists() and str(attempt) in archived_attempts:
                try:
                    shutil.rmtree(staged)
                    continue
                except OSError as exc:
                    logger.warning(f"could not clean core-update staging {staged}: {exc}")
            safe_to_remove = False

        if not safe_to_remove:
            continue
        # Earlier helpers kept evidence directly under the version directory.
        try:
            for pattern in ("backup", "backup.*", "edits-*"):
                for legacy in sorted(version_dir.glob(pattern)):
                    if legacy.is_dir() and any(legacy.iterdir()):
                        backups.commit(backups.create(sys_dir, "core-update", legacy, reason=reason,
                                                      op_id="layout-migration", label=label))
            legacy_journal = version_dir / "legacy-journal.json"
            if legacy_journal.is_file():
                backups.create_file(sys_dir, "core-update", legacy_journal, reason=reason,
                                    op_id="layout-migration", label=label)
            shutil.rmtree(version_dir)
        except (OSError, ValueError) as exc:
            logger.warning(f"could not preserve or clean core-update staging {version_dir}: {exc}")
    if not any(temp_update_dir.iterdir()):
        temp_update_dir.rmdir()


# WIRING-EXEMPT: DYNAMIC_ENTRYPOINT reason="P1-6 wiring happens in follow-up dispatch."
def m1_retire_shipped_files(base_dir: Path, sys_dir: Path, dry_run: bool = False) -> tuple[bool, Dict[str, List[str]]]:
    import os

    current_manifest_path = sys_dir / "core" / "release-manifest.json"
    if not current_manifest_path.exists():
        return True, {"retired": [], "kept_modified": []}
    
    current_manifest = {}
    try:
        with open(current_manifest_path, "r", encoding="utf-8") as f:
            current_manifest = json.load(f).get("files", {})
    except Exception:
        pass

    layout_file = sys_dir / "data" / "state" / "layout.json"
    candidate_manifests = []
    manifests_dir = sys_dir / "core" / "release-manifests"
    
    engram_version = None
    if layout_file.exists():
        try:
            with open(layout_file, "r", encoding="utf-8") as f:
                engram_version = json.load(f).get("engram_version")
        except Exception:
            pass
            
    if engram_version and (manifests_dir / f"{engram_version}.json").exists():
        candidate_manifests.append(manifests_dir / f"{engram_version}.json")
    elif manifests_dir.exists():
        candidate_manifests.extend(manifests_dir.glob("*.json"))

    def _is_protected(rel_path_str: str) -> bool:
        p = rel_path_str.replace("\\", "/")
        if p in ("_sys/runtimes.json", "_sys/tool-catalog.v1.json"):
            return True
        protected_prefixes = (
            ".engram/",
            "workspace/",
            "_sys/env/",
            "_sys/tools/",
            "_sys/data/",
        )
        for pref in protected_prefixes:
            if p.startswith(pref):
                return True
        return False

    def _compute_sha256(file_path: Path) -> str:
        return provisioner._hash_file(file_path, "sha256").upper()

    to_retire = {}
    for cand in candidate_manifests:
        try:
            with open(cand, "r", encoding="utf-8") as f:
                files_map = json.load(f).get("files", {})
                for path_str, hash_val in files_map.items():
                    if path_str not in current_manifest:
                        if not _is_protected(path_str):
                            to_retire.setdefault(path_str, set()).add(hash_val)
        except Exception:
            pass

    retired = []
    kept_modified = []
    errors_occurred = False
    
    dirs_to_check = set()

    for path_str, expected_hashes in to_retire.items():
        file_path = base_dir / path_str
        if file_path.exists() and file_path.is_file():
            try:
                actual_hash = _compute_sha256(file_path)
                if actual_hash in expected_hashes:
                    if not dry_run:
                        file_path.unlink()
                    retired.append(path_str)
                    dirs_to_check.add(file_path.parent)
                else:
                    kept_modified.append(path_str)
            except Exception as e:
                logger.error(f"Error processing {path_str}: {e}")
                errors_occurred = True

    sorted_dirs = sorted(list(dirs_to_check), key=lambda p: len(p.parts), reverse=True)
    
    def _is_dir_protected(d: Path) -> bool:
        try:
            rel = d.relative_to(base_dir).as_posix()
        except ValueError:
            return True
        if rel == ".":
            return True
        
        protected_prefixes = (
            ".engram",
            "workspace",
            "_sys/env",
            "_sys/tools",
            "_sys/data",
        )
        for pref in protected_prefixes:
            if rel == pref or rel.startswith(pref + "/"):
                return True
        return False

    if not dry_run:
        for d in sorted_dirs:
            curr = d
            while curr != base_dir and curr.is_relative_to(base_dir):
                if _is_dir_protected(curr):
                    break
                if curr.exists() and curr.is_dir():
                    try:
                        if not any(curr.iterdir()):
                            curr.rmdir()
                        else:
                            break
                    except Exception as e:
                        logger.error(f"Error removing dir {curr}: {e}")
                        errors_occurred = True
                        break
                else:
                    break
                curr = curr.parent

    return not errors_occurred, {"retired": retired, "kept_modified": kept_modified}

UNSUPPORTED_LAYOUT_WARNING = "Unsupported pre-3.2.6 layout: reinstall Engram (your data folders are not touched)."
UNSUPPORTED_LAYOUT_MARKERS = (".ais", ".ai", "_archive")  # legacy-source: migration only


def supported_layout(base_dir: Path, sys_dir: Path, *, warning_stream=None) -> bool:
    """Reject old/unreadable layouts; retain clean current-layout initialization."""
    layout_path = sys_dir / "data" / "state" / "layout.json"
    try:
        data = _load_json(layout_path)
    except FileNotFoundError:
        supported = not any((base_dir / name).exists() for name in UNSUPPORTED_LAYOUT_MARKERS)
    except (OSError, ValueError):
        supported = False
    else:
        version = data.get("layout_version") if isinstance(data, dict) else None
        supported = type(version) is int and version >= 2
    if not supported:
        print("WARNING: " + UNSUPPORTED_LAYOUT_WARNING, file=warning_stream)
    return supported


def migrate_layout(base_dir: Path, sys_dir: Path, dry_run: bool = False, *, merge_defaults: bool = True) -> int:
    import datetime
    try:
        from _sys.core.version import load_version_info
    except ModuleNotFoundError:
        from core.version import load_version_info
    
    if not supported_layout(base_dir, sys_dir):
        return 1
        
    m1_ok, m1_report = m1_retire_shipped_files(base_dir, sys_dir, dry_run=dry_run)
    
    m3_report = merge_declarations(dry_run=dry_run, sys_dir=sys_dir) if merge_defaults else []
    
    version_file = sys_dir / "data" / "state" / "version.json"
    if not version_file.exists():
        version_file = sys_dir / "core" / "version.json"
        
    engram_version = load_version_info(version_file).get("version", "unknown")
    
    migrated_at = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
    
    report = {
        "retired": m1_report["retired"],
        "kept_modified": m1_report["kept_modified"],
        "merged": m3_report
    }
    
    layout_data = {
        "layout_version": 2,
        "engram_version": engram_version,
        "migrated_at": migrated_at,
        "report": report
    }
    
    maintenance = ((base_dir / "Engram.exe.old").exists() or
                   (sys_dir / "data" / "temp" / "core-update").exists())
    if not report["retired"] and not report["merged"] and not maintenance:
        return 0 if m1_ok else 1

    print("\n--- Layout Migration Summary ---")
    if dry_run:
        print("[DRY RUN] No changes were made.")
    print(f"Engram Version: {engram_version}")
    print(f"Retired shipped files: {len(report['retired'])}")
    print(f"Kept modified shipped files: {len(report['kept_modified'])}")
    print(f"Merge actions: {len(report['merged'])}")
    
    if not dry_run:
        layout_json_path = sys_dir / "data" / "state" / "layout.json"
        layout_json_path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_json(layout_json_path, layout_data)
        
        # Register replaced files and ended attempts before dropping their staging data.
        old_exe = base_dir / "Engram.exe.old"
        if old_exe.exists():
            try:
                backups.create_file(sys_dir, "core-update", old_exe, reason="Engram.exe replaced by core update",
                                    op_id="layout-migration", label="engram-exe-old")
            except (OSError, ValueError) as exc:
                logger.warning(f"could not register {old_exe}: {exc}")

        temp_update_dir = sys_dir / "data" / "temp" / "core-update"
        if temp_update_dir.exists():
            _cleanup_core_update_staging(sys_dir, temp_update_dir)
        
    if not m1_ok:
        return 1
        
    return 0



# WIRING-EXEMPT: DYNAMIC_ENTRYPOINT reason="Called dynamically by core.dispatcher via dispatch.json."
def run_pipeline(ctx: dict) -> dict:
    base_dir = Path(ctx.get("base_dir", "."))
    sys_dir = Path(ctx.get("sys_dir", "_sys"))
    args = ctx.get("args", [])
    dry_run = "--dry-run" in args
    
    result = migrate_layout(base_dir, sys_dir, dry_run=dry_run)
    
    if result == 0:
        return {"status": "ok"}
    else:
        return {"status": "error"}


def update_layout(ctx: dict) -> dict:
    """Explicit maintenance for confirmed update execution only."""
    args = ctx.get("args", [])
    if any(a in args for a in ("--check", "--dry-run", "--help", "-h")):
        return {"status": "success"}
    if not ctx.get("update_confirmed") and not any(a in args for a in ("--yes", "-y")):
        return {"status": "success"}
    if ctx.get("layout_maintained"):
        return {"status": "success"}
    from core import updater
    try:
        updater._parse_args(args)
    except SystemExit as exc:
        return {"status": "failed", "exit_code": int(exc.code or 0), "quiet": True, "detail": "usage"}
    # Direct updater callers need not carry dispatcher context keys. Use the
    # updater's resolved installation roots, never the process working directory.
    base_dir = Path(ctx.get("base_dir") or updater._PORTABLE_ROOT)
    sys_dir = Path(ctx.get("sys_dir") or updater._SYS_DIR)
    # Update discovery/application owns declarations. Maintenance must not add
    # unrequested components or replace the proposal with shipped defaults.
    result = migrate_layout(base_dir, sys_dir, merge_defaults=False)
    ctx["layout_maintained"] = result == 0
    return {"status": "success" if result == 0 else "failed", "operation": "migration.update_layout"}
