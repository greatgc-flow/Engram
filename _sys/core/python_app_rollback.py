"""Switch one opted-in app to an earlier, previously registered generation."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile

from core import env_ops, python_env_restore, python_rebind, python_registry

KIND = "python-app-generation-rollback"
STEP = "publish-verified-app-rollback"


def _proposal(root, registry, owner, target_id, module):
    python_rebind._check_module(module)
    python_registry._identifier(target_id)
    binding, active = python_rebind._approved_app(registry, owner)
    target = registry["environments"].get(target_id)
    if target is None or target["owner"] != owner:
        raise ValueError("Requested environment is not registered to this app.")
    if binding["env_id"] == target_id:
        return registry
    active_build = registry["builds"][active["build_id"]]
    target_build = registry["builds"][target["build_id"]]
    if (target["generation"] >= active["generation"]
            or not python_rebind._compatible(active_build, target_build)
            or int(target_build["version"].rsplit(".", 1)[1]) >= int(active_build["version"].rsplit(".", 1)[1])):
        raise ValueError("Choose an earlier compatible app generation and Python patch.")
    successor = deepcopy(registry)
    successor["bindings"][owner].update(build_id=target["build_id"], env_id=target_id)
    successor["revision"] += 1
    python_registry._validate(root, successor)
    python_registry._transition(registry, successor)
    return successor


def _check_target(root, registry, target):
    base, destination, build = python_env_restore._paths(root, registry, target)
    if not python_env_restore._existing(root, destination, base):
        raise ValueError("Repair or relocate the previous app environment first.")
    python_env_restore._lock(root, target, build)
    return base, destination, build["version"]


def _verify_target(root, registry, target, module):
    base, destination, version = _check_target(root, registry, target)
    with tempfile.TemporaryDirectory(prefix="engram-app-probe-") as temporary:
        work = Path(temporary)
        python_env_restore.verify_environment(base, destination, work, version)
        python_env_restore.probe_module(destination / "Scripts/python.exe", work, module, read_only=True)


def _step(root, registry, target, module):
    def publish(ctx):
        _verify_target(root, registry, target, module)
        python_registry._reconcile(ctx)

    return env_ops.Step(STEP, publish, undo=lambda ctx: python_registry._reconcile(ctx, undo=True))


def recovery_steps(root, active, mode):
    try:
        data = active["data"]
        if not data and not active["steps"] and active["phase"] == "PLANNED":
            if mode == "rollback":
                return []
            raise ValueError("The operation has no recoverable intent. Run repair --rollback.")
        before = python_registry._decode(root, data["before"])
        after = python_registry._decode(root, data["after"])
        expected = _proposal(root, before, data["owner"], data["target_id"], data["module"])
        if expected is before or after != expected:
            raise ValueError("App rollback journal images differ from the approved transition.")
        target = after["environments"][data["target_id"]]
        if mode == "resume" and active["steps"].get(STEP) == "done":
            if python_registry._read(root) != data["after"].encode("utf-8"):
                raise ValueError("The published app registry differs from the recovery journal.")
            _check_target(root, after, target)
    except (ValueError, TypeError, KeyError, OSError) as exc:
        raise env_ops.JournalError(str(exc)) from exc
    return [_step(root, after, target, data["module"])]


def run(root, *, owner, target_id, module, apply):
    raw, before = python_rebind._snapshot(root)
    after = _proposal(root, before, owner, target_id, module)
    target = after["environments"][target_id]
    _check_target(root, after, target)
    info = {"destination": target["root_rel"], "build_id": target["build_id"], "env_id": target_id,
            "revision": before["revision"], "preview": not apply}
    if not apply or after is before:
        return {"exit_code": 0, **info, "changed": False}
    if sys.platform != "win32":
        raise ValueError("App generation rollback requires Windows x64.")
    proposed = python_registry._wire_document(after)

    def prepare():
        if python_registry._read(root) != raw:
            raise ValueError("Python registry changed. Review a fresh app rollback plan.")
        return {"before": raw.decode("utf-8"), "after": proposed, "owner": owner,
                "target_id": target_id, "module": module}

    result = env_ops.execute(root, KIND, [_step(root, after, target, module)], prepare=prepare)
    committed = result["phase"] == "COMMITTED"
    return {**info, **result, "changed": committed,
            "revision": after["revision"] if committed else before["revision"]}
