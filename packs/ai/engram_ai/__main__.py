"""Inspect local AI providers and run explicit local generation."""
import argparse
import json
from importlib import metadata
from pathlib import Path

from .hindsight import check_dependencies
from . import ollama


def _check_hindsight(args):
    report = check_dependencies(args.base, args.venv)
    return report | {"scope": "dependencies", "database": "NOT_CHECKED", "round_trip": "NOT_CHECKED"}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="engram-ai", description=__doc__)
    try:
        version = metadata.version("engram-ai-pack")
    except metadata.PackageNotFoundError:
        version = "unknown"
    parser.add_argument("--version", action="version", version=f"%(prog)s {version}")
    commands = parser.add_subparsers(required=True, metavar="PROVIDER")
    hindsight = commands.add_parser("hindsight", help="inspect the local Hindsight provider")
    actions = hindsight.add_subparsers(required=True, metavar="ACTION")
    canonical = actions.add_parser("check-dependencies", help="qualify the pinned Windows Hindsight venv")
    legacy = commands.add_parser("hindsight-dependencies", help="compatibility form of hindsight check-dependencies")
    for probe in (canonical, legacy):
        probe.set_defaults(run=_check_hindsight)
        probe.add_argument("--base", type=Path, metavar="DIR", required=True,
                           help="base directory of the pinned CPython 3.14.11 x64 runtime")
        probe.add_argument("--venv", type=Path, metavar="DIR", required=True,
                           help="separate venv that is running this command")
    local = commands.add_parser("ollama", help="list installed models or generate local text")
    local.set_defaults(run=ollama.run)
    ollama.register(local)
    args = parser.parse_args(argv)
    try:
        receipt = args.run(args)
    except (OSError, ValueError, RuntimeError, ImportError) as exc:
        parser.exit(2, f"{exc}\n")
    print(json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
