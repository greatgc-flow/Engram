"""Managed environment receipts, generation selection and journaled publication."""

import os
from pathlib import Path
import re
from types import SimpleNamespace

from core import apps_catalog, apps_store, env_ops, python_registry
from core.apps_inventory_scan import plain_absolute

ENVIRONMENT_STATE = "data/state/apps/environments.json"
ENVIRONMENT_HOME = "data/apps/environments"
PREVIEW_HOME = "data/temp/apps-resolver"
_OBJECT_HOME = "data/state/apps/environment-records"
_RUNTIME_LOCAL = {"lib/site-packages", "scripts", "pip-cache"}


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


def _row(root, value):
    from core.apps_plan import digest

    if isinstance(value, dict):
        return value
    row = apps_catalog.read(python_registry._plain(root, _object_path(value)))
    if digest(row) != value:
        raise ValueError("A managed environment record changed. Inspect apps environment state.")
    sealed = row.get("runtime", row)
    if isinstance(sealed.get("seal"), str):
        sealed["seal"] = _row(root, sealed["seal"])
    return row


def _save_row(root, row):
    runtime = row["runtime"]
    return _save(root, {**row, "runtime": {**runtime, "seal": _save(root, runtime["seal"])}})


def receipt(root):
    return {scope: {**record, "original": _row(root, record["original"]), "generations": {
        number: _row(root, row) for number, row in record["generations"].items()
    }} for scope, record in _index(root).items()}


def publish(root, before, after):
    apps_store._publish(root, before, after, state_path=ENVIRONMENT_STATE)


def absolute_plain(path):
    path = Path(os.path.abspath(path))
    plain_absolute(path)
    return path


def _tree_members(folder, *, skip_runtime_local=False, runtime_links=None):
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
            if entry.name == "__pycache__":
                continue
            child = Path(entry.path)
            info = entry.stat(follow_symlinks=False)
            relative = child.relative_to(folder).as_posix()
            if skip_runtime_local and relative.casefold() in _RUNTIME_LOCAL:
                continue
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


def generation_digests(folder, *, runtime=False, runtime_links=None):
    from core.apps_artifact import hashed
    from core.apps_plan import digest

    files = {}
    for relative, path, length in _tree_members(
        absolute_plain(folder), skip_runtime_local=runtime, runtime_links=runtime_links,
    ):
        if length is not None:
            info = path.lstat()
            link = runtime_links is not None and path.is_symlink()
            files[relative] = [length, info.st_mtime_ns, os.readlink(path) if link else hashed(path), link]
    return {"digest": digest({name: [row[2], row[3]] for name, row in files.items()}), "files": files}


def verify_seal(folder, seal, *, fast=False, added=None, runtime=False):
    import stat
    from core.apps_artifact import hashed
    from core.apps_inventory_scan import linked

    expected = {}
    for name, row in seal["files"].items():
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
                    raise ValueError(f"Approved file or directory changed: {name}")
                if added is None or entry.name == "__pycache__" or (
                    runtime and name.casefold() in _RUNTIME_LOCAL
                ):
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
            raise ValueError(f"Approved file missing: {name}")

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


def _selected(root, record, generation):
    return _row(root, record["original"] if generation == "original" else record["generations"][generation])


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


def preview_environment(root, request):
    from core.apps_plan import digest

    root = absolute_plain(root)
    scope = apps_catalog.valid_id(request["scope"])
    before = _index(root)
    existing = before.get(scope)
    operation = request["operation"]
    notes = []
    body = {
        "kind": env_ops.ENVIRONMENT_KIND,
        "status": "BLOCKED", "scope": scope, "operation": operation, "adapter": request["adapter"],
        "root_id": apps_store._root_id(root), "before": digest(before), "notes": notes,
        "previous": existing["active"] if existing else None,
        "rollback": "1" if existing else "original (while its files and runtime match)",
    }
    try:
        if operation == "rollback":
            generation = str(request.get("generation") or "1")
            if not existing or (generation != "original" and generation not in existing["generations"]):
                raise ValueError("Choose an existing generation or the original environment.")
            body["generation"] = generation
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
                except (OSError, ValueError):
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
        elif operation == "takeover" and existing is None:
            body["target"] = _adapter(request["adapter"]).preview(root, {**request, "scope": scope}, None, notes)
            _original(root, scope, before, body["target"]["original"])
        elif operation in ("add", "update") and existing and existing["adapter"] == request["adapter"]:
            active = existing["active"]
            _verify_target(root, scope, before, active)
            previous = _selected(root, existing, "1" if active == "original" else active)
            body["target"] = _adapter(request["adapter"]).preview(root, {**request, "scope": scope}, previous, notes)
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


def _after_image(ctx, before):
    plan, root = ctx.intent["plan"], ctx.sys_dir
    scope, operation = plan["scope"], plan["operation"]
    existing = before.get(scope)
    if operation == "rollback":
        target = _selected(root, existing, plan["generation"])
    else:
        from core.apps_plan import digest

        body = apps_catalog.read(python_registry._plain(root, plan["approval_path"]))
        if digest(body) != plan["approval"]:
            raise ValueError("The approved preview changed during recovery.")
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
        try:
            _verify_target(root, scope, before, number, item=target)
        except (OSError, ValueError):
            if number == "original" or _retired(_scope_home(root, scope), target):
                raise
        else:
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


def _steps_for_environment(root):
    from core import env_ops
    from core.apps_plan import digest

    def switch(ctx):
        scope = ctx.intent["plan"]["scope"]
        current = _index(root)
        current_digest = digest(current)
        if current_digest == ctx.data.get("after"):
            _verify_target(root, scope, current, current[scope]["active"])
            return
        if current_digest != ctx.intent["before"]:
            raise env_ops.JournalError("The environment receipt is unrelated to the pending operation. Keep it for repair.")
        after = _after_image(ctx, current)
        selected = after[scope]["active"]
        if ctx.intent["plan"]["operation"] == "takeover":
            _original(root, scope, current, _row(root, after[scope]["original"]))
        _verify_target(root, scope, after, selected)
        if ctx.checkpoint is None:
            raise ValueError("Environment writes require a durable journal.")
        ctx.checkpoint({"after": digest(after), "selected": selected})
        publish(root, current, after)
        _verify_target(root, scope, after, selected)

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
    from core import env_ops
    from core.apps_plan import digest

    root = absolute_plain(root)
    scope = apps_catalog.valid_id(body["scope"])
    _adapter(body["adapter"])
    python_registry._plain(root, "data/state/env-op.journal.jsonl")

    def prepare():
        before = _index(root)
        if body["root_id"] != apps_store._root_id(root) or body["before"] != digest(before):
            raise apps_store.Stale("The installation or environment receipt changed. Create a fresh preview.")
        operation = body["operation"]
        target = body["target"]
        plan = {"scope": scope, "operation": operation, "adapter": body["adapter"]}
        record = before.get(scope)
        replaced = None
        if target["adapter"] != body["adapter"]:
            raise ValueError("The environment manager does not match the preview.")
        if operation == "takeover" and scope not in before:
            _original(root, scope, before, target["original"])
            _adapter(target["adapter"]).verify_staged(target, root)
        elif operation in ("add", "update") and scope in before:
            _verify_target(root, scope, before, before[scope]["active"])
            _adapter(target["adapter"]).verify_staged(target, root)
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
        else:
            raise apps_store.Stale("The environment ownership changed. Create a fresh preview.")
        if operation != "rollback":
            stage = absolute_plain(target["staged_wheels"]).parent
            if stage not in _preview_folders(root, scope):
                raise ValueError("The approved preview folder is missing. Create a new preview.")
            approval = digest(body)
            path = (stage / f"approval-{approval}.json").relative_to(root).as_posix()
            apps_store._publish(root, {}, body, state_path=path)
            plan.update(approval=approval, approval_path=path)
        return {"version": 2, "root_id": body["root_id"], "before": body["before"], "plan": plan,
                "previous": record["active"] if record else None, "replaced": replaced}

    result = env_ops.execute(
        root, env_ops.ENVIRONMENT_KIND, _steps_for_environment(root),
        paths={"scope": _scope_home(root, scope)}, prepare_once=prepare,
        crash_after=crash_after,
    )
    if result["status"] != "success":
        raise ValueError(result["detail"])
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
            raise ValueError("An environment operation is unfinished. Run apps recover before launching.")
    state = _index(root)
    if scope not in state:
        raise ValueError("Choose a managed environment scope.")
    record = state[scope]
    generation = record["active"]
    row = _selected(root, record, generation)
    folder = _verify_target(root, scope, state, generation, item=row, fast=True)
    return _adapter(row["adapter"]).resolve_entry_point(folder, row, entry, launcher_only=launcher_only)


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
                findings.append({"name": "managed_pip", "ok": False, "level": "warning",
                    "detail": f"{scope} generation {number}: {error}. Run apps environment preview "
                              f"{scope} --rollback {rollback} --write-plan rebuild-{scope}-{rollback}.json"})
            if added:
                findings.append({"name": "managed_pip", "ok": True, "level": "info",
                    "detail": f"{scope} generation {number}, added: " + ", ".join(sorted(set(added)))})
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


def managed_inventory(root, scope):
    from core.apps_inventory_scan import linked

    root = absolute_plain(root)
    scope = apps_catalog.valid_id(scope)
    record = _index(root).get(scope, {})
    home = _scope_home(root, scope)
    rows = []
    generations = {_row(root, row)["path"]: number for number, row in record.get("generations", {}).items()}
    if home.is_dir():
        for folder in sorted(home.iterdir()):
            if linked(folder.lstat()) or not folder.is_dir() or folder.name.startswith("inputs-"):
                continue
            name = folder.name
            retired = re.fullmatch(r"retired-(g[1-9][0-9]*-[a-f0-9]{32})-[a-f0-9]{32}", name)
            number = generations.get(retired[1] if retired else name)
            status = "retired" if retired else (
                "active" if number and number == record.get("active") else "retained" if number else "unbound"
            )
            rows.append({"folder": folder.name, "generation": number, "status": status, "bytes": _folder_bytes(folder)})
    for folder in _preview_folders(root, scope):
        rows.append({"folder": folder.name, "generation": None, "status": "preview", "bytes": _folder_bytes(folder)})
    return rows
