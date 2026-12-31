"""Shared interruption points for the two public recovery commands."""

import pytest

from core import apps_environment_ops, apps_store, env_ops
from core.apps_plan import digest


def interrupted_environment(root, monkeypatch, point):
    before = {}
    after = {"sample": {"active": "1", "original": {}, "generations": {"1": {"packages": {}}}}}
    root.mkdir(parents=True, exist_ok=True)
    if point in ("planned", "paths", "torn"):
        journal = env_ops.journal_path(root)
        journal.parent.mkdir(parents=True)
        append = env_ops._append_record_fn(journal, [0], env_ops.utc_now)
        append("PHASE", name="PLANNED", kind=env_ops.ENVIRONMENT_KIND, op_id="example")
        if point != "planned":
            append("PATHS", paths={})
        if point == "torn":
            with journal.open("ab") as stream:
                stream.write(b'{"event":"DATA","intent":')
        return before, after

    publish = apps_environment_ops.publish
    monkeypatch.setattr(apps_environment_ops, "_verify_target", lambda *args: None)
    monkeypatch.setattr(apps_environment_ops, "_observe_selected", lambda *args: ("", {}, set(), {}, {}))
    approval = apps_environment_ops._save(root, {"observations": {}})

    def interrupted_build(ctx, _before, _body):
        ctx.checkpoint({"attempt": {"candidate": "reserved", "inputs": "reserved"}})
        raise env_ops.SimulatedCrash()

    def interrupted_switch(*args):
        publish(*args)
        raise env_ops.SimulatedCrash()

    monkeypatch.setattr(apps_environment_ops, "_after_image",
                        interrupted_build if point == "build" else lambda ctx, before, body: after)
    monkeypatch.setattr(apps_environment_ops, "publish", interrupted_switch)
    with pytest.raises(env_ops.SimulatedCrash):
        env_ops.execute(
            root, env_ops.ENVIRONMENT_KIND, apps_environment_ops._steps_for_environment(root),
            prepare_once=lambda: {
                "version": 2, "root_id": apps_store._root_id(root), "before": digest(before),
                "previous": None, "replaced": None,
                "plan": {"scope": "sample", "operation": "update", "adapter": "sample", "approval": approval},
            },
        )
    if point == "undone":
        with pytest.raises(env_ops.SimulatedCrash):
            env_ops.rollback(root, lambda journal: apps_store.recovery_steps(root, journal))
    monkeypatch.setattr(apps_environment_ops, "_after_image", lambda ctx, before, body: after)
    monkeypatch.setattr(apps_environment_ops, "publish", publish)
    return before, after
