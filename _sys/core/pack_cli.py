"""Public commands for the core-shipped pack catalog."""
from datetime import datetime, timezone
import json
from pathlib import Path
from subprocess import TimeoutExpired
import sys

from core import cli_help, env_ops, pack_install, pack_launch, pack_remove, python_cli
from core.pack_installed import (_idle, _installed_reference, _registry, _registry_bytes, _release,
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


def run(ctx):
    parser = cli_help.CliParser("pack")
    actions = parser.add_subparsers(dest="action")
    actions.add_parser("list", verb="pack").add_argument("--json", action="store_true")
    install = actions.add_parser("install", verb="pack")
    install.add_argument("--from", dest="source", type=Path)
    install.add_argument("--offline", action="store_true")
    install.add_argument("--verify-only", action="store_true")
    remove = actions.add_parser("remove", verb="pack")
    for action in (install, remove):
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
        if args.action == "remove":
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
