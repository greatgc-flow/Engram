"""Join read-only app owner observations, availability and consumer declarations."""

import re
from collections import defaultdict
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Thread
from time import monotonic

from core import apps_environment_ops, env_ops, main_venv, provisioner, version_resolver
from core.apps_environments import (
    NPM_VERSION, PACKAGE, READ_ERRORS, VERSION, Copy, catalogue_tools, file_copies, npm_copies, pack_copies,
    pip_copies, python_copies, token,
)
from core.apps_inventory_scan import bounded_metadata, metadata_json
from core.consumers import CONSUMERS

INCOMPLETE = 4
TIME_LIMIT = 4.0
UNMATCHED = "not found: matches nothing"
BENIGN = {None, "not installed", UNMATCHED, "editable-marker", "journal-pending"}
SCOPE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+_-]{0,127}(?:~(?:original|[1-9][0-9]{0,8}))?")
OWNER = re.compile(r"[a-z-]+(?::[a-z-]+)?")


def consumer_records(root, emit):
    try:
        declarations = metadata_json(root / CONSUMERS)
    except FileNotFoundError:
        return
    for project, targets in declarations.items():
        if not isinstance(targets, dict) or not project.strip() or not project.isprintable() or len(project) > 100:
            emit(Copy("consumers", "shared", "tool-consumers.json", "consumers", reason="malformed"))
            continue
        for target, policy in targets.items():
            name, sep, scope = target.rpartition("@")
            owner, qualified, identity = name.rpartition(":")
            if (not sep or not token(PACKAGE, identity) or not token(SCOPE, scope) or identity != identity.lower()
                    or (qualified and not token(OWNER, owner))
                    or not isinstance(policy, dict)
                    or policy.keys() - {"pin", "hold", "tell_first"}
                    or ("pin" in policy and not token(VERSION, policy["pin"]))
                    or ("tell_first" in policy and type(policy["tell_first"]) is not bool)
                    or ("hold" in policy and not (isinstance(policy["hold"], str) and policy["hold"].strip()
                                                 and policy["hold"].isprintable() and len(policy["hold"]) <= 240))):
                emit(Copy("consumers", "shared", "tool-consumers.json", "consumers", reason="malformed"))
                continue
            emit((target, project, policy))


def lookup_key(source):
    provider, package, pattern = (source.get(key) for key in ("discovery_provider", "discovery_id", "asset_pattern"))
    if provider != "manual" and isinstance(provider, str) and isinstance(package, str):
        return provider, package, pattern if isinstance(pattern, str) else None
    return None


def _latest(target, timeout):
    provider, package, pattern = target
    result = version_resolver.resolve_latest(
        package, provider, "", package, asset_pattern=pattern, observe_timeout=timeout)
    value = result.get("latest_version")
    if result.get("status") == "ok" and isinstance(value, str):
        value = value.removeprefix(package.rsplit("/", 1)[-1] + "-")
        return token(VERSION, value) if provider != "npm" or token(NPM_VERSION, value) else None
    return None


def journal_copy(root, emit):
    def read(path):
        try:
            return bounded_metadata(path, 2_000_000)
        except FileNotFoundError:
            return None

    state, journal = env_ops.journal_state(root, read=read)
    if state == "pending":
        emit(Copy("journal", "shared", env_ops.JOURNAL_FILENAME, "inspection",
                  reason="journal-unreadable" if isinstance(journal, env_ops.JournalError) else "journal-pending"))


def inspect(root, *, offline, show_all=False, timeout=TIME_LIMIT):
    root = Path(root).absolute()
    deadline = monotonic() + timeout
    messages = Queue(maxsize=8192)
    sources = set()
    lookups = set()
    versions = {}
    copies = []
    declarations = []

    def publish(kind, key, value=None):
        remaining = deadline - monotonic()
        if remaining > 0:
            try:
                messages.put((kind, key, value), timeout=remaining)
            except Full:
                pass

    def start(key, read, *, online=False):
        def worker():
            def emit(item):
                if monotonic() >= deadline:
                    raise TimeoutError
                if not next(records, None):
                    raise ValueError("Record count exceeds inspection limit")
                publish("record", key, item)

            records = iter(range(1, 8193))
            try:
                value = read(emit)
                if online:
                    publish("version", key, value)
            except (*READ_ERRORS, env_ops.JournalError):
                if not online:
                    publish("record", key, failure(key, "unreadable"))
            finally:
                publish("finished", key)
        Thread(target=worker, daemon=True).start()

    def managed(emit):
        def observe(scope, prefix, state, reason):
            if reason:
                emit(Copy("managed-pip", scope, "python", "pip environment", reason=reason))
            else:
                pip_copies(prefix, scope, "managed-pip", state, emit)
        apps_environment_ops.pip_copies(root, metadata_json, observe)

    def main(emit):
        pins = {}
        if not offline:
            try:
                pins = provisioner.runtime_pins(root / "defaults/requirements-runtime.txt",
                                                read=lambda path: bounded_metadata(path, 32_000).decode("utf-8"))
            except READ_ERRORS:
                emit(failure("requirements-runtime.txt", "unreadable"))
        pip_copies(main_venv.folder(root), "main", "main", "active", emit, optional=True, pins=pins)

    for key, read in {
        "catalogue": lambda emit: catalogue_tools(root, emit, lookup_key, policy=(root / CONSUMERS).exists()),
        "apps": lambda emit: file_copies(root, emit),
        "pack": lambda emit: pack_copies(root, emit),
        "python": lambda emit: python_copies(root, emit),
        "npm": lambda emit: npm_copies(root, emit),
        "main": main,
        "managed-pip": managed,
        "journal": lambda emit: journal_copy(root, emit),
        "consumers": lambda emit: consumer_records(root, emit),
    }.items():
        sources.add(key)
        start(key, read)
    pending = set()
    while sources or pending:
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        try:
            kind, key, value = messages.get(timeout=remaining)
        except Empty:
            break
        if kind == "finished":
            sources.discard(key)
            pending.discard(key)
        elif kind == "version":
            versions[key] = value
        elif isinstance(value, Copy):
            copies.append(value)
            lookup = value.lookup
            if not offline and lookup and lookup not in lookups:
                lookups.add(lookup)
                pending.add(lookup)
                start(lookup, lambda _, target=lookup: _latest(target, min(2.0, max(0.001, deadline - monotonic()))),
                      online=True)
        else:
            declarations.append(value)
    copies.extend(failure(key, "deadline") for key in sources)
    return join(copies, declarations, versions, offline=offline, show_all=show_all)


def failure(source: str, reason: str) -> Copy:
    identity = {"journal": env_ops.JOURNAL_FILENAME, "consumers": "tool-consumers.json"}.get(source, source)
    kind = "consumers" if source == "consumers" else "inspection"
    return Copy(source, "shared", identity, kind, reason=reason)


def consumer_keys(owner, identity, scope, aliases):
    return {f"{owner}:{identity}@{scope}", f"{identity}@{scope}",
            *(alias if "@" in alias[1:] else f"{alias}@{scope}" for alias in aliases)}


def resolve_consumer_targets(rows, targets):
    """Index verified copies and mark duplicate canonical keys."""
    matches = defaultdict(list)
    for row in rows:
        if (row["reason"] is None and row["installed"] is not None
                or targets and row["reason"] == "not installed" and (row["owner"] != "npm" or row["aliases"])):
            scope = row["scope"]
            row["key"] = f'{row["owner"]}:{row["id"]}@{scope}'
            for key in consumer_keys(row["owner"], row["id"], scope, row["aliases"]):
                matches[key].append(row)
    for row in rows:
        if len(matches.get(row["key"], ())) > 1:
            row["reason"] = "duplicate-copy"
    return {target: matches.get(target, ()) for target in targets}


def uncovered_routes(row):
    owner = row["owner"]
    if owner in {"provisioner", "bundled-npm"} or owner == "npm" and row["aliases"]:
        routes = ["repair/resume", "backup restore", "core overlay", "layout merge", "update revert"]
        if owner == "provisioner" and row["id"] == "python":
            routes.extend(("apps enable-packs", "portable bootstrap"))
        return routes
    return {"file": ["apps recovery"], "addon": ["apps recovery"], "npm": ["npm maintenance", "backup restore"],
            "pack": ["pack apply", "pack recovery"], "python-registry": ["Python install/update", "Python rebind/rollback"],
            "running-python": ["Python bootstrap", "core overlay"]}.get(owner, ["environment apply", "repair/resume", "backup restore"])


def join(copies, declarations, versions, *, offline, show_all):
    # A catalogue-only placeholder describes the same copy as a matching npm manifest.
    hints = {}
    for copy in copies:
        if copy.owner == "npm" and copy.aliases:
            if declarations and (previous := hints.get(copy[:3])):
                copy = copy._replace(aliases=tuple(dict.fromkeys((*previous.aliases, *copy.aliases))))
            hints[copy[:3]] = copy
    observed = {c[:3] for c in copies if c.kind not in {"inspection", "consumers"} and c.reason != "not installed"}
    absent_hints = set()
    rows = []
    changes_blocked = False
    for copy in sorted(copies, key=lambda c: (c.id, c.scope, c.owner, c.installed or "", c.reason or "")):
        key = copy[:3]
        hint = hints.get(key, copy)
        absent = copy.reason == "not installed" and copy.state != "data_retained"
        if absent and key in observed:
            continue
        if absent and declarations and key in hints:
            if key in absent_hints:
                continue
            absent_hints.add(key)
        changes_blocked |= copy.owner == "journal"
        row = dict(copy._asdict(), key=None,
                   available="unknown" if offline else versions.get(hint.lookup) or copy.candidate or "unknown",
                   consumers={}, blocked=[])
        row.pop("lookup")
        row["aliases"] = hint.aliases
        row.pop("candidate")
        if absent:
            row["state"] = "absent"
        rows.append(row)

    targets = resolve_consumer_targets(rows, {target for target, _, _ in declarations})
    for row in rows:
        row["installed"] = row["installed"] or "unknown"
    for target, project, policy in sorted(declarations, key=lambda d: d[:2]):
        matches = targets[target]
        if len(matches) != 1:
            name, _, scope = target.rpartition("@")
            rows.append(dict(owner="consumers", scope=scope, id=name, kind="consumer target", key=None,
                             installed="unknown", available="unknown", reason=UNMATCHED, state=None,
                             consumers={}, blocked=[], declaration={project: policy},
                             match="ambiguous" if matches else "unknown"))
            continue
        row = matches[0]
        previous = row["consumers"].setdefault(project, policy)
        if previous != policy:
            row.setdefault("additional_policies", []).append({project: policy})
        if (policy.get("pin") or policy.get("hold")) and not row["blocked"]:
            row["blocked"].append("not enforced yet")
            row["uncovered_routes"] = uncovered_routes(row)
    consumer_error = any(row["kind"] == "consumers" for row in rows)
    status = "incomplete" if any(row["reason"] not in BENIGN for row in rows) else "complete"
    return {"rows": [row for row in rows if show_all or row["reason"] != "not installed" or row["consumers"]],
            "status": status, "changes_blocked": changes_blocked,
            "consumer_error": "tool-consumers.json" if consumer_error else None}


def clip(value, width):
    value = value.encode("ascii", "backslashreplace").decode("ascii")
    return value if len(value) <= width else value[:width - 3] + "..."


def lines(report):
    widths = (40, 11, 11, 8, 5)
    headers = ("Tool key (--json for full key)", "Installed", "Available", "State", "Users")
    yield " ".join(f"{value:<{width}}" for value, width in zip(headers, widths)).rstrip()
    for row in report["rows"]:
        fields = [row["key"] or f'{row["id"]}@{row["scope"]}', row["installed"], row["available"],
                  row["state"] or "", str(len(row["consumers"]))]
        yield " ".join(f"{clip(value, width):<{width}}" for value, width in zip(fields, widths)).rstrip()
        reason = row["reason"] if row["reason"] not in {None, "not installed", "editable-marker"} else None
        if "not enforced yet" in row["blocked"]:
            yield "  not enforced yet (" + ", ".join(row["uncovered_routes"]) + ")"
        details = [reason] if reason else []
        kinds = set()
        for project, policy in (*row["consumers"].items(), *row.get("declaration", {}).items(),
                                *(pair for extra in row.get("additional_policies", []) for pair in extra.items())):
            valued = [key for key in ("pin", "hold") if key in policy]
            kinds.update(valued)
            flags = [f"{key} {policy[key]}" for key in valued]
            if policy.get("tell_first"):
                kinds.add("tell first")
                flags.append("tell first")
            if flags:
                details.append(f"{project} ({', '.join(flags)})")
        if details:
            joined = " | ".join(details).encode("ascii", "backslashreplace").decode("ascii")
            if len(joined) > 78:
                summary = " | ".join(filter(None, (reason, ", ".join(sorted(kinds)))))
                omitted = len(details) - bool(reason)
                joined = f"{summary} | +{omitted} more, see --json"
            yield "  " + joined
    if report["changes_blocked"]:
        yield "Environment changes are blocked."
