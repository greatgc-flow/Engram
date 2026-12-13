"""Download or import a pinned installer for manual review. Never run it."""

import os
import shutil
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from core import apps_artifact as artifact
from core import apps_catalog, env_lock, env_ops
from core.python_registry import _plain


def candidates(c):
    return {
        x["id"]: x["variants"][0]
        for x in c["items"].values()
        if x["owner"] == "handoff" and apps_catalog.installer_pin(x["variants"][0])
    }


def stage(root, key, v, *, offline=False, source=None):
    name = urlsplit(v["origin"]).path.split("/")[-1]
    if not name.lower().endswith((".exe", ".msi")) or len(artifact.parts(name)) != 1:
        raise ValueError("An exact installer file is required")
    rel = "/".join(
        ["data/setup-files/system", apps_catalog.valid_id(key), artifact.sha(v), name]
    )
    _plain(root, "data/state/env-op.lock")
    with env_lock.guard(root, env_ops.new_op_id("apps-handoff")):
        if env_ops.active_journal(root):
            raise ValueError("Repair pending")
        target = _plain(root, rel)
        if target.exists():
            artifact.verify(target, v)
            return target
        if shutil.disk_usage(root).free < 2 * artifact.limit(v):
            raise ValueError("Insufficient installer staging space")
        cached = artifact.acquire(root, v, offline, source)
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            local = Path(tmp) / "stage"
            shutil.copyfile(cached, local)
            artifact.verify(local, v)
            os.replace(local, target)
        return target


def outcome(kind, code):
    if kind == "msi":
        return {
            0: "RECHECK",
            1602: "CANCELLED",
            3010: "REBOOT_PENDING",
            1641: "REBOOT_PENDING",
        }.get(code, "UNCONFIRMED")
    return "UNCONFIRMED"
