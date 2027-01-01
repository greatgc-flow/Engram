"""Measured tool update discovery for _sys/runtimes.json.

Default discovery is read-only. With --propose-diff it writes proposal artifacts
under _archive/tool-updates/. With --apply it applies one previously generated
proposal after base_sha256 validation and explicit confirmation.
"""
from __future__ import annotations

import argparse
import copy
import difflib
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

_CHECKS_DIR = Path(__file__).parent
_SYS_DIR = _CHECKS_DIR.parent
_PORTABLE_ROOT = _SYS_DIR.parent

sys.path.insert(0, str(_SYS_DIR / "core"))
from root import bootstrap_root_package  # noqa: E402
bootstrap_root_package(_SYS_DIR)

import version_resolver  # noqa: E402

RUNTIMES_PATH = _SYS_DIR / "runtimes.json"
from _sys.core import provisioner, state_paths
ARCHIVE_ROOT = state_paths.proposals_dir(_SYS_DIR)
DISCOVERY_CACHE_PATH = state_paths.discovery_cache(_SYS_DIR)
RETENTION_KEEP = 20

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_INVALID_PROPOSAL = 2
EXIT_CONFIRMATION_REQUIRED = 3
EXIT_INSTALL_FAILED = 4


# WIRING-EXEMPT: EXPORTED_API reason="Called by tools/refresh_runtime_defaults.py outside the production scanner prefixes."
def discover_release_runtime(name: str, config: dict) -> dict:
    """Uncached shipped-default discovery, independent of installed-user policy."""
    result = version_resolver.resolve_latest(
        tool_name=name, provider=config["discovery_provider"],
        current_version=config["version"], discovery_id=config["discovery_id"],
        asset_pattern=config.get("asset_pattern"), force_refresh=True,
    )
    if name == "python" and result.get("status") == "ok":
        version = result["latest_version"]
        result["url"] = f"https://www.python.org/ftp/python/{version}/python-{version}-embed-amd64.zip"
    return result


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%SZ")


def _read_json(path: Path) -> dict[str, Any]:
    return _parse_json(path, path.read_bytes())


def _parse_json(path: Path, raw: bytes) -> dict[str, Any]:
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return data


def _declaration_before(path: Path, *, optional=False):
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        source = path.parent / "defaults" / path.name
        try:
            raw = source.read_bytes()
        except FileNotFoundError:
            if not optional:
                raise
            return None, {}, False
        return raw, _parse_json(source, raw), False
    return raw, _parse_json(path, raw), True


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=4) + "\n", encoding="utf-8")


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    try:
        _write_json(tmp, data)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _display_path(path: Path) -> str:
    try:
        return str(path.relative_to(_PORTABLE_ROOT))
    except ValueError:
        return str(path)


def _versions_equal(a: str, b: str) -> bool:
    def norm(v: str) -> str:
        v = str(v).strip()
        return v[1:] if v.startswith("v") and len(v) > 1 else v
    return norm(a) == norm(b)


CATALOG_PATH = _SYS_DIR / provisioner.TOOL_CATALOG_FILENAME


def normalize_only_list(only: Sequence[str] | None) -> list[str] | None:
    if only is None:
        return None
    result: list[str] = []
    for item in only:
        for part in item.split(","):
            part = part.strip()
            if part and part not in result:
                result.append(part)
    return result


def _iter_discoverable_entries(runtimes: dict[str, Any], only: list[str] | None = None):
    for section in ("tools", "runtimes"):
        entries = runtimes.get(section, {})
        if not isinstance(entries, dict):
            continue
        for name, cfg in entries.items():
            if not isinstance(cfg, dict):
                continue
            if only is not None and name not in only:
                continue
            provider = cfg.get("discovery_provider")
            if not provider or provider == "manual":
                yield section, name, cfg, None, None, "no discovery_provider" if not provider else "manual"
                continue
            discovery_id = cfg.get("discovery_id")
            if not discovery_id:
                yield section, name, cfg, None, "missing discovery_id", None
                continue
            yield section, name, cfg, str(provider), None, None

    catalog_lookup = RUNTIMES_PATH.parent / provisioner.TOOL_CATALOG_FILENAME
    if not catalog_lookup.exists() and RUNTIMES_PATH.parent == _SYS_DIR:
        catalog_lookup = _SYS_DIR / "defaults" / provisioner.TOOL_CATALOG_FILENAME
    catalog = provisioner.load_json_with_fallback(catalog_lookup)
    for tool in catalog.get("tools", []):
        if not isinstance(tool, dict):
            continue
        name = tool.get("tool_id")
        if not name or name in runtimes.get("tools", {}):
            continue
        aliases = tool.get("aliases", [])
        if only is not None and name not in only and not any(a in only for a in aliases):
            continue
        u_cfg = tool.get("update", {})
        if name in ("claude", "codex", "agy"):
            yield "catalog", name, tool, None, None, "manual"
            continue
        if u_cfg.get("mechanism") == "self_update":
            continue
        source = tool.get("source", {})
        provider = source.get("discovery_provider")
        discovery_id = source.get("discovery_id")
        cfg = {
            "version": tool.get("version", ""),
            "discovery_provider": provider,
            "discovery_id": discovery_id,
            "url": source.get("url"),
        }
        if not provider or provider == "manual":
            yield "catalog", name, cfg, None, None, "no discovery_provider" if not provider else "manual"
            continue
        if not discovery_id:
            yield "catalog", name, cfg, None, "missing discovery_id", None
            continue
        yield "catalog", name, cfg, str(provider), None, None



def _update_entry_from_discovery(entry: dict[str, Any], discovery: dict[str, Any]) -> None:
    latest = discovery.get("latest_version")
    if latest:
        entry["version"] = latest
    if discovery.get("url"):
        entry["url"] = discovery["url"]

    algo = discovery.get("checksum_algo")
    value = discovery.get("checksum_value")
    if algo and value and algo in {"sha256", "sha512", "sha3_256"}:
        for old_algo in ("sha256", "sha512", "sha3_256"):
            entry.pop(old_algo, None)
        entry[algo] = value


def discover_updates(
    only: Sequence[str] | None = None,
    allow_major_runtime_upgrade: bool = False,
    force_refresh: bool = False,
    ttl_seconds: int = version_resolver.DEFAULT_CACHE_TTL_SECONDS,
    root: Path | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    runtimes_path = RUNTIMES_PATH if root is None else root / "runtimes.json"
    catalog_path = CATALOG_PATH if root is None else root / provisioner.TOOL_CATALOG_FILENAME
    runtime_bytes, runtimes, _ = _declaration_before(runtimes_path)
    catalog_bytes, catalog, _ = _declaration_before(catalog_path, optional=True)
    assert runtime_bytes is not None
    base_sha = hashlib.sha256(runtime_bytes).hexdigest()
    catalog_base_sha = hashlib.sha256(catalog_bytes).hexdigest() if catalog_bytes is not None else None
    proposed = copy.deepcopy(runtimes)
    proposed_catalog = copy.deepcopy(catalog)

    payload: dict[str, Any] = {
        "artifact_dir": None,
        "base_sha256": base_sha,
        "catalog_base_sha256": catalog_base_sha,
        "updates_discovered": [],
        "up_to_date": [],
        "rate_limited": [],
        "errors": [],
        "not_checked": [],
        "notices": [],
    }

    normalized_only = normalize_only_list(only)
    if normalized_only is not None:
        valid_names: set[str] = {"engram", "core"}
        for s in ("runtimes", "tools"):
            valid_names.update(runtimes.get(s, {}).keys())
        for tool in catalog.get("tools", []):
            if isinstance(tool, dict):
                tid = tool.get("tool_id")
                if tid:
                    valid_names.add(tid)
                for alias in tool.get("aliases", []):
                    valid_names.add(alias)
        unknown = [n for n in normalized_only if n not in valid_names]
        if unknown:
            payload["errors"].append({
                "error": f"Unknown component in --only: {', '.join(unknown)}",
                "unknown_components": unknown,
            })
            return payload, runtimes, proposed, catalog, proposed_catalog

    for section, name, cfg, provider, config_error, not_checked_reason in _iter_discoverable_entries(runtimes, normalized_only):
        if not_checked_reason:
            payload["not_checked"].append({
                "component": name,
                "section": section,
                "reason": not_checked_reason
            })
            continue

        if config_error:
            payload["errors"].append({"tool": name, "error": config_error})
            continue

        current_version = str(cfg.get("version", ""))
        resolve_kwargs: dict[str, Any] = {
            "tool_name": name,
            "provider": str(provider),
            "current_version": current_version,
            "discovery_id": str(cfg.get("discovery_id")),
            "cache_path": DISCOVERY_CACHE_PATH if root is None else state_paths.discovery_cache(root),
            "force_refresh": force_refresh,
            "ttl_seconds": ttl_seconds,
        }
        if cfg.get("asset_pattern"):
            resolve_kwargs["asset_pattern"] = cfg.get("asset_pattern")

        try:
            discovery = version_resolver.resolve_latest(**resolve_kwargs)
        except TypeError:
            clean_kwargs = {k: v for k, v in resolve_kwargs.items() if k not in ("asset_pattern", "force_refresh", "ttl_seconds")}
            discovery = version_resolver.resolve_latest(**clean_kwargs)

        if name == "python":
            from core import repair
            status = repair.python_update_status(runtimes_path.parent, pin={
                "version": current_version, "url": cfg.get("url", ""), "sha256": cfg.get("sha256")},
                discovery=discovery)
            payload["python_status"] = status
            if status["installed"] and discovery.get("status") != "ok":
                payload.setdefault("could_not_check", []).append({
                    "component": name, "error_type": discovery.get("error_type", "unavailable"),
                    "detail": discovery.get("detail", "Python discovery failed"),
                })
            continue

        status = discovery.get("status")
        if status == "discovery_unavailable":
            payload["rate_limited"].append(name)
            continue
        if status != "ok":
            payload["errors"].append({
                "tool": name,
                "status": status,
                "error_type": discovery.get("error_type"),
                "detail": discovery.get("detail"),
            })
            continue

        latest_version = str(discovery.get("latest_version", ""))
        if not latest_version:
            payload["errors"].append({"tool": name, "error": "discovery result missing latest_version"})
            continue

        if _versions_equal(current_version, latest_version):
            payload["up_to_date"].append(name)
            continue

        if discovery.get("detail") == "notice_only":
            payload["notices"].append({
                "component": name, "section": section, "current_version": current_version,
                "latest_version": latest_version, "detail": discovery.get("detail"),
            })
            continue

        if name == "nodejs":
            def _parse_major(v: str) -> int | None:
                try:
                    return int(v.lstrip("v").split(".")[0])
                except Exception:
                    return None
            curr_maj = _parse_major(current_version)
            latest_maj = _parse_major(latest_version)
            if curr_maj is not None and latest_maj is not None and latest_maj > curr_maj:
                if not allow_major_runtime_upgrade:
                    payload["notices"].append({
                        "component": name,
                        "section": section,
                        "current_version": current_version,
                        "latest_version": latest_version,
                        "detail": (
                            f"Node.js major upgrade {current_version} -> {latest_version} requires explicit opt-in: "
                            "rerun with --allow-major-runtime-upgrade to proceed."
                        ),
                    })
                    continue

        # A pinned artifact must never inherit the previous artifact's hash or
        # silently fall back to computed TLS trust when discovery lacks a digest.
        if any(cfg.get(a) for a in ("sha256", "sha512", "sha3_256")) and not (
            discovery.get("checksum_algo") in {"sha256", "sha512", "sha3_256"}
            and discovery.get("checksum_value")
        ):
            payload["errors"].append({"tool": name, "error": "pinned update missing checksum"})
            continue

        update = {
            "tool": name,
            "section": section,
            "current_version": current_version,
            "latest_version": latest_version,
            "url": discovery.get("url"),
            "checksum_algo": discovery.get("checksum_algo"),
            "checksum_value": discovery.get("checksum_value"),
        }
        payload["updates_discovered"].append(update)
        if section in proposed and name in proposed[section]:
            _update_entry_from_discovery(proposed[section][name], discovery)
        elif section == "catalog":
            for i, tool in enumerate(proposed_catalog.get("tools", [])):
                if isinstance(tool, dict) and tool.get("tool_id") == name:
                    tool["version"] = latest_version
                    if "source" in tool and isinstance(tool["source"], dict):
                        if discovery.get("url"):
                            tool["source"]["url"] = discovery.get("url")
                        algo = discovery.get("checksum_algo")
                        value = discovery.get("checksum_value")
                        if algo and value and algo in {"sha256", "sha512", "sha3_256"}:
                            if "digest" in tool["source"]:
                                existing_digest = tool["source"]["digest"]
                                if isinstance(existing_digest, str) and existing_digest.startswith(f"{algo}:"):
                                    tool["source"]["digest"] = f"{algo}:{value}"

    return payload, runtimes, proposed, catalog, proposed_catalog



def prune_tool_update_archives(archive_root: Path = ARCHIVE_ROOT, keep: int = RETENTION_KEEP) -> None:
    if keep < 1 or not archive_root.exists():
        return
    dirs = [p for p in archive_root.iterdir() if p.is_dir()]
    dirs.sort(key=lambda p: p.name, reverse=True)
    for old in dirs[keep:]:
        shutil.rmtree(old, ignore_errors=True)


def _proposal_digest(payload, proposed, proposed_catalog):
    from core.apps_plan import digest

    return digest([{key: value for key, value in payload.items() if key != "proposal_digest"},
                   proposed, proposed_catalog])


def write_proposal_artifacts(payload: dict[str, Any], runtimes: dict[str, Any], proposed: dict[str, Any], catalog: dict[str, Any], proposed_catalog: dict[str, Any]) -> Path:
    from core import consumers

    changes_declarations = runtimes != proposed or catalog != proposed_catalog
    if changes_declarations:
        root = RUNTIMES_PATH.parent
        payload["writer_review"], _ = consumers.guarded(
            root, lambda: _declaration_copies(root, runtimes, proposed, catalog, proposed_catalog),
            observe_only=True,
        )
    artifact_dir = ARCHIVE_ROOT / _utc_stamp()
    suffix = 1
    while artifact_dir.exists():
        artifact_dir = ARCHIVE_ROOT / f"{_utc_stamp()}-{suffix}"
        suffix += 1
    artifact_dir.mkdir(parents=True, exist_ok=False)

    payload["artifact_dir"] = _display_path(artifact_dir)
    if changes_declarations:
        payload["proposal_digest"] = _proposal_digest(payload, proposed, proposed_catalog)
    proposal_path = artifact_dir / "proposal.json"
    proposed_path = artifact_dir / "runtimes.proposed.json"
    diff_path = artifact_dir / "runtimes.diff"
    catalog_proposed_path = artifact_dir / "tool-catalog.proposed.json"
    catalog_diff_path = artifact_dir / "tool-catalog.diff"

    _write_json(proposal_path, payload)
    _write_json(proposed_path, proposed)
    if proposed_catalog:
        _write_json(catalog_proposed_path, proposed_catalog)

    current_text = json.dumps(runtimes, ensure_ascii=False, indent=4).splitlines(keepends=True)
    proposed_text = json.dumps(proposed, ensure_ascii=False, indent=4).splitlines(keepends=True)
    diff = difflib.unified_diff(
        current_text,
        proposed_text,
        fromfile=str(RUNTIMES_PATH),
        tofile=str(proposed_path),
    )
    diff_path.write_text("".join(diff), encoding="utf-8")

    if catalog and proposed_catalog:
        catalog_current_text = json.dumps(catalog, ensure_ascii=False, indent=4).splitlines(keepends=True)
        catalog_proposed_text = json.dumps(proposed_catalog, ensure_ascii=False, indent=4).splitlines(keepends=True)
        catalog_diff = difflib.unified_diff(
            catalog_current_text,
            catalog_proposed_text,
            fromfile=str(CATALOG_PATH),
            tofile=str(catalog_proposed_path),
        )
        catalog_diff_path.write_text("".join(catalog_diff), encoding="utf-8")

    prune_tool_update_archives()
    return artifact_dir


def verify_proposal_still_valid(artifact_dir: str | Path, *, proposal: dict[str, Any] | None = None) -> bool:
    try:
        if proposal is None:
            proposal = _read_json(Path(artifact_dir) / "proposal.json")
        _approved_before(proposal)
    except (OSError, ValueError):
        return False
    return True


def _approved_before(proposal):
    runtimes = _declaration_before(RUNTIMES_PATH)
    catalog = _declaration_before(CATALOG_PATH, optional=True)
    runtime_bytes, catalog_bytes = runtimes[0], catalog[0]
    if runtime_bytes is None or hashlib.sha256(runtime_bytes).hexdigest() != proposal.get("base_sha256"):
        raise ValueError("stale proposal: current runtimes.json sha256 does not match proposal base_sha256")
    expected = proposal.get("catalog_base_sha256")
    if expected is not None and (catalog_bytes is None or hashlib.sha256(catalog_bytes).hexdigest() != expected):
        raise ValueError("stale proposal: current catalogue sha256 does not match proposal catalog_base_sha256")
    return runtimes, catalog


def _resolve_artifact_dir_under_archive(artifact_dir: str | Path) -> Path:
    archive_root = ARCHIVE_ROOT.resolve()
    candidate = Path(artifact_dir)
    candidates = [candidate]
    if not candidate.is_absolute():
        candidates.append(_PORTABLE_ROOT / candidate)

    for item in candidates:
        resolved = item.resolve()
        try:
            resolved.relative_to(archive_root)
            return resolved
        except ValueError:
            continue
    raise ValueError(f"artifact_dir must be under {archive_root}")


def _planned_changes(proposal: dict[str, Any]) -> list[str]:
    changes = []
    for update in proposal.get("updates_discovered", []):
        if not isinstance(update, dict):
            continue
        tool = update.get("tool", "?")
        current = update.get("current_version", "?")
        latest = update.get("latest_version", "?")
        changes.append(f"{tool}: {current} -> {latest}")
    return changes


def _run_install_step() -> subprocess.CompletedProcess:
    return subprocess.run(
        [rf".\{_SYS_DIR.name}\core\bootstrap.bat", "--skip-update"],
        cwd=str(_PORTABLE_ROOT),
        capture_output=True,
        text=True,
    )


def _declaration_copies(root, before, after, old_catalog, new_catalog, *, repairs=()):
    targets, npm_targets, locations = {}, {}, {}
    npm_names = set()
    replaces_node = False
    for kind, old, new in [
        ("runtime", before.get("runtimes", {}), after.get("runtimes", {})),
        ("tool", before.get("tools", {}), after.get("tools", {})),
        ("peer", {row["tool_id"]: row for row in old_catalog.get("tools", ())},
                 {row["tool_id"]: row for row in new_catalog.get("tools", ())}),
    ]:
        for name in sorted(old.keys() | new.keys()):
            previous, target = old.get(name, {}), new.get(name, {})
            repair = f"{'tool' if kind == 'peer' else kind}/{name}" in repairs
            if (previous == target and not repair) or (kind == "runtime" and name == "python"):
                continue
            replaces_node |= kind == "runtime" and name == "nodejs"
            for index, config in enumerate((previous, target)):
                if config:
                    pkg = provisioner.npm_peer_package(config)
                    key = f"npm:{pkg}@npm" if pkg else f"provisioner:{name}@shared"
                    versions = (npm_targets if pkg else targets).setdefault(key, [None, None])
                    folder, names = provisioner.declaration_location(root, kind, name, config)
                    receipt_dir = root / "tools" / name if pkg else folder
                    versions[index] = (provisioner._receipt_version(receipt_dir / ".install_manifest.json")
                                       if repair and index == 0 else config.get("version"))
                    if pkg:
                        npm_names.update(names)
                    else:
                        locations.setdefault((key, folder), set()).update(names)
    groups = [((key,), (folder,), tuple(sorted(names))) for (key, folder), names in locations.items()
              if provisioner.has_installation_files(folder)]
    if npm_targets or replaces_node:
        for neighbor, versions in provisioner._npm_write_set(root, include_bundled=replaces_node).items():
            npm_targets.setdefault(neighbor, list(versions))
        targets.update(npm_targets)
        if replaces_node:
            node_key = "provisioner:nodejs@shared"
            npm_targets = {node_key: targets[node_key], **npm_targets}
        groups.extend(provisioner._npm_groups(root, npm_targets, next(iter(npm_targets)), sorted(npm_names)))
    return targets, groups


def _restore_selection(published, previous, names, *, catalogue=False):
    """Restore selected entries from this transaction's before-image."""
    catalogue_entries = {}
    if catalogue:
        old = {row["tool_id"]: row for row in previous.get("tools", ())}
        catalogue_entries = {row["tool_id"]: row for row in published.get("tools", ())}
        sections = [(old, catalogue_entries)]
    else:
        published = {**published, **{key: dict(published[key]) for key in ("runtimes", "tools") if key in published}}
        sections = [(previous.get(key, {}), published[key]) for key in ("runtimes", "tools") if key in published]
    reverted = set()
    for old, new in sections:
        for name in names:
            if old.get(name) == new.get(name):
                continue
            if name in old:
                new[name] = old[name]
            else:
                new.pop(name, None)
            reverted.add(name)
    return ({**published, "tools": list(catalogue_entries.values())} if catalogue else published), reverted


def apply_proposal(
    artifact_dir: str | Path,
    *,
    yes: bool = False,
    install: bool = False,
    reconcile=None,
    approved_digest: str | None = None,
) -> tuple[int, dict[str, Any]]:
    result: dict[str, Any] = {
        "artifact_dir": str(artifact_dir),
        "applied": False,
        "install_requested": bool(install),
        "install_succeeded": None,
        "planned_changes": [],
        "errors": [],
    }

    try:
        resolved_dir = _resolve_artifact_dir_under_archive(artifact_dir)
    except (OSError, ValueError) as exc:
        result["errors"].append(f"path rejected: {exc}")
        return EXIT_INVALID_PROPOSAL, result

    result["artifact_dir"] = _display_path(resolved_dir)
    proposal_path = resolved_dir / "proposal.json"
    proposed_path = resolved_dir / "runtimes.proposed.json"
    backup_path = resolved_dir / "runtimes.json.bak"

    try:
        proposal = _read_json(proposal_path)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        result["errors"].append(f"invalid proposal.json: {exc}")
        return EXIT_INVALID_PROPOSAL, result

    result["planned_changes"] = _planned_changes(proposal)

    try:
        proposed = _read_json(proposed_path)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        result["errors"].append(f"invalid runtimes.proposed.json: {exc}")
        return EXIT_INVALID_PROPOSAL, result

    catalog_proposed_path = resolved_dir / "tool-catalog.proposed.json"
    catalog_backup_path = resolved_dir / "tool-catalog.v1.json.bak"

    has_catalog_update = proposal.get("catalog_base_sha256") is not None and catalog_proposed_path.exists()
    proposed_catalog: dict[str, Any] = {}
    
    if has_catalog_update:
        try:
            proposed_catalog = _read_json(catalog_proposed_path)
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            result["errors"].append(f"invalid tool-catalog.proposed.json: {exc}")
            return EXIT_INVALID_PROPOSAL, result

    saved_digest = proposal.get("proposal_digest")
    review = proposal.get("writer_review")
    if saved_digest is None and review is None and approved_digest is None:
        review = {"targets": {}, "consumers": []}
    elif (not isinstance(review, dict) or not isinstance(review.get("consumers"), list)
            or not isinstance(review.get("targets"), dict)
            or saved_digest != _proposal_digest(proposal, proposed, proposed_catalog)
            or (approved_digest is not None and approved_digest != saved_digest)):
        result["errors"].append("Stale or modified proposal. Generate a fresh preview.")
        return EXIT_INVALID_PROPOSAL, result
    if saved_digest is not None:
        result.update(proposal_digest=saved_digest, consumers=review["consumers"])

    if not yes:
        if not verify_proposal_still_valid(resolved_dir, proposal=proposal):
            result["errors"].append("stale proposal: current runtimes.json sha256 does not match proposal base_sha256")
            return EXIT_INVALID_PROPOSAL, result
        result["confirmation_required"] = True
        return EXIT_CONFIRMATION_REQUIRED, result

    from core import consumers, env_ops
    from core.registrar import _atomic_write_bytes

    try:
        with consumers.writer(RUNTIMES_PATH.parent, env_ops.new_op_id("apply-declarations")):
            try:
                runtimes, catalog = _approved_before(proposal)
            except (OSError, ValueError) as exc:
                result["errors"].append(str(exc))
                return EXIT_INVALID_PROPOSAL, result
            root = RUNTIMES_PATH.parent
            previous, previous_catalog = runtimes[1], catalog[1] if has_catalog_update else {}

            def copies():
                if saved_digest is None and (previous != proposed or previous_catalog != proposed_catalog):
                    raise consumers.Refused("Proposal has no declaration approval. Generate a fresh preview.")
                return _declaration_copies(root, previous, proposed, previous_catalog, proposed_catalog)

            verified = False
            written = []
            declarations = [(RUNTIMES_PATH, proposed, backup_path, runtimes)]
            if has_catalog_update:
                declarations.append((CATALOG_PATH, proposed_catalog, catalog_backup_path, catalog))

            def publish():
                for _, _, backup, (raw, _, _) in declarations:
                    if raw is not None:
                        backup.write_bytes(raw)
                for path, data, _, before in declarations:
                    try:
                        _atomic_write_json(path, data)
                    except OSError as exc:
                        if path == CATALOG_PATH:
                            raise OSError(f"catalog apply failed, reverted runtimes.json: {exc}") from exc
                        raise
                    written.append((path, before))

            def verify(_):
                nonlocal verified
                if any(_read_json(path) != data for path, data, _, _ in declarations):
                    raise ValueError("Could not verify published declarations")
                verified = True
                if reconcile is not None and (names := reconcile()):
                    print(f"\nReverting {len(names)} failed/deferred component(s)...")
                    reverted = set()
                    for path, data, _, (_, previous, _) in declarations:
                        current = _read_json(path)
                        restored, changed = _restore_selection(data, previous, names, catalogue=path == CATALOG_PATH)
                        if changed:
                            if current != data:
                                raise ValueError(f"Cannot restore changed declaration {path.name}")
                            _atomic_write_json(path, restored)
                            reverted.update(changed)
                    result["reverted"] = sorted(reverted)

            def restore():
                if verified:
                    return
                for path, (raw, _, was_live) in reversed(written):
                    if was_live and raw is not None:
                        _atomic_write_bytes(path, raw)
                    else:
                        path.unlink(missing_ok=True)

            consumers.guarded(root, copies, publish, approved=review, verify=verify, restore=restore)
            result["applied"] = True
            result["backup_path"] = _display_path(backup_path)
            if has_catalog_update:
                result["catalog_backup_path"] = _display_path(catalog_backup_path)
    except consumers.Refused as exc:
        names = [row["tool"] for row in proposal.get("updates_discovered", ()) if isinstance(row, dict) and "tool" in row]
        selected = exc.key.split(":", 1)[1].rsplit("@", 1)[0] if exc.key else None
        refused = selected or next(iter(names), None)
        result.update(completed=[], refused=refused, untouched=[name for name in names if name != refused])
        result["errors"].append(f"apply failed: {exc}")
        return EXIT_ERROR, result
    except consumers.LOCK_ERRORS as exc:
        result["errors"].append(f"apply failed: {exc}")
        return EXIT_ERROR, result

    if install:
        try:
            cp = _run_install_step()
        except OSError as exc:
            result["install_succeeded"] = False
            result["install_error"] = str(exc)
            return EXIT_INSTALL_FAILED, result

        result["install_returncode"] = cp.returncode
        result["install_stdout"] = cp.stdout
        result["install_stderr"] = cp.stderr
        result["install_succeeded"] = cp.returncode == 0
        if cp.returncode != 0:
            return EXIT_INSTALL_FAILED, result

    return EXIT_OK, result


def run(
    *,
    propose_diff: bool = False,
    only: Sequence[str] | None = None,
    allow_major_runtime_upgrade: bool = False,
    force_refresh: bool = False,
    ttl_seconds: int = version_resolver.DEFAULT_CACHE_TTL_SECONDS,
) -> dict[str, Any]:
    payload, runtimes, proposed, catalog, proposed_catalog = discover_updates(
        only=only,
        allow_major_runtime_upgrade=allow_major_runtime_upgrade,
        force_refresh=force_refresh,
        ttl_seconds=ttl_seconds,
    )
    if propose_diff:
        write_proposal_artifacts(payload, runtimes, proposed, catalog, proposed_catalog)
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Measured update discovery for _sys/runtimes.json")
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    parser.add_argument("--propose-diff", action="store_true", help="write read-only proposal artifacts")
    parser.add_argument("--apply", metavar="ARTIFACT_DIR", help="apply a previously generated proposal")
    parser.add_argument("--yes", action="store_true", help="confirm --apply mutation")
    parser.add_argument("--install", action="store_true", help="run _sys/core/bootstrap.bat --skip-update after successful --apply --yes")
    parser.add_argument("--refresh", "-r", action="store_true", help="bypass discovery cache and force fresh network check")
    parser.add_argument("--only", nargs="+", help="filter discovery to specific tools")
    args = parser.parse_args(argv)

    if args.install and not args.apply:
        print(json.dumps({"errors": ["--install requires --apply"]}, ensure_ascii=False, indent=2))
        return EXIT_ERROR
    if args.yes and not args.apply:
        print(json.dumps({"errors": ["--yes requires --apply"]}, ensure_ascii=False, indent=2))
        return EXIT_ERROR
    if args.apply and args.propose_diff:
        print(json.dumps({"errors": ["--apply cannot be combined with --propose-diff"]}, ensure_ascii=False, indent=2))
        return EXIT_ERROR

    if args.apply:
        code, payload = apply_proposal(args.apply, yes=args.yes, install=args.install)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return code

    try:
        run_kwargs: dict[str, Any] = {"propose_diff": args.propose_diff, "only": args.only}
        if args.refresh:
            run_kwargs["force_refresh"] = True
        try:
            payload = run(**run_kwargs)
        except TypeError:
            run_kwargs.pop("force_refresh", None)
            payload = run(**run_kwargs)
    except Exception as exc:
        payload = {
            "artifact_dir": None,
            "base_sha256": None,
            "updates_discovered": [],
            "up_to_date": [],
            "rate_limited": [],
            "errors": [{"error": str(exc)}],
            "not_checked": [],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return EXIT_ERROR

    if args.json or args.propose_diff:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"[tool-updates] updates: {len(payload['updates_discovered'])}")
        print(f"[tool-updates] up-to-date: {len(payload['up_to_date'])}")
        print(f"[tool-updates] rate-limited: {len(payload['rate_limited'])}")
        print(f"[tool-updates] not-checked: {len(payload['not_checked'])}")
        print(f"[tool-updates] errors: {len(payload['errors'])}")

    if payload["errors"]:
        if any("unknown_components" in err for err in payload["errors"]):
            return EXIT_INVALID_PROPOSAL
        return EXIT_ERROR
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
