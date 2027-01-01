"""Command interface for managed package environments."""

import argparse
import json
import os
from pathlib import Path
import subprocess

from core import apps_environment_ops, apps_plan, apps_store, env_lock


def caller_path(value):
    if "://" in str(value):
        raise ValueError("Supply a local filesystem path.")
    return Path(os.path.abspath(Path(os.environ.get("ENGRAM_CALLER_CWD") or ".") / value))


def _print_review(review, target):
    changes = review["changes"]
    print("Added", ", ".join(f"{name} {new}" for name, (old, new) in changes.items()
                             if old is None and new is not None) or "none", sep=": ")
    print("Updated", ", ".join(f"{name} {old} -> {new}"
                               for name, (old, new) in changes.items() if old and new) or "none", sep=": ")
    print("Removed", ", ".join(f"{name} ({reason})" for name, reason in review["removed"].items()) or "none", sep=": ")
    print("Found by hand", ", ".join(
        f"{name} {old} -> {new}" if old else f"{name} {new} (added by hand)"
        for name, (old, new) in target.get("found_by_hand", {}).items()
    ) or "none", sep=": ")
    print("Requested", ", ".join(review["direct"].values()) or "none", sep=": ")


def launch(root, binding, args, cwd):
    scope, entry = binding.split(":", 1)
    with env_lock.guard(root, "apps-environment-launch", wait=2, settle_exchange=False):
        executable, command = apps_environment_ops.resolve_entry_point(root, scope, entry)
        scripts = executable.parent
        environ = os.environ.copy()
        environ["VIRTUAL_ENV"] = str(scripts.parent)
        environ["PATH"] = str(scripts) + os.pathsep + environ.get("PATH", os.defpath)
        environ.pop("PYTHONHOME", None)
        child = subprocess.Popen([str(executable), *command, *args], cwd=cwd, env=environ)
    return child.wait()

def run(root, args):
    parser = argparse.ArgumentParser(prog="engram apps environment", allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True, parser_class=argparse.ArgumentParser)
    preview = commands.add_parser("preview")
    preview.add_argument("scope")
    mode = preview.add_mutually_exclusive_group()
    mode.add_argument("--takeover", nargs="?", const="", metavar="VENV")
    mode.add_argument("--add", action="append", metavar="REQUIREMENT")
    mode.add_argument("--update", action="append", metavar="REQUIREMENT")
    mode.add_argument("--remove", action="append", metavar="PACKAGE", help="Remove named packages from main.")
    mode.add_argument("--rollback", metavar="GENERATION")
    mode.add_argument("--undo", action="store_true", help="Exchange main with its previous revision.")
    mode.add_argument("--restore-previous", action="store_true",
                      help="Resolve the previous main package set for the current Python.")
    mode.add_argument("--adopt", action="store_true", help="Review packages installed or updated with pip by hand.")
    preview.add_argument("--direct", action="append", metavar="INSTALLED_PACKAGE")
    preview.add_argument("--runtime", metavar="REVIEWED_PYTHON_HOME")
    preview.add_argument("--write-plan")
    preview.add_argument("--json", action="store_true", help="Show the npm inventory as JSON. "
                         "The preview checks launcher and target file presence. Whether they work is untested.")
    listing = commands.add_parser("list")
    listing.add_argument("scope")
    clean = commands.add_parser("clean-leftovers", description="Remove unreferenced generation, input and build folders.")
    clean.add_argument("scope")
    rebuild = commands.add_parser("rebuild", description="Preview rebuilding damaged embedded generations.")
    rebuild.add_argument("scope")
    rebuild.add_argument("--write-plan")
    for planner in (preview, rebuild):
        planner.add_argument("--index", metavar="WHEEL_DIRECTORY")
        planner.add_argument("--index-url", "--extra-index-url", "--extra-index", help=argparse.SUPPRESS)
        planner.add_argument("--wheel", action="append", default=[])
    discard = commands.add_parser("discard-preview", description="Delete one staging folder shown by list.")
    discard.add_argument("scope")
    discard.add_argument("folder")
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
    if selected.action == "preview" and selected.scope.casefold() == "npm":
        from core import apps_npm_preview

        if any(value is not None and value is not False and value != [] for key, value in vars(selected).items()
               if key not in {"action", "scope", "json"}):
            preview.error("The npm preview only accepts --json.")
        return apps_npm_preview.run(root, selected.json)
    if selected.action == "preview" and selected.json:
        preview.error("--json is available for the npm preview.")
    if selected.action in ("preview", "rebuild") and selected.index_url is not None:
        preview.error("Custom, credentialed and extra indexes are blocked. Use the default HTTPS index or --index.")
    if selected.action == "list":
        print(json.dumps(apps_environment_ops.managed_inventory(root, selected.scope)))
        return 0
    if selected.action == "clean-leftovers":
        import sys

        removed, kept = apps_environment_ops.clean_leftovers(root, selected.scope)
        for folder, reason in kept.items():
            print(f"Kept {folder}: {reason}", file=sys.stderr)
        print(json.dumps(removed))
        return 0
    if selected.action == "discard-preview":
        apps_environment_ops.discard_preview(root, selected.scope, selected.folder)
        return 0
    if selected.action == "retire":
        if not selected.apply:
            folder = apps_environment_ops.retirement_target(root, selected.scope, selected.generation)
            print("Review", folder.name, "for retirement. Repeat with --apply to rename it and keep its files.")
            return 0
        result = apps_environment_ops.retire_generation(root, selected.scope, selected.generation)
        print("Retired", result.name, "and kept its files.")
        return 0
    if selected.action == "preview":
        from core.main_venv import SCOPE

        main = selected.scope.casefold() == SCOPE
        if not main and not selected.write_plan:
            preview.error("Supply --write-plan for the independent scope.")
        if (selected.runtime or selected.direct) and selected.takeover is None:
            preview.error("--runtime and --direct require takeover")
        if (selected.rollback or selected.undo) and (selected.index or selected.wheel):
            preview.error("Rollback uses retained inputs. Omit --index and --wheel.")
        if not main and (selected.takeover == "" or selected.remove or selected.undo or selected.restore_previous):
            preview.error("Independent scopes require a takeover path and use generation rollback.")
        if main and selected.rollback and selected.rollback != "previous":
            preview.error("Main only retains its previous revision. Use --undo.")
        operation = next((name for name in ("add", "update", "remove", "adopt", "rollback", "restore_previous")
                          if getattr(selected, name)), None)
        if selected.takeover is not None:
            operation = "takeover"
        elif selected.undo:
            operation = "rollback"
        elif operation is None:
            if not main:
                preview.error("Choose an operation for the independent scope.")
            operation = "auto"
    else:
        operation = "rebuild"
    paths = {key: caller_path(value) if value is not None else None for key, value in (
        ("original", getattr(selected, "takeover", None) or None), ("index", selected.index),
        ("runtime", getattr(selected, "runtime", None)),
    )}
    envelope = apps_plan.resolve(None, {
        "kind": "apps-environment", "adapter": "pip", "scope": selected.scope, "operation": operation,
        **paths, "wheels": [caller_path(wheel) for wheel in selected.wheel],
        "requirements": (getattr(selected, "add", None) or getattr(selected, "update", None)
                         or getattr(selected, "remove", None) or []),
        "generation": getattr(selected, "rollback", None), "direct": getattr(selected, "direct", None),
    }, {"sys_dir": root})
    output = apps_environment_ops.absolute_plain(caller_path(
        selected.write_plan or apps_environment_ops.preview_filename(selected.scope),
    ))
    body = envelope["body"]
    if body["status"] == "BLOCKED":
        apps_environment_ops.write_plan(output, body)
        print("Preview blocked.", " ".join(body["notes"]))
        print(apps_environment_ops.preview_advice(operation))
        return 3
    digest = apps_environment_ops.write_plan(output, body)
    if operation != "rebuild":
        _print_review(body, body.get("target", {}))
    for number, review in body.get("reviews", {}).items():
        print(f"Generation {number}")
        _print_review(review, body.get("targets", {}).get(number, {}))
    print("Notes", " ".join(body["notes"]) or "none", sep=": ")
    if "main_before" in body:
        if body["main_previous"] is not None:
            print("After applying, preview an offline return with",
                  apps_environment_ops.preview_command(body["scope"], "--undo"))
    elif operation not in ("rollback", "rebuild"):
        print("After applying, preview an offline return with",
              apps_environment_ops.preview_command(selected.scope, "--rollback", "1"))
    print("Review the plan and its evidence before applying.")
    print(apps_environment_ops.format_command("engram", "apps", "apply", "--plan", str(output), "--approve", digest))
    return 0
