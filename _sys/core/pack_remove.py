"""Journaled deactivation that preserves the pack's slot and its data."""
import re

from core import env_manifest, env_ops, pack_apply, pack_launch, python_registry
from core.pack_installed import _generation, _idle, _ordinary_directory, _registry_bytes, _registry_entries, _verify_owner
from core.pack_update_catalog import _matches, _require, decode_metadata, read_metadata
from core.python_registry import _plain

KIND = pack_apply.REMOVE_KIND
UNSHIM = "remove-pack-shim"
QUARANTINE = "quarantine-pack-programs"
STEPS = (UNSHIM, QUARANTINE, pack_apply.PUBLISH)
_OP_ID = re.compile(r"[0-9]{8}T[0-9]{6}Z-" + KIND + r"-[0-9a-f]{8}")
_LANES = ("generations", "venvs")


def _transition(owner, raw, package):
    rows = _registry_entries(owner, raw)
    row = rows.get(package)
    _require(row is not None and row["state"] == "INSTALLED", "pack is not installed")
    after = decode_metadata(raw)
    for entry in after["entries"]:
        if entry["package_id"] == package:
            entry.update(state="DATA_RETAINED", active_generation=None, previous_generation=None,
                         release_manifest_sha256=None, runtime_binding_ids=[])
    after["revision"] += 1
    wire = pack_apply._wire(after)
    _registry_entries(owner, wire.encode("ascii"))
    return row, wire


def _shim(root, package):
    relative = pack_launch.shim_path(package)
    path = _plain(root.parent, relative)
    expected = pack_launch.shim_text(package).encode("ascii")
    if pack_apply._exists(path):
        _require(read_metadata(root.parent, relative, len(expected)) == expected, f"pack shim changed: {relative}")
        return path, True
    return path, False


def _quarantine(slot, op_id):
    return f"{slot}/app/quarantine/{op_id}"


def _plan(root, owner, before, package, op_id):
    row, after = _transition(owner, before, package)
    _verify_owner(root, owner, row)
    slot = row["slot_rel"]
    _, had_shim = _shim(root, package)
    _require(not pack_apply._exists(_plain(root, _quarantine(slot, op_id))), "pack quarantine destination exists")
    moves = []
    for lane in _LANES:
        folder = _plain(root, f"{slot}/app/{lane}")
        if pack_apply._exists(folder):
            _require(_ordinary_directory(folder), f"pack {lane} path is not a directory")
            moves.extend(f"{lane}/{child.name}" for child in sorted(folder.iterdir())
                         if _generation(child.name) and _ordinary_directory(child))
    return {"action": "remove", "package": package, "profile": row["profile"], "slot_rel": slot,
            "had_shim": had_shim, "moves": moves, "before": before.decode("utf-8"), "after": after}


def _steps(root):
    def unshim(ctx):
        path, exists = _shim(root, ctx.data["package"])
        _require(exists == ctx.data["had_shim"], "pack shim changed during removal")
        if exists:
            path.unlink()

    def restore_shim(ctx):
        if ctx.data["had_shim"]:
            package = ctx.data["package"]
            path, exists = _shim(root, package)
            if not exists:
                env_manifest._atomic_write_text(path, pack_launch.shim_text(package))

    def move(ctx, *, undo=False):
        slot = ctx.data["slot_rel"]
        quarantine = _quarantine(slot, ctx.op_id)
        for relative in ctx.data["moves"]:
            live = _plain(root, f"{slot}/app/{relative}")
            retained = _plain(root, f"{quarantine}/{relative}")
            source, target = (retained, live) if undo else (live, retained)
            if undo and not pack_apply._exists(source):
                _require(_ordinary_directory(target), f"pack directory is missing: {relative}")
                continue
            _require(_ordinary_directory(source) and not pack_apply._exists(target),
                     f"pack directory changed during removal: {relative}")
            target.parent.mkdir(parents=True, exist_ok=True)
            pack_apply._rename(source, target)

    def publish(ctx, *, undo=False):
        pack_apply._reconcile(root, ctx.data["before"], ctx.data["after"], undo=undo)

    return [env_ops.Step(UNSHIM, unshim, undo=restore_shim),
            env_ops.Step(QUARANTINE, move, undo=lambda ctx: move(ctx, undo=True)),
            env_ops.Step(pack_apply.PUBLISH, publish, undo=lambda ctx: publish(ctx, undo=True))]


def recovery_steps(root, active, mode):
    data = active["data"]
    package = data["package"]
    _require(package in pack_launch.PACKS and _matches(_OP_ID, active["op_id"]) and data["action"] == "remove",
             "invalid pack removal recovery identity")
    owner = python_registry._installation(root)
    row, after = _transition(owner, data["before"].encode("utf-8"), package)
    _verify_owner(root, owner, row)
    _require(data["after"] == after and data["slot_rel"] == row["slot_rel"] and data["profile"] == row["profile"]
             and type(data["had_shim"]) is bool, "invalid pack removal recovery images")
    moves = data["moves"]
    _require(type(moves) is list and len(moves) == len(set(moves))
             and all(type(item) is str and item.partition("/")[0] in _LANES and _generation(item.partition("/")[2])
                     for item in moves), "invalid pack removal recovery paths")
    _require(mode == "rollback" or all(active["steps"].get(name) == "done" for name in STEPS),
             "An interrupted pack removal can only be rolled back.")
    return _steps(root)


def remove(root, package, *, dry_run, yes, confirm, crash_after=None):
    journal = _idle(root)
    owner = python_registry._installation(root)
    before = _registry_bytes(root)
    row = _registry_entries(owner, before).get(package) if before is not None else None
    _require(row is not None, f"{package} is not installed.")
    if row["state"] == "DATA_RETAINED":
        _verify_owner(root, owner, row)
        _require(journal == _idle(root) and before == _registry_bytes(root), "pack state changed during inspection")
        return {"exit_code": 0, "detail": f"{package} is already removed. Its data is retained."}

    op_id = env_ops.new_op_id(KIND)
    _plan(root, owner, before, package, op_id)
    _require(journal == _idle(root) and before == _registry_bytes(root), "pack state changed during inspection")
    if dry_run:
        return {"exit_code": 0, "detail": f"Would remove {package} and retain its data."}
    if not yes and not confirm(package):
        return {"exit_code": 10, "detail": "Pack removal declined. Use --yes for non-interactive removal."}

    def prepare():
        _require(before == _registry_bytes(root) and owner == python_registry._installation(root),
                 "pack registry changed; review a fresh removal plan")
        return _plan(root, owner, before, package, op_id)

    result = env_ops.execute(root, KIND, _steps(root), op_id=op_id, prepare=prepare, crash_after=crash_after)
    if result["phase"] == "COMMITTED":
        result["detail"] = f"Removed {package}. Its data is retained."
    elif result.get("failed_step"):
        result["detail"] = f"{result['failed_step']}: {result['detail']}"
    return result
