import hashlib
import io
import shutil
import zipfile
from pathlib import Path

import pytest
from core import apps_catalog, apps_plan, env_ops
from core import apps_store as store

ROOT = Path(__file__).resolve().parents[2]


def packed(files):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as z:
        for name, value in files:
            z.writestr(name, value)
    return stream.getvalue()


@pytest.fixture
def pilot(tmp_path):
    root = tmp_path / "work" / "_sys"
    shutil.copytree(ROOT / "defaults", root / "defaults")
    return root


def local(root, content=b"first", name="pandoc.exe", pin="1", files=None):
    import json

    data = packed(files or [(name, content)])
    file = root / "defaults/apps.json"
    c = apps_catalog.read(file)
    v = next(x for x in c["records"] if x["id"] == "pandoc")
    v.update(
        pin=pin,
        integrity="sha256:" + hashlib.sha256(data).hexdigest(),
        bins=["pandoc.exe"],
        max_bytes=8192,
    )
    file.write_text(json.dumps(c))
    path = root / "data/setup-files/apps" / v["integrity"][7:]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def plan(root, operation="install"):
    c = apps_catalog.load(root)
    body = apps_plan.resolve(
        c,
        apps_plan.intent(["pandoc"], offline=True, operation=operation),
        store.observe(root, c),
    )
    return {"body": body, "digest": apps_plan.digest(body)}


def install(root, operation="install", **kw):
    p = plan(root, operation)
    return store.apply(root, p, p["digest"], **kw)


def test_T047_lifecycle(pilot):
    local(pilot)
    install(pilot)
    first = store.location(pilot, "pandoc")
    assert first.read_bytes() == b"first"
    assert install(pilot)["status"] == "unchanged"
    local(pilot, b"new", pin="2")
    install(pilot, "update")
    assert store.location(pilot, "pandoc").read_bytes() == b"new"
    assert first.read_bytes() == b"first"
    assert install(pilot, "rollback")["status"] == "success"
    assert store.location(pilot, "pandoc") == first
    install(pilot, "remove")
    with pytest.raises(ValueError):
        store.location(pilot, "pandoc")
    assert first.exists()


def test_T032_stale_approval(pilot):
    cache = local(pilot)
    p = plan(pilot)
    with pytest.raises(ValueError, match="approval"):
        store.apply(pilot, p, "wrong")
    cache.write_bytes(b"bad")
    with pytest.raises(ValueError):
        store.apply(pilot, p, p["digest"])
    assert not (pilot / "data/apps").exists()


@pytest.mark.parametrize(
    "name",
    ["../x", "AUX", "c:/x", "file:stream", "a\\b", "/x", "PANDOC.EXE", "bad./file"],
)
def test_T041_members(pilot, name):
    local(pilot, files=[("pandoc.exe", b"ok"), (name, b"bad")])
    with pytest.raises(ValueError):
        install(pilot)
    with pytest.raises(ValueError):
        store.location(pilot, "pandoc")


def test_T048_interrupt(pilot):
    local(pilot)
    install(pilot)
    local(pilot, b"next", pin="2")
    with pytest.raises(env_ops.SimulatedCrash):
        install(pilot, "update", crash_after="apps-switch")
    result = env_ops.rollback(pilot, lambda active: store.recovery_steps(pilot, active))
    assert result["phase"] == "ROLLED_BACK"
    assert store.location(pilot, "pandoc").read_bytes() == b"first"


def test_T049_failed_update(pilot):
    local(pilot)
    install(pilot)
    local(pilot, name="wrong.exe", pin="2")
    with pytest.raises(ValueError):
        install(pilot, "update")
    assert store.location(pilot, "pandoc").read_bytes() == b"first"
