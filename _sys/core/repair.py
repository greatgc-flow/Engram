import argparse
import dataclasses
import json
import os
import sys
import contextlib
import io
import re
import urllib.request
import urllib.error
import subprocess
from pathlib import Path
from typing import Optional, Callable, Any, NamedTuple

from core.baseline_packages import BASELINE_PACKAGES
from core import cli_help, env_manifest, venv_manager, env_ops, env_lock
from core import python_manager, python_registry, relocation, venv_repair, layout_migration
from core.venv_manager import default_runner
from core.registrar import find_stale_entries
from core.relocation import RegistryOps


# Engram's baseline venv packages by DISTRIBUTION name (pip installs pywinpty; its module is winpty).
_BASELINE_PIP_NAMES = frozenset(re.split(r"[<>=!~\[]", spec, maxsplit=1)[0].lower()
                                for spec, _ in BASELINE_PACKAGES)
# Seams python_manager.plan_python_update understands (other seams belong to other building blocks).
_PYTHON_SEAMS = frozenset({"downloader", "runner", "free_space", "holders", "rename", "sleep", "now", "venv_policy"})


def _cli_result(res: dict, *, mode: str, sys_dir: Path | None = None) -> dict:
    """Map an env_ops result dict onto the CLI result contract (design section 10 exit codes).

    0 ok | 11 preflight / zero mutation | 12 verification failed and rolled back | 13 rollback failed
    | 14 a non-terminal journal blocks the request. An explicit --rollback that ends ROLLED_BACK is a success.
    """
    phase = res.get("phase")
    status = res.get("status")
    detail = res.get("detail", "")
    failure_detail = ""
    if sys_dir is not None and status != "success":
        records = env_ops.read_journal(sys_dir)
        if (phase == "ROLLED_BACK" and records and res.get("op_id")
                and records[0].get("op_id") == res["op_id"] and res.get("failed_step")):
            step = res["failed_step"]
            error = next((r.get("error", "") for r in reversed(records)
                          if r.get("state") == "failed" and r.get("name") == step), "")
            # Never echo arbitrary subprocess output or local paths.
            detail = f"{step} failed ({detail})"
            if error.startswith(("Holders active: PID ", "Offline bootstrap missing.",
                                 "Bootstrap checksum mismatch.", "Bootstrap download failed.",
                                 "Staged Python cannot import pip or virtualenv.")):
                detail += f". {error}"
            elif error.startswith(("get-pip failed:", "virtualenv install failed:")):
                detail += ". " + error.split(":", 1)[0] + ". Check package availability."
        failures = [r for r in records
                    if r.get("state") == "failed" and r.get("error", "").startswith(
                        ("[Warning] Python minor update preflight failed:",
                         "[Warning] Venv dependency verification failed:"))]
        if failures:
            failure_detail = failures[-1]["error"]
    if phase == "COMMITTED" and res.get("post_failed"):
        code = 1
    elif phase == "ROLLBACK_FAILED":
        code = 13
    elif mode == "rollback" and phase == "ROLLED_BACK":
        return {"status": "success", "operation": "repair", "detail": "rolled back", "exit_code": 0,
                "op_id": res.get("op_id"), "phase": phase}
    elif status == "success":
        code = 0
    elif phase == "ROLLED_BACK" and (res.get("failed_step") == "minor-restore-preflight"
            or failure_detail.startswith("[Warning] Python minor update preflight failed:")):
        code = 11
    elif phase == "ROLLED_BACK":
        code = 12
    elif phase is None:
        code = 14 if "journal" in detail.lower() else 11
    else:
        code = 12
    result = {"status": "success" if code == 0 else "failed", "operation": "repair", "detail": detail,
              "exit_code": code, "op_id": res.get("op_id"), "phase": phase, "failed_step": res.get("failed_step")}
    for key in ("post_failed", "recovery", "failure", "quiet"):
        if key in res:
            result[key] = res[key]
    if failure_detail:
        result["failure"] = failure_detail
        if code == 11:
            result["detail"] = failure_detail
            result["quiet"] = True  # The preflight printed its single failure summary.
    return result


def detect(
    sys_dir: Path | str, base_dir: Path | str, *, 
    runner: Any = default_runner, registry: Optional[RegistryOps] = None, 
    now: Optional[Callable[[], str]] = None
) -> dict:
    sys_dir = Path(sys_dir)
    base_dir = Path(base_dir)
    
    localappdata = None
    if "LOCALAPPDATA" in os.environ:
        localappdata = Path(os.environ["LOCALAPPDATA"])
    
    mread = env_manifest.read_manifest(sys_dir)
    manifest_data = mread.data if mread.status == "ok" else None
    
    drift = env_manifest.detect_root_drift(manifest_data, base_dir, sys_dir, localappdata=localappdata)
    drift_dict = dataclasses.asdict(drift)
    
    findings = venv_manager.run_checks(sys_dir, runner=runner, manifest=manifest_data)
    findings_dicts = [dataclasses.asdict(f) if hasattr(f, "level") else f for f in findings]
    
    stale_registry = find_stale_entries(sys_dir, relay_root=localappdata)
    journal = env_ops.journal_blocks(sys_dir)
    lock = env_lock.inspect(sys_dir) if hasattr(env_lock, "inspect") else None
    
    return {
        "manifest": mread.status,
        "drift": drift_dict,
        "findings": findings_dicts,
        "stale_registry": stale_registry,
        "journal": journal,
        "journal_phase": env_ops.current_phase(sys_dir),
        "lock": lock,
    }


def build_plan(
    sys_dir: Path | str, base_dir: Path | str, detection: dict, *, 
    only: set[str] | None = None, remap_ai_state: bool = False, 
    offline: bool = False, allow_rebuild: bool = True, **seams
) -> dict:
    sys_dir = Path(sys_dir)
    base_dir = Path(base_dir)
    
    if only == {"python-envs"}:
        from core import python_env_restore
        spec = python_env_restore.plan(sys_dir, relocate=seams.get("relocate_managed", False))
        summary = [f"Rebuild locked environment {item['params']['env_id']}" for item in spec]
        return {"steps": steps_from_spec(sys_dir, base_dir, spec, **seams), "spec": spec,
                "summary": summary, "kind": "repair"}

    if only == {"python-versions"}:
        from core import python_restore
        spec = python_restore.plan(sys_dir)
        summary = [f"Restore exact offline build {item['params']['build_id']}" for item in spec]
        return {"steps": steps_from_spec(sys_dir, base_dir, spec, **seams), "spec": spec,
                "summary": summary, "kind": "repair"}

    valid_only = {"python", "venv", "registry", "state", "ai-state", "manifest", "packages"}
    if only is not None:
        invalid = only - valid_only
        if invalid:
            raise ValueError(f"Unknown only values: {invalid}. Valid: {valid_only}")

    spec = []
    summary = []
    pack_relocation = {}
    
    manifest_status = detection.get("manifest")
    drift = detection.get("drift", {})
    # Only genuine failures drive a venv repair; passing ok/info checks are not findings.
    findings = [f for f in detection.get("findings", [])
                if f.get("ok") is False or f.get("level") in ("warning", "error")]
    stale_registry = detection.get("stale_registry", [])

    moved = drift.get("status") in ("moved", "copied")
    relocate_root = moved and (only is None or bool(only & {"registry", "state", "ai-state"}))
    copy_root = relocate_root and drift.get("status") == "copied"
    copy_install_id = None
    if copy_root or (drift.get("status") == "moved" and (only is None or "venv" in only)):
        from core import pack_apply
        digest, pack_specs = pack_apply.relocation_plan(sys_dir)
        pack_relocation = {"pack_relocation": (digest, pack_specs)}
        spec.extend(pack_specs)
        summary.extend(f"Rebuild pack venv offline for {item['params']['package']}" for item in pack_specs)
        if copy_root:
            has_python_registry = pack_apply._exists(python_registry.registry_path(sys_dir))
            pack_relocation["copy_has_python_registry"] = has_python_registry
            if digest is not None or has_python_registry:
                copy_install_id = env_manifest.new_install_id()
                pack_relocation["pack_copy_install_id"] = copy_install_id
    if manifest_status in ("absent", "corrupt") and not moved:
        # When the root moved, the relocation plan writes the manifest itself (write-manifest step).
        if only is None or "manifest" in only:
            spec.append({"name": "adopt-manifest", "group": "B", "kind": "manifest", "params": {}})
            summary.append("Adopt existing tree into new manifest")
    
    if relocate_root:
        spec.append({
            "name": "relocate",
            "group": "A",
            "kind": "relocation",
            "params": {
                "remap_ai_state": remap_ai_state,
                "offline": offline,
                "drift": drift,
                "copy_install_id": copy_install_id,
            }
        })
        summary.append(f"Relocate environment (detected {drift.get('status')})")

    # If stale_registry alone with consistent drift => no venv steps
    if findings and drift.get("status") not in ("moved", "copied"):
        if only is None or "venv" in only:
            spec.append({
                "name": "repair-venv",
                "group": "A",
                "kind": "venv",
                "params": {
                    "allow_rebuild": allow_rebuild,
                    "pip_candidates": [r["leftover"] for r in venv_manager.pip_leftovers(
                        sys_dir / "env" / "venv" / "Lib" / "site-packages") if r["removable"]],
                    "findings": findings
                }
            })
            if (all(f.get("name") == "pip_leftovers" for f in findings)
                    and not spec[-1]["params"]["pip_candidates"]):
                summary.append("Pip leftovers kept. No verified duplicates to move. "
                               "Run engram doctor for manual inspection steps.")
            else:
                summary.append("Repair venv (" + ", ".join(f["name"] for f in findings) + ")")
    elif drift.get("status") in ("moved", "copied"):
        if only is None or "venv" in only:
            spec.append({
                "name": "repair-venv",
                "group": "A",
                "kind": "venv",
                "params": {
                    "allow_rebuild": allow_rebuild,
                    "pip_candidates": [r["leftover"] for r in venv_manager.pip_leftovers(
                        sys_dir / "env" / "venv" / "Lib" / "site-packages") if r["removable"]],
                    "findings": findings or [{"name": "console_scripts", "level": "warning",
                                          "detail": "stale-launchers: after relocation"}]
                }
            })
            summary.append("Repair venv (post-relocation)")

    if copy_install_id is not None:
        spec.append({"kind": "pack-copy-ownership", "name": "rebind-pack-copy", "group": "A",
                     "params": {"new_id": copy_install_id}})
        summary.append("Rebind copied registry ownership")

    steps = steps_from_spec(sys_dir, base_dir, spec, **seams)
    
    return {
        "steps": steps,
        "spec": spec,
        "summary": summary if summary else ["nothing to repair"],
        "kind": "repair",
        **pack_relocation,
    }


def steps_from_spec(sys_dir: Path | str, base_dir: Path | str, spec: list[dict], **seams) -> list[env_ops.Step]:
    sys_dir = Path(sys_dir)
    base_dir = Path(base_dir)
    out = []
    
    for item in spec:
        kind = item["kind"]
        params = item.get("params", {})
        
        if kind == "manifest":
            def do_adopt(ctx):
                props = env_manifest.propose_adoption(sys_dir, base_dir)
                env_manifest.write_manifest(sys_dir, props)
                # an adopted, unmoved install: record where it lives so a LATER move is detectable
                env_manifest._atomic_write_text(sys_dir / "data" / env_manifest.LAST_BASE_DIR_FILENAME, str(base_dir))

            def adopted(ctx):
                return env_manifest.read_manifest(sys_dir).status == "ok"
            out.append(env_ops.Step("adopt-manifest", do_adopt, done=adopted, group="B"))
            
        elif kind == "relocation":
            drift_dict = params.get("drift", {})
            remap = params.get("remap_ai_state", False)
            drift_obj = env_manifest.RootDrift(
                status=drift_dict.get("status", "unknown"),
                previous_root=drift_dict.get("previous_root"),
                source=drift_dict.get("source")
            )
            localappdata = Path(os.environ.get("LOCALAPPDATA", sys_dir / "temp"))
            m = env_manifest.read_manifest(sys_dir).data
            r_steps = relocation.plan_relocation(
                sys_dir, base_dir, manifest=m, drift=drift_obj, 
                localappdata=localappdata, remap_ai_state=remap, 
                now=seams.get("now"), copy_install_id=params.get("copy_install_id"),
            )
            out.extend(r_steps)
            
        elif kind == "venv":
            allow_rebuild = params.get("allow_rebuild", True)
            findings = params.get("findings", [])
            runner = seams.get("runner", default_runner)
            m = env_manifest.read_manifest(sys_dir).data
            v_steps = venv_repair.plan_venv_repair(
                sys_dir, findings, manifest=m, runner=runner, allow_rebuild=allow_rebuild,
                pip_candidates=params.get("pip_candidates")
            )
            out.extend(v_steps)
            
        elif kind == "python-envs":
            from core import python_env_restore
            out.append(python_env_restore.step(sys_dir, **params))

        elif kind == "pack-venv":
            from core import pack_apply
            out.append(pack_apply.relocation_step(sys_dir, **params))

        elif kind == "pack-copy-ownership":
            from core import pack_apply
            out.append(pack_apply.copy_ownership_step(sys_dir, **params))

        elif kind == "python-versions":
            from core import python_restore
            out.append(python_restore.step(sys_dir, **params))

        elif kind == "python":
            target = params.get("target_version")
            url = params.get("url")
            p_steps = python_manager.plan_python_update(
                sys_dir, target, url=url, sha256=params.get("sha256"),
                allow_downgrade=params.get("allow_downgrade", False),
                allow_major=params.get("allow_major", False),
                offline=params.get("offline", False), force=params.get("force", False),
                installed=params.get("installed"), had_venv=params.get("had_venv"),
                **{k: v for k, v in seams.items() if k in _PYTHON_SEAMS})
            out.extend(p_steps)
            
        elif kind == "packages":
            runner = seams.get("runner", default_runner)
            all_packages = bool(params.get("all_packages"))

            def do_snapshot(ctx):
                snap = venv_manager.build_snapshot(sys_dir, now=env_ops.utc_now())
                venv_manager.write_snapshot(sys_dir, snap)
                ctx.data["packages_before"] = [p["name"] for p in snap["packages"]]

            def do_upgrade_packages(ctx):
                venv_python = sys_dir / "env" / "venv" / "Scripts" / "python.exe"
                names = sorted(_BASELINE_PIP_NAMES)
                if all_packages:
                    latest = venv_manager.latest_snapshot(sys_dir) or {"packages": []}
                    names += sorted(
                        p["name"] for p in latest["packages"]
                        if p.get("requested") and not p.get("editable") and p["name"].lower() not in _BASELINE_PIP_NAMES
                    )
                rc, out_text = runner([str(venv_python), "-m", "pip", "install", "--upgrade", *names], 600.0)
                if rc != 0:
                    raise RuntimeError(f"pip upgrade failed: {out_text.strip()[-300:]}")
                ctx.data["packages_upgraded"] = names

            out.append(env_ops.Step("snapshot-packages", do_snapshot, group="A"))
            out.append(env_ops.Step("upgrade-packages", do_upgrade_packages, group="A"))

    return out


def _python_pin(sys_dir: Path) -> dict:
    """The Python pin declared in runtimes.json (version/url/sha256); empty strings when absent."""
    try:
        data = json.loads((Path(sys_dir) / "runtimes.json").read_text(encoding="utf-8"))
        py = data["runtimes"]["python"]
    except (OSError, ValueError, KeyError):
        py = {}
    return {"version": py.get("version", ""), "url": py.get("url", ""), "sha256": py.get("sha256")}


def _installed_python(sys_dir: Path, seams: dict) -> Optional[str]:
    manifest = env_manifest.read_manifest(sys_dir)
    version = ((manifest.data or {}).get("python") or {}).get("version") if manifest.status == "ok" else None
    if version:
        return version
    exe = Path(sys_dir) / "env" / "python" / "python.exe"
    if not exe.is_file():
        return None
    import re
    rc, out = seams.get("runner", default_runner)([str(exe), "--version"], 20.0)
    m = re.search(r"(\d+\.\d+\.\d+)", out or "")
    return m.group(1) if rc == 0 and m else None


def python_update_status(sys_dir: Path, *, installed: str | None = None,
                         pin: dict | None = None, discovery: dict | None = None,
                         offline: bool = False, refresh: bool = False, seams: dict | None = None,
                         verify_minor: bool = True) -> dict:
    """Shared discovery and display data for Python checks and managed plans."""
    from core import version_resolver, state_paths
    import textwrap
    seams = seams or {}
    pin = pin if pin is not None else _python_pin(sys_dir)
    installed = installed or _installed_python(sys_dir, seams)
    if offline:
        discovery = {"status": "offline", "detail": "offline mode (--offline)"}
    if discovery is None:
        try:
            discovery = seams.get(
                "resolve_python", version_resolver.resolve_latest)(
                    "python", "endoflife_python", installed or pin["version"], "python",
                    cache_path=state_paths.discovery_cache(sys_dir), force_refresh=refresh)
        except Exception as exc:
            discovery = {"status": "error", "detail": str(exc)}
    cycle = ".".join(installed.split(".")[:2]) if installed else None
    patch = (discovery.get("latest_patch_by_cycle") or {}).get(cycle)
    minor = discovery.get("latest_minor_cycle")
    latest = discovery.get("latest_version")
    lines = [f"Python: installed / pin / latest patch in installed minor / latest stable minor: "
             f"{installed or 'none'} / {pin['version'] or 'none'} / {patch or 'unknown'} / "
             f"{minor or 'unknown'}" + (f" ({latest})" if latest else "")]
    if discovery.get("status") != "ok" or (installed and not patch):
        lines.append(f"[i] Python discovery unavailable ({discovery.get('detail') or 'installed minor not found'}); "
                     f"falling back to pin {pin['version'] or 'none'}.")
    patch_newer = bool(patch and installed and
                       python_manager.classify_change(installed, patch) == "patch")
    commands = []
    if patch_newer:
        commands.append("engram update -o python -y")
        lines.append("Patch update: engram update -o python -y")
    elif installed and pin["version"] and python_manager.classify_change(installed, pin["version"]) == "patch":
        lines.append("Patch update: engram update -o python -y")
    minor_newer = False
    if minor and cycle and tuple(map(int, minor.split("."))) > tuple(map(int, cycle.split("."))) and latest:
        minor_newer = True
    readiness = None
    if (minor_newer and discovery.get("status") == "ok" and verify_minor
            and re.fullmatch(r"\d+\.\d+\.\d+", latest)):
        url = pin["url"] if latest == pin["version"] and pin["url"] else (
            f"https://www.python.org/ftp/python/{latest}/python-{latest}-embed-amd64.zip")
        readiness = _minor_readiness(Path(sys_dir), latest, url, offline=offline, seams=seams)
    minor_ok = bool(readiness and readiness.state == "ok")
    readiness_lines = []
    if minor_newer:
        if readiness is None:
            readiness = PythonReadiness(latest, "", (), "unverifiable",
                                        "readiness not checked")
        if minor_ok:
            commands.append("engram update -o python --latest -y")
            notice = f"Python {minor} dependency readiness verified."
        else:
            label = ("blocked" if readiness.state == "blocked" else
                     "readiness unverifiable")
            notice = (f"[Warning] Python {minor} {label}: "
                      f"{_readiness_reason(readiness.reason).rstrip('.')}.")
        readiness_lines = textwrap.wrap(notice, width=80, subsequent_indent="  ")
        if minor_ok:
            # Wrap prose only; executable advice must remain copyable.
            readiness_lines.append("  Next: engram update -o python --latest -y")
        else:
            readiness_lines.extend(_python_recovery_lines(readiness))
        lines.extend(readiness_lines)
    checked = bool(discovery.get("status") == "ok" and installed and patch and minor and latest)
    reason = None
    if not installed:
        notice = f"Python: not installed under {Path(sys_dir) / 'env' / 'python'}."
        report_lines = textwrap.wrap(
            notice.encode("ascii", "backslashreplace").decode(), width=80,
            subsequent_indent="  ")
        report_lines.append("  Next: _sys\\core\\bootstrap.bat")
        commands = []
    elif not checked:
        if offline:
            reason = "offline mode (--offline)"
        elif discovery.get("status") != "ok":
            detail = (discovery.get("detail") or
                      discovery.get("status") or "unknown error")
            detail = " ".join(str(detail).split())
            detail = detail.encode("ascii", "backslashreplace").decode()
            if len(detail) > 48:
                detail = detail[:45] + "..."
            reason = f"discovery failed: {detail}"
        elif not patch:
            reason = f"installed minor {cycle} not in release list"
        else:
            missing = "minor" if not minor else "version"
            reason = f"discovery failed: release list missing latest {missing}"
        reason = reason.encode("ascii", "backslashreplace").decode()
        report_lines = textwrap.wrap(f"Python: {reason}", width=80,
                                     subsequent_indent="  ")
        commands = []
    elif not patch_newer and not minor_newer:
        report_lines = [f"Python: {installed} is up to date."]
    else:
        report_lines = [
            "Python:",
            f"  Installed: {installed}",
            f"  Latest patch (same minor): {patch}",
            f"  Latest minor: {minor} ({latest})",
        ]
        if patch_newer:
            report_lines.append("  Patch update: engram update -o python -y")
    if checked:
        report_lines.extend(readiness_lines)
    return {"installed": installed, "patch": patch, "discovery": discovery,
            "lines": lines, "checked": checked, "report_lines": report_lines,
            "commands": commands, "reason": reason, "readiness": readiness}


def _python_fetch(url: str, *, method: str = "GET"):
    request = urllib.request.Request(url, method=method, headers={"User-Agent": "engram-python-update"})
    with urllib.request.urlopen(request, timeout=20) as response:
        if response.getcode() != 200:
            raise ValueError(f"HTTP {response.getcode()}")
        return json.loads(response.read()) if method == "GET" else None


class PythonReadiness(NamedTuple):
    """JSON-compatible result reused only inside its originating invocation."""
    target: str
    url: str
    specs: tuple[str, ...]
    state: str
    reason: str = ""
    kind: str = "unknown"


def _readiness_reason(value: Any) -> str:
    text = python_manager._dependency_output(str(value))
    text = re.sub(r"[a-zA-Z][a-zA-Z0-9+.-]*://[^\s<>'\"]+",
                  lambda match: venv_manager.sanitize_url(match.group()).split("?", 1)[0]
                  .split("#", 1)[0], text)
    return python_manager.failure_reason(text)


def _python_readiness_json(readiness: PythonReadiness, *, latest: bool = True) -> dict:
    reason = _readiness_reason(readiness.reason)
    dependency_block = (readiness.state == "blocked"
                        and reason.startswith("no compatible dependency set"))
    blocker = reason
    if reason == "no compatible dependency set":
        blocker += ": pip supplied no specific dependency diagnostic"
    advice = ("The new Python is not broken; the currently installed package versions "
              "could not be carried over." if dependency_block else "")
    target = "--latest" if latest else f"--to {readiness.target}"
    commands = [
        ("engram update -o packages -y", "now"),
        (f"engram update -o python {target} --refresh --check", "after_package_update"),
        (f"engram update -o python {target} -y", "only_if_check_passes"),
        ("engram doctor", "only_if_check_passes"),
    ] if dependency_block else []
    return {"state": _readiness_reason(readiness.state), "reason": reason,
            "blocker": _readiness_reason(blocker), "kind": _readiness_reason(readiness.kind),
            "advice": _readiness_reason(advice),
            "next_commands": [{"command": _readiness_reason(command),
                               "when": _readiness_reason(when)} for command, when in commands]}


def _python_recovery_lines(readiness: PythonReadiness, *, latest: bool = True) -> list[str]:
    import textwrap
    guidance = _python_readiness_json(readiness, latest=latest)
    if not guidance["advice"]:
        return []
    lines = []
    if readiness.reason == "no compatible dependency set":
        lines.append("  pip supplied no specific dependency diagnostic.")
    lines.extend(textwrap.wrap(guidance["advice"], width=80, initial_indent="  ",
                               subsequent_indent="  "))
    lines.extend([
        "  Update the baseline packages:",
        "    " + guidance["next_commands"][0]["command"],
        "  Re-check the target; if it still blocks, investigate the blocker above:",
        "    " + guidance["next_commands"][1]["command"],
        "  Only if that check passes:",
        "    " + guidance["next_commands"][2]["command"],
        "    " + guidance["next_commands"][3]["command"],
    ])
    return lines


class PythonReadinessError(ValueError):
    def __init__(self, readiness: PythonReadiness):
        self.readiness = readiness
        super().__init__(f"Python minor pre-flight {readiness.state}: {readiness.reason}")


def _python_minor_preflight(target: str, url: str, *, managed_python: Path,
                            specs: tuple[str, ...], fetch: Callable | None = None,
                            run: Callable | None = None) -> PythonReadiness:
    """HEAD the archive and let managed pip resolve the complete target baseline."""
    def result(state, reason="", kind="unknown"):
        return PythonReadiness(target, url, specs, state, _readiness_reason(reason), kind)

    fetch = fetch or _python_fetch
    run = run or subprocess.run
    try:
        fetch(url, method="HEAD")
    except urllib.error.HTTPError as exc:
        if exc.code in (404, 410):
            return result("blocked", "embed archive unavailable")
        return result("unverifiable", f"embed archive check failed: {exc}")
    except Exception as exc:
        return result("unverifiable", f"embed archive check failed: {exc}")

    major, minor, _ = target.split(".")
    argv = [str(managed_python), "-m", "pip", "install", "--dry-run",
            "--ignore-installed", "--only-binary=:all:", "--platform", "win_amd64",
            "--python-version", target, "--implementation", "cp",
            "--abi", f"cp{major}{minor}", *specs]
    try:
        resolved = run(argv, capture_output=True, encoding="utf-8", errors="replace", timeout=120)
    except subprocess.TimeoutExpired:
        return result("unverifiable", "pip resolver timed out")
    except Exception as exc:
        return result("unverifiable", f"pip resolver unavailable: {exc}")
    output = (resolved.stdout or "") + "\n" + (resolved.stderr or "")
    lower = output.lower()
    if resolved.returncode == 0:
        return result("ok")
    kind = python_manager.dependency_failure_kind(output)
    # Index outages can end with 'No matching distribution'; they take precedence.
    network_markers = ("retrying", "connectionerror", "connection error", "connection refused",
                       "connection reset", "network is unreachable", "network unavailable",
                       "name resolution", "getaddrinfo", "timed out", "timeout",
                       "proxyerror", "sslerror", "certificate verify failed",
                       "could not fetch url", "401 client error", "403 client error",
                       "429 client error", "500 server error", "503 server error")
    if any(marker in lower for marker in network_markers):
        return result("unverifiable", "network unavailable", kind)
    incompatibility = ("resolutionimpossible", "no matching distribution found",
                       "could not find a version that satisfies the requirement",
                       "conflicting dependencies")
    if (any(marker in lower for marker in incompatibility)
            or re.search(r"error:.*requires a different python", lower)):
        return result("blocked", python_manager.dependency_failure_reason(output), kind)
    return result("unverifiable", "pip resolver failed: " + (output.strip() or
                  f"exit {resolved.returncode}"), kind)


def _minor_readiness(sys_dir: Path, target: str, url: str, *,
                     offline: bool, seams: dict) -> PythonReadiness:
    if offline:
        return PythonReadiness(target, url, (), "unverifiable", "offline mode (--offline)")
    try:
        # Same read-only metadata snapshot and T1 pins as the execution restore.
        snapshot = venv_manager.build_snapshot(sys_dir, now=env_ops.utc_now())
        specs = tuple(python_manager.baseline_install_specs(snapshot))
    except Exception as exc:
        return PythonReadiness(target, url, (), "unverifiable",
                               _readiness_reason(f"baseline snapshot unavailable: {exc}"))
    managed_python = sys_dir / "env" / "venv" / "Scripts" / "python.exe"
    if not managed_python.is_file():
        managed_python = sys_dir / "env" / "python" / "python.exe"
    return _python_minor_preflight(target, url, managed_python=managed_python, specs=specs,
                                   fetch=seams.get("fetch", _python_fetch),
                                   run=seams.get("resolver_run", subprocess.run))


def _spec_needs_runner(spec: list[dict]) -> bool:
    """A python swap renames env/python, which the engine process itself is running on (design 6.1)."""
    return any(item.get("kind") == "python" for item in spec)


def _in_runner() -> bool:
    return os.environ.get("ENGRAM_IN_RUNNER") == "1"


def _handoff_result(sys_dir: Path, op_label: str) -> dict:
    staged = sys_dir / "env" / "python.new"
    source = staged if Path(sys.executable).resolve().parent == staged.resolve() else None
    exe = python_manager.prepare_runner(sys_dir, env_ops.new_op_id(op_label), confirmed=True, source=source)
    print(f"[i] Handing off to a runner interpreter so the Python tree can be replaced: {exe}")
    return {"status": "success", "operation": "repair", "detail": "handoff to runner", "handoff": True,
            "exit_code": 75}


def _plan_json(plan: dict) -> dict:
    """JSON-serialisable view of a plan (Step objects hold callables)."""
    return {"kind": plan.get("kind"), "summary": plan.get("summary", []), "spec": plan.get("spec", []),
            "steps": [{"name": s.name, "group": s.group} for s in plan.get("steps", [])]}


def _print_plan(plan: dict):
    if not plan["steps"]:
        lines = [line for line in plan.get("summary", []) if line != "nothing to repair"]
        for line in lines:
            print(line)
        if not lines:
            print("nothing to repair")
        return
    for s in plan["summary"]:
        print(s)
    for i, step in enumerate(plan["steps"], 1):
        print(f"Step {i}: [{step.group}] {step.name}")


def _repair_engine_main(ctx: dict, build_plan_fn: Callable, parser_setup: Callable[[argparse.ArgumentParser], None] = None) -> dict:
    """Emit exactly one final JSON result, including failures and recovery modes."""
    if "--json" not in ctx.get("args", []) or cli_help.wants_help(ctx.get("args", [])):
        try:
            return _repair_engine_run(ctx, build_plan_fn, parser_setup)
        except env_ops.JournalUnreadable as exc:
            return {"status": "failed", "operation": "repair", "detail": str(exc), "exit_code": 14}
    with contextlib.redirect_stdout(io.StringIO()):
        try:
            result = _repair_engine_run(ctx, build_plan_fn, parser_setup)
        except Exception as exc:
            result = {"status": "failed", "operation": ctx.get("command", "repair"),
                      "detail": str(exc), "exit_code": 11}
    if not result.get("handoff"):
        print(json.dumps(result, default=str))
    result["quiet"] = True
    return result


def _repair_engine_run(ctx: dict, build_plan_fn: Callable, parser_setup: Callable[[argparse.ArgumentParser], None] = None) -> dict:
    with contextlib.ExitStack() as lifecycle:
        return _repair_with_lifecycle(ctx, build_plan_fn, parser_setup, lifecycle)


def _repair_with_lifecycle(ctx, build_plan_fn, parser_setup, lifecycle):
    sys_dir = Path(ctx["sys_dir"])
    base_dir = Path(ctx["base_dir"])
    args_list = ctx.get("args", [])
    command = ctx.get("command", "engram repair")
    help_verb = command if command in ("repair", "relocate", "update") else "repair"

    p = cli_help.CliParser(help_verb)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--yes", "-y", action="store_true")
    p.add_argument("--offline", action="store_true")
    p.add_argument("--remap-ai-state", action="store_true")
    recovery = p.add_mutually_exclusive_group()
    recovery.add_argument("--resume", action="store_true")
    recovery.add_argument("--rollback", action="store_true")
    archive_mode = help_verb == "repair"
    if archive_mode:
        recovery.add_argument("--inspect-journal", action="store_true")
        recovery.add_argument("--archive-journal", action="store_true")
    p.add_argument("--json", action="store_true")
    p.add_argument("--only")
    
    if parser_setup:
        parser_setup(p)
    
    try:
        args = p.parse_args(args_list)
        inspect = archive_mode and args.inspect_journal
        archive = archive_mode and args.archive_journal
        if (inspect or archive) and (args.apply or args.dry_run or args.only or args.remap_ai_state
                                     or args.offline or (inspect and args.yes)):
            p.error("Journal inspection and archiving are separate from environment repair plans")
        if args.dry_run and (args.resume or args.rollback):
            recovery_flag = "--resume" if args.resume else "--rollback"
            p.error(f"--dry-run cannot be combined with {recovery_flag}")
        valid_only = {"python", "venv", "registry", "state", "ai-state", "manifest", "packages"}
        if help_verb in ("repair", "relocate"):
            valid_only.add("python-envs")
        if help_verb == "repair":
            valid_only.add("python-versions")
        selected = set(args.only.split(",")) if args.only else set()
        if selected & {"python-versions", "python-envs"} and len(selected) != 1:
            p.error("python-versions and python-envs must be repaired as separate scopes")
        if args.only is not None and (not args.only or set(args.only.split(",")) - valid_only):
            p.error("--only requires comma-separated names: " + ",".join(sorted(valid_only)))
    except SystemExit as e:
        return {"status": "success" if e.code == 0 else "failed", "operation": "repair", "detail": "usage", "exit_code": 0 if e.code == 0 else 2}
    if args.dry_run or getattr(args, "check", False):
        args.apply = False  # --dry-run and --check always win: checks never apply

    if not layout_migration.supported_layout(base_dir, sys_dir, warning_stream=sys.stderr if args.json else None):
        return {"status": "failed", "operation": "repair", "detail": layout_migration.UNSUPPORTED_LAYOUT_WARNING, "exit_code": 11}

    if inspect or archive:
        from core import journal_recovery
        return journal_recovery.archive_journal(sys_dir, confirmed=archive and args.yes)

    only_set = set(args.only.split(",")) if args.only else None
    seams = ctx.get("seams", {})
    input_fn = seams.get("input_fn", input)

    result = None
    try:
        if args.rollback or (args.resume and archive_mode):
            from core import file_exchange
            result = file_exchange.recover(sys_dir, resume=args.resume)
        pending = env_ops.journal_blocks(sys_dir) if result is None else None
    except (OSError, ValueError, env_lock.EnvLockBusy, env_ops.JournalError) as exc:
        detail = str(exc)
        if type(exc) is env_ops.JournalUnreadable:
            detail += "\n" + env_ops.install_command(sys_dir, subprocess.list2cmdline([help_verb, *args_list]))
        elif isinstance(exc, env_lock.EnvLockBusy):
            detail += "\nAfter the operation finishes, retry " + env_ops.install_command(
                sys_dir, subprocess.list2cmdline([help_verb, *args_list]))
        return {"status": "failed", "operation": "repair", "detail": detail, "exit_code": 11}
    if result is not None:
        if result["phase"] == "COMMITTED" and not args.json:
            print(result["detail"])
        return _cli_result(result, mode="rollback")
    if pending is not None and pending["kind"] == env_ops.FILE_EXCHANGE_KIND:
        detail = f"File exchange {pending['op_id']} needs recovery. Run {env_ops.recovery_command(pending, sys_dir)}."
        return {"status": "failed", "operation": "repair", "detail": detail, "exit_code": 14}

    from core import main_venv

    main_kinds = {"python", "venv", "packages"}
    requested = getattr(args, "update_components", only_set) or main_kinds
    requested_main = bool(requested & main_kinds)
    environment_lock = None

    def admit(*, checks_main):
        held = environment_lock
        if held is None:
            held = lifecycle.enter_context(env_lock.guard(sys_dir, env_ops.new_op_id("repair"), settle_exchange=False))
        if checks_main:
            main_venv.require_legacy(sys_dir)
        return held

    if args.apply and pending is None and not (args.resume or args.rollback):
        try:
            environment_lock = admit(checks_main=requested_main)
        except (OSError, ValueError, env_lock.EnvLockBusy) as exc:
            return {"status": "failed", "operation": "repair", "detail": str(exc), "exit_code": 11}
    
    if only_set == {"python-envs"}:
        detection = {"journal": pending}
    else:
        detection = detect(sys_dir, base_dir, now=seams.get("now"))
    
    if hasattr(args, "from_path") and args.from_path and not detection.get("drift", {}).get("previous_root"):
        status = "moved" if not Path(args.from_path).exists() else "copied"
        detection["drift"] = {"status": status, "previous_root": args.from_path, "source": "--from"}
    
    if detection["journal"] is not None:
        if not args.resume and not args.rollback:
            journal = detection["journal"]
            msg = f"Non-terminal journal for {journal.get('op_id')!r} blocks the request. Run {env_ops.recovery_command(journal, sys_dir)}."
            if not args.json:
                print(msg)
            return {"status": "failed", "operation": "repair", "detail": msg, "exit_code": 14}
            
    if args.resume or args.rollback:
        from core import pack_apply
        active = detection["journal"]
        active_kind = active.get("kind") if active else None
        # A first install with an open journal always returns to its before-image.
        legacy_apps = active_kind == "apps-files" and "binding" not in active.get("intent", {})
        mode = "resume" if args.resume and active_kind != pack_apply.INSTALL_KIND and not legacy_apps else "rollback"
        if not active:
            return {"status": "failed", "operation": "repair",
                    "detail": f"No journal to {mode}. Run {env_ops.install_command(sys_dir, 'doctor')}.", "exit_code": 11}
        spec = active.get("data", {}).get("spec", [])
        if _spec_needs_runner(spec) and not _in_runner():
            try:
                with env_lock.guard(sys_dir, env_ops.new_op_id(mode), settle_exchange=False):
                    if env_ops.journal_blocks(sys_dir) != pending:
                        raise env_ops.JournalError("Active operation changed before recovery")
                    return _handoff_result(sys_dir, mode)
            except (env_lock.EnvLockBusy, env_ops.JournalError) as exc:
                return {"status": "failed", "operation": "repair", "detail": str(exc), "exit_code": 11}

        def steps_for(locked):
            kind = locked.get("kind")
            if locked["op_id"] != active["op_id"] or kind != active_kind:
                raise env_ops.JournalError("Active operation changed before recovery")
            if kind == python_registry.KIND:
                return python_registry.recovery_steps(sys_dir, locked, mode)
            from core import python_app_rollback, python_rebind, python_runtime_backup
            if kind == python_runtime_backup.KIND:
                return python_runtime_backup.recovery_steps(sys_dir, locked, mode)
            if kind == python_rebind.KIND:
                return python_rebind.recovery_steps(sys_dir, locked, mode)
            if kind == python_app_rollback.KIND:
                return python_app_rollback.recovery_steps(sys_dir, locked, mode)
            if kind in ("apps-files", env_ops.ENVIRONMENT_KIND):
                from core import apps_store
                return apps_store.recovery_steps(sys_dir, locked)
            if kind in pack_apply.KINDS:
                return pack_apply.recovery_steps(sys_dir, locked, mode)
            return steps_from_spec(sys_dir, base_dir, spec, **seams)

        try:
            if mode == "resume":
                res = env_ops.resume(sys_dir, steps_for)
            else:
                res = env_ops.rollback(sys_dir, steps_for)
        except env_ops.JournalError as exc:
            return {"status": "failed", "operation": "repair", "detail": str(exc), "exit_code": 11}
        return _cli_result(res, mode=mode, sys_dir=sys_dir)

    try:
        plan = build_plan_fn(sys_dir, base_dir, detection, only=only_set, remap_ai_state=args.remap_ai_state, offline=args.offline, cli_args=args, seams=seams)
    except ValueError as ve:
        if isinstance(ve, PythonReadinessError):
            readiness = ve.readiness
            latest = getattr(args, "latest", False)
            if not args.json:
                import textwrap
                minor = ".".join(readiness.target.split(".")[:2])
                label = "blocked" if readiness.state == "blocked" else "readiness unverifiable"
                print("\n".join(textwrap.wrap(
                    f"[Warning] Python {minor} {label}: {readiness.reason.rstrip('.')}.",
                    width=80, subsequent_indent="  ") + _python_recovery_lines(readiness, latest=latest)))
            return {"status": "failed", "operation": "repair", "detail": str(ve),
                    "exit_code": 1 if getattr(args, "check", False) else 11, "quiet": True,
                    "readiness": _python_readiness_json(readiness, latest=latest)}
        return {"status": "failed", "operation": "repair", "detail": str(ve),
                "exit_code": 1 if getattr(args, "check", False) else 11}
        
    if not plan["steps"]:
        if not args.json:
            _print_plan(plan)
        if getattr(args, "check", False) and plan.get("checked") is False:
            return {"status": "failed", "operation": "repair", "detail": "unchecked requested components",
                    "exit_code": 1, "quiet": True, "plan": _plan_json(plan)}
        return {"status": "success", "operation": "repair", "detail": "nothing to repair", "exit_code": 0,
                "plan": _plan_json(plan)}
        
    if not args.apply:
        if not args.json:
            _print_plan(plan)
            if not getattr(args, "check", False):
                print("Run with --yes to execute." if plan.get("kind") == "update" else "Run with --apply to execute.")
        if getattr(args, "check", False) and plan.get("checked") is False:
            return {"status": "failed", "operation": "repair", "detail": "unchecked requested components",
                    "exit_code": 1, "quiet": True, "plan": _plan_json(plan)}
        return {"status": "success", "operation": "repair", "detail": "dry run", "exit_code": 0,
                "plan": _plan_json(plan)}
        
    writes_main = any(item["kind"] in main_kinds for item in plan["spec"])
    if environment_lock is None or (writes_main and not requested_main):
        try:
            environment_lock = admit(checks_main=writes_main)
        except (OSError, ValueError, env_lock.EnvLockBusy) as exc:
            return {"status": "failed", "operation": "repair", "detail": str(exc), "exit_code": 11}

    if not args.yes and os.environ.get("ENGRAM_ASSUME_YES") != "1":
        if sys.stdin and sys.stdin.isatty():
            _print_plan(plan)
            if args.json:
                print("Proceed? [y/N] ", end="", file=sys.stderr, flush=True)
            ans = input_fn("" if args.json else "Proceed? [y/N] ")
            if not ans.lower().startswith('y'):
                return {"status": "failed", "operation": "repair", "detail": "user declined", "exit_code": 10}
        else:
            return {"status": "failed", "operation": "repair", "detail": "non-interactive without --yes", "exit_code": 11}

    if _spec_needs_runner(plan["spec"]) and not _in_runner():
        return _handoff_result(sys_dir, plan["kind"])
    op_id = env_ops.new_op_id(plan["kind"])
    paths = python_manager.allocate_paths(sys_dir, op_id, env_ops.utc_now)
    copy_install_id = plan.get("pack_copy_install_id")

    def prepare():
        if "pack_relocation" not in plan:
            return {}
        from core import pack_apply
        if pack_apply.relocation_plan(sys_dir, op_id=op_id) != plan["pack_relocation"]:
            raise ValueError("Pack state changed; review a fresh relocation plan.")
        if "copy_has_python_registry" in plan:
            if pack_apply._exists(python_registry.registry_path(sys_dir)) != plan["copy_has_python_registry"]:
                raise ValueError("Python registry changed; review a fresh relocation plan.")
            if copy_install_id is not None:
                return pack_apply.prepare_copy_ownership(sys_dir, copy_install_id)
        return {}

    try:
        from core.pack_installed import _MAX_METADATA
        env_lock.settle_writer(sys_dir)
        # The estimate covers the planned records only; half the read cap leaves
        # room for step data added later and for records appended on resume.
        res =env_ops.execute(sys_dir, plan["kind"], plan["steps"], op_id=op_id, paths=paths,
                              initial_data={"spec": plan["spec"]},
                              prepare_once=prepare,
                              environment_lock=environment_lock,
                              journal_limit=_MAX_METADATA // 2 if copy_install_id is not None else None)
    except env_ops.JournalError as exc:
        return {"status": "failed", "operation": "repair", "detail": str(exc), "exit_code": 14}
    except (OSError, ValueError) as exc:
        return {"status": "failed", "operation": "repair", "detail": str(exc), "exit_code": 11}
    return _cli_result(res, mode="apply", sys_dir=sys_dir)


def repair_main(ctx: dict) -> dict:
    return _repair_engine_main(ctx, build_plan)


def relocate_main(ctx: dict) -> dict:
    def setup(p):
        p.add_argument("--from", dest="from_path")
    def plan_managed(*args, **kwargs):
        return build_plan(*args, relocate_managed=True, **kwargs)
    return _repair_engine_main(ctx, plan_managed, setup)


def update_env_main(ctx: dict, only: set[str]) -> dict:
    def setup(p):
        p.set_defaults(update_components=only)
        p.add_argument("--check", action="store_true")
        p.add_argument("--refresh", "-r", action="store_true")
        target = p.add_mutually_exclusive_group()
        target.add_argument("--to", dest="to_version")
        target.add_argument("--latest", action="store_true")
        p.add_argument("--all-packages", action="store_true")
        p.add_argument("--allow-major-runtime-upgrade", action="store_true")
        p.add_argument("--force", action="store_true")
        
    def update_plan(s, b, d, *, cli_args, seams, **kw):
        spec = []
        summary = []
        checked = True
        if "python" in only:
            pin = _python_pin(s)
            explicit = getattr(cli_args, "to_version", None)
            latest = cli_args.latest
            status = python_update_status(s, pin=pin, offline=cli_args.offline,
                                          refresh=cli_args.refresh, seams=seams,
                                          verify_minor=not bool(explicit))
            installed = status["installed"]
            discovery = status["discovery"]
            if not status["checked"]:
                checked = False
            readiness = status.get("readiness")
            if readiness and readiness.state == "unverifiable":
                checked = False
            if latest and (discovery.get("status") != "ok" or not re.fullmatch(
                    r"\d+\.\d+\.\d+", discovery.get("latest_version") or "")):
                raise ValueError("Python latest unavailable: " + (discovery.get("detail") or "discovery failed"))
            summary.extend(status["lines"][:1] if latest else status["lines"])
            target = discovery["latest_version"] if latest else explicit or status["patch"] or pin["version"]
            if not re.fullmatch(r"\d+\.\d+\.\d+", target or ""):
                raise ValueError("Python target must be X.Y.Z; provide --to or a valid runtimes.json pin.")
            if installed and not explicit:
                change = python_manager.classify_change(installed, target)
                if change == "downgrade" or (not latest and change in ("minor", "major")):
                    reason = ("latest target would downgrade" if latest else
                              "automatic target would downgrade or cross a minor; use --to or --latest")
                    summary.append(f"[i] Keeping Python {installed}; {reason} ({target}).")
                    target = installed
            url = pin["url"] if target == pin["version"] and pin["url"] else (
                f"https://www.python.org/ftp/python/{target}/python-{target}-embed-amd64.zip")
            sha = pin["sha256"] if target == pin["version"] else None
            had_venv = (Path(s) / "env" / "venv" / "Scripts" / "python.exe").is_file()
            change = python_manager.classify_change(installed, target)
            if change in ("downgrade", "major") and not getattr(cli_args, "allow_major_runtime_upgrade", False):
                raise ValueError(f"Blocked {change} update {installed} -> {target}: pass --allow-major-runtime-upgrade and --yes.")
            # Reuse advice readiness to refuse before execution. Applied swaps
            # also pass the target-interpreter restore preflight under the lock.
            if installed and installed.split(".")[:2] != target.split(".")[:2]:
                readiness = status["readiness"]
                if readiness is None or readiness.target != target or readiness.url != url:
                    readiness = _minor_readiness(Path(s), target, url,
                                                 offline=cli_args.offline, seams=seams)
                if readiness.state == "unverifiable":
                    checked = False
                if readiness.state != "ok":
                    message = f"Python minor pre-flight {readiness.state}: {readiness.reason}"
                    if not cli_args.force:
                        raise PythonReadinessError(readiness)
                    summary.append("[Warning] --force overrides: " + message)
            if change == "same" and not getattr(cli_args, "force", False):
                summary.append(f"Python already at {target}")
            else:
                spec.append({
                    "name": "update-python", "group": "A", "kind": "python",
                    "params": {"target_version": target, "url": url, "sha256": sha,
                               "allow_downgrade": change == "downgrade", "allow_major": change == "major",
                               "offline": getattr(cli_args, "offline", False), "force": cli_args.force,
                               "installed": installed, "had_venv": had_venv},
                })
                if not sha:
                    summary.append("[Warning] downloaded over HTTPS from python.org; no pinned SHA-256")
                summary.append(f"Update python {installed or 'none'} -> {target} ({change})")

        if "venv" in only:
            spec.append({
                "name": "repair-venv", "group": "A", "kind": "venv", 
                "params": {"allow_rebuild": True, "findings": d.get("findings", [])}
            })
            summary.append("Refresh venv")
            
        if "packages" in only:
            spec.append({
                "name": "upgrade-packages", "group": "A", "kind": "packages",
                "params": {"all_packages": getattr(cli_args, "all_packages", False)}
            })
            summary.append("Upgrade packages")
            
        steps = steps_from_spec(s, b, spec, **seams)
        return {"steps": steps, "spec": spec, "summary": summary, "kind": "update", "checked": checked}
        
    return _repair_engine_main(ctx, update_plan, setup)
