"""Stage and publish one explicitly approved app patch generation."""
import hashlib
import json
import re
import sys
from copy import deepcopy

from core import env_lock, env_ops, provisioner, python_env_restore, python_registry

KIND = "python-app-rebind"
_POLICY = "compatible-patch-v1"
_MODULE = re.compile(r"[A-Za-z_][A-Za-z_0-9]*(?:\.[A-Za-z_][A-Za-z_0-9]*)*")
_COMPATIBILITY = ("implementation", "series", "abi", "arch", "flavor", "provider")


def _app(registry, owner):
    python_registry._identifier(owner)
    binding = (registry or {}).get("bindings", {}).get(owner, {})
    if binding.get("kind") != "app":
        raise ValueError("Requested app has no registered Python environment.")
    return binding, registry["environments"][binding["env_id"]]


def executable(root, owner):
    if env_ops.active_journal(root) or env_lock.inspect(root)["state"] == "held":
        raise env_ops.JournalError("Finish the pending Engram environment operation first.")
    registry = python_registry.inventory(root)["registry"]
    _, environment = _app(registry, owner)
    base, destination, _ = python_env_restore._paths(root, registry, environment)
    if not python_env_restore._existing(root, destination, base):
        raise ValueError("The selected app environment requires relocation.")
    return destination / "Scripts/python.exe"


def _proposal(root, registry, owner, lock_ref, module):
    if not isinstance(module, str) or len(module) > 160 or not _MODULE.fullmatch(module):
        raise ValueError("Use a Python module name for the application probe.")
    binding, environment = _app(registry, owner)
    if binding["constraint_ref"] != _POLICY:
        raise ValueError("The app has not opted in to Engram-compatible patch rebinding.")
    old_id = binding["build_id"]
    old = registry["builds"][old_id]
    selected = registry["series"][old["series"]]["active_build"]
    new = registry["builds"][selected]
    python_env_restore._lock_path(root, lock_ref)
    if old_id == selected:
        if lock_ref != environment["lock_ref"]:
            raise ValueError("The app is already bound to the active patch with a different lock.")
        return binding["env_id"], registry
    if (any(old[key] != new[key] for key in _COMPATIBILITY)
            or int(new["version"].split(".")[-1]) <= int(old["version"].split(".")[-1])):
        raise ValueError("The active runtime is not a compatible newer patch.")
    material = json.dumps([owner, binding["env_id"], selected, lock_ref], ensure_ascii=True).encode("ascii")
    env_id = "patch-" + hashlib.sha256(material).hexdigest()[:32]
    destination = environment["root_rel"].rsplit("/", 1)[0] + "/" + env_id
    successor = deepcopy(registry)
    if env_id in successor["environments"]:
        raise ValueError("The proposed app generation is already registered.")
    generation = max(env["generation"] for env in registry["environments"].values() if env["owner"] == owner)
    successor["environments"][env_id] = {**environment, "build_id": selected, "lock_ref": lock_ref,
                                         "root_rel": destination, "generation": generation + 1}
    successor["bindings"][owner].update(build_id=selected, env_id=env_id)
    successor["revision"] += 1
    python_registry._validate(root, successor)
    python_registry._transition(registry, successor)
    return env_id, successor


def _check_inputs(root, registry, new, owner, env_id):
    _, old_env = _app(registry, owner)
    base, old_path, old_build = python_env_restore._paths(root, registry, old_env)
    if not python_env_restore._existing(root, old_path, base):
        raise ValueError("Repair or relocate the current app environment first.")
    if registry is new:
        return
    candidate = new["environments"][env_id]
    _, destination, build = python_env_restore._paths(root, new, candidate)
    if destination.exists():
        raise ValueError("The candidate app environment path is occupied.")
    old_wheels = dict(python_env_restore._lock(root, old_env, old_build)["wheels"])
    wheels = dict(python_env_restore._lock(root, candidate, build)["wheels"])
    if wheels != old_wheels:
        raise ValueError("App patch rebinding requires the same approved wheel set.")
    for name, digest in wheels.items():
        if provisioner._hash_file(python_env_restore._wheel_path(root, name), "sha256") != digest:
            raise ValueError(f"Wheel digest mismatch: {name}")


def _steps(root, doc, env_id, module):
    stage = python_env_restore.step(root, env_id=env_id, revision=doc["revision"],
                                    installation_id=doc["installation_id"], candidate=doc, module=module)
    return [stage, python_registry._step()]


def recovery_steps(root, active, mode):
    try:
        data = active["data"]
        if not data and not active["steps"] and active["phase"] == "PLANNED":
            if mode == "rollback":
                return []
            raise ValueError("The operation has no recoverable intent. Run repair --rollback.")
        before = python_registry._decode(root, data["before"])
        after = python_registry._decode(root, data["after"])
        env_id, expected = _proposal(root, before, data["owner"], data["lock"], data["module"])
        if expected is before or after != expected:
            raise ValueError("App rebind journal images differ from the approved transition.")
        stages = _steps(root, after, env_id, data["module"])
        if mode == "resume" and active["phase"] == "STEPS_RUNNING":
            ctx = env_ops.OpContext(root, active["op_id"], KIND, {}, data)
            if active["steps"].get(stages[0].name) == "done" and not stages[0].done(ctx):
                raise ValueError("The verified candidate environment changed. Run repair --rollback.")
            if active["steps"].get(python_registry.STEP) == "done":
                if python_registry._read(root) != data["after"].encode("utf-8"):
                    raise ValueError("The published app registry differs from the recovery journal.")
            elif active["steps"].get(python_registry.STEP) is None:
                if python_registry._read(root) != data["before"].encode("utf-8"):
                    raise ValueError("The app registry changed before publication.")
    except (ValueError, TypeError, KeyError, OSError) as exc:
        raise env_ops.JournalError(str(exc)) from exc
    return stages


def run(root, *, owner, lock_ref, module, apply):
    for name in (python_registry.FILENAME, env_lock.LOCK_FILENAME, env_ops.JOURNAL_FILENAME):
        python_registry._state_file(root, name)
    if env_ops.active_journal(root):
        raise env_ops.JournalError("Run repair --resume or --rollback first.")
    raw = python_registry._read(root)
    if raw is None:
        raise ValueError("No Python apps are registered.")
    before = python_registry._decode(root, raw)
    env_id, after = _proposal(root, before, owner, lock_ref, module)
    new_env = after["environments"][env_id]
    info = {"destination": new_env["root_rel"], "build_id": new_env["build_id"],
            "revision": before["revision"], "preview": not apply}
    _check_inputs(root, before, after, owner, env_id)
    if not apply or after is before:
        return {"exit_code": 0, **info, "changed": False}
    if sys.platform != "win32":
        raise ValueError("App environment rebinding requires Windows x64.")
    proposed = json.dumps(after, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    if len(proposed.encode("utf-8")) > python_registry._MAX_BYTES:
        raise ValueError("Python registry exceeds size limit.")

    def prepare():
        if python_registry._read(root) != raw:
            raise ValueError("Python registry changed. Review a fresh app rebind plan.")
        _check_inputs(root, before, after, owner, env_id)
        return {"before": raw.decode("utf-8"), "after": proposed, "owner": owner,
                "lock": lock_ref, "module": module}

    result = env_ops.execute(root, KIND, _steps(root, after, env_id, module), prepare=prepare)
    committed = result["phase"] == "COMMITTED"
    return {**info, **result, "changed": committed,
            "revision": after["revision"] if committed else before["revision"]}
