"""Command interface for managed package environments."""

import argparse
import json
from pathlib import Path
import subprocess

from core import apps_environment_ops, apps_plan, env_lock


def launch(root, binding, args, cwd):
    scope, entry = binding.split(":", 1)
    with env_lock.guard(root, "apps-environment-launch"):
        executable, command = apps_environment_ops.resolve_entry_point(root, scope, entry)
        child = subprocess.Popen([str(executable), *command, *args], cwd=cwd)
    return child.wait()

def run(root, args):
    parser = argparse.ArgumentParser(prog="engram apps environment", allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True, parser_class=argparse.ArgumentParser)
    preview = commands.add_parser("preview")
    preview.add_argument("scope")
    mode = preview.add_mutually_exclusive_group(required=True)
    mode.add_argument("--takeover", type=Path, metavar="VENV")
    mode.add_argument("--add", action="append", metavar="REQUIREMENT")
    mode.add_argument("--update", action="append", metavar="REQUIREMENT")
    mode.add_argument("--rollback", metavar="GENERATION")
    preview.add_argument("--index", type=Path, metavar="WHEEL_DIRECTORY")
    preview.add_argument("--wheel", action="append", default=[], type=Path)
    preview.add_argument("--direct", action="append", metavar="INSTALLED_PACKAGE")
    preview.add_argument("--runtime", type=Path, metavar="REVIEWED_PYTHON_HOME")
    preview.add_argument("--write-plan", required=True, type=Path)
    listing = commands.add_parser("list")
    listing.add_argument("scope")
    retire = commands.add_parser(
        "retire",
        description=(
            "Rename a retained generation and keep all files. Finish using the folder first. "
            "On Windows an external runtime may hold no handle inside it. "
            "Handles opened with delete sharing may also allow the rename."
        ),
    )
    retire.add_argument("scope")
    retire.add_argument("generation")
    retire.add_argument("--apply", action="store_true")
    selected = parser.parse_args(args)
    if selected.action == "list":
        print(json.dumps(apps_environment_ops.managed_inventory(root, selected.scope)))
        return 0
    if selected.action == "retire":
        if not selected.apply:
            folder = apps_environment_ops.retirement_target(root, selected.scope, selected.generation)
            print("Review", folder.name, "for retirement. Repeat with --apply to rename it and keep its files.")
            return 0
        result = apps_environment_ops.retire_generation(root, selected.scope, selected.generation)
        print("Retired", result.name, "and kept its files.")
        return 0
    if (selected.runtime or selected.direct) and not selected.takeover:
        preview.error("--runtime and --direct require takeover")
    if selected.rollback and (selected.index or selected.wheel):
        preview.error("Rollback uses retained inputs. Omit --index and --wheel.")
    operation = next(name for name in ("takeover", "add", "update", "rollback") if getattr(selected, name))
    envelope = apps_plan.resolve(None, {
        "kind": "apps-environment", "adapter": "pip", "scope": selected.scope, "operation": operation,
        "original": selected.takeover, "index": selected.index, "runtime": selected.runtime,
        "wheels": selected.wheel, "requirements": selected.add or selected.update or [],
        "generation": selected.rollback, "direct": selected.direct,
    }, {"sys_dir": root})
    output = apps_environment_ops.absolute_plain(selected.write_plan)
    with output.open("x", encoding="utf-8") as stream:
        json.dump(envelope, stream, indent=2, ensure_ascii=True)
        stream.write("\n")
    if envelope["body"]["status"] == "BLOCKED":
        print("Preview blocked. Open the local plan for the reason and next action.")
        return 3
    print("Review the local plan, then pass its file and this approval digest to apps apply.")
    print(envelope["digest"])
    return 0
