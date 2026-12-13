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
            # The Windows ZIP writer normalizes backslashes. Preserve the actual
            # invalid wire name in both headers instead of testing a valid path.
            z.writestr("a|b" if name == "a\\b" else name, value)
    raw = stream.getvalue()
    if any(name == "a\\b" for name, _ in files):
        assert raw.count(b"a|b") == 2
        raw = raw.replace(b"a|b", b"a\\b")
    return raw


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


def test_T044_archive_never_launched(pilot, monkeypatch):
    import json
    from types import SimpleNamespace

    from core import apps_artifact

    file = pilot / "defaults/apps.json"
    c = apps_catalog.read(file)
    for x in c["records"]:
        if x["id"] in ("7zr", "7zip"):
            raw = x["id"].encode()
            h = hashlib.sha256(raw).hexdigest()
            x["integrity"] = "sha256:" + h
            cached = pilot / "data/setup-files/apps" / h
            cached.parent.mkdir(exist_ok=True, parents=True)
            cached.write_bytes(raw)
    file.write_text(json.dumps(c))
    cat = apps_catalog.load(pilot)
    p = apps_plan.resolve(
        cat, apps_plan.intent(["7zip"], offline=True), store.observe(pilot, cat)
    )
    assert p["status"] == "READY"
    names = ["7z.exe", "7z.dll", "7zFM.exe", "7zG.exe", "License.txt"]
    listing = "Type = 7z\n----------\n" + "\n\n".join(
        "Path = " + n + "\nSize = 2\nAttributes = A\nEncrypted = -" for n in names
    )
    calls = []

    def runner(argv, **kwargs):
        assert Path(argv[0]).name == "7zr.exe"
        calls.append(argv[1])
        if argv[1] == "x":
            out = Path(next(x[2:] for x in argv if x.startswith("-o")))
            for n in names:
                (out / n).write_bytes(b"ok")
        return SimpleNamespace(stdout=listing, returncode=0)

    monkeypatch.setattr(apps_artifact, "run_extractor", runner)
    store.apply(pilot, {"body": p, "digest": apps_plan.digest(p)}, apps_plan.digest(p))
    assert calls == ["l", "x"]
    assert store.location(pilot, "7zip").name == "7zFM.exe"


def test_T046_mutable_state_survives(pilot):
    local(pilot)
    install(pilot)
    prev = store.location(pilot, "pandoc")
    (prev.parent / "profile.txt").write_text("personal")
    local(pilot, b"changed", pin="2")
    with pytest.raises(ValueError, match="untracked"):
        install(pilot, "update")
    assert (prev.parent / "profile.txt").read_text() == "personal"


def test_T024_active_full_python(pilot, monkeypatch):
    from core import python_registry

    build = {
        "series": "3.14",
        "version": "3.14.10",
        "executable_rel": "env/py/python.exe",
        "state": "ACTIVE",
    }
    reg = {
        "series": {"3.14": {"active_build": "build-a"}},
        "builds": {"build-a": build},
    }
    monkeypatch.setattr(python_registry, "inventory", lambda root: {"registry": reg})
    c = apps_catalog.load(pilot)

    def actions():
        return apps_plan.resolve(c, apps_plan.intent(["ai"]), store.observe(pilot, c))[
            "actions"
        ]

    assert actions()[0]["id"] == "py312"
    target = pilot / build["executable_rel"]
    target.parent.mkdir(parents=True)
    target.write_bytes(b"interpreter")
    assert actions()[0]["id"] == "py314"
    assert actions()[0]["operation"] == "retain"
    assert actions()[1]["operation"] == "guide"


def test_T033_T085_moved_root(pilot):
    local(pilot)
    install(pilot)
    p = plan(pilot, "remove")
    moved = pilot.rename(pilot.parent / "\ud55c\uae00 drive")
    with pytest.raises(store.Stale):
        store.apply(moved, p, p["digest"])
    assert store.location(moved, "pandoc").read_bytes() == b"first"


def test_T035_shortfall(pilot, monkeypatch):
    from types import SimpleNamespace

    local(pilot)
    monkeypatch.setattr(shutil, "disk_usage", lambda path: SimpleNamespace(free=10))
    with pytest.raises(ValueError, match="73718 bytes"):
        install(pilot)
    assert not (pilot / "data/apps").exists()


def test_real_grepwin_layout(pilot):
    c = apps_catalog.load(pilot)
    row = c["items"]["grepwin"]["variants"][0]
    assert row["bins"] == ["grepWin-x64-2.1.12_portable.exe"]


def test_T086_host_change(pilot, monkeypatch):
    local(pilot)
    p = plan(pilot)
    monkeypatch.setattr(store.platform, "node", lambda: "other-machine")
    with pytest.raises(store.Stale):
        store.apply(pilot, p, p["digest"])
    assert not (pilot / "data/apps").exists()


def test_T032_unrecognized_intent_cannot_be_approved(pilot):
    local(pilot)
    p = plan(pilot)
    p["body"]["intent"]["unexpected"] = True
    p["digest"] = apps_plan.digest(p["body"])
    with pytest.raises(ValueError):
        store.apply(pilot, p, p["digest"])
    assert not (pilot / "data/apps").exists()
