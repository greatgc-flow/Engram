"""Managed environment receipts, generation selection and journaled publication."""

import json
import os
from pathlib import Path
import re
from types import SimpleNamespace

from core import apps_catalog, apps_store, env_ops, python_registry
from core.apps_inventory_scan import plain_absolute

ENVIRONMENT_STATE = "data/state/apps/environments.json"
ENVIRONMENT_HOME = "data/apps/environments"


def receipt(root):
    return apps_store._state(root, state_path=ENVIRONMENT_STATE)


def publish(root, before, after):
    apps_store._publish(root, before, after, state_path=ENVIRONMENT_STATE)


def absolute_plain(path):
    path = Path(os.path.abspath(path))
    plain_absolute(path)
    return path


def _tree_members(folder, *, skip_runtime_local=False, omit_caches=False):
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
            info = entry.stat(follow_symlinks=False)
            relative = child.relative_to(folder).as_posix()
            if skip_runtime_local and relative.casefold() in {"lib/site-packages", "scripts", "pip-cache"}:
                continue
            if linked(info):
                raise ValueError("A linked file or directory cannot be managed: " + relative)
            if stat.S_ISDIR(info.st_mode):
                if omit_caches and child.name == "__pycache__" and all(
                    item.suffix == ".pyc" and not linked(item.lstat()) and item.is_file()
                    for item in child.iterdir()
                ):
                    continue
                yield relative, child, None
                pending.append(child)
            elif stat.S_ISREG(info.st_mode):
                yield relative, child, info.st_size
            else:
                raise ValueError("An unsupported file was found: " + relative)


def generation_digests(folder, *, runtime=False, omit_caches=False):
    from core.apps_artifact import hashed
    from core.apps_plan import digest

    members = []
    size = 0
    for relative, path, length in _tree_members(
        absolute_plain(folder), skip_runtime_local=runtime, omit_caches=omit_caches,
    ):
        if length is None:
            members.append((relative, "directory", ""))
        else:
            size += length
            members.append((relative, "file", hashed(path)))
    return {"digest": digest(sorted(members)), "bytes": size}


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
        inputs_match=apps_pip.inputs_match,
        recover_inputs=apps_pip.recover_inputs,
        attempt_inputs=apps_pip.attempt_inputs,
        retain_inputs=apps_pip.retain_inputs,
        build_generation=apps_pip.build_generation,
        resolve_entry_point=apps_pip.resolve_entry_point,
    )


def _original(root, scope, state, target):
    path = absolute_plain(target["path"])
    if root.is_relative_to(path) or path.is_relative_to(root / ENVIRONMENT_HOME):
        raise ValueError("Choose a separately owned environment outside Engram's managed generations.")
    for key, record in state.items():
        other = absolute_plain(record["original"]["path"])
        if key != scope and (path.is_relative_to(other) or other.is_relative_to(path)):
            raise ValueError("This original overlaps an environment already taken over.")
    if generation_digests(path) != target["seal"]:
        raise ValueError("The original environment files changed. Use generation 1 or review a fresh takeover.")
    _adapter(target["adapter"]).verify_original_runtime(root, target)
    return path


def _retired(home, row):
    return any(home.glob(f"retired-{row['path']}-*"))


def _verify_target(root, scope, state, generation):
    record = state[scope]
    if generation == "original":
        return _original(root, scope, state, record["original"])
    item = record["generations"][generation]
    folder = generation_path(root, scope, item)
    if _retired(folder.parent, item):
        raise ValueError("That generation was retired. Choose a different generation.")
    if generation_digests(folder) != item["seal"]:
        raise ValueError("The managed generation files changed. Preview rollback to rebuild it.")
    _adapter(item["adapter"]).verify_build_runtime(root, item, folder)
    return folder


def preview_environment(root, request):
    from core.apps_plan import digest

    root = absolute_plain(root)
    scope = apps_catalog.valid_id(request["scope"])
    before = receipt(root)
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
                body["target"] = existing["original"]
            else:
                target = existing["generations"][generation]
                folder = generation_path(root, scope, target)
                if _retired(folder.parent, target):
                    raise ValueError("That generation was retired. Choose a different generation.")
                try:
                    _verify_target(root, scope, before, generation)
                except (OSError, ValueError):
                    _adapter(target["adapter"]).verify_inputs(root, target)
                    notes.append("The selected generation will be rebuilt from its retained inputs.")
                body["target"] = target
        elif operation == "takeover" and existing is None:
            body["target"] = _adapter(request["adapter"]).preview(root, request, None, notes)
            _original(root, scope, before, body["target"]["original"])
        elif operation in ("add", "update") and existing and existing["adapter"] == request["adapter"]:
            active = existing["active"]
            _verify_target(root, scope, before, active)
            previous = existing["generations"]["1" if active == "original" else active]
            body["target"] = _adapter(request["adapter"]).preview(root, request, previous, notes)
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
    retained = None
    for item in (previous.get("inputs"), target.get("inputs")):
        if item and adapter.inputs_match(root, target, item):
            retained = item
            break
    if retained is None:
        target = adapter.recover_inputs(root, target, previous)
        if previous.get("inputs") and adapter.inputs_match(root, target, previous["inputs"]):
            retained = previous["inputs"]
        else:
            adapter.verify_staged(target)
    ident = uuid4().hex
    candidate = home / f"g{number}-{ident}"
    inputs = retained or (home / f"inputs-{ident}").relative_to(root).as_posix()
    attempt = {"candidate": candidate.relative_to(root).as_posix(), "inputs": inputs}
    ctx.checkpoint({"attempt": adapter.attempt_inputs(target, attempt)})
    home.mkdir(parents=True, exist_ok=True)
    if retained is None:
        retain_inputs(python_registry._plain(root, inputs), root, target)
    row = build_generation(candidate, root, target, inputs)
    return {**row, "path": candidate.name, "inputs": inputs}


def _after_image(ctx):
    plan, before, root = ctx.intent["plan"], ctx.intent["before"], ctx.sys_dir
    scope, operation, target = plan["scope"], plan["operation"], plan["target"]
    existing = before.get(scope)
    if operation == "takeover":
        _original(root, scope, before, target["original"])
        number = "1"
        record = {"adapter": target["adapter"], "original": target["original"], "generations": {}}
    else:
        record = {**existing, "generations": dict(existing["generations"])}
        number = str(max(map(int, record["generations"])) + 1)
    if operation == "rollback":
        number = plan["generation"]
        try:
            _verify_target(root, scope, before, number)
        except (OSError, ValueError):
            if number == "original" or _retired(_scope_home(root, scope), target):
                raise
            record["generations"][number] = _attempt(ctx, target, number)
    else:
        record["generations"][number] = _attempt(ctx, target, number)
    return {**before, scope: {**record, "active": number}}


def _steps_for_environment(root):
    from core import env_ops

    def switch(ctx):
        before = ctx.intent["before"]
        scope = ctx.intent["plan"]["scope"]
        current = receipt(root)
        after = ctx.data.get("after")
        if after is not None and current == after:
            _verify_target(root, scope, after, after[scope]["active"])
            return
        if current != before:
            raise env_ops.JournalError("The environment receipt is unrelated to the pending operation. Keep it for repair.")
        after = _after_image(ctx)
        selected = after[scope]["active"]
        if ctx.intent["plan"]["operation"] == "takeover":
            _original(root, scope, before, after[scope]["original"])
        _verify_target(root, scope, after, selected)
        if ctx.checkpoint is None:
            raise ValueError("Environment writes require a durable journal.")
        ctx.checkpoint({"after": after})
        publish(root, before, after)
        _verify_target(root, scope, after, selected)

    def undo(ctx):
        before = ctx.intent["before"]
        if receipt(root) != before:
            publish(root, ctx.data.get("after"), before)

    return [env_ops.Step("environment-switch", switch, undo=undo)]


def recovery_steps(root, active):
    from core import env_ops

    intent = active["intent"]
    plan = intent["plan"]
    if intent["root_id"] != apps_store._root_id(root):
        raise env_ops.JournalError("Restore the original installation folder before recovery.")
    if not {"scope", "operation", "target", "adapter"} <= plan.keys():
        raise env_ops.JournalError("The environment operation has an incomplete intent. Keep it for repair.")
    current = receipt(root)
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
        before = receipt(root)
        if body["root_id"] != apps_store._root_id(root) or body["before"] != digest(before):
            raise apps_store.Stale("The installation or environment receipt changed. Create a fresh preview.")
        operation = body["operation"]
        target = body["target"]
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
            collection = before[scope]
            expected = collection["original"] if generation == "original" else collection["generations"].get(generation)
            if expected != target:
                raise apps_store.Stale("The selected rollback target changed. Create a fresh preview.")
            if generation == "original":
                _verify_target(root, scope, before, generation)
            elif _retired(_scope_home(root, scope), target):
                raise ValueError("That generation was retired. Choose a different generation.")
        else:
            raise apps_store.Stale("The environment ownership changed. Create a fresh preview.")
        intent = {"version": 1, "root_id": body["root_id"], "before": before, "plan": body}
        reserved = sum(len(json.dumps(image, ensure_ascii=True)) for image in (intent, before, target))
        if reserved + (64 << 10) > env_ops.ENVIRONMENT_JOURNAL_LIMIT:
            raise ValueError("This plan and its receipt images exceed the journal size limit.")
        return intent

    result = env_ops.execute(
        root, env_ops.ENVIRONMENT_KIND, _steps_for_environment(root),
        paths={"scope": _scope_home(root, scope)}, prepare_once=prepare,
        crash_after=crash_after, journal_limit=env_ops.ENVIRONMENT_JOURNAL_LIMIT,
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
    state = receipt(root)
    if scope not in state:
        raise ValueError("Choose a managed environment scope.")
    record = state[scope]
    generation = record["active"]
    folder = _verify_target(root, scope, state, generation)
    row = record["original"] if generation == "original" else record["generations"][generation]
    return _adapter(row["adapter"]).resolve_entry_point(folder, row, entry, launcher_only=launcher_only)


def retirement_target(root, scope, number):
    if env_ops.active_journal(root):
        raise ValueError("Finish recovery before retiring a generation.")
    record = receipt(root).get(apps_catalog.valid_id(scope))
    if not record or number not in record["generations"]:
        raise ValueError("Choose an owned generation to retire.")
    if number in ("1", record["active"]):
        raise ValueError("Keep generation 1 and the active generation available.")
    row = record["generations"][number]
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


def managed_inventory(root, scope):
    from core.apps_inventory_scan import linked

    root = absolute_plain(root)
    record = receipt(root).get(apps_catalog.valid_id(scope), {})
    home = _scope_home(root, scope)
    rows = []
    generations = {row["path"]: number for number, row in record.get("generations", {}).items()}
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
            size = sum(length or 0 for _, _, length in _tree_members(folder))
            rows.append({"folder": folder.name, "generation": number, "status": status, "bytes": size})
    return rows
