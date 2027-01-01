"""Journaled application of signed managed-pack patches and program restores.

The confirmed public update runs one journal per package. A patch stages the
approved release beside the active generation and builds its venv before
publishing the registry pointer. A restore quarantines the changed program
and rebuilds it and its venv from the exact installed release.
"""
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
from subprocess import TimeoutExpired
import time

from core import env_manifest, env_ops, pack_launch, python_registry
from core.pack_artifact import ensure_artifact
from core.pack_installed import (_COMPAT_SLOTS, _MAX_METADATA, _REGISTRY, ACTIONABLE, Finding, _finding,
                                 _installed_reference, _ordinary_directory, _registry, _registry_bytes,
                                 _registry_entries, _release, _verify_owner, load_artifact, verify_program)
from core.pack_update_catalog import _ID, _SHA256, _matches, _require, decode_metadata, read_metadata
from core.pack_update_catalog import verify_shipped_catalog
from core.python_registry import _plain

KIND = "pack-release-apply"
INSTALL_KIND = "pack-release-install"
REMOVE_KIND = "pack-release-remove"
KINDS = (KIND, INSTALL_KIND, REMOVE_KIND)
QUARANTINE = "quarantine-changed-program"
STAGE = "stage-signed-generation"
BUILD = "build-pack-venv"
PUBLISH = "publish-pack-registry"
_STEPS = {"patch": (STAGE, BUILD, PUBLISH), "restore": (QUARANTINE, STAGE, BUILD)}
_OP_ID = re.compile(r"[0-9]{8}T[0-9]{6}Z-" + re.escape(KIND) + r"-[0-9a-f]{8}")
# Windows MAX_PATH including the terminator; many tools still ignore the long path opt-in.
_MAX_PATH = 260
_FREE_MARGIN = 16 * 1024 * 1024


def _rename(source, target, *, attempts=5, sleep=time.sleep):
    """Rename a directory, retrying briefly while scanners hold freshly written files."""
    for attempt in range(attempts):
        try:
            os.rename(source, target)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            sleep(0.2 * (attempt + 1))


def _wire(doc):
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def _layout(package, action, manifest, op_id):
    """Return the only journal paths an operation on this package may touch."""
    slot = _COMPAT_SLOTS.get(package, f"packages/{package}")
    generation = f"gen-{manifest}"
    return {"slot_rel": slot,
            "generation_rel": f"{slot}/app/generations/{generation}",
            "staging_rel": f"{slot}/app/staging/{op_id}",
            "quarantine_rel": f"{slot}/app/quarantine/{op_id}" if action == "restore" else None}


def _transition(before_raw, package, manifest):
    """Derive the registry after-image of a patch from its before-image."""
    after = deepcopy(decode_metadata(before_raw.encode("ascii")))
    entries = [row for row in after["entries"] if row["package_id"] == package]
    _require(len(entries) == 1 and entries[0]["state"] == "INSTALLED", "patch target is not installed")
    row = entries[0]
    row.update(previous_generation=row["active_generation"], active_generation=f"gen-{manifest}",
               release_manifest_sha256=manifest)
    after["revision"] += 1
    return _wire(after)


def _reconcile(root, before, after, *, undo=False):
    """Write one registry image; the atomic replace leaves only the recorded before or after image."""
    path = _plain(root, _REGISTRY)
    current = _registry_bytes(root)
    old, new = before.encode("utf-8") if before is not None else None, after.encode("utf-8")
    target = old if undo else new
    if current == target:
        return
    _require(current in (old, new), "package registry diverged from the journal; compare "
             f"data/state/package-registry.json with the journal images, then run {env_ops.install_command(root, 'repair --rollback')}")
    if target is None:
        path.unlink()
    else:
        env_manifest._atomic_write_text(path, target.decode("utf-8"))


def _exists(path):
    """Report an existing entry without following links, so dangling junctions count."""
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _remove_tree(root, relative):
    path = _plain(root, relative)
    try:
        _require(_ordinary_directory(path), "refusing to remove a link or non-directory")
    except FileNotFoundError:
        return
    shutil.rmtree(path)


def _stage_generation(root, data, release, members):
    staging = _plain(root, data["staging_rel"])
    staging.mkdir(parents=True)
    for name, payload in sorted(members.items()):
        path = _plain(root, data["staging_rel"] + "/" + name)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    verify_program(root, data["staging_rel"], release)
    generation = _plain(root, data["generation_rel"])
    generation.parent.mkdir(parents=True, exist_ok=True)
    _rename(staging, generation)
    verify_program(root, data["generation_rel"], release)


def _unstage_generation(root, data):
    _remove_tree(root, data["staging_rel"])
    if not data["reuse"]:
        _remove_tree(root, data["generation_rel"])


def _venv_backup(slot, op_id):
    return f"{slot}/app/quarantine/{op_id}-venv"


def _venv_present(root, relative):
    path = _plain(root, relative)
    if not _exists(path):
        return False
    _require(_ordinary_directory(path), f"pack venv path is not a directory: {relative}")
    return True


def _venv_step(root, name, build, *, plan=None):
    """Replace a venv in its final location, with its original held for rollback."""
    def paths(ctx):
        data = ctx.data if plan is None else plan
        relative = data["venv_rel"]
        backup = _plain(root, _venv_backup(data["slot_rel"], python_registry._identifier(ctx.op_id)))
        return data["had_venv"], relative, _plain(root, relative), backup

    def rebuild(ctx):
        had_venv, relative, target, backup = paths(ctx)
        if had_venv and not _exists(backup):
            _require(_ordinary_directory(target), f"pack venv is missing: {relative}")
            backup.parent.mkdir(parents=True, exist_ok=True)
            _rename(target, backup)
        else:
            _remove_tree(root, relative)
        build()

    def undo(ctx):
        had_venv, relative, target, backup = paths(ctx)
        if had_venv and not _exists(backup):
            _require(_ordinary_directory(target), f"previous pack venv is missing: {relative}")
            return
        _remove_tree(root, relative)
        if had_venv:
            _require(_ordinary_directory(backup), "quarantined pack venv is not a directory")
            _rename(backup, target)

    return env_ops.Step(name, rebuild, undo=undo)


def relocation_plan(root, *, op_id=None):
    """Capture the active pack generations for the repair engine's relocation spec."""
    raw = _registry_bytes(root)
    if raw is None:
        return None, []
    owner = python_registry._installation(root)
    digest = sha256(raw).hexdigest()
    specs = []
    for package, row in sorted(_registry_entries(owner, raw).items()):
        if row["state"] == "DATA_RETAINED":
            continue
        _require(row["state"] == "INSTALLED" and package in pack_launch.PACKS and row["profile"] == "lite",
                 f"pack {package} requires recovery before relocation")
        _verify_owner(root, owner, row)
        slot = row["slot_rel"]
        relative = pack_launch.venv_relative(slot, row["active_generation"])
        if op_id is not None:
            _require(not _exists(_plain(root, _venv_backup(slot, op_id))), "pack venv quarantine already exists")
        specs.append({"kind": "pack-venv", "name": f"relocate-pack-{package}", "group": "A",
                      "params": {"package": package, "manifest": row["release_manifest_sha256"],
                                 "registry_digest": digest, "had_venv": _venv_present(root, relative)}})
    return digest, specs


def relocation_step(root, *, package, manifest, registry_digest, had_venv):
    from core import pack_install
    _require(package in pack_launch.PACKS and _matches(_SHA256, manifest) and _matches(_SHA256, registry_digest)
             and type(had_venv) is bool, "invalid pack relocation intent")
    slot = _COMPAT_SLOTS[package]
    relative = pack_launch.venv_relative(slot, f"gen-{manifest}")

    def build():
        raw = _registry_bytes(root)
        _require(raw is not None and sha256(raw).hexdigest() == registry_digest,
                 "pack registry changed; review a fresh relocation plan")
        catalog = verify_shipped_catalog(root, now=datetime.now(timezone.utc))
        owner, rows = _registry(root, catalog, raw)
        row = rows[package]
        _require(row["state"] == "INSTALLED" and row["release_manifest_sha256"] == manifest,
                 "active pack release changed")
        _verify_owner(root, owner, row)
        release = _release(root, _installed_reference(row, catalog))
        verify_program(root, f"{slot}/app/generations/gen-{manifest}", release)
        interpreter = pack_install._managed_python(root, package)
        _require(interpreter is not None, "compatible managed Python is missing; run engram python install")
        pack_install.build_venv(root, package, release, interpreter, slot)

    return _venv_step(root, f"relocate-pack-{package}", build,
                      plan={"slot_rel": slot, "venv_rel": relative, "had_venv": had_venv})


def prepare_copy_ownership(root, new_id):
    """Capture ownership before-images under the repair lock, before rebuilding venvs."""
    owner = python_registry._installation(root)
    raw = _registry_bytes(root)
    runtime = python_registry._read(root)
    images = {"owner": owner}
    if raw is not None:
        images["registry"] = raw.decode("utf-8")
        images["receipts"] = {package: _verify_owner(root, owner, row).decode("utf-8")
                              for package, row in _registry_entries(owner, raw).items()}
    if runtime is not None:
        document = python_registry._decode(root, runtime)
        document.update(installation_id=new_id, revision=document["revision"] + 1)
        images["python"] = {"before": runtime.decode("utf-8"), "after": python_registry._wire_document(document)}
    return {"pack_copy_ownership": images}


def copy_ownership_step(root, *, new_id):
    """Rebind the copied registries and receipts with replayable, atomic file writes."""
    python_registry._identifier(new_id)

    def rebind_receipts(images, before, owner, undo):
        raw = before.encode("utf-8")
        rows = _registry_entries(owner, raw)
        document = decode_metadata(raw)
        document.update(installation_id=new_id, revision=document["revision"] + 1)
        for row in document["entries"]:
            package, slot = row["package_id"], row["slot_rel"]
            relative = f"{slot}/state/ownership.json"
            old = images["receipts"][package].encode("utf-8")
            new = _wire({"installation_id": new_id, "package_id": package, "slot_rel": slot}).encode("ascii")
            _require(sha256(old).hexdigest() == rows[package]["ownership_receipt_sha256"],
                     "copy ownership receipt differs from journal")
            current = read_metadata(root, relative, 4096)
            _require(current in (old, new), "copy ownership receipt diverged from journal images")
            target = old if undo else new
            if current != target:
                env_manifest._atomic_write_text(_plain(root, relative), target.decode("utf-8"))
            row["ownership_receipt_sha256"] = sha256(new).hexdigest()
        return _wire(document)

    def reconcile(ctx, *, undo=False):
        images = ctx.intent.get("pack_copy_ownership") or ctx.data["pack_copy_ownership"]
        owner = images["owner"]
        _require(python_registry._installation(root) == owner and new_id != owner,
                 "copy installation identity changed during relocation")
        before = images.get("registry")
        if before is not None:
            after = rebind_receipts(images, before, owner, undo)
        if "python" in images:
            python_registry._reconcile(ctx, images["python"], undo=undo)
        if before is not None:
            _reconcile(root, before, after, undo=undo)

    return env_ops.Step("rebind-pack-copy", reconcile, undo=lambda ctx: reconcile(ctx, undo=True))


def _steps(root, action, prepared=None, *, with_venv=True):
    """Build the fixed step list from the journaled intent in ctx.data.

    Recovery passes no prepared release, so it can only undo or finish.
    """
    def program():
        _require(prepared and "release" in prepared,
                 "interrupted staging cannot resume; run engram update to roll it back")
        return prepared["release"]

    def stage(ctx):
        data = ctx.data
        if data["reuse"]:
            verify_program(root, data["generation_rel"], program())
            return
        release = program()
        _stage_generation(root, data, release, load_artifact(root, release))

    def unstage(ctx):
        _unstage_generation(root, ctx.data)

    def quarantine(ctx):
        data = ctx.data
        source = _plain(root, data["generation_rel"])
        if not _exists(source):
            return  # A deleted program leaves nothing to keep; staging rebuilds it.
        target = _plain(root, data["quarantine_rel"])
        target.parent.mkdir(parents=True, exist_ok=True)
        _rename(source, target)

    def unquarantine(ctx):
        data = ctx.data
        source = _plain(root, data["quarantine_rel"])
        target = _plain(root, data["generation_rel"])
        if _exists(source):
            _require(not _exists(target), "both quarantined and active programs exist")
            _rename(source, target)

    def publish(ctx):
        _reconcile(root, ctx.data["before"], ctx.data["after"])

    def unpublish(ctx):
        _reconcile(root, ctx.data["before"], ctx.data["after"], undo=True)

    def build():
        from core import pack_install
        release = program()
        data = prepared["data"]
        pack_install.build_venv(root, data["package"], release, prepared["interpreter"], data["slot_rel"])

    built = {QUARANTINE: env_ops.Step(QUARANTINE, quarantine, undo=unquarantine),
             STAGE: env_ops.Step(STAGE, stage, undo=unstage),
             BUILD: _venv_step(root, BUILD, build),
             PUBLISH: env_ops.Step(PUBLISH, publish, undo=unpublish)}
    return [built[name] for name in _STEPS[action] if with_venv or name != BUILD]


def _check_space(root, data, release):
    bases = [data["generation_rel"], data["staging_rel"]]
    if data["quarantine_rel"]:
        bases.append(data["quarantine_rel"])
    longest = max(len(str(Path(root, base, name))) for base in bases for name in release.members)
    _require(longest < _MAX_PATH, f"pack path needs {longest} characters; move Engram to a shorter folder")
    needed = sum(size for size, _ in release.members.values()) + _FREE_MARGIN
    _require(shutil.disk_usage(root).free >= needed, f"pack staging needs {needed} free bytes")


def _plan(root, catalog, finding, raw, op_id, now):
    """Recheck the displayed row under the lifecycle lock and return its journal intent."""
    _require(verify_shipped_catalog(root, now=now) == catalog, "shipped catalog changed; review a fresh update plan")
    current = read_metadata(root, _REGISTRY, _MAX_METADATA)
    _require(current == raw, "package registry changed; review a fresh update plan")
    owner, rows = _registry(root, catalog, raw)
    row = rows.get(finding.package)
    _require(row is not None and row["profile"] == finding.profile, "package registry changed")
    observed = _finding(root, owner, row, catalog, allow_download=False)
    _require(observed == finding and observed.installed_manifest == finding.installed_manifest
             and observed.candidate_manifest == finding.candidate_manifest,
             "package state changed; review a fresh update plan")
    scope = (finding.package, finding.profile)
    action = "patch" if finding.state == "PATCH_CANDIDATE" else "restore"
    manifest = finding.candidate_manifest if action == "patch" else finding.installed_manifest
    publisher = catalog.publishers[scope]["publisher_key_id"]
    release = _release(root, {"package_id": scope[0], "profile": scope[1],
                              "publisher_key_id": publisher, "manifest_sha256": manifest})
    data = {"action": action, "package": scope[0], "profile": scope[1], "manifest_sha256": manifest,
            "before": raw.decode("ascii"), "after": None, "reuse": False, **_layout(scope[0], action, manifest, op_id)}
    _require(row["slot_rel"] == data["slot_rel"], "registry slot differs from the package layout")
    _check_space(root, data, release)
    if action == "patch":
        data["after"] = _transition(data["before"], scope[0], manifest)
        try:
            _plain(root, data["generation_rel"]).lstat()
        except FileNotFoundError:
            pass
        else:
            # Only an exact copy of the approved release may be adopted; anything else stays untouched.
            try:
                verify_program(root, data["generation_rel"], release)
            except ValueError as exc:
                raise ValueError(f"{data['generation_rel']} exists but is not the approved release ({exc}); "
                                 "move it aside and run the update again") from exc
            data["reuse"] = True
    from core import pack_install
    _require(scope[0] in pack_launch.PACKS and scope[1] == "lite", "pack venv build requires a supported Lite pack")
    interpreter = pack_install._managed_python(root, scope[0])
    _require(interpreter is not None, "compatible managed Python is missing; run engram python install")
    venv_rel = pack_launch.venv_relative(data["slot_rel"], f"gen-{manifest}")
    had_venv = _venv_present(root, venv_rel)
    _require(action == "restore" or not had_venv, f"candidate pack venv already exists: {venv_rel}")
    _require(not _exists(_plain(root, _venv_backup(data["slot_rel"], op_id))), "pack venv quarantine already exists")
    return data | {"venv_rel": venv_rel, "had_venv": had_venv}, release, interpreter


def apply(root, catalog, findings, raw, *, now, allow_download=True, crash_after=None, environment_lock=None):
    """Apply actionable rows in order and stop at the first incomplete transaction."""
    pending = [finding for finding in findings if finding.state in ACTIONABLE]
    results = []
    for index, finding in enumerate(pending):
        op_id = env_ops.new_op_id(KIND)
        prepared = {}

        def prepare(finding=finding, op_id=op_id):
            prepared["data"], prepared["release"], prepared["interpreter"] = _plan(
                root, catalog, finding, raw, op_id, now)
            return prepared["data"]

        action = "patch" if finding.state == "PATCH_CANDIDATE" else "restore"
        try:
            if action == "patch" and allow_download:
                reference = catalog.candidates[(finding.package, finding.profile)]
                ensure_artifact(root, _release(root, reference))
            result = env_ops.execute(root, KIND, _steps(root, action, prepared), op_id=op_id,
                                     prepare=prepare, crash_after=crash_after, environment_lock=environment_lock)
        except (OSError, ValueError, TimeoutExpired, env_ops.JournalError) as exc:
            result = {"phase": None, "detail": str(exc), "op_id": op_id}
        results.append((finding, result))
        if result.get("phase") != "COMMITTED":
            results.extend((rest, {"phase": "NOT_ATTEMPTED"}) for rest in pending[index + 1:])
            break
        if prepared["data"]["after"] is not None:
            raw = prepared["data"]["after"].encode("ascii")
    return results


def _with_venv(active):
    # A modern journal records venv intent before BUILD starts. Legacy patches
    # have neither that intent nor a recorded BUILD step.
    return "venv_rel" in active["data"] or "had_venv" in active["data"] or BUILD in active["steps"]


def _required_steps(active):
    if active["kind"] == REMOVE_KIND:
        from core import pack_remove
        return pack_remove.STEPS
    names = _STEPS.get(active["data"].get("action"), ())
    return tuple(name for name in names if name != BUILD or _with_venv(active))


def _validated(active):
    """Rebuild and check a journal intent so recovery touches only its own paths."""
    data = active["data"]
    action = data.get("action")
    _require(active.get("kind") == KIND and action in _STEPS, "unexpected pack recovery operation")
    package, manifest = data.get("package"), data.get("manifest_sha256")
    _require(_matches(_ID, package) and _matches(_ID, data.get("profile")) and _matches(_SHA256, manifest)
             and _matches(_OP_ID, active["op_id"]), "invalid pack recovery identity")
    _require(all(data.get(key) == value for key, value in _layout(package, action, manifest, active["op_id"]).items())
             and type(data.get("before")) is str and type(data.get("reuse")) is bool,
             "pack recovery paths differ from the package layout")
    if action == "patch":
        _require(data.get("after") == _transition(data["before"], package, manifest), "registry images differ")
    else:
        _require(data.get("after") is None and data["reuse"] is False, "restore journal changes the registry")
    if _with_venv(active):
        _require(package in pack_launch.PACKS and data["profile"] == "lite"
                 and data.get("venv_rel") == pack_launch.venv_relative(data["slot_rel"], f"gen-{manifest}")
                 and type(data.get("had_venv")) is bool and (action == "restore" or not data["had_venv"]),
                 "pack venv recovery paths differ from the package layout")
    return data


def recovery_steps(root, active, mode):
    """Return undo-capable steps; resume is allowed only once every step finished."""
    try:
        if not active["data"] and not active["steps"] and active["phase"] == "PLANNED":
            if mode == "rollback":
                return []
            raise ValueError("The operation has no recoverable intent. Run repair --rollback.")
        kind = active.get("kind")
        if kind == INSTALL_KIND:
            from core import pack_install
            _require(mode == "rollback", "An interrupted pack install must be rolled back.")
            return pack_install.recovery_steps(root, active)
        if kind == REMOVE_KIND:
            from core import pack_remove
            return pack_remove.recovery_steps(root, active, mode)
        data = _validated(active)
        names = _required_steps(active)
        if mode == "resume" and any(active["steps"].get(name) != "done" for name in names):
            raise ValueError("An interrupted pack transaction can only be rolled back.")
    except (ValueError, TypeError, KeyError, AttributeError, UnicodeError) as exc:
        raise env_ops.JournalError(str(exc)) from exc
    return _steps(root, data["action"], with_venv=_with_venv(active))


def interrupted(root):
    """Describe an unfinished pack journal without changing it."""
    active = env_ops.active_journal(root)
    kind = active.get("kind") if active else None
    if kind not in KINDS:
        return None
    data = active.get("data") or {}
    names = _required_steps(active)
    finished = bool(names) and active["phase"] in ("PLANNED", "STEPS_RUNNING") and all(
        active["steps"].get(name) == "done" for name in names)
    return {"op_id": active["op_id"], "kind": kind, "package": data.get("package", "unknown"),
            "profile": data.get("profile", "unknown"), "action": data.get("action", "unknown"),
            "mode": "resume" if finished else "rollback"}


def recover(root, *, environment_lock=None):
    """Finish a transaction that reached its last step; roll back anything else."""
    state = interrupted(root)
    if state is None:
        return {"phase": "ABSENT", "detail": "no interrupted pack transaction remains"}

    def steps_for(locked):
        if locked["op_id"] != state["op_id"] or locked.get("kind") != state["kind"]:
            raise env_ops.JournalError("Active operation changed before recovery")
        return recovery_steps(root, locked, state["mode"])

    try:
        runner = env_ops.resume if state["mode"] == "resume" else env_ops.rollback
        result = runner(root, steps_for, environment_lock=environment_lock)
    except env_ops.JournalError as exc:
        result = {"phase": None, "detail": str(exc)}
    return {**result, **{key: state[key] for key in ("op_id", "package", "profile", "action", "mode")}}


__all__ = ["KIND", "Finding", "apply", "interrupted", "recover", "recovery_steps"]
