"""
updater.py - First-class update dispatch pipeline.
"""
import argparse
import os
import sys
import shutil
import json
import stat
import textwrap
import uuid
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from subprocess import TimeoutExpired
from typing import Any

_CORE_DIR = Path(__file__).resolve().parent
_SYS_DIR = _CORE_DIR.parent
_PORTABLE_ROOT = _SYS_DIR.parent
if str(_CORE_DIR) not in sys.path:
    sys.path.insert(0, str(_CORE_DIR))

from root import bootstrap_root_package, find_root  # noqa: E402
bootstrap_root_package(_SYS_DIR)

from checks import check_tool_updates
from core import cli_help, env_lock, env_ops, provisioner, state_paths
from core.doctor import check_components


def _download_and_stage_core_update(
    url: str, checksum_value: str, zip_path: Path, staged_dir: Path
) -> None:
    """Securely download and extract a core-update archive.

    Reuses provisioner's already-hardened `_secure_download` (rejects
    cross-host redirects except a narrow verified-CDN allowlist) and
    `_extract` (rejects zip-slip path-traversal and symlink archive
    members) instead of a raw `urllib.request.urlretrieve` +
    `zipfile.ZipFile(...).extractall()`, which has neither protection --
    a malicious or compromised update archive could otherwise write
    outside `staged_dir` during extraction itself, before any of this
    function's own post-extraction content checks ever run.
    """

    provisioner._secure_download(url, zip_path)

    actual_hash = provisioner._hash_file(zip_path, "sha256")
    if actual_hash.lower() != checksum_value.lower():
        raise ValueError(
            f"Checksum mismatch: expected {checksum_value}, got {actual_hash}"
        )

    if staged_dir.exists():
        shutil.rmtree(staged_dir, ignore_errors=True)
    staged_dir.mkdir(parents=True)
    provisioner._extract(zip_path, staged_dir)


_ENV_COMPONENTS = frozenset({"python", "venv", "packages"})
_EXTRA_PYTHON = "python-versions"
_MIGRATE_LAYOUT_COMMAND = r"_sys\core\dispatch.bat migrate-layout"


def _env_update_args(args_list: list[str]) -> list[str]:
    """Translate `engram update` flags into repair-engine flags: drop --only and its values, map --yes/--dry-run."""
    out: list[str] = []
    skipping_only = False
    dry_run = any(a in ("--dry-run", "--check") for a in args_list)
    for a in args_list:
        if a in ("--only", "-o"):
            skipping_only = True
            continue
        if a.startswith("--only=") or (a.startswith("-o") and not a.startswith("--")):
            continue
        if skipping_only and not a.startswith("-"):
            continue
        skipping_only = False
        if a in ("--yes", "-y"):
            if not dry_run:  # --dry-run always wins: plan only, never execute (no snapshots, no journal)
                out += ["--apply", "--yes"]
        elif a == "--dry-run":
            continue
        elif a == "--check":
            out.append("--check")
        else:
            out.append(a)
    return out


def _parse_args(args: list[str]) -> argparse.Namespace:
    parser = cli_help.CliParser("update")
    parser.add_argument("--yes", "-y", action="store_true")
    parser.add_argument("--sync", action="store_true")
    parser.add_argument("--manual", action="store_true")
    parser.add_argument("--rollback", action="store_true")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--refresh", "-r", action="store_true")
    parser.add_argument("--only", "-o", nargs="+")
    parser.add_argument("--without-pack", action="store_true")
    parser.add_argument("--without-python-versions", action="store_true")
    parser.add_argument("--allow-major-runtime-upgrade", action="store_true")
    parser.add_argument("--exact", action="append", default=[], metavar="COPY=VERSION")
    # python/venv/packages only (forwarded to the repair engine by _env_update_args)
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--to", dest="to_version")
    target.add_argument("--latest", action="store_true")
    parser.add_argument("--all-packages", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--json", action="store_true")
    parsed = parser.parse_args(args)
    only = check_tool_updates.normalize_only_list(parsed.only) or []
    if parsed.sync and (not parsed.manual or len(only) != 1 or parsed.rollback
                        or parsed.to_version is not None or parsed.latest or parsed.refresh):
        parser.error("--sync requires --manual --only TOOL with no update target")
    if parsed.without_pack and only:
        parser.error("--without-pack applies to an unscoped update")
    if parsed.without_python_versions and only:
        parser.error("--without-python-versions applies to an unscoped update")
    if _EXTRA_PYTHON in only:
        if only != [_EXTRA_PYTHON]:
            parser.error("--only python-versions requires an exclusive component scope")
        if (parsed.latest or parsed.to_version or parsed.force or parsed.all_packages
                or parsed.allow_major_runtime_upgrade):
            parser.error("--only python-versions patches installed series and takes no explicit version or force options")
        if parsed.refresh and parsed.offline:
            parser.error("--refresh cannot be combined with --offline for python-versions")
    else:
        if parsed.latest and only not in (["python"], ["nodejs"]):
            parser.error("--latest requires exactly one component: "
                         "engram update --latest --only python or "
                         "engram update --latest --only nodejs")
        if parsed.json and (not parsed.only or not set(only) <= _ENV_COMPONENTS):
            parser.error("--json requires --only python, venv, packages or python-versions")
    return parsed


def manual_scope(args):
    from core.manual_update import TOOLS
    names = check_tool_updates.normalize_only_list(args.only) or []
    return args.manual or args.rollback or (args.to_version is not None and bool(set(names) & set(TOOLS)))


def run(ctx: dict[str, Any]) -> dict[str, Any]:
    with ExitStack() as lifecycle:
        return _run_update(ctx, lifecycle)


def _managed_pack_report(sys_dir: Path, *, allow_download=True, environment_lock=None) -> tuple[list, str | None, dict | None]:
    """Return pack display lines, any unresolved scope and the plan a confirmed update may apply."""
    from core import pack_apply
    try:
        interrupted = pack_apply.interrupted(sys_dir)
    except env_ops.JournalUnreadable as exc:
        return [], f"environment journal requires recovery: {exc}", None
    except (OSError, env_ops.JournalError):
        return [], "package state could not be inspected", None
    if interrupted is not None:
        line = (f"{interrupted['package']}/{interrupted['profile']}: INTERRUPTED "
                f"({interrupted['action']} {interrupted['op_id']}; confirmed update will {interrupted['mode']})")
        return [line], "an interrupted pack transaction requires recovery", {"recover": interrupted}

    registry, fixture = state_paths.package_recovery_markers(sys_dir)
    try:
        info = registry.lstat()
    except FileNotFoundError:
        try:
            fixture.lstat()
        except FileNotFoundError:
            return [], None, None
        except OSError:
            return [], "package state could not be inspected", None
        return [], "test fixture state requires a separate recovery review", None
    except OSError:
        return [], "package state could not be inspected", None
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return [], "package registry is not an ordinary file", None

    from core.pack_update_catalog import verify_shipped_catalog
    try:
        catalog = verify_shipped_catalog(sys_dir, now=datetime.now(timezone.utc))
    except FileNotFoundError:
        return [], "trusted application update catalog is unavailable", None
    except (OSError, TimeoutExpired):
        return [], "shipped catalog or verifier could not be read or run", None
    except ValueError as exc:
        return [], f"shipped catalog rejected: {exc}", None
    from core.pack_installed import ACTIONABLE, inspect_installed
    try:
        fixture.lstat()
    except FileNotFoundError:
        pass
    except OSError:
        return [], "package state could not be inspected", None
    else:
        return [], "test fixture state requires a separate recovery review", None
    try:
        findings, unresolved, raw = inspect_installed(
            sys_dir, catalog, allow_download=allow_download, environment_lock=environment_lock)
    except (OSError, ValueError, env_ops.JournalError) as exc:
        return [], f"catalog sequence {catalog.sequence} verified; package registry rejected: {exc}", None
    actions = [finding for finding in findings if finding.state in ACTIONABLE]
    plan = {"catalog": catalog, "findings": findings, "raw": raw} if actions else None
    return [finding.display() for finding in findings], unresolved, plan


def _apply_managed_packs(sys_dir: Path, plan: dict, *, allow_download=True, environment_lock=None):
    """Run confirmed pack transactions; return result lines, unresolved scope and any failure."""
    from core import pack_apply
    print("\nApplying managed app packs...")
    if "recover" in plan:
        outcome = {**plan["recover"], **pack_apply.recover(sys_dir, environment_lock=environment_lock)}
        label = {"COMMITTED": "COMPLETED", "ROLLED_BACK": "ROLLED_BACK",
                 "ABSENT": "ALREADY_RECOVERED"}.get(outcome.get("phase"))
        line = f"{outcome['package']}/{outcome['profile']}: {label or 'RECOVERY_FAILED'} ({outcome['op_id']})"
        print(f"  {line}")
        if label is None:
            return [line], None, (f"pack recovery failed: {outcome.get('detail')}. "
                                  f"Run {env_ops.install_command(sys_dir, 'repair --rollback')} after fixing the cause.")
        lines, unresolved, fresh = _managed_pack_report(
            sys_dir, allow_download=allow_download, environment_lock=environment_lock)
        for item in lines:
            print(f"  {item}")
        if fresh is not None:
            unresolved = unresolved or "run engram update again to review the remaining pack changes"
        return [line, *lines], unresolved, None
    results = pack_apply.apply(sys_dir, plan["catalog"], plan["findings"], plan["raw"],
                               now=datetime.now(timezone.utc), allow_download=allow_download,
                               environment_lock=environment_lock)
    lines, failure = [], None
    for finding, outcome in results:
        phase = outcome.get("phase")
        done = "APPLIED" if finding.state == "PATCH_CANDIDATE" else "RESTORED"
        state = {"COMMITTED": done, "ROLLED_BACK": "ROLLED_BACK", "NOT_ATTEMPTED": "NOT_ATTEMPTED"}.get(
            phase, "RECOVERY_REQUIRED" if phase else "REFUSED")
        version = finding.installed + (f" -> {finding.candidate}" if finding.candidate else "")
        detail = "" if phase in ("COMMITTED", "NOT_ATTEMPTED") else f": {outcome.get('detail')}"
        line = f"{finding.package}/{finding.profile}: {state} ({version}){detail}"
        print(f"  {line}")
        lines.append(line)
        if phase != "COMMITTED" and failure is None:
            failure = f"{finding.package}/{finding.profile} pack change did not complete"
            if phase not in (None, "ROLLED_BACK", "NOT_ATTEMPTED"):
                failure += f". Run {env_ops.install_command(sys_dir, 'repair --rollback')} to recover"
    unresolved = None
    if not failure:
        _, unresolved, fresh = _managed_pack_report(
            sys_dir, allow_download=allow_download, environment_lock=environment_lock)
        if fresh is not None:
            unresolved = unresolved or "run engram update again to review the remaining pack changes"
    return lines, unresolved, failure


def _extra_python_plan(sys_dir: Path, *, offline: bool):
    from core import python_install, python_registry

    try:
        python_registry.registry_path(sys_dir).lstat()
    except FileNotFoundError:
        return None
    return python_install.plan_update(sys_dir, [], offline, sys_dir / "data/setup-files/python-archives")


def _extra_python_line(row: dict) -> str:
    version = row["installed"]
    if row["version"] != version:
        version += f" -> {row['version']}"
    detail = f": {row['detail']}" if row.get("detail") else ""
    return f"{row['series']}: {row['status']} ({version}){detail}"


def _write_update_receipt(sys_dir: Path, receipt: dict) -> Path:
    artifact_dir = receipt["artifact_dir"]
    receipt_dir = sys_dir / "data" / "state" / "update" / "receipts"
    receipt_dir.mkdir(parents=True, exist_ok=True)
    receipt_path = receipt_dir / f"{Path(artifact_dir).name}.json"
    if artifact_dir:
        check_tool_updates._write_json(receipt_path, receipt)
        print(f"\nUpdate receipt written to {receipt_path}")
    return receipt_path


def _run_update(ctx: dict[str, Any], lifecycle: ExitStack) -> dict[str, Any]:
    args_list = ctx.get("args", [])
    try:
        args = _parse_args(args_list)
    except SystemExit as e:
        # argparse's own --help/-h exits 0 after already printing full usage;
        # only a real parse error (exit code 2) should fail the pipeline.
        if e.code in (0, None):
            return {"status": "success", "detail": "help displayed"}
        return {"status": "failed", "detail": f"Argument parsing failed with code {e.code}", "exit_code": 2, "quiet": True}

    from core import layout_migration
    if not layout_migration.supported_layout(_PORTABLE_ROOT, _SYS_DIR):
        return {"status": "failed", "detail": layout_migration.UNSUPPORTED_LAYOUT_WARNING}

    normalized_only = check_tool_updates.normalize_only_list(getattr(args, "only", None))
    only_set = set(normalized_only) if normalized_only is not None else None
    from core import manual_update
    if manual_scope(args):
        return manual_update.run(_SYS_DIR, args, normalized_only)
    if only_set == {_EXTRA_PYTHON}:
        from core import python_cli
        flags = ["update"]
        if args.dry_run or args.check or not args.yes:
            flags.append("--check")
        else:
            flags.append("--yes")
        if args.offline:
            flags.append("--offline")
        if args.json:
            flags.append("--json")
        return python_cli.run({**ctx, "args": flags})

    # Managed environment components (design section 10): python / venv / packages go through the
    # journaled repair engine (dry-run by default; --yes applies), never through tool discovery.
    env_components = only_set & _ENV_COMPONENTS if only_set else set()
    if env_components:
        if only_set - _ENV_COMPONENTS:
            print("[Error] python/venv/packages cannot be combined with tool names in --only")
            return {"status": "failed", "exit_code": 2, "quiet": True,
                    "detail": "python/venv/packages cannot be combined with tool names in --only"}
        from core import repair
        return repair.update_env_main({**ctx, "args": _env_update_args(args_list)}, env_components)

    if args.latest and args.offline:
        return {"status": "failed", "detail": "Node.js latest unavailable: offline mode", "exit_code": 1}
    if args.latest and not args.yes:
        args.dry_run = True

    # Discovery updates the cache during provider lookups, before publishing
    # the proposal. Hold admission from that first write through deployment.
    from core import main_venv

    environment_lock = None
    try:
        if not (args.check or args.dry_run):
            environment_lock = lifecycle.enter_context(
                env_lock.guard(_SYS_DIR, env_ops.new_op_id("update"), settle_exchange=False))
        if only_set is None:
            main_venv.require_legacy(_SYS_DIR)
    except env_lock.EnvLockBusy as exc:
        return {"status": "failed", "detail": str(exc), "exit_code": 11}
    except (OSError, ValueError, env_ops.JournalError) as exc:
        return {"status": "failed", "detail": str(exc), "exit_code": 14}

    live_runtimes = provisioner.load_json_with_fallback(provisioner.resolve_declared_config(_SYS_DIR, "runtimes.json"))
    catalog = provisioner.load_json_with_fallback(provisioner.resolve_declared_config(_SYS_DIR, provisioner.TOOL_CATALOG_FILENAME))

    if only_set is None:
        try:
            shipped_tools = json.loads(
                (_SYS_DIR / "defaults" / "runtimes.json").read_text(encoding="utf-8")
            ).get("tools", {})
            missing_tools = sorted(shipped_tools.keys() - live_runtimes.get("tools", {}).keys())
        except (OSError, ValueError, AttributeError):
            missing_tools = []
        if missing_tools:
            print(f"{len(missing_tools)} default tool(s) not in your declaration: "
                  f"{', '.join(missing_tools)}. Run '{_MIGRATE_LAYOUT_COMMAND}', "
                  "then 'engram update' to adopt them.")

    if only_set is not None:
        valid_names: set[str] = {"engram", "core"}
        for s in ("runtimes", "tools"):
            valid_names.update(live_runtimes.get(s, {}).keys())
        for tool in catalog.get("tools", []):
            if isinstance(tool, dict):
                tid = tool.get("tool_id")
                if tid:
                    valid_names.add(tid)
                for alias in tool.get("aliases", []):
                    valid_names.add(alias)
        unknown = [n for n in normalized_only if n not in valid_names]
        if unknown:
            cli_help.report_unknown("update", "component", unknown[0], valid_names,
                                    message=f"[Error] Unknown component: {', '.join(unknown)}")
            return {"status": "failed", "detail": f"Unknown component in --only: {', '.join(unknown)}",
                    "exit_code": 2, "quiet": True}

    force_refresh = getattr(args, "refresh", False)
    if force_refresh:
        print(">>> Discovering updates (forced refresh)...")
    else:
        print(">>> Discovering updates...")
    sys_dir = _SYS_DIR
    allow_major = getattr(args, "allow_major_runtime_upgrade", False)
    
    run_kwargs: dict[str, Any] = {"propose_diff": True, "force_refresh": force_refresh}
    if normalized_only is not None:
        run_kwargs["only"] = normalized_only
    if allow_major:
        run_kwargs["allow_major_runtime_upgrade"] = True

    try:
        # Signature compatibility is checked *before* execution. Catching TypeError
        # from the invocation would also catch a bug inside the discoverer and
        # silently drop an explicitly requested refresh or major-version guard.
        import inspect

        signature = inspect.signature(check_tool_updates.run)
        accepts_extra = any(
            param.kind == inspect.Parameter.VAR_KEYWORD
            for param in signature.parameters.values()
        )
        unsupported = [
            key for key in run_kwargs
            if not accepts_extra and key not in signature.parameters
        ]
        requested = {
            "only": normalized_only is not None,
            "force_refresh": bool(force_refresh),
            "allow_major_runtime_upgrade": bool(allow_major),
        }
        blocked = [key for key in unsupported if requested.get(key, True)]
        if blocked:
            raise TypeError(
                "Update discovery does not support requested option(s): "
                + ", ".join(sorted(blocked))
            )
        compatible_kwargs = {
            key: value for key, value in run_kwargs.items()
            if key not in unsupported
        }
        payload = check_tool_updates.run(**compatible_kwargs)
    except Exception as e:
        detail = f"Node.js latest unavailable: {e}" if args.latest else f"Update discovery failed: {e}"
        return {"status": "failed", "detail": detail}

    if args.latest and any(payload.get(key) for key in
                           ("errors", "rate_limited", "could_not_check", "not_checked")):
        return {"status": "failed", "detail": "Node.js latest unavailable", "exit_code": 1}

    if payload.get("errors"):
        return {"status": "failed", "detail": "Update discovery encountered errors", "errors": payload["errors"]}

    artifact_dir = payload.get("artifact_dir")
    if not artifact_dir:
        return {"status": "failed", "detail": "No artifact dir returned by update discovery"}
    
    runtimes_updates = []
    tools_updates = []
    ai_clis_updates = []
    
    for update in payload.get("updates_discovered", []):
        if not isinstance(update, dict):
            print(f"  [Warning] Malformed update item in payload: {update} — skipped")
            continue
        if update.get("tool") == "python":
            # Python replacement belongs to the managed environment engine.
            continue
        section = update.get("section")
        if section not in ("runtimes", "tools", "catalog"):
            tool = update.get("tool")
            if tool in live_runtimes.get("runtimes", {}):
                section = "runtimes"
            elif tool in live_runtimes.get("tools", {}):
                section = "tools"
            elif any(isinstance(t, dict) and (t.get("tool_id") == tool or tool in t.get("aliases", [])) for t in catalog.get("tools", [])):
                section = "catalog"
            else:
                print(f"  [Warning] Unknown component section '{section}' for update '{tool}' — skipped")
                continue
            update["section"] = section
        if section == "runtimes":
            runtimes_updates.append(update)
        elif section == "tools":
            tools_updates.append(update)
        elif section == "catalog":
            ai_clis_updates.append(update)
            
    repairs_needed = check_components(sys_dir).get("missing", [])
    if only_set is None:
        repairs_needed = [r for r in repairs_needed if r.split("/")[-1] not in manual_update.TOOLS]
    if only_set is not None:
        alias_map = {}
        for tool in catalog.get("tools", []):
            if isinstance(tool, dict):
                tid = tool.get("tool_id")
                if tid:
                    alias_map[tid.lower()] = tid
                    for a in tool.get("aliases", []):
                        alias_map[a.lower()] = tid
        canonical_only = {alias_map.get(n.lower(), n) for n in only_set}
        filtered_repairs = []
        for rep in repairs_needed:
            clean_rep = rep.split("/", 1)[-1]
            if clean_rep in only_set or clean_rep in canonical_only:
                filtered_repairs.append(rep)
        repairs_needed = filtered_repairs

    not_checked = list(payload.get("not_checked", []))
    could_not_check = list(payload.get("could_not_check", []))
    pack_lines = []
    pack_unchecked = None
    pack_plan = None
    if only_set is None and not args.without_pack:
        pack_lines, pack_unchecked, pack_plan = _managed_pack_report(
            sys_dir, allow_download=not args.offline, environment_lock=environment_lock)
        if pack_unchecked is not None:
            not_checked.append({"component": "Managed app packs", "reason": pack_unchecked})
    extra_python = None
    if only_set is None and not args.without_python_versions:
        try:
            extra_python = _extra_python_plan(sys_dir, offline=args.offline)
        except Exception as exc:  # discovery must never abort the update; report it unchecked
            not_checked.append({"component": "Extra Python series", "reason": str(exc)})
        if extra_python is not None:
            for row in extra_python.rows:
                if row["status"] not in ("READY", "NO_NEWER_BUILD"):
                    not_checked.append({"component": f"Extra Python series {row['series']}",
                                        "reason": f"{row['version']}: {row['status']}"})
    python_status = None
    if only_set is None:
        from core import repair
        python_status = payload.get("python_status")
        if python_status is None or args.offline:
            python_status = repair.python_update_status(
                sys_dir, offline=args.offline, refresh=force_refresh)
        readiness = python_status.get("readiness")
        # Replace legacy Python notices and unchecked entries with this check.
        not_checked = [n for n in not_checked if n.get("component") != "python"]
        could_not_check = [n for n in could_not_check if n.get("component") != "python"]
        if not python_status["checked"] and python_status["installed"]:
            not_checked.append({"component": "Python",
                                "reason": python_status["reason"]})
        if readiness and readiness.state == "unverifiable":
            not_checked.append({"component": "Python readiness",
                                "reason": readiness.reason})

    # ---------------------------------------------------------
    # Engram Core Channel Detection & Discovery
    # ---------------------------------------------------------
    from core import version_resolver
    from checks.check_tool_updates import DISCOVERY_CACHE_PATH
    
    core_update = None
    core_not_checked = None
    core_error = None
    
    want_core = only_set is None or bool(only_set & {"engram", "core"})
    if want_core:
        try:
            version_file = layout_migration.core_update_version_file(
                _SYS_DIR, reconcile=not (args.check or args.dry_run))
        except OSError as exc:
            return {"status": "failed", "detail": f"Could not inspect the core update journal: {exc}", "exit_code": 1}
        try:
            from core.version import is_newer_release, load_version_info
            current_version_info = load_version_info(version_file)
        except ImportError:
            current_version_info = provisioner.load_json_with_fallback(version_file)

        current_engram_version = current_version_info.get("version", "unknown")
        
        if (_PORTABLE_ROOT / ".git").exists():
            core_not_checked = {"component": "Engram core", "reason": "git checkout — use git pull"}
        else:
            local_appdata = os.environ.get("LOCALAPPDATA", "")
            if local_appdata:
                winget_path = Path(local_appdata) / "Microsoft" / "WinGet" / "Packages"
                try:
                    if _PORTABLE_ROOT.is_relative_to(winget_path):
                        core_not_checked = {"component": "Engram core", "reason": "managed by WinGet — run winget upgrade greatgc-flow.Engram"}
                except ValueError:
                    pass
                    
        if not core_not_checked:
            core_discovery = version_resolver.resolve_latest(
                tool_name="Engram core",
                provider="engram_release",
                current_version=current_engram_version,
                discovery_id="greatgc-flow/Engram",
                cache_path=DISCOVERY_CACHE_PATH,
                force_refresh=force_refresh,
            )
            status = core_discovery.get("status")
            if status != "ok":
                if status == "discovery_unavailable":
                    core_not_checked = {"component": "Engram core", "reason": "rate limited"}
                else:
                    core_error = {
                        "component": "Engram core",
                        "error_type": core_discovery.get("error_type", "unknown"),
                        "detail": core_discovery.get("detail", "unknown error")
                    }
            else:
                if core_discovery.get("source") == "cache_ttl":
                    checked_at = core_discovery.get("checked_at") or "unknown"
                    print(f"Core discovery: cached ({checked_at}); "
                          "run 'engram update --refresh' to check for newer.")
                latest = core_discovery.get("latest_version")
                if latest and is_newer_release(latest, current_engram_version):
                    core_update = {
                        "tool": "engram",
                        "component": "Engram core",
                        "current_version": current_engram_version,
                        "latest_version": latest,
                        "url": core_discovery.get("url"),
                        "checksum_algo": core_discovery.get("checksum_algo"),
                        "checksum_value": core_discovery.get("checksum_value"),
                    }
                
    if core_not_checked:
        not_checked.append(core_not_checked)
    if core_error:
        could_not_check.append(core_error)
        
    core_updates = [core_update] if core_update else []
    # ---------------------------------------------------------

    self_update_tools = []
    for tool in catalog.get("tools", []):
        if not isinstance(tool, dict):
            continue
        tid = tool.get("tool_id")
        if not tid or tid in manual_update.TOOLS:
            continue
        u_cfg = tool.get("update", {})
        if u_cfg.get("mechanism") == "self_update":
            if only_set is not None:
                aliases = tool.get("aliases", [])
                if tid not in only_set and not any(a in only_set for a in aliases):
                    continue
            bin_name = u_cfg.get("bin", tool.get("install", {}).get("bin", f"{tid}.exe"))
            exe_path = sys_dir / "tools" / tid / bin_name
            npm_cmd = provisioner.npm_global_dir(sys_dir) / f"{tid}.cmd"
            if exe_path.exists() or npm_cmd.exists():
                manifest_path = sys_dir / "tools" / tid / ".install_manifest.json"
                cur_ver = tool.get("version", "unknown")
                if manifest_path.exists():
                    try:
                        m_data = json.loads(manifest_path.read_text(encoding="utf-8"))
                        if m_data.get("observed_version"):
                            cur_ver = m_data.get("observed_version")
                    except Exception:
                        pass
                update_argv = u_cfg.get("argv", ["update"])
                if update_argv and update_argv[0] in (tid, bin_name):
                    update_argv = update_argv[1:]
                self_update_tools.append({
                    "tool": tid,
                    "name": tool.get("name", tid),
                    "current_version": cur_ver,
                    "mechanism": "self_update",
                    "command": " ".join([tid, *update_argv]),
                })

    from core.consumers import CONSUMERS
    pin_options = {"exact": args.exact} if args.exact else {}
    deploy_ctx = {**ctx, "sys_dir": sys_dir, **pin_options}
    if only_set is not None:
        deploy_ctx["only"] = only_set
    else:
        deploy_ctx["exclude"] = manual_update.TOOLS
    if (sys_dir / CONSUMERS).exists():
        _, review = check_tool_updates.apply_proposal(artifact_dir, **pin_options)
        refusals = list(review.get("errors", []))
        changed = {row["tool"] for row in (*runtimes_updates, *tools_updates, *ai_clis_updates)}
        refusals.extend(provisioner.review_deploy(deploy_ctx, live_runtimes, catalog, changed))
        for tool in self_update_tools:
            result = provisioner.self_update_peer(tool["tool"], sys_dir, preview=True)
            if result["status"] == "consumer_refused":
                refusals.append(result["detail"])
        if refusals:
            return {"status": "failed", "detail": "\n".join(refusals)}

    notices = [n for n in payload.get("notices", [])
               if n.get("component") != "python"]
    has_actionable = bool(
        core_updates
        or runtimes_updates
        or tools_updates
        or ai_clis_updates
        or repairs_needed
        or self_update_tools
    )
    
    pack_changes = 0
    if pack_plan is not None:
        from core.pack_installed import ACTIONABLE
        pack_changes = 1 if "recover" in pack_plan else sum(
            finding.state in ACTIONABLE for finding in pack_plan["findings"])
    python_changes = len(extra_python.staged) if extra_python is not None else 0
    python_commands = python_status["commands"] if python_status else []
    print("\nCore, tools, packs and extra Python series apply here;\n"
          "  python/venv/packages need -o, without tool names.")
    if python_status:
        print("\n" + "\n".join(python_status["report_lines"]))

    if could_not_check:
        print("\nCould not check (provider failures):")
        for cnc in could_not_check:
            print(f"  - {cnc.get('component')} ({cnc.get('error_type')}: {cnc.get('detail')})")
            
    if core_updates:
        print("\nEngram core:")
        for update in core_updates:
            display_name = update.get("component") or update.get("tool") or "Engram core"
            print(f"  {display_name}: {update.get('current_version')} -> {update.get('latest_version')}")
            
    if runtimes_updates:
        print("\nRuntimes:")
        for update in runtimes_updates:
            print(f"  {update.get('tool')}: {update.get('current_version')} -> {update.get('latest_version')}")
            
    if tools_updates:
        print("\nTools:")
        for update in tools_updates:
            print(f"  {update.get('tool')}: {update.get('current_version')} -> {update.get('latest_version')}")
            
    if ai_clis_updates:
        print("\nAI CLIs:")
        for update in ai_clis_updates:
            print(f"  {update.get('tool')}: {update.get('current_version')} -> {update.get('latest_version')}")

    if self_update_tools:
        print("\nSelf-updating tools (delegated in-place update):")
        for su in self_update_tools:
            print(f"  {su.get('tool')} {su.get('current_version')}: self-updating; "
                  f"engram update runs '{su['command']}'")
            
    if repairs_needed:
        print("\nRepairs (missing components planned for reinstall):")
        for r in repairs_needed:
            print(f"  - {r}")

    if notices:
        print("\nNotices / Manual update advisories:")
        for n in notices:
            print(f"  - {n.get('component')}: {n.get('detail')}")

    if pack_lines:
        print("\nManaged app packs:")
        for line in pack_lines:
            print(f"  {line}")

    if extra_python is not None and extra_python.rows:
        print("\nExtra Python series:")
        for row in extra_python.rows:
            print(f"  {_extra_python_line(row)}")

    if not_checked:
        print("\nNot checked:")
        for nc in not_checked:
            line = f"  - {nc.get('component')} ({nc.get('reason')})"
            if str(nc.get("component", "")).startswith("Python"):
                line = "\n".join(textwrap.wrap(
                    line.strip(), width=80, initial_indent="  ",
                    subsequent_indent="    "))
            print(line)
        if any(n.get("reason") == "manual" and n.get("component") in manual_update.TOOLS
               for n in not_checked):
            print("  Check manual tools: engram update --manual --check")

    if has_actionable or python_commands or pack_changes or python_changes:
        print("\nNext steps:")
        if has_actionable:
            print("  engram update     Apply core + tools after confirmation")
            print("  engram update -y  Apply core + tools without prompting")
            if pack_changes:
                print("  The same confirmation applies the managed app pack changes above.")
            if python_changes:
                print("  The same confirmation applies the extra Python patches above.")
        elif python_changes:
            changes = "extra Python patches"
            if pack_changes:
                changes += " and managed app pack changes"
            print(f"  engram update     Apply {changes} after confirmation")
            print(f"  engram update -y  Apply {changes} without prompting")
        elif pack_changes:
            print("  engram update     Apply managed app pack changes after confirmation")
            print("  engram update -y  Apply managed app pack changes without prompting")
        for command in python_commands:
            print(f"  {command}")
    elif not could_not_check and not not_checked and not notices:
        print("\nEverything is up to date.")
    else:
        print("\nNo updates found among checked components.")

    if args.check:
        # Manual pins deliberately skip discovery; keep the advisory visible
        # without reporting a provider failure for an otherwise healthy check.
        if could_not_check or any(n.get("reason") != "manual" for n in not_checked) or (python_status and not python_status["checked"]
                               and python_status["installed"]):
            sys.exit(1)
            return {"status": "failed", "detail": "Update discovery encountered provider failures"}
        sys.exit(0)
        return {"status": "success", "detail": "Update check complete"}

    if not has_actionable and not pack_changes and not python_changes:
        if pack_unchecked is not None and not args.dry_run:
            return {"status": "incomplete", "detail": pack_unchecked, "exit_code": 1}
        return {"status": "success", "detail": "No updates discovered"}

    total_changes = (
        len(core_updates)
        + len(runtimes_updates)
        + len(tools_updates)
        + len(ai_clis_updates)
        + len(repairs_needed)
        + len(self_update_tools)
        + pack_changes
        + python_changes
    )

    if args.dry_run:
        print(f"\nDry run complete. Proposal written to {artifact_dir}")
        return {"status": "success", "detail": "Dry run complete"}

    if not args.yes:
        try:
            choice = input(f"\nApply {total_changes} {'change' if total_changes == 1 else 'changes'}? [y/N] ")
        except (EOFError, OSError):
            choice = "n"
        if choice.strip().lower() != "y":
            print(f"\nUpdate declined.")
            sys.exit(3)

    pack_results = []
    pack_failed = None
    if environment_lock is not None:
        try:
            env_lock.settle_writer(sys_dir)
        except (OSError, ValueError, env_ops.JournalError) as exc:
            return {"status": "failed", "detail": str(exc), "exit_code": 14}
    if pack_changes:
        try:
            pack_results, pack_unchecked, pack_failed = _apply_managed_packs(
                sys_dir, pack_plan, allow_download=not args.offline, environment_lock=environment_lock)
        except env_ops.JournalUnreadable as exc:
            return {"status": "failed", "detail": str(exc), "exit_code": 14}
        if not has_actionable and not python_changes:
            if pack_failed:
                return {"status": "failed", "detail": pack_failed, "exit_code": 1,
                        "managed_pack_results": pack_results}
            if pack_unchecked is not None:
                return {"status": "incomplete", "detail": pack_unchecked, "exit_code": 1,
                        "managed_pack_results": pack_results}
            return {"status": "success", "detail": "Managed app packs applied",
                    "managed_pack_results": pack_results}
        if pack_failed:
            pack_unchecked = pack_failed
            if env_ops.journal_state(sys_dir)[0] == "pending":
                # Core and tool apply would refuse the pending journal; report the pack outcome instead.
                return {"status": "failed", "detail": pack_failed, "exit_code": 14,
                        "managed_pack_results": pack_results}

    extra_receipt = {}
    python_failed = None
    if python_changes:
        from core import python_install

        print("\nApplying extra Python patches...")
        results, python_exit = python_install.apply_updates(sys_dir, extra_python, environment_lock=environment_lock)
        extra_receipt["python_version_results"] = results
        if pack_results:
            extra_receipt["managed_pack_results"] = pack_results
        for row in results:
            print(f"  {_extra_python_line(row)}")
        missing_cache = [row for row in results if row["status"] == "MISSING_CACHE"]
        if missing_cache:
            print("\nNot checked:")
            for row in missing_cache:
                print(f"  - Extra Python series {row['series']} ({row['version']}: MISSING_CACHE)")
        if python_exit:
            python_failed = "One or more extra Python patches did not complete."
        if python_exit == 14 or not has_actionable:
            _write_update_receipt(sys_dir, {"artifact_dir": artifact_dir, **extra_receipt})
            if python_exit == 14:
                return {"status": "failed", "exit_code": 14, **extra_receipt,
                        "detail": f"{python_failed} Finish the current Engram lifecycle operation or run "
                                  f"{env_ops.install_command(sys_dir, 'repair --resume')} or "
                                  f"{env_ops.install_command(sys_dir, 'repair --rollback')} if recovery is pending."}
            if python_failed or pack_failed:
                return {"status": "failed", "detail": python_failed or pack_failed,
                        "exit_code": 1, **extra_receipt}
            if pack_unchecked is not None:
                return {"status": "incomplete", "detail": pack_unchecked, "exit_code": 1, **extra_receipt}
            return {"status": "success", **extra_receipt}

    try:
        active = env_ops.active_journal(sys_dir)
        if active is not None:
            raise env_ops.JournalError(
                f"Environment operation {active['op_id']} requires recovery. "
                f"Run {env_ops.install_command(sys_dir, 'repair --resume')} or "
                f"{env_ops.install_command(sys_dir, 'repair --rollback')}.")
    except (OSError, ValueError, env_ops.JournalError) as exc:
        return {"status": "failed", "detail": str(exc), "exit_code": 14, **extra_receipt}

    print("\nApplying declarations...")
    exit_code, apply_result = check_tool_updates.apply_proposal(
        artifact_dir, yes=True, **pin_options
    )

    if exit_code in (1, 2):
        return {"status": "failed", "detail": "Apply failed or proposal invalid/stale",
                "apply_result": apply_result, **extra_receipt}
    elif exit_code != 0:
        return {"status": "failed", "detail": f"Unknown exit code {exit_code}",
                "apply_result": apply_result, **extra_receipt}

    maintenance_ctx = {**ctx, "base_dir": _PORTABLE_ROOT, "sys_dir": sys_dir,
                       "update_confirmed": True}
    maintenance = layout_migration.update_layout(maintenance_ctx)
    if maintenance["status"] == "failed":
        return {**maintenance, **extra_receipt}

    print("\nReconciling via provisioner (in-process)...")
    try:
        deploy_ctx["environment_lock"] = environment_lock
        deploy_result = provisioner.deploy(deploy_ctx)
        if deploy_result.get("status") == "error":
            print(f"Provisioner deploy error: {deploy_result.get('detail')}")
            return {"status": "incomplete", "detail": "applied but deploy failed", **extra_receipt}
    except Exception as e:
        print(f"Provisioner deploy exception: {e}")
        return {"status": "incomplete", "detail": "applied but deploy threw exception", **extra_receipt}

    failed = deploy_result.get("failed", [])
    deferred = deploy_result.get("deferred", [])
    reverted_components = []

    if self_update_tools:
        print("\nRunning self-updates for self-managed tools...")
        for su in self_update_tools:
            tool_id = su.get("tool")
            print(f"  >>> Updating {tool_id} (in-place)...")
            res = provisioner.self_update_peer(tool_id, sys_dir)
            st = res.get("status")
            det = res.get("detail", "")
            if st == "success":
                print(f"  [OK] {tool_id} updated: {det}")
                deploy_result.setdefault("installed", []).append(tool_id)
            elif st == "consumer_refused":
                failed.append({"component": tool_id, "status": st, "detail": det})
            elif st == "already_current":
                print(f"  [OK] {tool_id} (already_current: {det})")
            elif st == "in_use_deferred":
                print(f"  [!] {tool_id} deferred: {det}")
                deferred.append(tool_id)
            else:
                print(f"  [!] {tool_id} update warning: {det}")
    
    if failed or deferred:
        # We need to revert the specific components in runtimes.json and tool-catalog.v1.json
        comp_names = []
        for item in failed + deferred:
            c = item.get("component") if isinstance(item, dict) else str(item)
            if c and c not in comp_names:
                comp_names.append(c)

        print(f"\nReverting {len(comp_names)} failed/deferred component(s)...")
        
        backup_path = apply_result.get("backup_path")
        catalog_backup_path = apply_result.get("catalog_backup_path")
        
        if backup_path and Path(backup_path).exists():
            try:
                old_runtimes = json.loads(Path(backup_path).read_text(encoding="utf-8"))
                live_runtimes_path = _SYS_DIR / "runtimes.json"
                live_runtimes = json.loads(live_runtimes_path.read_text(encoding="utf-8"))
                
                changed = False
                for comp in comp_names:
                    for section in ["runtimes", "tools"]:
                        if section in live_runtimes and section in old_runtimes and comp in live_runtimes[section]:
                            if comp in old_runtimes[section]:
                                live_runtimes[section][comp] = old_runtimes[section][comp]
                            else:
                                del live_runtimes[section][comp]
                            changed = True
                            if comp not in reverted_components:
                                reverted_components.append(comp)
                            
                if changed:
                    check_tool_updates._atomic_write_json(live_runtimes_path, live_runtimes)
            except Exception as e:
                print(f"Failed to revert runtimes.json: {e}")

        if catalog_backup_path and Path(catalog_backup_path).exists():
            try:
                old_catalog = json.loads(Path(catalog_backup_path).read_text(encoding="utf-8"))
                live_catalog_path = _SYS_DIR / provisioner.TOOL_CATALOG_FILENAME
                live_catalog = json.loads(live_catalog_path.read_text(encoding="utf-8"))
                
                changed = False
                for comp in comp_names:
                    if "tools" in live_catalog and "tools" in old_catalog:
                        # Find index in live
                        for i, tool in enumerate(live_catalog["tools"]):
                            if tool.get("tool_id") == comp:
                                # Find in old
                                old_tool = next((t for t in old_catalog["tools"] if t.get("tool_id") == comp), None)
                                if old_tool:
                                    live_catalog["tools"][i] = old_tool
                                else:
                                    del live_catalog["tools"][i]
                                changed = True
                                if comp not in reverted_components:
                                    reverted_components.append(comp)
                                break
                                
                if changed:
                    check_tool_updates._atomic_write_json(live_catalog_path, live_catalog)
            except Exception as e:
                print(f"Failed to revert tool-catalog.v1.json: {e}")

    receipt = {
        "artifact_dir": artifact_dir,
        "planned_changes": apply_result.get("planned_changes", []),
        "applied": deploy_result.get("installed", []),
        "reverted": reverted_components,
        "deferred": deferred,
        "errors": failed,
        **extra_receipt,
    }
    if pack_unchecked is not None:
        receipt["managed_packs_unchecked"] = pack_unchecked
    if pack_lines:
        receipt["managed_pack_findings"] = pack_lines
    if pack_results:
        receipt["managed_pack_results"] = pack_results
    receipt_path = _write_update_receipt(sys_dir, receipt)

    # Core update handoff would go here (Section 8.4)
    if core_update:
        print("\nStaging Engram core update...")
        from core.layout import INSTALL_ROOT_ENTRIES, OPTIONAL_PACK_SLOT_ROOTS

        target_version = core_update["latest_version"]
        update_root = _SYS_DIR / "data" / "temp" / "core-update"
        version_dir = update_root / target_version
        attempt_id = uuid.uuid4().hex[:16]
        stage = version_dir / f"stage-{attempt_id}"
        staged_dir = stage / "staged"

        stage_created = False
        try:
            update_root.parent.mkdir(parents=True, exist_ok=True)
            with layout_migration.core_update_guard(update_root):
                stage.mkdir(parents=True)
                stage_created = True
            print(f"  - Downloading {core_update['url']}...")
            _download_and_stage_core_update(
                core_update["url"], core_update["checksum_value"], stage / "update.zip", staged_dir
            )

            root_entries = list(staged_dir.iterdir())
            if len(root_entries) == 1 and root_entries[0].is_dir():
                wrapped_dir = root_entries[0]
                for item in wrapped_dir.iterdir():
                    shutil.move(str(item), str(staged_dir))
                wrapped_dir.rmdir()
                
            # Verifications
            staged_version_file = staged_dir / "_sys" / "core" / "version.json"
            if not staged_version_file.exists():
                raise ValueError("staged/_sys/core/version.json not found")
            staged_version = json.loads(staged_version_file.read_text(encoding="utf-8")).get("version")
            if staged_version != target_version:
                raise ValueError(f"staged version tag '{staged_version}' does not match target '{target_version}'")
                
            # Check root entries
            for entry in staged_dir.iterdir():
                if entry.name not in INSTALL_ROOT_ENTRIES:
                    raise ValueError(f"staged root entry '{entry.name}' not in INSTALL_ROOT_ENTRIES")
                    
            # Check no staged path falls under protected areas
            protected = [
                ".engram", "workspace",
                f"{_SYS_DIR.name}/env", f"{_SYS_DIR.name}/tools",
                f"{_SYS_DIR.name}/data/state", f"{_SYS_DIR.name}/data/logs",
                f"{_SYS_DIR.name}/data/cache", f"{_SYS_DIR.name}/data/temp",
                f"{_SYS_DIR.name}/data/backups",
                f"{_SYS_DIR.name}/runtimes.json", f"{_SYS_DIR.name}/tool-catalog.v1.json",
            ]
            if _SYS_DIR.name != "_sys":
                protected.extend([
                    "_sys/env", "_sys/tools",
                    "_sys/data/state", "_sys/data/logs",
                    "_sys/data/cache", "_sys/data/temp",
                    "_sys/data/backups",
                    "_sys/runtimes.json", "_sys/tool-catalog.v1.json",
                ])
            protected.extend(f"{prefix}/{slot}" for prefix in {_SYS_DIR.name, "_sys"}
                             for slot in OPTIONAL_PACK_SLOT_ROOTS)
            for p in staged_dir.rglob("*"):
                rel_p = p.relative_to(staged_dir).as_posix()
                for prot in protected:
                    if rel_p.casefold() == prot.casefold() or rel_p.casefold().startswith(prot.casefold() + "/"):
                        raise ValueError(f"staged path '{rel_p}' falls under protected area '{prot}'")
                    
            # Check manifest hashes
            manifest_path = staged_dir / "_sys" / "core" / "release-manifest.json"
            if manifest_path.exists():
                manifest_files = json.loads(manifest_path.read_text(encoding="utf-8")).get("files", {})
                for path_str, expected_hash in manifest_files.items():
                    target_file = staged_dir / path_str
                    if target_file.exists() and target_file.is_file():
                        actual_file_hash = provisioner._hash_file(target_file, "sha256")
                        if actual_file_hash.upper() != expected_hash.upper():
                            raise ValueError(f"staged file '{path_str}' hash mismatch")

            # Handoff
            print("  - Handing off to core_update_helper.ps1...")
            
            helper_dest = stage / "core_update_helper.ps1"
            with layout_migration.core_update_guard(update_root):
                helper_src = layout_migration.core_update_helper_file(_SYS_DIR, update_root)
                shutil.copyfile(helper_src, helper_dest)

            plan_payload = {
                "target_dir": str(_PORTABLE_ROOT),
                "staged_dir": str(staged_dir),
                "backup_dir": str(version_dir / "backup"),
                "journal_path": str(version_dir / "journal.json"),
                "attempt": f"attempt-{attempt_id}",
                "lock_path": str(update_root.with_suffix(".lock")),
                "parent_pid": os.getpid(),
                "sys_dir_name": _SYS_DIR.name,
                "current_version": str(core_update["current_version"]),
                "target_version": target_version,
            }
            plan_file = stage / "plan.json"
            plan_file.write_text(json.dumps(plan_payload, indent=2, ensure_ascii=False), encoding="utf-8")
            
            provisioner._launch_detached_powershell_helper(
                helper_dest, plan_file, stage
            )
            
            print(f"\nEngram will finish updating to {target_version} after this updater process exits.")
            receipt["core_handoff"] = True
            check_tool_updates._atomic_write_json(receipt_path, receipt)
            
        except Exception as e:
            if stage_created and not receipt.get("core_handoff"):
                shutil.rmtree(stage, ignore_errors=True)
            print(f"  - Core update staging failed: {e}")
            failed.append("Engram core")
            receipt["errors"] = failed
            check_tool_updates._atomic_write_json(receipt_path, receipt)
            sys.exit(1)

    if failed:
        sys.exit(1)

    if python_failed:
        return {"status": "failed", "detail": python_failed, "exit_code": 1,
                "apply_result": apply_result, **extra_receipt}
    if pack_unchecked is not None:
        return {"status": "incomplete", "detail": pack_unchecked, "exit_code": 1,
                "apply_result": apply_result, **extra_receipt}
    return {"status": "success", "apply_result": apply_result, **extra_receipt}
