"""Check consumer policy for the copies a writer is about to change."""

import os
import shlex
import sys
from pathlib import Path
from typing import NamedTuple

CONSUMERS = "data/state/tool-consumers.json"


class Target(NamedTuple):
    version: str | None
    aliases: tuple[str, ...] = ()
    installed: bool = True


class ConflictingClaims(ValueError):
    """Catalogue rows claim the same write destination."""


def exact_args(exact):
    import re
    from core import apps_check as check

    pattern = re.compile(f"{check.OWNER.pattern}:{check.PACKAGE.pattern}@{check.SCOPE.pattern}={check.VERSION.pattern}", re.ASCII)
    return filter(pattern.fullmatch, exact)


def retry_command(command, exact, selection):
    arguments = (*command, *(arg for value in (*exact_args(exact), selection)
                             for arg in ("--exact", value)))
    if os.name != "nt":
        return " " + shlex.join(arguments)

    def quote(arg, powershell):
        if arg and all(c.isalnum() or c in "-_./:\\" for c in arg):
            return arg
        if powershell:
            # PowerShell reads the typographic single quotes as delimiters too.
            return "'" + "".join(c * 2 if c in "'\u2018\u2019\u201a\u201b" else c for c in arg) + "'"
        return '"' + arg + '"'

    cmd = " ".join(quote(arg, False) for arg in arguments)
    powershell = " ".join(quote(arg, True) for arg in arguments)
    return f"\ncmd: {cmd}\nPowerShell: & {powershell}"


def node_swap_refusals(root, preserve_paths, records):
    from core import apps_check, apps_environments, provisioner
    from core.apps_inventory_scan import metadata_json

    protected = {key for key, _, policy in records if policy.keys() & {"pin", "hold"}}
    if not protected:
        return []
    tools = {key for key in protected if key.endswith("@npm") and (":" not in key or key.startswith("npm:"))}
    for key, kind, config, shipped in apps_environments.catalogue_entries(root, include_live=True):
        if kind == "peer":
            for entry in (config, shipped):
                if provisioner.npm_peer_package(entry):
                    copy = apps_environments.provision_identity(key, kind, entry, shipped)
                    tools.update(protected & apps_check.consumer_keys(copy.owner, copy.id, copy.scope, copy.aliases))
    if not tools:
        return []

    defaults = metadata_json(root / "defaults/runtimes.json")
    shipped_paths = defaults["runtimes"]["nodejs"]["preserve_paths"]
    missing = set(map(Path, shipped_paths)) - set(map(Path, preserve_paths))
    if not missing:
        return []
    paths = ", ".join(sorted(path.as_posix() for path in missing))
    return [f"Node swap requires keeping {paths} to protect {', '.join(sorted(tools))}."]


def refuse(root, targets, *, exact=(), preview=False, command=None, automatic=False, node_preserve_paths=None):
    damaged = ["Damaged data/state/tool-consumers.json. Repair it before retrying. No command."]
    try:
        (root / CONSUMERS).lstat()
    except FileNotFoundError:
        return []
    except OSError:
        return damaged
    from core import apps_check

    records = []
    try:
        apps_check.consumer_records(root, records.append)
        if any(isinstance(record, apps_check.Copy) for record in records):
            raise ValueError("Invalid declaration")
    except apps_check.READ_ERRORS:
        return damaged
    try:
        targets = targets()
        refusals = node_swap_refusals(root, node_preserve_paths, records) if node_preserve_paths is not None else []
    except ConflictingClaims as exc:
        return [f"{exc}. No command."]
    except apps_check.READ_ERRORS:
        return ["Unresolved tool write target. No command."]

    notices = set()
    for key, (version, aliases, installed) in targets.items():
        owner, _, scoped = key.rpartition(":")
        name, _, scope = scoped.rpartition("@")
        keys = apps_check.consumer_keys(owner, name, scope, aliases)
        selection = f"{key}={version}"
        for declared, project, policy in records:
            if declared not in keys:
                continue
            if preview and policy.get("tell_first"):
                notices.add(f"{key}: {project} (tell first)")
            for kind in policy.keys() & {"pin", "hold"}:
                if kind == "pin" and not installed and version == policy[kind]:
                    continue
                can_select = (installed or kind == "hold") and bool(apps_check.token(apps_check.VERSION, version))
                if can_select and selection in exact:
                    continue
                retry = retry_command(command, exact, selection) if command and can_select else " No command."
                refusals.append(f"{key}: {project} ({kind} {policy[kind]}).{retry}")
    if notices and not (automatic and refusals):
        print(" | ".join(sorted(notices)), file=sys.stderr)
    return sorted(set(refusals))
