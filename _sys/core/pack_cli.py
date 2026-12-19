"""Public commands for the core-shipped pack catalog."""
from datetime import datetime, timezone
import json
from pathlib import Path
from subprocess import TimeoutExpired
import sys

from core import cli_help, env_ops, pack_apply, pack_install, pack_launch, pack_remove, python_cli
from core.pack_artifact import ensure_artifact, validate_artifact_source
from core.pack_installed import (_archive_members, _finding, _idle, _installed_reference, _registry, _registry_bytes, _release,
                                 _verify_owner)
from core.pack_update_catalog import _require, verify_shipped_catalog


def _list(root, as_json):
    journal = _idle(root)
    try:
        catalog = verify_shipped_catalog(root, now=datetime.now(timezone.utc))
    except FileNotFoundError as exc:
        raise ValueError("Shipped pack catalog or verifier is unavailable.") from exc
    raw = _registry_bytes(root)
    owner, installed = _registry(root, catalog, raw) if raw is not None else (None, {})
    records = []
    for (package, profile), reference in sorted(catalog.candidates.items()):
        row = installed.get(package)
        record = {"package": package, "profile": profile, "version": _release(root, reference).version,
                  "state": "absent", "installed_version": None}
        if row and row["profile"] == profile:
            _verify_owner(root, owner, row)
            _require(row["state"] != "PARTIAL", f"{package} requires recovery")
            if row["state"] == "DATA_RETAINED":
                record["state"] = "retained data"
            else:
                record["state"] = "installed"
                record["installed_version"] = _release(root, _installed_reference(row, catalog)).version
        records.append(record)
    _require(journal == _idle(root) and raw == _registry_bytes(root), "pack state changed during inspection")
    if as_json:
        print(json.dumps(records))
    else:
        for record in records:
            state = record["state"]
            if record["installed_version"]:
                state += " " + record["installed_version"]
            print(f"{record['package']}/{record['profile']} {record['version']}: {state}")
    return {"status": "success", "exit_code": 0}


def _confirm(label):
    if sys.stdin.isatty():
        try:
            return input(f"{label}? [y/N] ").strip().lower() in ("y", "yes")
        except EOFError:
            pass
    return False


def _patch(root, args):
    """Patch one installed Lite pack locally through the existing journal."""
    _idle(root)
    catalog = verify_shipped_catalog(root, now=datetime.now(timezone.utc))
    raw = _registry_bytes(root)
    _require(raw is not None, "no installed packs")
    owner, rows = _registry(root, catalog, raw)
    row = rows.get(args.name)
    _require(row is not None and row["profile"] == "lite", "installed Lite pack required")
    finding = _finding(root, owner, row, catalog, allow_download=False)
    if finding.state == "CURRENT":
        return {"exit_code": 0, "detail": finding.display()}
    _require(finding.state in ("PATCH_CANDIDATE", "ARTIFACT_UNVERIFIED"), finding.display())
    release = _release(root, catalog.candidates[args.name, "lite"])
    source = None
    if args.source is not None:
        source = validate_artifact_source(root, python_cli._caller_directory() / args.source)
        with source.open("rb") as stream:
            _archive_members(stream.read(release.artifact[1] + 1), release)
    else:
        _require(finding.state == "PATCH_CANDIDATE", "Supply the approved patch ZIP with --from PATH")
    label = f"Patch {args.name} {finding.installed} -> {release.version} from {source or 'verified cache'}"
    if args.dry_run:
        return {"exit_code": 0, "detail": "Would " + label}
    if not args.yes and not _confirm(label):
        return {"exit_code": 10, "detail": "Pack patch declined."}
    ensure_artifact(root, release, source=source, offline=True)
    finding = _finding(root, owner, row, catalog, allow_download=False)
    _require(finding.state == "PATCH_CANDIDATE", finding.display())
    (_, result), = pack_apply.apply(root, catalog, [finding], raw,
                                   now=datetime.now(timezone.utc), allow_download=False)
    if result.get("phase") == "COMMITTED":
        return {"exit_code": 0, "detail": f"Patched {args.name} to {release.version}"}
    return {"exit_code": result.get("exit_code", 1), "detail": result.get("detail") or "Pack patch failed"}


def run(ctx):
    parser = cli_help.CliParser("pack")
    actions = parser.add_subparsers(dest="action")
    actions.add_parser("list", verb="pack").add_argument("--json", action="store_true")
    install = actions.add_parser("install", verb="pack")
    install.add_argument("--from", dest="source", type=Path)
    install.add_argument("--offline", action="store_true")
    install.add_argument("--verify-only", action="store_true")
    patch = actions.add_parser("patch", verb="pack")
    patch.add_argument("--from", dest="source", type=Path)
    remove = actions.add_parser("remove", verb="pack")
    for action in (install, patch, remove):
        action.add_argument("name", choices=sorted(pack_launch.PACKS))
        action.add_argument("--yes", action="store_true")
        action.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(ctx["args"])
    if args.action is None:
        parser.error("an action is required")
    if args.action == "install" and args.verify_only and args.source is None:
        parser.error("--verify-only requires --from PATH")
    root = Path(ctx["sys_dir"])
    try:
        if args.action == "list":
            return _list(root, args.json)
        if args.action == "patch":
            result = _patch(root, args)
        elif args.action == "remove":
            result = pack_remove.remove(root, args.name, dry_run=args.dry_run, yes=args.yes,
                                        confirm=lambda name: _confirm(f"Remove {name} and retain its data"))
        else:
            source = python_cli._caller_directory() / args.source if args.source is not None else None
            result = pack_install.install(root, args.name, source,
                                          dry_run=args.dry_run, yes=args.yes,
                                          verify_only=args.verify_only, offline=args.offline,
                                          confirm=lambda label: _confirm(f"Install {label}"))
        if result["exit_code"]:
            return result | {"status": "failed"}
        print(result["detail"])
        return result | {"status": "success"}
    except (OSError, ValueError, TimeoutExpired, env_ops.JournalError) as exc:
        return {"status": "failed", "exit_code": 1, "detail": str(exc)}
