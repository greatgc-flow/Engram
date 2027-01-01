"""Managed environment receipts, generation selection and journaled publication."""

import os
from pathlib import Path
import re
import shlex
from types import SimpleNamespace

from core import apps_catalog, apps_store, env_ops, python_registry
from core.apps_inventory_scan import plain_absolute

ENVIRONMENT_STATE = "data/state/apps/environments.json"
ENVIRONMENT_HOME = "data/apps/environments"
PREVIEW_HOME = "data/temp/apps-resolver"
_OBJECT_HOME = "data/state/apps/environment-records"


def _evidence_fields(value, transfer):
    if isinstance(value, dict):
        return {key: transfer(item) if key in {"seal", "sha256", "manager_sha256", "main_before", "main_previous"}
                else _evidence_fields(item, transfer) for key, item in value.items()}
    if isinstance(value, list):
        return [_evidence_fields(item, transfer) for item in value]
    return value


def _write_json(path, value, *, indent=None):
    import json

    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=indent, ensure_ascii=True)
        stream.write("\n")


def write_plan(path, body):
    from core.apps_plan import digest

    evidence = {}

    def store(item):
        key = digest(item)
        evidence[key] = item
        return {"ref": key}

    compact = _evidence_fields(body, store) if body["status"] == "READY" else {
        key: item for key, item in body.items()
        if key not in {"target", "targets", "rebuild_runtime", "main_before", "main_previous", "main_stage"}
    }
    sidecar = path.with_name(path.name + ".evidence.json")
    if path.exists():
        raise FileExistsError(f"Choose a new plan file. {path.name} already exists.")
    if evidence:
        compact["evidence"] = {"file": sidecar.name, "digest": digest(evidence)}
        _write_json(sidecar, evidence)
    approval = digest(compact)
    try:
        _write_json(path, {"body": compact, "digest": approval}, indent=2)
    except OSError:
        if evidence:
            sidecar.unlink()
        raise
    return approval


def read_plan_evidence(path, body):
    from core.apps_plan import digest

    ref = body.get("evidence")
    if ref is None:
        return body
    if path is None:
        raise ValueError("Apply the plan from its file with engram apps apply --plan and --approve.")
    try:
        sidecar = absolute_plain(path).with_name(Path(path).name + ".evidence.json")
        if ref["file"] != sidecar.name:
            raise ValueError
        evidence = apps_catalog.read(absolute_plain(sidecar))
        if digest(evidence) != ref["digest"]:
            raise ValueError
        return _evidence_fields({key: item for key, item in body.items() if key != "evidence"},
                                lambda item: evidence[item["ref"]])
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise ValueError("Plan evidence is missing or changed. Restore it beside the plan or create a fresh preview.") from error


def preview_advice(operation):
    if operation == "rollback":
        return "Restore the named inputs or choose an available generation, then create a fresh rollback preview."
    return "Resolve the reason above and repeat preview with a new --write-plan file."


def format_command(*arguments):
    if os.name != "nt":
        return shlex.join(arguments)

    def quote(arg):
        if arg and all(c.isalnum() or c in "-_./:\\" for c in arg):
            return arg
        if any(c in arg for c in '$`"'):
            return "'" + arg.replace("'", "''") + "'"
        return '"' + arg + '"'

    return " ".join(map(quote, arguments))


def preview_command(scope, *options):
    return format_command("engram", "apps", "environment", "preview", scope, *options,
                          "--write-plan", preview_filename(scope))


def preview_filename(scope):
    from uuid import uuid4

    return f"{scope}-{uuid4().hex[:8]}.json"


def _index(root):
    return apps_store._state(root, state_path=ENVIRONMENT_STATE)


def _object_path(key):
    if not re.fullmatch(r"[a-f0-9]{64}", key):
        raise ValueError("Invalid managed environment record reference.")
    return f"{_OBJECT_HOME}/{key}.json"


def _save(root, row):
    from core.apps_plan import digest

    key = digest(row)
    apps_store._publish(root, {}, row, state_path=_object_path(key))
    return key


def _row(root, value, *, read=apps_catalog.read, resolve_seal=True):
    from core.apps_plan import digest

    if isinstance(value, dict):
        return value
    row = read(python_registry._plain(root, _object_path(value)))
    if digest(row) != value:
        raise ValueError("A managed environment record changed. Inspect apps environment state.")
    sealed = row.get("runtime", row)
    if resolve_seal and isinstance(sealed.get("seal"), str):
        sealed["seal"] = _row(root, sealed["seal"])
    return row


def _save_row(root, row):
    runtime = row["runtime"]
    return _save(root, {**row, "runtime": {**runtime, "seal": _save(root, runtime["seal"])}})


def publish(root, before, after):
    apps_store._publish(root, before, after, state_path=ENVIRONMENT_STATE)


def absolute_plain(path):
    path = Path(os.path.abspath(path))
    plain_absolute(path)
    return path


def _excluded(relative, exclusions):
    return relative.rsplit("/", 1)[-1] == "__pycache__" or (
        (relative.casefold() if os.name == "nt" else relative) in exclusions
    )


def _under_exclusion(relative, exclusions):
    if os.name == "nt":
        relative = relative.casefold()
    return any(relative == prefix or relative.startswith(prefix + "/") for prefix in exclusions)


def _tree_members(folder, *, exclusions=(), runtime_links=None, include_bytecode=False):
    import stat
    from core.apps_inventory_scan import linked

    if not folder.is_dir() or linked(folder.lstat()):
        raise ValueError("The selected folder is missing or linked: " + folder.name)
    pending = [folder]
    while pending:
        current = pending.pop()
        with os.scandir(current) as scan:
            entries = sorted(scan, key=lambda entry: entry.name)
        for entry in entries:
            child = Path(entry.path)
            relative = child.relative_to(folder).as_posix()
            if _excluded(relative, exclusions) and not (
                include_bytecode and child.name == "__pycache__"
            ):
                continue
            info = entry.stat(follow_symlinks=False)
            if linked(info):
                if (runtime_links is not None and stat.S_ISLNK(info.st_mode)
                        and child.parent == folder / "Scripts"):
                    target = Path(os.readlink(child).removeprefix("\\\\?\\"))
                    alias = re.fullmatch(r"(pythonw?)\d+(?:\.\d+)?\.exe", child.name, re.IGNORECASE)
                    expected = None
                    if alias and target == Path(alias[1] + ".exe"):
                        expected = child.parent / target
                    elif child.suffix.lower() in {".dll", ".pyd", ".zip"} and target == runtime_links / child.name:
                        expected = target
                    if expected is not None and stat.S_ISREG(absolute_plain(expected).lstat().st_mode):
                        yield relative, child, info.st_size
                        continue
                raise ValueError("A linked file or directory cannot be managed: " + relative)
            if stat.S_ISDIR(info.st_mode):
                yield relative, child, None
                pending.append(child)
            elif stat.S_ISREG(info.st_mode):
                yield relative, child, info.st_size
            else:
                raise ValueError("An unsupported file was found: " + relative)


def generation_digests(folder, *, exclusions=(), runtime_links=None):
    from core.apps_artifact import hashed
    from core.apps_plan import digest

    files = {}
    for relative, path, length in _tree_members(
        absolute_plain(folder), exclusions=exclusions, runtime_links=runtime_links,
    ):
        if length is not None:
            info = path.lstat()
            link = runtime_links is not None and path.is_symlink()
            files[relative] = [length, info.st_mtime_ns, os.readlink(path) if link else hashed(path), link]
    return {"digest": digest({name: [row[2], row[3]] for name, row in files.items()}), "files": files}


class SealError(ValueError):
    def __init__(self, message, path):
        super().__init__(f"{message}: {path}")
        self.path = path


def verify_seal(folder, seal, *, fast=False, added=None, exclusions=()):
    import stat
    from core.apps_artifact import hashed
    from core.apps_inventory_scan import linked

    expected = {}
    newly_excluded = set(exclusions).difference(seal.get("excluded", ()))
    for name, row in seal["files"].items():
        if newly_excluded and _under_exclusion(name, newly_excluded):
            continue
        parent, _, leaf = name.rpartition("/")
        expected.setdefault(parent, {})[leaf] = row
        while parent:
            higher, _, leaf = parent.rpartition("/")
            siblings = expected.setdefault(higher, {})
            if leaf in siblings:
                break
            siblings[leaf] = None
            parent = higher

    def check(directory, relative):
        remaining = expected.get(relative, {}).copy()
        if not remaining and added is None:
            return
        with os.scandir(directory) as entries:
            for entry in entries:
                name = f"{relative}/{entry.name}" if relative else entry.name
                if entry.name in remaining:
                    row = remaining.pop(entry.name)
                    info = entry.stat(follow_symlinks=False)
                    if row is None and not linked(info) and stat.S_ISDIR(info.st_mode):
                        check(entry.path, name)
                        continue
                    if row is not None:
                        size, mtime, checksum, link = row
                        if link and stat.S_ISLNK(info.st_mode) and os.readlink(entry.path) == checksum:
                            continue
                        if (not link and not linked(info) and stat.S_ISREG(info.st_mode) and (
                            (fast and size == info.st_size and mtime == info.st_mtime_ns)
                            or hashed(Path(entry.path)) == checksum
                        )):
                            continue
                    raise SealError("Approved file or directory changed", name)
                if added is None or _excluded(name, exclusions):
                    continue
                info = entry.stat(follow_symlinks=False)
                if not linked(info) and stat.S_ISDIR(info.st_mode):
                    check(entry.path, name)
                else:
                    added.append(name)
        if remaining:
            leaf = min(remaining)
            name = f"{relative}/{leaf}" if relative else leaf
            while name in expected:
                name += "/" + min(expected[name])
            raise SealError("Approved file missing", name)

    folder = absolute_plain(folder)
    if not folder.is_dir():
        raise ValueError(f"Approved folder missing: {folder.name}")
    check(folder, "")


def _scope_home(root, scope):
    return python_registry._plain(root, f"{ENVIRONMENT_HOME}/{apps_catalog.valid_id(scope)}")


def generation_path(root, scope, row):
    name = row["path"]
    if not isinstance(name, str) or not re.fullmatch(r"g[1-9][0-9]*-[a-f0-9]{32}", name):
        raise ValueError("Invalid generation path in environment receipt.")
    return python_registry._plain(_scope_home(root, scope), name)


def _adapter(name):
    if name != "pip":
        raise ValueError("Choose a supported environment manager.")
    from core import apps_pip, apps_pip_runtime

    return SimpleNamespace(
        preview=apps_pip.preview,
        verify_original_runtime=apps_pip_runtime.verify_original_runtime,
        verify_build_runtime=apps_pip_runtime.verify_build_runtime,
        verify_staged=apps_pip.verify_staged,
        verify_inputs=apps_pip.verify_inputs,
        refresh_runtime=apps_pip_runtime.refresh_embedded_runtime,
        validate_rebuild=apps_pip.validate_rebuild,
        inputs_match=apps_pip.inputs_match,
        retain_inputs=apps_pip.retain_inputs,
        build_generation=apps_pip.build_generation,
        resolve_entry_point=apps_pip.resolve_entry_point,
        observe_generation=apps_pip.observe_generation,
        retained_wheels=apps_pip.retained_wheels,
        cleanup_packages=apps_pip.cleanup_packages,
        package_for_file=apps_pip.package_for_file,
    )


def _original(root, scope, state, target, *, fast=False, added=None):
    path = absolute_plain(target["path"])
    if root.is_relative_to(path) or path.is_relative_to(root / ENVIRONMENT_HOME):
        raise ValueError("Choose a separately owned environment outside Engram's managed generations.")
    if not fast:
        for key, record in state.items():
            if key == scope:
                continue
            other = Path(_row(root, record["original"])["path"])
            if path.is_relative_to(other) or other.is_relative_to(path):
                raise ValueError("This original overlaps an environment already taken over.")
    adapter = _adapter(target["adapter"])
    verify_seal(path, target["seal"], fast=fast, added=added)
    adapter.verify_original_runtime(root, target, fast=fast, added=added)
    return path


def _retired(home, row):
    return any(home.glob(f"retired-{row['path']}-*"))


def _selected(root, record, generation, **options):
    return _row(root, record["original"] if generation == "original" else record["generations"][generation], **options)


def pip_copies(root, read, observe):
    """Select the original and retained generations without verifying seals or launching them."""
    from core.apps_inventory_scan import bounded_entries, plain_absolute

    plain_absolute(root)
    try:
        index = apps_store._state(root, read=read, state_path=ENVIRONMENT_STATE)
    except FileNotFoundError:
        return
    for scope, record in index.items():
        try:
            scope = apps_catalog.valid_id(scope)
        except ValueError:
            scope = None
        if scope is None or not isinstance(record, dict) or not isinstance(record.get("generations"), dict):
            observe(scope or "pip-environments", None, None, "malformed")
            continue
        numbers = list(record["generations"])
        if "original" in record:
            numbers.append("original")
        active = record.get("active")
        if active not in numbers:
            observe(scope, None, None, "malformed")
        retired = None
        for number in numbers:
            if not isinstance(number, str) or not re.fullmatch(r"original|[1-9][0-9]{0,8}", number):
                observe(scope, None, None, "malformed")
                continue
            label = scope if number == active else f"{scope}~{number}"
            try:
                row = _selected(root, record, number, read=read, resolve_seal=False)
                if number == "original":
                    path = Path(row["path"])
                    if ".." in path.parts or not path.is_relative_to(root.parent):
                        raise ValueError("Original is outside the installation")
                    plain_absolute(path)
                else:
                    path = generation_path(root, scope, row)
                    if not plain_absolute(path).exists():
                        if retired is None:
                            home = _scope_home(root, scope)
                            retired = {entry.name.removeprefix("retired-").rsplit("-", 1)[0]
                                       for entry in bounded_entries(home) if entry.name.startswith("retired-")} if home.exists() else set()
                        if path.name in retired:
                            continue
            except (OSError, ValueError, TypeError, KeyError, RecursionError):
                observe(label, None, None, "unreadable")
                continue
            observe(label, path, "active" if number == active else "kept", None)


def _verify_target(root, scope, state, generation, *, item=None, fast=False, added=None):
    record = state[scope]
    if item is None:
        item = _selected(root, record, generation)
    if generation == "original":
        return _original(root, scope, state, item, fast=fast, added=added)
    folder = generation_path(root, scope, item)
    if _retired(folder.parent, item):
        raise ValueError("That generation was retired. Choose a different generation.")
    adapter = _adapter(item["adapter"])
    verify_seal(folder, item["seal"], fast=fast, added=added)
    adapter.verify_build_runtime(root, item, folder, fast=fast, added=added)
    return folder


def _observe_selected(root, scope, record, number):
    row = _selected(root, record, number)
    folder = absolute_plain(row["path"]) if number == "original" else generation_path(root, scope, row)
    if number != "original" and _retired(folder.parent, row):
        raise ValueError("That generation was retired. Choose a different generation.")
    return _adapter(row["adapter"]).observe_generation(row, folder)


def _review_transition(observed, old, target, *, rollback=None, approved_removals=()):
    current = observed[1] if observed is not None else {}
    entries = old.get("bindings", {}) | (observed[4] if observed is not None else {})
    installed = {name: row["version"] for name, row in current.items()}
    baseline = installed if rollback is not None else {
        name: row["version"] for name, row in old.get("packages", {}).items()
    }
    proposed = {name: row["version"] for name, row in target["packages"].items()}
    missing = installed.keys() - proposed.keys()
    unapproved = missing - set(approved_removals)
    if unapproved and rollback is None:
        raise ValueError("The proposed change omits installed packages: " + ", ".join(sorted(unapproved)))
    removed = {name: "requested removal" if name in approved_removals else f"absent from rollback target {rollback}"
               for name in sorted(missing)}
    for entry, binding in sorted(entries.items()):
        new_binding = target["bindings"].get(entry)
        if not new_binding or new_binding["package"] != binding["package"]:
            removed[f"{binding['package']}: {binding['name']}"] = "entry point removed"
    return {
        "changes": {name: [baseline.get(name), proposed.get(name)] for name in sorted(baseline.keys() | proposed.keys())
                    if baseline.get(name) != proposed.get(name)},
        "removed": removed,
        "direct": target["direct"],
    }


def _preview_rebuild(root, scope, state, request, body):
    record = state[scope]
    adapter = _adapter(record["adapter"])
    runtime = None
    targets, reviews = {}, {}
    retained = {number: _row(root, ref) for number, ref in record["generations"].items()}
    for number, old in sorted(retained.items(), key=lambda item: int(item[0])):
        if not old["runtime"].get("embedded") or _retired(_scope_home(root, scope), old):
            continue
        try:
            _verify_target(root, scope, state, number, item=old)
        except (OSError, ValueError):
            if runtime is None:
                runtime = adapter.refresh_runtime(root, old["runtime"])
        else:
            continue
        observed = _observe_selected(root, scope, record, number)
        body["observations"][number] = observed[0]
        folder = generation_path(root, scope, old)
        manual = {(name, row["version"]) for name, row in observed[1].items()
                  if row["version"] != old["packages"].get(name, {}).get("version")}
        wheels = [wheel for _, wheel in adapter.retained_wheels(root, retained.values(), manual)]
        try:
            target = adapter.preview(root, {**request, "scope": scope, "generation": number,
                                            "observed": observed, "pip_site": folder,
                                            "rebuild_runtime": runtime, "wheels": [*request.get("wheels", []), *wheels]},
                                     old, body["notes"])
        except (OSError, ValueError) as error:
            raise ValueError(f"Generation {number}: {error}") from error
        reviews[number] = _review_transition(observed, old, target)
        targets[number] = target
    if not targets:
        raise ValueError("No managed embedded generation needs rebuilding. Run engram doctor for other findings.")
    body.update(targets=targets, reviews=reviews)
    body["notes"].append(f"Rebuild the reviewed generations and keep {record['active']} selected.")


def preview_environment(root, request):
    from core.apps_plan import digest
    from core import main_venv

    root = absolute_plain(root)
    scope = apps_catalog.valid_id(request["scope"])
    original = request.get("original")
    if (scope == main_venv.SCOPE and original is not None
            and Path(os.path.abspath(original)) != main_venv.folder(root)):
        raise ValueError("The name main belongs to this installation's own environment. Choose another name.")
    before = {} if scope == main_venv.SCOPE else _index(root)
    existing = before.get(scope)
    operation = request["operation"]
    notes = []
    body = {
        "kind": env_ops.ENVIRONMENT_KIND,
        "status": "BLOCKED", "scope": scope, "operation": operation, "adapter": request["adapter"],
        "root_id": apps_store._root_id(root), "before": digest(before), "notes": notes,
        "previous": existing["active"] if existing else None, "observations": {},
        "rollback": "1" if existing else "original (while its files and runtime match)",
    }
    try:
        if scope == main_venv.SCOPE:
            if request["adapter"] != "pip" or request.get("runtime"):
                raise ValueError("Main uses the installation's Python and provisioner declarations.")
            main_venv.preview(root, request, body)
        elif operation == "rebuild":
            if not existing:
                raise ValueError("Choose a managed environment scope.")
            _preview_rebuild(root, scope, before, request, body)
        elif operation == "rollback":
            generation = str(request.get("generation") or "1")
            if not existing or (generation != "original" and generation not in existing["generations"]):
                raise ValueError("Choose an existing generation or the original environment.")
            body["generation"] = generation
            active = existing["active"]
            current = _observe_selected(root, scope, existing, active)
            body["observations"][active] = current[0]
            selected = current if generation == active else _observe_selected(root, scope, existing, generation)
            body["observations"][generation] = selected[0]
            if generation == "original":
                _verify_target(root, scope, before, generation)
                body["target"] = _selected(root, existing, generation)
            else:
                target = _selected(root, existing, generation)
                folder = generation_path(root, scope, target)
                if _retired(folder.parent, target):
                    raise ValueError("That generation was retired. Choose a different generation.")
                try:
                    _verify_target(root, scope, before, generation)
                    if selected[1] != target["packages"] or selected[4] != target["bindings"]:
                        raise ValueError("Installed packages differ from the rollback lock.")
                except (OSError, ValueError):
                    body["replay"] = True
                    adapter = _adapter(target["adapter"])
                    runtime = target["runtime"]
                    refreshed = adapter.refresh_runtime(root, runtime)
                    adapter.verify_inputs(root, {**target, "runtime": refreshed})
                    if refreshed.get("embedded") and refreshed["seal"]["digest"] != runtime["seal"]["digest"]:
                        from core.venv_manager import interpreter_version_skew

                        adapter.validate_rebuild(root, target, refreshed)
                        body["rebuild_runtime"] = refreshed
                        skew = interpreter_version_skew(runtime["identity"]["version"],
                                                        refreshed["identity"]["version"])
                        if skew:
                            notes.append(f"Python changed from {runtime['identity']['version']} to "
                                         f"{refreshed['identity']['version']}. Retained wheels passed resolution.")
                    notes.append("The selected generation will be rebuilt from its retained inputs.")
                body["target"] = target
            new = _selected(root, existing, "1") if generation == "original" else body["target"]
            if generation == "original":
                new = {**new, "packages": selected[1], "bindings": selected[4]}
            body.update(_review_transition(current, {}, new, rollback=generation))
            if body.get("replay") and active != generation:
                body["reviews"] = {generation: _review_transition(selected, {}, new, rollback=generation)}
            notes.append(f"Select {generation} offline after verifying its approved inputs.")
        elif operation == "takeover" and existing is None:
            body["target"] = _adapter(request["adapter"]).preview(root, {**request, "scope": scope}, None, notes)
            _original(root, scope, before, body["target"]["original"])
            body.update(_review_transition(None, {}, body["target"]))
        elif operation in ("add", "update", "adopt") and existing and existing["adapter"] == request["adapter"]:
            active = existing["active"]
            adapter = _adapter(request["adapter"])
            if operation == "adopt" and active == "original":
                raise ValueError("Select a managed generation before taking in manual pip changes.")
            previous = _selected(root, existing, "1" if active == "original" else active)
            pip_site = (_selected(root, existing, "original")["path"] if active == "original"
                        else generation_path(root, scope, previous))
            if active == "original":
                _verify_target(root, scope, before, active)
            else:
                try:
                    adapter.verify_build_runtime(root, previous, pip_site)
                except (OSError, ValueError) as error:
                    if previous["runtime"].get("embedded"):
                        raise ValueError(f"{error} Run engram apps environment rebuild {scope}.") from error
                    raise
            observed = _observe_selected(root, scope, existing, active)
            body["target"] = adapter.preview(root, {**request, "scope": scope, "generation": active, "observed": observed,
                                                   "pip_site": pip_site}, previous, notes)
            body["observations"][active] = observed[0]
            body.update(_review_transition(observed, previous, body["target"]))
        else:
            raise ValueError("Select an unused scope for takeover or an existing scope for package changes.")
        body["status"] = "READY"
    except (OSError, ValueError) as error:
        notes.append(str(error))
    return {"body": body, "digest": digest(body)}


def retain_inputs(destination, root, target):
    return _adapter(target["adapter"]).retain_inputs(destination, root, target)


def build_generation(folder, root, target, inputs):
    return _adapter(target["adapter"]).build_generation(folder, root, target, inputs)


def _attempt(ctx, target, number):
    from uuid import uuid4

    if ctx.checkpoint is None:
        raise ValueError("Environment writes require a durable journal.")
    root, scope = ctx.sys_dir, ctx.intent["plan"]["scope"]
    home = _scope_home(root, scope)
    previous = ctx.data.get("attempt", {})
    adapter = _adapter(target["adapter"])
    if target["runtime"].get("embedded"):
        adapter.verify_build_runtime(root, target)
    retained = None
    for item in (previous.get("inputs"), target.get("inputs")):
        if item and adapter.inputs_match(root, target, item):
            retained = item
            break
    if retained is None:
        adapter.verify_staged(target)
    ident = uuid4().hex
    candidate = home / f"g{number}-{ident}"
    inputs = retained or (home / f"inputs-{ident}").relative_to(root).as_posix()
    attempt = {"candidate": candidate.relative_to(root).as_posix(), "inputs": inputs}
    ctx.checkpoint({"attempt": attempt})
    home.mkdir(parents=True, exist_ok=True)
    if retained is None:
        retain_inputs(python_registry._plain(root, inputs), root, target)
    row = build_generation(candidate, root, target, inputs)
    return {**row, "path": candidate.name, "inputs": inputs}


def _after_image(ctx, before, body):
    plan, root = ctx.intent["plan"], ctx.sys_dir
    scope, operation = plan["scope"], plan["operation"]
    existing = before.get(scope)
    if operation == "rebuild":
        generations = dict(existing["generations"])
        for number in plan["generations"]:
            generations[number] = _save_row(root, _attempt(ctx, body["targets"][number], number))
        return {**before, scope: {**existing, "generations": generations}}
    if operation == "rollback":
        target = _selected(root, existing, plan["generation"])
    else:
        target = body["target"]
    if operation == "takeover":
        _original(root, scope, before, target["original"])
        number = "1"
        record = {"adapter": target["adapter"], "original": _save_row(root, target["original"]), "generations": {}}
    else:
        record = {**existing, "generations": dict(existing["generations"])}
        number = str(max(map(int, record["generations"])) + 1)
    if operation == "rollback":
        number = plan["generation"]
        if not plan.get("replay"):
            _verify_target(root, scope, before, number, item=target)
            return {**before, scope: {**record, "active": number}}
        adapter = _adapter(target["adapter"])
        runtime = target["runtime"]
        if plan.get("rebuild_runtime"):
            runtime = _row(root, plan["rebuild_runtime"])
        elif not runtime.get("embedded"):
            runtime = adapter.refresh_runtime(root, runtime)
        target = {**target, "runtime": runtime}
        adapter.verify_inputs(root, target)
    record["generations"][number] = _save_row(root, _attempt(ctx, target, number))
    return {**before, scope: {**record, "active": number}}


def _approved_body(root, plan):
    from core.apps_plan import digest

    if "approval_path" in plan:
        body = apps_catalog.read(python_registry._plain(root, plan["approval_path"]))
        if digest(body) != plan["approval"]:
            raise ValueError("The approved preview changed during recovery.")
        return body
    if "approval" in plan:
        return _row(root, plan["approval"])
    raise ValueError("This operation lacks a package review. Roll back recovery and create a fresh preview.")


def _verify_observations(root, scope, record, body):
    for number, expected in body["observations"].items():
        if _observe_selected(root, scope, record, number)[0] != expected:
            raise apps_store.Stale(f"Installed Python packages in generation {number} changed. Create a fresh preview.")


def _steps_for_environment(root):
    from core import env_ops
    from core.apps_plan import digest

    def verify(plan, state):
        scope = plan["scope"]
        for number in plan.get("generations", [state[scope]["active"]]):
            _verify_target(root, scope, state, number)

    def switch(ctx):
        plan = ctx.intent["plan"]
        scope = plan["scope"]
        current = _index(root)
        current_digest = digest(current)
        if current_digest == ctx.data.get("after"):
            verify(plan, current)
            return
        if current_digest != ctx.intent["before"]:
            raise env_ops.JournalError("The environment receipt is unrelated to the pending operation. Keep it for repair.")
        body = _approved_body(root, plan)
        if "observations" not in body:
            raise ValueError("The preview lacks a package review. Roll back recovery and create a fresh preview.")
        _verify_observations(root, scope, current.get(scope), body)
        after = _after_image(ctx, current, body)
        selected = after[scope]["active"]
        if plan["operation"] == "takeover":
            _original(root, scope, current, _row(root, after[scope]["original"]))
        verify(plan, after)
        if ctx.checkpoint is None:
            raise ValueError("Environment writes require a durable journal.")
        _verify_observations(root, scope, current.get(scope), body)
        ctx.checkpoint({"after": digest(after), "selected": selected})
        publish(root, current, after)
        verify(plan, after)

    def undo(ctx):
        current = _index(root)
        current_digest = digest(current)
        if current_digest == ctx.intent["before"]:
            return
        if current_digest != ctx.data.get("after"):
            raise env_ops.JournalError("The environment receipt is unrelated to the pending operation. Keep it for repair.")
        scope = ctx.intent["plan"]["scope"]
        before = dict(current)
        previous = ctx.intent["previous"]
        if previous is None:
            del before[scope]
        elif ctx.intent["plan"]["operation"] == "rebuild":
            record = current[scope]
            before[scope] = {**record, "generations": record["generations"] | _row(root, ctx.intent["replaced"])}
        else:
            selected = ctx.data["selected"]
            generations = dict(current[scope]["generations"])
            if ctx.intent.get("replaced") is not None:
                generations[selected] = ctx.intent["replaced"]
            elif selected != "original":
                generations.pop(selected, None)
            before[scope] = {**current[scope], "active": previous, "generations": generations}
        if digest(before) != ctx.intent["before"]:
            raise env_ops.JournalError("The pending operation cannot restore the previous receipt.")
        record = current[scope]
        restored = before.get(scope, {})
        for number, reference in record["generations"].items():
            if (reference == restored.get("generations", {}).get(number)
                    and (number != record["active"] or number == restored.get("active"))):
                continue
            observed = _observe_selected(root, scope, record, number)
            approved = _row(root, reference)["packages"]
            changed = [name for name, row in observed[1].items()
                       if row["version"] != approved.get(name, {}).get("version")]
            if changed:
                raise ValueError(f"Generation {number} has unreviewed packages: {', '.join(sorted(changed))}. "
                                 "Save these packages and uninstall them from that generation before retrying "
                                 "`engram apps recover rollback`.")
        if record["active"] == "original" and restored.get("active") != "original":
            _verify_target(root, scope, current, "original")
        publish(root, current, before)

    return [env_ops.Step("environment-switch", switch, undo=undo)]


def recovery_steps(root, active):
    from core import env_ops
    from core.apps_plan import digest

    intent = active["intent"]
    plan = intent["plan"]
    if intent["root_id"] != apps_store._root_id(root):
        raise env_ops.JournalError("Restore the original installation folder before recovery.")
    if intent.get("version") != 2 or not {"scope", "operation", "adapter"} <= plan.keys():
        raise env_ops.JournalError("The environment operation has an incomplete intent. Keep it for repair.")
    current = digest(_index(root))
    if current != intent["before"] and current != active["data"].get("after"):
        raise env_ops.JournalError("The environment receipt is unrelated to the pending operation. Keep it for repair.")
    return _steps_for_environment(root)


def apply_environment(root, body, *, crash_after=None):
    from core import main_venv

    root = absolute_plain(root)
    if body["scope"] == main_venv.SCOPE:
        if body["root_id"] != apps_store._root_id(root):
            raise apps_store.Stale("This preview belongs to another installation. Create a fresh preview.")
        return main_venv.apply(root, body, crash_after=crash_after)
    from core import env_ops
    from core.apps_plan import digest

    scope = apps_catalog.valid_id(body["scope"])
    _adapter(body["adapter"])

    def prepare():
        before = _index(root)
        if body["root_id"] != apps_store._root_id(root) or body["before"] != digest(before):
            raise apps_store.Stale("The installation or environment receipt changed. Create a fresh preview.")
        operation = body["operation"]
        target = body.get("target")
        plan = {"scope": scope, "operation": operation, "adapter": body["adapter"]}
        record = before.get(scope)
        replaced = None
        if "observations" not in body:
            raise apps_store.Stale("The preview lacks a package review. Create a fresh preview.")
        _verify_observations(root, scope, record, body)
        staged = {}
        if operation == "takeover" and scope not in before:
            _original(root, scope, before, target["original"])
            staged["1"] = target
        elif operation in ("add", "update", "adopt") and scope in before:
            if record["active"] == "original":
                _verify_target(root, scope, before, "original")
            staged["next"] = target
        elif operation == "rebuild" and scope in before:
            staged = body["targets"]
            plan["generations"] = list(staged)
            replaced = _save(root, {number: record["generations"][number] for number in staged})
        elif operation == "rollback" and scope in before:
            generation = body["generation"]
            plan["generation"] = generation
            expected = _selected(root, before[scope], generation)
            if expected != target:
                raise apps_store.Stale("The selected rollback target changed. Create a fresh preview.")
            if generation == "original":
                _verify_target(root, scope, before, generation)
            elif _retired(_scope_home(root, scope), target):
                raise ValueError("That generation was retired. Choose a different generation.")
            elif "rebuild_runtime" in body:
                runtime = body["rebuild_runtime"]
                if not (target["runtime"].get("embedded") and runtime.get("embedded")):
                    raise ValueError("Only an embedded Python generation can be rebuilt for the current runtime.")
                adapter = _adapter(target["adapter"])
                rebind = {**target, "runtime": runtime}
                adapter.verify_build_runtime(root, rebind)
                adapter.verify_inputs(root, rebind)
                plan["rebuild_runtime"] = _save(root, {**runtime, "seal": _save(root, runtime["seal"])})
            if generation != "original":
                replaced = before[scope]["generations"][generation]
            if body.get("replay"):
                plan["replay"] = True
            plan["approval"] = _save(root, {"observations": body["observations"]})
        else:
            raise apps_store.Stale("The environment ownership changed. Create a fresh preview.")
        if staged:
            stages = set(_preview_folders(root, scope))
            for target in staged.values():
                if target["adapter"] != body["adapter"]:
                    raise ValueError("The environment manager does not match the preview.")
                stage = absolute_plain(target["staged_wheels"]).parent
                if stage not in stages:
                    raise ValueError("The approved preview folder is missing. Create a new preview.")
                _adapter(target["adapter"]).verify_staged(target, root)
            approval = digest(body)
            folder = absolute_plain(next(iter(staged.values()))["staged_wheels"]).parent
            path = (folder / f"approval-{approval}.json").relative_to(root).as_posix()
            apps_store._publish(root, {}, body, state_path=path)
            plan.update(approval=approval, approval_path=path)
        return {"version": 2, "root_id": body["root_id"], "before": body["before"], "plan": plan,
                "previous": record["active"] if record else None, "replaced": replaced}

    return _execute_environment(root, scope, prepare, crash_after,
                                "Resolve the reported issue and create a fresh preview.")


def _execute_environment(root, scope, prepare, crash_after, advice):
    python_registry._plain(root, "data/state/env-op.journal.jsonl")
    try:
        result = env_ops.execute(
            root, env_ops.ENVIRONMENT_KIND, _steps_for_environment(root),
            paths={"scope": _scope_home(root, scope)}, prepare_once=prepare,
            crash_after=crash_after,
        )
    except env_ops.JournalError as error:
        raise ValueError(f"{error}. Run engram apps recover resume or engram apps recover rollback.") from error
    except apps_store.Stale:
        raise
    except (OSError, ValueError) as error:
        raise ValueError(f"{error} {advice}") from error
    if result["status"] != "success":
        if env_ops.active_journal(root):
            advice = "Run engram apps recover resume or engram apps recover rollback."
        raise ValueError(f"{result['detail']}. {advice}")
    return result


def resolve_entry_point(root, scope, entry, *, launcher_only=False):
    from core import env_ops

    root = absolute_plain(root)
    scope = apps_catalog.valid_id(scope)
    active = env_ops.active_journal(root)
    if active:
        intent = active["intent"]
        plan = intent.get("plan") if isinstance(intent, dict) else None
        pending_scope = plan.get("scope") if isinstance(plan, dict) else None
        if active["kind"] != env_ops.ENVIRONMENT_KIND or pending_scope in (None, scope):
            raise ValueError("An environment operation is unfinished. Run engram apps recover resume "
                             "or engram apps recover rollback before launching.")
    state = _index(root)
    if scope not in state:
        raise ValueError("Choose a managed environment scope.")
    record = state[scope]
    generation = record["active"]
    row = _selected(root, record, generation)
    adapter = _adapter(row["adapter"])
    try:
        folder = _verify_target(root, scope, state, generation, item=row, fast=True)
    except (OSError, ValueError) as error:
        rollback = preview_command(scope, "--rollback", "1" if generation == "original" else generation)
        if generation == "original":
            raise ValueError(f"{error}\nReturn to a managed generation with:\n{rollback}") from error
        package = adapter.package_for_file(root, row, error.path) if isinstance(error, SealError) else None
        if package:
            adopt = preview_command(scope, "--adopt")
            raise ValueError(f"{error} (package {package})\nPreview to take in manual pip changes:\n{adopt}"
                             f"\nOr preview rollback to undo them:\n{rollback}") from error
        raise ValueError(f"{error}\nPreview rollback to restore the approved environment:\n{rollback}") from error
    return adapter.resolve_entry_point(folder, row, entry, launcher_only=launcher_only)


def retirement_target(root, scope, number):
    if env_ops.active_journal(root):
        raise ValueError("Finish recovery before retiring a generation.")
    record = _index(root).get(apps_catalog.valid_id(scope))
    if not record or number not in record["generations"]:
        raise ValueError("Choose an owned generation to retire.")
    if number in ("1", record["active"]):
        raise ValueError("Keep generation 1 and the active generation available.")
    row = _selected(root, record, number)
    folder = generation_path(root, scope, row)
    if not folder.is_dir() or _retired(folder.parent, row):
        raise ValueError("That generation is already retired or missing.")
    return folder


def retire_generation(root, scope, number):
    from uuid import uuid4
    from core import env_lock

    root = absolute_plain(root)
    with env_lock.guard(root, "apps-environment-retire"):
        folder = retirement_target(root, scope, number)
        destination = folder.with_name(f"retired-{folder.name}-{uuid4().hex}")
        try:
            return folder.rename(destination)
        except OSError as error:
            raise ValueError("The folder could not be renamed. Close programs and files using it, then retry.") from error


def managed_findings(root):
    state = _index(root)
    findings = []
    for scope, record in state.items():
        embedded_drift = []
        numbers = list(record["generations"])
        if record["active"] == "original":
            numbers.append("original")
        for number in numbers:
            row = _selected(root, record, number)
            if number != "original" and _retired(_scope_home(root, scope), row):
                continue
            added = []
            try:
                _verify_target(root, scope, state, number, item=row, added=added)
            except (OSError, ValueError) as error:
                rollback = "1" if number == "original" else number
                detail = f"Run {preview_command(scope, '--rollback', rollback)}"
                if number != "original" and row["runtime"].get("embedded"):
                    try:
                        _adapter(row["adapter"]).verify_build_runtime(root, row)
                    except (OSError, ValueError):
                        embedded_drift.append(f"generation {number}: {error}")
                        continue
                findings.append({"name": "managed_pip", "ok": False, "level": "warning",
                    "detail": f"{scope} generation {number}: {error}. {detail}"})
            if added:
                findings.append({"name": "managed_pip", "ok": True, "level": "info",
                    "detail": f"{scope} generation {number}, added: " + ", ".join(sorted(set(added)))})
        if embedded_drift:
            findings.append({"name": "managed_pip", "ok": False, "level": "warning",
                "detail": f"{scope}: {'; '.join(embedded_drift)}. "
                          f"Run engram apps environment rebuild {scope}"})
    return findings


def _preview_folders(root, scope):
    from core.apps_inventory_scan import linked

    parent = python_registry._plain(root, PREVIEW_HOME)
    for folder in sorted(parent.glob("preview-*")):
        if not re.fullmatch(r"preview-[a-z0-9_]{8}", folder.name) or linked(folder.lstat()) or not folder.is_dir():
            continue
        marker = python_registry._plain(folder, "scope")
        if marker.is_file() and marker.stat().st_size <= 64 and marker.read_text("utf-8") == scope:
            yield folder


def discard_preview(root, scope, name):
    import shutil
    from core import env_lock

    root = absolute_plain(root)
    scope = apps_catalog.valid_id(scope)
    with env_lock.guard(root, "apps-environment-discard"):
        if env_ops.active_journal(root):
            raise ValueError("Finish recovery before discarding a preview.")
        for folder in _preview_folders(root, scope):
            if folder.name == name:
                shutil.rmtree(folder)
                return
        raise ValueError("Choose a preview shown by list for this scope.")


def _folder_bytes(folder):
    from core.apps_inventory_scan import linked

    total = 0
    with os.scandir(folder) as entries:
        for entry in entries:
            info = entry.stat(follow_symlinks=False)
            if not linked(info):
                total += _folder_bytes(entry.path) if entry.is_dir(follow_symlinks=False) else info.st_size
    return total


def _leftover(name):
    return bool(re.fullmatch(r"(?:g[1-9][0-9]*|inputs)-[a-f0-9]{32}|v-[a-z0-9_]{8}", name))


def _generation_folders(root, scope):
    from core.apps_inventory_scan import linked

    scope = apps_catalog.valid_id(scope)
    record = _index(root).get(scope, {})
    home = _scope_home(root, scope)
    kept = {number: _row(root, ref) for number, ref in record.get("generations", {}).items()}
    generations = {row["path"]: number for number, row in kept.items()}
    inputs = {Path(row["inputs"]).name for row in kept.values()}
    if home.is_dir():
        for folder in sorted(home.iterdir()):
            if linked(folder.lstat()) or not folder.is_dir() or folder.name in inputs:
                continue
            name = folder.name
            retired = re.fullmatch(r"retired-(g[1-9][0-9]*-[a-f0-9]{32})-[a-f0-9]{32}", name)
            number = generations.get(retired[1] if retired else name)
            status = "retired" if retired else (
                "active" if number and number == record.get("active") else "retained" if number else
                "unbound" if _leftover(name) else "unrecognized"
            )
            yield folder, number, status


def managed_inventory(root, scope):
    from core import main_venv

    if scope == main_venv.SCOPE:
        root = absolute_plain(root)
        return main_venv.managed_inventory(root) | {
            "previews": [{"folder": folder.name, "bytes": _folder_bytes(folder)}
                         for folder in _preview_folders(root, scope)],
        }
    root = absolute_plain(root)
    env_ops.active_journal(root)
    rows = [{"folder": folder.name, "generation": number, "status": status, "bytes": _folder_bytes(folder)}
            for folder, number, status in _generation_folders(root, scope)]
    for folder in _preview_folders(root, scope):
        rows.append({"folder": folder.name, "generation": None, "status": "preview", "bytes": _folder_bytes(folder)})
    return rows


def clean_leftovers(root, scope):
    import shutil
    from core import env_lock

    root = absolute_plain(root)
    scope = apps_catalog.valid_id(scope)
    with env_lock.guard(root, "apps-environment-clean"):
        if env_ops.active_journal(root):
            raise ValueError("Run engram apps recover resume or engram apps recover rollback before cleanup.")
        record = _index(root).get(scope, {})
        retained = [_row(root, ref) for ref in record.get("generations", {}).values()]
        adapter = _adapter(record.get("adapter", "pip"))
        holdings = set()
        for row in retained:
            try:
                holdings.update(adapter.cleanup_packages(generation_path(root, scope, row)))
            except (OSError, ValueError):
                pass  # Unreadable packages cannot establish that another copy exists.
        versions = {(name, package["version"]) for row in retained for name, package in row["packages"].items()}
        holdings.update(package for package, _ in adapter.retained_wheels(root, retained, versions - holdings))
        home = _scope_home(root, scope)
        removed, kept = [], {}
        for folder, _, status in _generation_folders(root, scope):
            if status == "unbound":
                folder = python_registry._plain(home, folder.name)
                try:
                    unique = adapter.cleanup_packages(folder) - holdings
                except (OSError, ValueError) as error:
                    kept[str(folder)] = f"could not review installed packages ({error})"
                    continue
                if unique:
                    packages = ", ".join(f"{name}=={version}" for name, version in sorted(unique))
                    kept[str(folder)] = (f"no retained generation or wheel contains {packages}. "
                                         "This folder may be deleted by hand once those packages are no longer needed.")
                    continue
                try:
                    shutil.rmtree(folder)
                except OSError as error:
                    raise ValueError(f"Could not remove {folder.name}. Close programs using it, then retry cleanup.") from error
                removed.append(folder.name)
        return removed, kept
