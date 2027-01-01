import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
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
            wire = "a|b" if name == "a\\b" else name
            if isinstance(wire, str):
                wire = zipfile.ZipInfo(wire, (2020, 1, 1, 0, 0, 0))
            z.writestr(wire, value)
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
        max_bytes=max(8192, len(data)),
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


@pytest.mark.parametrize("exact,allowed", [((), False), (("file:pandoc@shared=2",), True),
                                          (("file:pandoc@shared=1",), False)])
def test_approved_file_rechecks_pin_after_preview(pilot, exact, allowed):
    local(pilot)
    install(pilot)
    local(pilot, content=b"second", pin="2")
    prepared = plan(pilot, "update")
    policy = pilot / "data/state/tool-consumers.json"
    policy.write_text(json.dumps({"Example": {"pandoc@shared": {"pin": "1"}}}))
    if allowed:
        store.apply(pilot, prepared, prepared["digest"], exact=exact)
    else:
        with pytest.raises(ValueError, match="Example.*pin"):
            store.apply(pilot, prepared, prepared["digest"], exact=exact)
    assert store._state(pilot)["pandoc"]["pin"] == ("2" if allowed else "1")


def test_settings_rechecks_hold_at_switch(pilot, tmp_path, monkeypatch, capsys):
    live = editor(pilot, "1")
    source = tmp_path / "settings"
    source.mkdir()
    (source / "config.xml").write_bytes(b"user")
    policy = pilot / "data/state/tool-consumers.json"
    key = "file:notepad++@shared"
    policy.write_text(json.dumps({"Example": {key: {"tell_first": True}}}))
    preview = store.import_settings(pilot, "notepad++", source, None)
    assert capsys.readouterr().err.splitlines() == [f"{key}: Example (tell first)"]
    copy = store._copy_generation

    def stage(*args, **kwargs):
        row = copy(*args, **kwargs)
        policy.write_text(json.dumps({"Example": {key: {"hold": "freeze"}}}))
        return row

    monkeypatch.setattr(store, "_copy_generation", stage)
    with pytest.raises(ValueError, match="Example.*hold"):
        store.import_settings(pilot, "notepad++", source, preview["digest"])
    assert store.location(pilot, "notepad++").parent == live
    assert (live / "config.xml").read_bytes() == b"factory"
    store.import_settings(pilot, "notepad++", source, preview["digest"], exact=(f"{key}=1",))
    assert (store.location(pilot, "notepad++").parent / "config.xml").read_bytes() == b"user"


def test_canonical_settings_preview_without_app_catalog(pilot, tmp_path, capsys):
    from core import apps_cli

    editor(pilot, "1")
    source = tmp_path / "settings"
    source.mkdir()
    (source / "config.xml").write_bytes(b"user")
    preview = store.import_settings(pilot, "notepad++", source, None)
    (pilot / "defaults/apps.json").unlink()
    assert apps_cli._main(pilot, ["import-settings", "notepad++", "--from", str(source)]) == 0
    assert json.loads(capsys.readouterr().out) == preview


@pytest.mark.parametrize("entry", ["approved", "settings", "picker"])
@pytest.mark.parametrize("shell", ["cmd", "PowerShell"])
@pytest.mark.skipif(os.name != "nt", reason="The printed retry uses dispatch.bat")
def test_app_retry_runs_with_named_paths_from_another_folder(pilot, tmp_path, entry, shell):
    spaced_root = tmp_path / "install copy" / "_sys"
    spaced_root.parent.mkdir()
    pilot.rename(spaced_root)
    pilot = spaced_root
    core = pilot / "core"
    shutil.copytree(ROOT / "core", core, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy2(ROOT / "dispatch.json", pilot)
    entry_script = core / "dispatcher.py"
    if entry == "picker":
        # A pipe supplies the same selections as an interactive terminal.
        entry_script = core / "picker_fixture.py"
        entry_script.write_text('import runpy, sys\nfrom pathlib import Path\n'
                                'sys.stdin.isatty = lambda: True\n'
                                'runpy.run_path(str(Path(__file__).with_name("dispatcher.py")), run_name="__main__")\n')
    (core / "dispatch.bat").write_text(f'@echo off\n"{sys.executable}" "%~dp0{entry_script.name}" %*\n')
    caller = tmp_path / "original caller"
    caller.mkdir()
    outside = tmp_path / "other caller"
    outside.mkdir()
    env = {name: value for name, value in os.environ.items()
           if name not in {"ENGRAM_CALLER_CWD", "PYTHONPATH"}}

    def apps(*args):
        return subprocess.run([sys.executable, str(entry_script), "apps", *args],
                              cwd=caller, env=env, capture_output=True, text=True,
                              input="\n" if entry == "picker" else None)

    if entry == "settings":
        key = "notepad++"
        editor(pilot, "1")
        source = caller / "my settings"
        source.mkdir()
        (source / "config.xml").write_bytes(b"new")
        args = ["import-settings", key, "--from=" + source.name]
        preview = apps(*args)
        assert preview.returncode == 0, preview.stderr
        args += ["--approve", json.loads(preview.stdout)["digest"]]
        named = [source]
    else:
        key = "pandoc"
        local(pilot)
        install(pilot)
        local(pilot, b"second", pin="2")
        if entry == "approved":
            prepared = plan(pilot, "update")
            reviewed = caller / "reviewed plan.json"
            reviewed.write_text(json.dumps(prepared))
            args = ["apply", "--plan", reviewed.name, "--approve", prepared["digest"]]
            named = [reviewed]
        else:
            profile = caller / "my profile.json"
            profile.write_text(json.dumps({k: v for k, v in apps_plan.intent([key], offline=True).items()
                                           if k in {"requested", "features", "choices", "portable_only", "offline"}}))
            output = caller / "new plan.json"
            args = ["--update", "--profile=" + profile.name, "--write-plan", output.name]
            named = [profile, output]

    policy = pilot / "data/state/tool-consumers.json"
    policy.write_text(json.dumps({"Example": {f"file:{key}@shared": {"hold": "review"}}}))
    first = apps(*args)
    assert first.returncode and "Example (hold review)" in first.stderr
    retry = next(line.removeprefix(f"{shell}: ") for line in first.stderr.splitlines()
                 if line.startswith(f"{shell}: "))
    if shell == "PowerShell":
        command = ["powershell.exe", "-NoProfile", "-Command", retry]
    else:
        command = retry
    assert all(str(path) in retry for path in named)
    second = subprocess.run(command, cwd=outside, env=env, shell=shell == "cmd", capture_output=True, text=True,
                            input="\nAPPLY\n" if entry == "picker" else None)
    assert second.returncode == 0, (second.stdout, second.stderr)
    if entry == "picker":
        assert json.loads(output.read_text())["body"]["actions"][0]["id"] == key
    binary = store.location(pilot, key)
    assert ((binary.parent / "config.xml").read_bytes() == b"new" if entry == "settings"
            else binary.read_bytes() == b"second")


@pytest.mark.parametrize("entry", ["picker", "approved", "settings"])
@pytest.mark.parametrize("case", ["pin", "hold", "alias", "other-owner", "exact", "wrong", "damage", "free", "late", "absent"])
def test_app_selection_consumer_policy(pilot, tmp_path, monkeypatch, capsys, entry, case):
    from core import apps_cli

    key = "notepad++" if entry == "settings" else "pandoc"
    policy = pilot / "data/state/tool-consumers.json"
    policy.parent.mkdir(parents=True, exist_ok=True)
    catalog_path = pilot / "defaults/apps.json"
    if entry == "settings" and case != "absent":
        editor(pilot, "1")
    elif entry != "settings" and case != "absent":
        local(pilot)
        install(pilot)
    if entry != "settings":
        local(pilot, content=b"second", pin="2")
    catalog = apps_catalog.read(catalog_path)
    next(row for row in catalog["records"] if row["id"] == key).setdefault("aliases", []).append("fixture-alias")
    catalog_path.write_text(json.dumps(catalog))
    identity = {"other-owner": f"provisioner:{key}@shared", "alias": "fixture-alias@shared"}.get(case, f"file:{key}@shared")
    version = "1" if entry == "settings" else "2"
    def declare():
        rule = {"hold": "review"} if case == "hold" else {"pin": "3"}
        policy.write_text("{" if case == "damage" else json.dumps({"Example": {identity: rule}}))

    exact = [f"file:{key}@shared={version if case == 'exact' else '3'}"] if case in {"exact", "wrong"} else []
    exact_options = [arg for value in exact for arg in ("--exact", value)]
    if case not in {"free", "late"}:
        declare()
    if entry == "settings":
        source = tmp_path / "settings"
        source.mkdir()
        (source / "config.xml").write_bytes(b"new")
        copy = store._copy_generation
        def late_copy(*args, **kwargs):
            declare()
            return copy(*args, **kwargs)
        if case == "late":
            monkeypatch.setattr(store, "_copy_generation", late_copy)
        def run():
            args = ["import-settings", key, "--from", str(source), *exact_options]
            assert apps_cli._main(pilot, args) == 0
            review = json.loads(capsys.readouterr().out)
            assert apps_cli._main(pilot, [*args, "--approve", review["digest"]]) == 0
    elif entry == "picker":
        monkeypatch.setattr(apps_cli.sys.stdin, "isatty", lambda: True)
        monkeypatch.setattr(apps_cli, "select", lambda *a, **kw: [key])
        def confirm(_):
            if case == "late":
                declare()
            return "APPLY"
        monkeypatch.setattr("builtins.input", confirm)
        options = ["--offline", "--update"] if case != "absent" else ["--offline"]
        def run():
            assert apps_cli._main(pilot, options + exact_options) == 0
    else:
        prepared = plan(pilot, "install" if case == "absent" else "update")
        reviewed = tmp_path / "reviewed plan.json"
        reviewed.write_text(json.dumps(prepared))
        staged = store._stage
        def late_stage(*args, **kwargs):
            declare()
            return staged(*args, **kwargs)
        if case == "late":
            monkeypatch.setattr(store, "_stage", late_stage)
        def run():
            assert apps_cli._main(pilot, ["apply", "--plan", str(reviewed), "--approve", prepared["digest"],
                                          *exact_options]) == 0

    if case in {"free", "exact", "other-owner"}:
        run()
        active = store.location(pilot, key)
        assert (active.parent / "config.xml").read_bytes() == b"new" if entry == "settings" else active.read_bytes() == b"second"
    else:
        with pytest.raises(ValueError, match="Example|Damaged|installed app"):
            run()
        if case != "absent":
            active = store.location(pilot, key)
            assert (active.parent / "config.xml").read_bytes() == b"factory" if entry == "settings" else active.read_bytes() == b"first"
        else:
            assert key not in store._state(pilot)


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


def test_T044_archive_never_launched(pilot, monkeypatch, capsys):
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
    import subprocess
    from core import apps_cli

    cli = store.location(pilot, "7zip").with_name("7z.exe")
    moved = pilot.rename(pilot.parent / "이동 root")
    cli = moved / cli.relative_to(pilot)
    assert apps_cli._main(moved, ["path", "7z"]) == 0
    assert Path(capsys.readouterr().out.strip()) == cli
    launches = []

    def launch(argv, **kwargs):
        launches.append(argv)
        return SimpleNamespace(returncode=2)

    monkeypatch.setattr(subprocess, "run", launch)
    assert apps_cli._main(moved, ["run", "7z", "--", "t", "my file.zip"]) == 2
    assert launches == [[str(cli), "t", "my file.zip"]]
    cli.write_bytes(b"changed")
    with pytest.raises(ValueError, match="changed"):
        apps_cli._main(moved, ["run", "7z"])
    assert len(launches) == 1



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


def editor(root, pin=None, operation="install", preview=False):
    import json

    if pin:
        path = root / "defaults/apps.json"
        c = apps_catalog.read(path)
        v = next(x for x in c["records"] if x["id"] == "notepad++")
        files = [("notepad++.exe", pin.encode()), ("config.xml", b"factory")]
        if pin == "2":
            files.append(("plugins/new/new.dll", b"vendor"))
        data = packed(files)
        h = hashlib.sha256(data).hexdigest()
        v.update(pin=pin, integrity="sha256:" + h, max_bytes=8192)
        path.write_text(json.dumps(c))
        cache = root / "data/setup-files/apps" / h
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(data)
    c = apps_catalog.load(root)
    body = apps_plan.resolve(
        c,
        apps_plan.intent(["notepad++"], offline=True, operation=operation),
        store.observe(root, c),
    )
    p = {"body": body, "digest": apps_plan.digest(body)}
    if preview:
        return p
    store.apply(root, p, p["digest"])
    return store.location(root, "notepad++").parent


def test_T044_vendor_wins_and_extras_stay_in_old_tree(pilot):
    old = editor(pilot, "1")
    for name in (
        "config.xml",
        "session.xml",
        "shortcuts.xml",
        "plugins/new/new.dll",
        "plugins/extra/x.dll",
    ):
        f = old / name
        f.parent.mkdir(exist_ok=True, parents=True)
        f.write_bytes(b"personal")
    new = editor(pilot, "2", "update")
    for name in ("config.xml", "session.xml", "shortcuts.xml"):
        assert (new / name).read_bytes() == b"personal"
    assert (new / "plugins/new/new.dll").read_bytes() == b"vendor"
    assert not (new / "plugins/extra/x.dll").exists()
    assert (old / "plugins/extra/x.dll").read_bytes() == b"personal"


def test_T052_rollback_preserves_current_settings(pilot):
    old = editor(pilot, "1")
    new = editor(pilot, "2", "update")
    (new / "config.xml").write_bytes(b"recent")
    restored = editor(pilot, operation="rollback")
    assert (restored / "notepad++.exe").read_bytes() == b"1"
    assert (restored / "config.xml").read_bytes() == b"recent"
    assert (old / "config.xml").read_bytes() == b"factory"
    assert not (restored / "plugins/new/new.dll").exists()


def test_T032_changed_settings_invalidate_review(pilot):
    first = editor(pilot, "1")
    p = editor(pilot, "2", "update", True)
    (first / "session.xml").write_bytes(b"changed")
    with pytest.raises(store.Stale):
        store.apply(pilot, p, p["digest"])
    assert store.location(pilot, "notepad++").parent == first


def test_T063_hash_drift_never_goes_online(pilot, monkeypatch):
    import urllib.request

    payload = local(pilot)
    p = plan(pilot)
    payload.write_bytes(b"modified")
    monkeypatch.setattr(
        urllib.request, "build_opener", lambda *a: pytest.fail("network")
    )
    with pytest.raises(store.Stale):
        store.apply(pilot, p, p["digest"])
    assert not (pilot / "data/apps").exists()


def test_T043_changed_extractor_is_never_run(tmp_path, monkeypatch):
    from core import apps_artifact as artifact

    exe = tmp_path / "7zr.exe"
    archive = tmp_path / "sfx"
    archive.write_bytes(b"ok")
    exe.write_bytes(b"drift")
    v = {
        "id": "7zip",
        "pin": "1",
        "integrity": "sha256:" + hashlib.sha256(b"ok").hexdigest(),
    }
    monkeypatch.setattr(
        artifact, "run_extractor", lambda *a, **kw: pytest.fail("execution")
    )
    with pytest.raises(ValueError, match="digest"):
        artifact.unpack_7zip(archive, tmp_path, v, exe, dict(v, id="7zr"))


@pytest.mark.parametrize("point", ["apps-preflight", "apps-switch"])
def test_T048_resume_at_switch(pilot, point):
    local(pilot)
    with pytest.raises(env_ops.SimulatedCrash):
        install(pilot, crash_after=point)
    assert (pilot / store.STATE).exists() == (point == "apps-switch")
    result = env_ops.resume(pilot, lambda active: store.recovery_steps(pilot, active))
    assert result["phase"] == "COMMITTED"
    assert store.location(pilot, "pandoc").read_bytes() == b"first"
    assert install(pilot)["status"] == "unchanged"


def test_T040_pending_legacy_journal(pilot, monkeypatch):
    local(pilot)
    p = plan(pilot)
    monkeypatch.setattr(env_ops, "active_journal", lambda root: {"op_id": "ongoing"})
    monkeypatch.setattr(env_ops, "execute", lambda *a, **k: pytest.fail("nested lock"))
    with pytest.raises(ValueError, match="repair"):
        store.apply(pilot, p, p["digest"])


def test_T089_offline_subset(pilot, monkeypatch):
    import urllib.request

    local(pilot)
    monkeypatch.setattr(
        urllib.request, "build_opener", lambda *a: pytest.fail("network")
    )
    c = apps_catalog.load(pilot)
    facts = store.observe(pilot, c)
    body = apps_plan.resolve(
        c, apps_plan.intent(["pandoc", "tesseract"], offline=True), facts
    )
    sub = apps_plan.file_subset(c, body, facts)
    assert sub["intent"]["offline"]
    h = apps_plan.digest(sub)
    with pytest.raises(store.Stale):
        store.apply(pilot, {"body": sub, "digest": h}, apps_plan.digest(body))
    store.apply(pilot, {"body": sub, "digest": h}, h)
    assert set(apps_catalog.read(pilot / store.STATE)) == {"pandoc"}
    assert not (pilot / "data/setup-files/system").exists()


def test_T042_link_rejected(pilot):
    import stat

    link = zipfile.ZipInfo("link")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    local(pilot, files=[("pandoc.exe", b"ok"), (link, b"target")])
    with pytest.raises(ValueError, match="archive member"):
        install(pilot)
    assert not list((pilot / "data/apps/programs/pandoc").iterdir())


def test_T032_catalog_change(pilot):
    import json

    local(pilot)
    approved = plan(pilot)
    path = pilot / "defaults/apps.json"
    c = apps_catalog.read(path)
    next(v for v in c["records"] if v["id"] == "pandoc")["pin"] = "other"
    path.write_text(json.dumps(c))
    with pytest.raises(store.Stale):
        store.apply(pilot, approved, approved["digest"])
    assert not (pilot / "data/apps").exists()


def test_T048_reject_swapped_host_after_switch(pilot, monkeypatch):
    local(pilot)
    with pytest.raises(env_ops.SimulatedCrash):
        install(pilot, crash_after="apps-switch")
    monkeypatch.setattr(store.platform, "node", lambda: "replacement")
    with pytest.raises(env_ops.JournalError, match="host"):
        env_ops.resume(pilot, lambda active: store.recovery_steps(pilot, active))


def test_T034_readonly_preview(pilot, monkeypatch, capsys):
    import sys
    import urllib.request

    from core import apps_cli

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected write or network")

    monkeypatch.setattr(urllib.request, "build_opener", forbidden)
    monkeypatch.setattr(Path, "mkdir", forbidden)
    monkeypatch.setattr(env_ops, "execute", forbidden)
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    assert apps_cli._main(pilot, ["plan", "--add", "pandoc"]) == 0
    assert "READY" in capsys.readouterr().out
    assert not (pilot / "data").exists()


def plugin_image(version=b"v1"):
    import struct

    data = bytearray(1024)
    data[:2] = b"MZ"
    data[60] = 64
    data[64:70] = b"PE\0\0d\x86"
    data[70] = 1
    data[84] = 240
    data[87:90] = b"\x20\x0b\x02"
    struct.pack_into("<I", data, 196, 16)
    struct.pack_into("<II", data, 200, 4096, 400)
    struct.pack_into("<III", data, 340, 4096, 512, 512)
    struct.pack_into("<IIII", data, 536, 6, 0, 4160, 0)
    for i, name in enumerate(
        [
            b"setInfo",
            b"getName",
            b"getFuncsArray",
            b"beNotified",
            b"messageProc",
            b"isUnicode",
        ]
    ):
        struct.pack_into("<I", data, 576 + i * 4, 4224 + i * 32)
        data[640 + i * 32 : 640 + i * 32 + len(name)] = name
    return bytes(data) + version


def plugin_plan(root, files, op="install", key="compareplus"):
    import json

    path = root / "defaults/apps.json"
    c = apps_catalog.read(path)
    v = next(x for x in c["records"] if x["id"] == key)
    data = packed(files)
    h = hashlib.sha256(data).hexdigest()
    v.update(integrity="sha256:" + h, max_bytes=8192)
    path.write_text(json.dumps(c))
    (root / "data/setup-files/apps" / h).write_bytes(data)
    catalog = apps_catalog.load(root)
    body = apps_plan.resolve(
        catalog,
        apps_plan.intent([key], offline=True, operation=op),
        store.observe(root, catalog),
    )
    assert body["status"] == "READY"
    return {"body": body, "digest": apps_plan.digest(body)}


@pytest.mark.parametrize(
    "files",
    [
        [("other.dll", plugin_image())],
        [("ComparePlus.dll", plugin_image().replace(b"isUnicode", b"badExport"))],
        [("ComparePlus.dll", plugin_image().replace(b"d\x86", b"L\x01"))],
    ],
)
def test_T046_reject_unsupported_plugin(pilot, files):
    old = editor(pilot, "8.7.5")
    plan = plugin_plan(pilot, files)
    with pytest.raises(ValueError, match="plugin"):
        store.apply(pilot, plan, plan["digest"])
    assert store.location(pilot, "notepad++").parent == old


def test_T046_plugin_update_and_editor_rollback(pilot):
    old = editor(pilot, "8.7.5")
    (old / "session.xml").write_bytes(b"mine")
    dll = "ComparePlus.dll"
    first = [(dll, plugin_image()), ("libs/extra", b"first")]
    plan = plugin_plan(pilot, first)
    store.apply(pilot, plan, plan["digest"])
    assert store.location(pilot, "compareplus").read_bytes() == plugin_image()
    assert plugin_plan(pilot, first)["body"]["actions"][-1]["operation"] == "retain"
    plan = plugin_plan(pilot, [(dll, plugin_image(b"2"))], "update")
    store.apply(pilot, plan, plan["digest"])
    current = store.location(pilot, "compareplus")
    assert not (current.parent / "libs/extra").exists()
    assert current.read_bytes() == plugin_image(b"2")
    restored = editor(pilot, operation="rollback")
    assert (restored / "session.xml").read_bytes() == b"mine"
    assert store.location(pilot, "compareplus").read_bytes() == plugin_image()


@pytest.mark.parametrize(
    "key,exe,names",
    [
        ("winmerge", "WinMergeU.exe", ["WinMerge.ini"]),
        (
            "everything",
            "everything.exe",
            ["Everything.ini", "Bookmarks.csv", "Filters.csv"],
        ),
    ],
)
def test_T045_conditional_settings(pilot, key, exe, names):
    import json

    def change(op, pin=None):
        if pin:
            path = pilot / "defaults/apps.json"
            catalog = apps_catalog.read(path)
            row = next(x for x in catalog["records"] if x["id"] == key)
            files = [(exe, pin.encode()), (names[0], b"vendor")]
            for name in row.get("bundled", []):
                files.append(("MergePlugins/" + name, b"script"))
            if key == "winmerge":
                files = [("WinMerge/" + name, data) for name, data in files]
            data = packed(files)
            h = hashlib.sha256(data).hexdigest()
            row.update(pin=pin, integrity="sha256:" + h, max_bytes=8192)
            path.write_text(json.dumps(catalog))
            cache = pilot / "data/setup-files/apps" / h
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_bytes(data)
        c = apps_catalog.load(pilot)
        facts = store.observe(pilot, c)
        strict = apps_plan.intent([key], portable_only=True, offline=True, operation=op)
        assert apps_plan.resolve(c, strict, facts)["status"] == "BLOCKED"
        body = apps_plan.resolve(c, dict(strict, portable_only=False), facts)
        assert body["status"] == "READY"
        h = apps_plan.digest(body)
        store.apply(pilot, {"body": body, "digest": h}, h)
        return store.location(pilot, key).parent

    old = change("install", "1")
    for name in names:
        (old / name).write_bytes(name.encode())
    from core import apps_import

    source = pilot.parent / "legacy"
    shutil.copytree(old, source / key)
    v = apps_catalog.load(pilot)["items"][key]["variants"][0]
    receipt = {key: {"version": v["pin"], "dest": key, "sha256": v["integrity"][7:]}}
    (source / ".portakit-state.json").write_text(json.dumps(receipt))
    report = apps_import.compare(pilot, source)[0]
    assert report["status"] == "MATCH"
    assert report["settings"] == dict.fromkeys(names, "MATCH")
    (source / key / names[-1]).write_bytes(b"edited")
    assert apps_import.compare(pilot, source)[0]["settings"][names[-1]] == "CHANGED"
    new = change("update", "2")
    for name in names:
        assert (new / name).read_bytes() == name.encode()
        (new / name).write_bytes(name.encode() + b"new")
    restored = change("rollback")
    assert (restored / exe).read_bytes() == b"1"
    for name in names:
        assert (restored / name).read_bytes() == name.encode() + b"new"
        assert (old / name).read_bytes() == name.encode()


@pytest.mark.parametrize("mode", ["resume", "rollback"])
def test_T048_apps_only_recovery(pilot, mode):
    from core import apps_cli

    local(pilot)
    with pytest.raises(env_ops.SimulatedCrash):
        install(pilot, crash_after="apps-switch")
    assert apps_cli.run({"sys_dir": pilot, "args": ["recover", mode]})["exit_code"] == 0
    assert not env_ops.active_journal(pilot)
    if mode == "rollback":
        with pytest.raises(ValueError, match="No active"):
            store.location(pilot, "pandoc")
    else:
        assert store.location(pilot, "pandoc").read_bytes() == b"first"


def test_T069_T036_contentflow_import_and_update(pilot, tmp_path, capsys):
    import json

    from core import apps_cli

    archive = local(pilot)
    old = tmp_path / "legacy"
    folder = old / "pandoc/1"
    folder.mkdir(parents=True)
    binary = folder / "pandoc.exe"
    binary.write_bytes(b"first")
    inventory = {"pandoc.exe": hashlib.sha256(binary.read_bytes()).hexdigest()}
    marker = folder / ".contentflow-tool.json"
    marker.write_text(
        json.dumps(
            {
                "id": "pandoc",
                "version": "1",
                "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
                "files": inventory,
                "bins": inventory,
            }
        )
    )
    before = marker.read_bytes()
    profile = tmp_path / "selection.json"

    def command(*args):
        return apps_cli.run({"sys_dir": pilot, "args": list(args)})["exit_code"]

    assert command("import", "--from", str(old), "--dry-run", "--json") == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]["state"] == "MATCH" and rows[0]["owner"] == "external"
    assert "entry" not in rows[0] and str(old) not in str(rows)
    assert not (pilot / store.STATE).exists()
    assert command("compare", "--from", str(old), "--json") == 3
    assert json.loads(capsys.readouterr().out)[0]["status"] == "NOT_INSTALLED"
    assert command("path", "pandoc", "--from", str(old)) == 0
    assert Path(capsys.readouterr().out.strip()) == binary
    assert command("import", "--from", str(old), "--save-profile", str(profile)) == 0
    assert json.loads(profile.read_bytes())["requested"] == ["pandoc"]
    assert str(old) not in profile.read_text()
    assert command("plan", "--profile", str(profile), "--offline", "--json") == 0
    install(pilot)
    capsys.readouterr()
    assert command("import", "--from", str(old), "--json") == 0
    assert json.loads(capsys.readouterr().out)[0]["owner"] == "engram"
    assert command("compare", "--from", str(old), "--json") == 0
    assert json.loads(capsys.readouterr().out)[0]["counts"]["MATCH"] == 1
    assert command("compare", "--from", str(old)) == 0
    assert "MATCH" in capsys.readouterr().out
    local(pilot, b"upgrade", pin="2")
    install(pilot, "update")
    assert store.location(pilot, "pandoc").read_bytes() == b"upgrade"
    assert marker.read_bytes() == before and binary.read_bytes() == b"first"
    assert command("import", "--from", str(old), "--json") == 3
    assert json.loads(capsys.readouterr().out)[0]["state"] == "REVIEW_VARIANT"


def test_managed_run_forwards_arguments(pilot, monkeypatch):
    import subprocess

    from core import apps_cli

    local(pilot)
    install(pilot)
    exe = store.location(pilot, "pandoc")
    calls = []

    def launch(args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, 37)

    monkeypatch.setattr(subprocess, "run", launch)
    monkeypatch.setenv("ENGRAM_CALLER_CWD", str(pilot.parent))
    ctx = {"sys_dir": pilot, "args": ["run", "pandoc", "--", "--help", "a b", "x&y"]}
    assert apps_cli.run(ctx)["exit_code"] == 37
    args, options = calls[0]
    assert args == [str(exe), "--help", "a b", "x&y"]
    assert Path(options["cwd"]) == pilot.parent and not options.get("shell")
    exe.write_bytes(b"changed")
    assert apps_cli.run(ctx)["exit_code"] == 4
    assert len(calls) == 1


def test_real_program_in_managed_slot(pilot, monkeypatch):
    """A local test pin exercises process launch without downloading a vendor tool."""
    import os
    import subprocess

    from core import dispatcher

    if os.name == "nt":
        program = Path(os.environ["SystemRoot"]) / "System32/where.exe"
        flag = "/?"
    else:
        program = Path("/bin/echo")
        flag = "--help"
    local(pilot, program.read_bytes())
    install(pilot)
    exe = store.location(pilot, "pandoc")
    if os.name != "nt":
        exe.chmod(0o755)
    shutil.copyfile(ROOT / "dispatch.json", pilot / "dispatch.json")
    monkeypatch.setattr(dispatcher, "sys_dir", pilot)
    monkeypatch.setenv("ENGRAM_CALLER_CWD", str(pilot.parent))
    expected = subprocess.run(
        [str(program), flag], capture_output=True, check=False
    ).returncode
    assert (
        dispatcher.main(["dispatcher.py", "apps", "run", "pandoc", "--", flag])
        == expected
    )


def test_offline_cache_import(pilot, tmp_path):
    from core import apps_cli

    archive = local(pilot)
    supplied = tmp_path / "pandoc.zip"
    archive.rename(supplied)
    ctx = {"sys_dir": pilot, "args": ["cache", "pandoc", "--from", str(supplied)]}
    assert plan(pilot)["body"]["status"] == "OFFLINE_MISS"
    assert apps_cli.run(ctx)["exit_code"] == 0
    assert not (pilot / store.STATE).exists()
    assert plan(pilot)["body"]["status"] == "READY"
    assert install(pilot)["status"] == "success"
    supplied.write_bytes(b"wrong")
    assert apps_cli.run(ctx)["exit_code"] == 4
    assert store.location(pilot, "pandoc").read_bytes() == b"first"


def test_T062_offline_mixed_owners(pilot, monkeypatch):
    import urllib.request

    from core import apps_artifact

    monkeypatch.setattr(
        urllib.request, "build_opener", lambda *a: pytest.fail("network")
    )
    c = apps_catalog.load(pilot)
    request = apps_plan.intent(["pandoc", "tesseract", "jq"], offline=True)

    def reasons():
        body = apps_plan.resolve(c, request, store.observe(pilot, c))
        assert body["status"] == "OFFLINE_MISS"
        return {r["id"]: r["reason"] for r in body["actions"]}

    rows = reasons()
    assert all("offline cache miss" in rows[k] for k in ("pandoc", "tesseract"))
    assert "offline owner check" in rows["jq"]
    v = c["items"]["tesseract"]["variants"][0]
    v.update(
        integrity="sha256:" + hashlib.sha256(b"fixture").hexdigest(), exact_bytes=7
    )
    path = apps_artifact.cached_path(pilot, v)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fixture")
    assert "stage-system tesseract --offline" in reasons()["tesseract"]


def test_T038_npm_owner_review(pilot):
    c = apps_catalog.load(pilot)
    for integrity in ("", "sha512:" + "0" * 128):
        c["items"]["codex"]["variants"][0]["integrity"] = integrity
        body = apps_plan.resolve(c, apps_plan.intent(["codex"]), {})
        row = body["actions"][-1]
        assert (
            row["operation"] == "guide"
            and "npm" in row["reason"]
            and "engram update --check" in row["reason"]
        )
        h = apps_plan.digest(body)
        with pytest.raises(ValueError, match="pending"):
            store.apply(pilot, {"body": body, "digest": h}, h)


def test_T049_locked_after_switch(pilot, monkeypatch):
    local(pilot)
    install(pilot)
    old = store.location(pilot, "pandoc")
    local(pilot, b"new", pin="2")
    verify = store._verify

    def locked(folder, record):
        if (
            folder != old.parent
            and store._state(pilot)["pandoc"]["ref"] == record["ref"]
        ):
            raise PermissionError("busy")
        return verify(folder, record)

    with monkeypatch.context() as patch:
        patch.setattr(store, "_verify", locked)
        with pytest.raises(ValueError, match="retry"):
            install(pilot, "update")
    assert store.location(pilot, "pandoc") == old
    assert old.read_bytes() == b"first"
    install(pilot, "update")
    assert store.location(pilot, "pandoc").read_bytes() == b"new"


def test_T051_runtime_consumers(pilot, monkeypatch):
    c = apps_catalog.load(pilot)
    (pilot / "python.exe").touch()
    doc = {
        "series": {"3.12": {"active_build": "current"}},
        "builds": {
            "current": {
                "version": "3.12.16",
                "series": "3.12",
                "executable_rel": "python.exe",
            },
            "prior": {"series": "3.12"},
            "other": {"series": "3.14"},
        },
        "environments": {
            "a": {"owner": "reader", "build_id": "current"},
            "b": {"owner": "writer", "build_id": "prior"},
            "c": {"owner": "other", "build_id": "other"},
        },
    }
    monkeypatch.setattr(
        store.python_registry, "inventory", lambda root: {"registry": doc}
    )
    with pytest.raises(ValueError, match="reader, writer") as err:
        apps_plan.resolve(
            c, apps_plan.intent(["py312"], operation="remove"), store.observe(pilot, c)
        )
    assert "other" not in str(err.value)
    assert (pilot / "python.exe").exists()


def test_T050_resume_only_on_original_volume(pilot):
    local(pilot)
    with pytest.raises(env_ops.SimulatedCrash):
        install(pilot, crash_after="apps-switch")
    original = pilot.rename(pilot.with_name("disconnected"))
    shutil.copytree(original, pilot)
    with pytest.raises(env_ops.JournalError, match="root"):
        store.recovery_steps(pilot, env_ops.active_journal(pilot))
    pilot.rename(pilot.with_name("copy"))
    original.rename(pilot)
    result = env_ops.resume(pilot, lambda active: store.recovery_steps(pilot, active))
    assert result["phase"] == "COMMITTED"
    assert store.location(pilot, "pandoc").read_bytes() == b"first"


def test_T086_copy_cannot_replay_approval(pilot):
    local(pilot)
    approved = plan(pilot)
    original = pilot.rename(pilot.with_name("original"))
    shutil.copytree(original, pilot)
    with pytest.raises(store.Stale):
        store.apply(pilot, approved, approved["digest"])
    assert not (pilot / store.STATE).exists()
    assert install(pilot)["status"] == "success"


def test_T052_settings_import_then_update_and_move(pilot, tmp_path, capsys):
    import json
    from core import apps_cli

    old = editor(pilot, "1")
    (old / "session.xml").write_bytes(b"active")
    legacy = tmp_path / "이전" / "notepad++"
    legacy.mkdir(parents=True)
    (legacy / "config.xml").write_bytes(b"user")
    (legacy / "unknown.dll").write_bytes(b"external")
    args = ["import-settings", "notepad++", "--from", str(legacy)]

    def review():
        assert apps_cli._main(pilot, args) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["replace"] == ["config.xml"]
        return report["digest"]

    approval = review()
    assert (old / "config.xml").read_bytes() == b"factory"
    (legacy / "config.xml").write_bytes(b"changed")
    with pytest.raises(store.Stale):
        apps_cli._main(pilot, args + ["--approve", approval])
    assert apps_cli._main(pilot, args + ["--approve", review()]) == 0
    assert (old / "config.xml").read_bytes() == b"factory"
    assert (legacy / "config.xml").read_bytes() == b"changed"
    new = editor(pilot, "2", "update")
    moved = pilot.rename(pilot.with_name("새 폴더"))
    folder = store.location(moved, "notepad++").parent
    assert folder.name == new.name
    assert (folder / "config.xml").read_bytes() == b"changed"
    assert (folder / "session.xml").read_bytes() == b"active"
    assert not (folder / "unknown.dll").exists()


def test_pinned_zip_fixture_does_not_embed_wall_clock():
    with zipfile.ZipFile(io.BytesIO(packed([("file", b"same")]))) as z:
        assert z.getinfo("file").date_time == (2020, 1, 1, 0, 0, 0)


def test_T062_offline_reuses_staged_installer_without_download_cache(pilot, tmp_path):
    from core import apps_artifact, apps_handoff

    c = apps_catalog.load(pilot)
    v = c["items"]["espeak-ng"]["variants"][0]
    source = tmp_path / "fixture.msi"
    source.write_bytes(b"fixture")
    v.update(integrity="sha256:" + apps_artifact.hashed(source), exact_bytes=7)
    staged = apps_handoff.stage(pilot, "espeak-ng", v, source=source, offline=True)
    apps_artifact.cached_path(pilot, v).unlink()
    request = apps_plan.intent(["espeak-ng"], offline=True)
    body = apps_plan.resolve(c, request, store.observe(pilot, c))
    assert body["status"] == "MANUAL_REQUIRED"
    assert "review-system espeak-ng" in body["actions"][-1]["reason"]
    staged.write_bytes(b"changed")
    with pytest.raises(ValueError, match="digest"):
        apps_handoff.stage(pilot, "espeak-ng", v, offline=True)


def test_portakit_compare_preserves_source_and_reports_gaps(pilot, tmp_path, capsys):
    import json
    from core import apps_cli

    managed = editor(pilot, "8.7.5")
    key = "notepad++"
    v = apps_catalog.load(pilot)["items"][key]["variants"][0]
    source = tmp_path / "이전 설치"
    old = source / key
    old.mkdir(parents=True)
    receipt = {key: {"version": v["pin"], "dest": key, "sha256": v["integrity"][7:]}}
    (source / ".portakit-state.json").write_text(json.dumps(receipt))
    (old / "notepad++.exe").write_bytes(b"8.7.5")
    (old / "config.xml").write_bytes(b"personal")
    (old / "session.xml").write_bytes(b"private")
    addon = old / "plugins/ComparePlus/ComparePlus.dll"
    addon.parent.mkdir(parents=True)
    addon.write_bytes(plugin_image())
    extra = old / "plugins/private-name.ini"
    extra.write_bytes(b"secret")
    marker = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in old.rglob("*") if p.is_file()}

    def compare(rc):
        assert apps_cli._main(pilot, ["compare", "--from", str(source), "--json"]) == rc
        raw = capsys.readouterr().out
        assert "private" not in raw and "secret" not in raw and str(source) not in raw
        return json.loads(raw)[0]

    row = compare(3)
    assert row["settings"] == {"config.xml": "CHANGED", "session.xml": "MISSING"}
    assert row["addons"] == {"compareplus": "MISSING"}
    assert row["counts"] == {"MATCH": 1, "CHANGED": 1, "MISSING": 3, "UNTRACKED": 0}
    token = store.import_settings(pilot, key, old, None)["digest"]
    store.import_settings(pilot, key, old, token)
    plan = plugin_plan(pilot, [("ComparePlus.dll", plugin_image())])
    store.apply(pilot, plan, plan["digest"])
    row = compare(3)
    assert row["counts"]["MISSING"] == 1 and row["addons"]["compareplus"] == "MATCH"
    active = store.location(pilot, key).parent
    shutil.copyfile(extra, active / "plugins" / extra.name)
    assert compare(3)["counts"]["UNTRACKED"] == 1
    assert all((p.stat().st_mtime_ns, p.read_bytes()) == pair for p, pair in marker.items())
    assert (managed / "config.xml").read_bytes() == b"factory"
    extra.unlink()
    assert compare(0)["status"] == "MATCH"
    (old / "notepad++.exe").write_bytes(b"different")
    assert compare(3)["counts"]["CHANGED"] == 1
    (old / "notepad++.exe").write_bytes(b"8.7.5")
    editor(pilot, "8.7.6", "update")
    assert compare(3)["status"] != "MATCH"


@pytest.mark.parametrize("selected_ids", [("compareplus",), ("jsontools",),
                                          ("compareplus", "jsontools")])
def test_portakit_plugin_opt_in_roundtrip(pilot, tmp_path, capsys, selected_ids):
    import json
    from core import apps_cli

    key = "notepad++"
    # Prepare the reviewed host and add-on archives in the offline cache.
    editor(pilot, "8.7.5", preview=True)
    for addon in selected_ids:
        dll = apps_plan.PLUGINS[addon]
        plugin_plan(pilot, [(dll, plugin_image(addon.encode()))], key=addon)
    v = apps_catalog.load(pilot)["items"][key]["variants"][0]
    source = tmp_path / "기존"
    old = source / key
    for addon in selected_ids:
        dll = apps_plan.PLUGINS[addon]
        plugin = old / "plugins" / dll[:-4] / dll
        plugin.parent.mkdir(parents=True)
        plugin.write_bytes(plugin_image(b"legacy"))
    (old / "notepad++.exe").write_bytes(b"legacy")
    other = old / "plugins/other.dll"
    other.write_bytes(b"unknown")
    marker = source / ".portakit-state.json"
    marker.write_text(json.dumps({key: {"version": v["pin"], "dest": key,
                                       "sha256": v["integrity"][7:]}}))
    original = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in source.rglob("*") if p.is_file()}

    def export(name, *options):
        profile = tmp_path / name
        args = ["import", "--from", str(source), "--save-profile", str(profile),
                "--json", *options]
        assert apps_cli._main(pilot, args) == 0
        report = json.loads(capsys.readouterr().out)[0]
        assert report["plugins"] == dict.fromkeys(selected_ids, "DETECTED")
        assert "legacy" not in profile.read_text() and "other.dll" not in profile.read_text()
        return profile

    plain = export("plain.json")
    assert json.loads(plain.read_bytes())["requested"] == [key]
    selected = export("selected.json", "--include-plugins")
    assert json.loads(selected.read_bytes())["requested"] == [*selected_ids, key]
    assert not (pilot / store.STATE).exists()
    args = ["plan", "--profile", str(selected), "--offline", "--json"]
    assert apps_cli._main(pilot, args) == 0
    plan = json.loads(capsys.readouterr().out)
    assert [a["id"] for a in plan["body"]["actions"]] == [key, *selected_ids]
    store.apply(pilot, plan, plan["digest"])
    for addon in selected_ids:
        assert store.location(pilot, addon).read_bytes() == plugin_image(addon.encode())
    assert not (store.location(pilot, key).parent / "plugins/other.dll").exists()
    assert all((p.stat().st_mtime_ns, p.read_bytes()) == pair for p, pair in original.items())


@pytest.mark.parametrize("case", ["incompatible", "changed", "missing", "valid"])
def test_portakit_plugin_receipt_review(pilot, tmp_path, capsys, case):
    import json
    from core import apps_cli

    key = "notepad++"
    v = apps_catalog.load(pilot)["items"][key]["variants"][0]
    folder = tmp_path / "legacy"
    old = folder / key
    addon = old / "plugins/JsonTools/JsonTools.dll"
    addon.parent.mkdir(parents=True)
    if case == "incompatible":
        addon.write_bytes(b"not a supported plugin")
    else:
        pin = apps_catalog.load(pilot)["items"]["jsontools"]["variants"][0]
        addon.write_bytes(plugin_image(b"legacy"))
        record = dict(hostSha256=v["integrity"][7:], sha256=pin["integrity"][7:],
                      version=pin["pin"], dest="plugins/JsonTools", requiredFile=addon.name,
                      fileHashes={addon.name: hashlib.sha256(addon.read_bytes()).hexdigest()})
        (folder / ".portakit-plugin-state.json").write_text(json.dumps({
            "notepad++:jsontools-npp": record
        }))
        if case == "changed":
            addon.write_bytes(plugin_image(b"changed"))
        elif case == "missing":
            addon.unlink()
    (old / "notepad++.exe").write_bytes(b"external")
    (folder / ".portakit-state.json").write_text(json.dumps({
        key: {"version": v["pin"], "dest": key, "sha256": v["integrity"][7:]}
    }))
    profile = tmp_path / "selection.json"
    args = ["import", "--from", str(folder), "--include-plugins",
            "--save-profile", str(profile), "--json"]
    if case == "valid":
        assert apps_cli._main(pilot, args) == 0
        assert json.loads(profile.read_bytes())["requested"] == ["jsontools", key]
        return
    assert apps_cli._main(pilot, args) == 3
    assert json.loads(capsys.readouterr().out)[0]["plugins"] == {"jsontools": "REVIEW"}
    assert json.loads(profile.read_bytes())["requested"] == [key]


def test_missing_receipted_plugin_requires_review_even_when_all_files_match(pilot, tmp_path, capsys):
    import json
    from core import apps_cli

    key = "notepad++"
    current = editor(pilot, "8.7.5")
    v = apps_catalog.load(pilot)["items"][key]["variants"][0]
    source = tmp_path / "legacy"
    shutil.copytree(current, source / key)
    (source / ".portakit-state.json").write_text(json.dumps({
        key: {"version": v["pin"], "dest": key, "sha256": v["integrity"][7:]}
    }))
    (source / ".portakit-plugin-state.json").write_text('{"notepad++:compareplus": {}}')
    args = ["compare", "--from", str(source)]
    assert apps_cli._main(pilot, args + ["--json"]) == 3
    row, = json.loads(capsys.readouterr().out)
    assert row["counts"]["MATCH"] == 2
    assert row["status"] == "REVIEW" and row["addons"]["compareplus"] == "REVIEW"
    assert apps_cli._main(pilot, args) == 3
    assert "compareplus" in capsys.readouterr().out


def test_editor_plan_names_inactive_and_restored_plugins(pilot):
    editor(pilot, "8.7.5")
    plan = plugin_plan(pilot, [("ComparePlus.dll", plugin_image())])
    store.apply(pilot, plan, plan["digest"])
    active = store.location(pilot, "notepad++").parent
    (active / "session.xml").write_bytes(b"personal")
    update = editor(pilot, "8.8.9", "update", preview=True)
    assert "Inactive after switch: compareplus" in update["body"]["actions"][0]["reason"]
    store.apply(pilot, update, update["digest"])
    rollback = editor(pilot, operation="rollback", preview=True)
    assert "Restored plugins: compareplus" in rollback["body"]["actions"][0]["reason"]
    assert rollback["body"]["actions"][0]["variant"] == "8.7.5-stored"
    store.apply(pilot, rollback, rollback["digest"])
    assert store.location(pilot, "compareplus").read_bytes() == plugin_image()
    assert (store.location(pilot, "notepad++").parent / "session.xml").read_bytes() == b"personal"


def test_editor_generated_settings_survive_plugin_install_update_and_rollback(pilot):
    current = editor(pilot, "8.7.5")
    names = ("langs.xml", "stylers.xml", "userDefineLang.xml", "contextMenu.xml")
    for name in names:
        (current / name).write_bytes(name.encode())
    plan = plugin_plan(pilot, [("ComparePlus.dll", plugin_image())])
    store.apply(pilot, plan, plan["digest"])
    updated = editor(pilot, "8.8.9", "update")
    for name in names:
        assert (updated / name).read_bytes() == name.encode()
    (updated / "stylers.xml").write_bytes(b"latest")
    restored = editor(pilot, operation="rollback")
    assert (restored / "stylers.xml").read_bytes() == b"latest"
    assert (current / "stylers.xml").read_bytes() == b"stylers.xml"
    (restored / "unknown.xml").write_bytes(b"manual")
    with pytest.raises(ValueError, match="untracked"):
        editor(pilot, operation="rollback")


def test_editor_plugin_preferences_follow_settings_but_not_unknown_files(pilot, tmp_path):
    current = editor(pilot, "8.7.5")
    source = tmp_path / "legacy"
    files = ("plugins/Config/ComparePlus.ini", "plugins/Config/JsonTools/JsonTools.ini")
    for name in files:
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"[settings]")
    other = source / "plugins/Config/other.dll"
    other.write_bytes(b"unmanaged")
    key = "notepad++"
    token = store.import_settings(pilot, key, source, None)["digest"]
    (source / files[0]).write_bytes(b"[changed]")
    with pytest.raises(store.Stale):
        store.import_settings(pilot, key, source, token)
    token = store.import_settings(pilot, key, source, None)["digest"]
    store.import_settings(pilot, key, source, token)
    assert not (current / files[0]).exists()
    active = store.location(pilot, key).parent
    assert not (active / other.relative_to(source)).exists()
    (active / other.relative_to(source)).write_bytes(b"extra")
    plan = plugin_plan(pilot, [("ComparePlus.dll", plugin_image())])
    store.apply(pilot, plan, plan["digest"])
    updated = editor(pilot, "8.8.9", "update")
    for name in files:
        assert (updated / name).read_bytes() == (source / name).read_bytes()
    assert not (updated / other.relative_to(source)).exists()
    (updated / files[1]).write_bytes(b"[latest]")
    restored = editor(pilot, operation="rollback")
    assert (restored / files[1]).read_bytes() == b"[latest]"
    assert (active / other.relative_to(source)).read_bytes() == b"extra"


def test_update_picker_reviews_only_changed_managed_items(pilot, monkeypatch, capsys):
    import sys
    from core import apps_cli

    local(pilot)
    install(pilot)
    editor(pilot, "8.7.5")
    local(pilot, b"new", pin="2")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    answers = iter(["/@installed", "/@updates", "1", "", ""])
    screens = []

    def ask(prompt):
        screens.append(capsys.readouterr().out)
        return next(answers)

    monkeypatch.setattr("builtins.input", ask)
    assert apps_cli._main(pilot, ["--update", "--offline"]) == 0
    assert "notepad++" in screens[1] and "current" in screens[1]
    assert "pandoc" in screens[2] and "1 -> 2" in screens[2]
    assert "notepad++" not in screens[2] and "winmerge" not in screens[2]
    assert "UPDATE pandoc" in screens[-1]
    assert store.location(pilot, "pandoc").read_bytes() == b"first"


def test_update_picker_includes_current_plugins_when_editor_changes(pilot, capsys):
    from core import apps_cli

    editor(pilot, "8.7.5")
    plan = plugin_plan(pilot, [("ComparePlus.dll", plugin_image())])
    store.apply(pilot, plan, plan["digest"])
    editor(pilot, "8.9.9.1", operation="update", preview=True)
    answers = iter(["/@updates", "1", ""])
    selected = apps_cli.select(apps_catalog.load(pilot), lambda _: next(answers),
                               managed=store.managed_rows(pilot))
    assert selected == ["compareplus"]
    output = capsys.readouterr().out
    assert "reselect for editor" in output and "8.7.5 -> 8.9.9.1" in output
    assert "[+] P notepad++" in output and "by compareplus" in output


@pytest.mark.parametrize("version", [1, 2])
def test_portakit_saved_kit_selection(pilot, tmp_path, capsys, version):
    import json
    from core import apps_cli

    with zipfile.ZipFile(ROOT.parent / "packs/recovery/portakit.zip") as archive:
        tools = json.loads(archive.read("catalog.json"))["tools"]
    host = next(t for t in tools if t["id"] == "notepad++")

    def lock(tool):
        return {k: tool[k] for k in ("version", "sha256", "dest")}

    kit = {"schemaVersion": version, "name": "private-kit", "tools": ["notepad++"],
           "lockedPins": {"notepad++": lock(host)}, "osBuiltins": [], "researchOnly": []}
    if version == 2:
        kit["pluginSelections"] = [
            {"id": "jsontools-npp" if p["id"] == "jsontools" else p["id"],
             "host": "notepad++", "status": "PINNED_METADATA_ONLY", "lockedPin": lock(p)}
            for p in host["recommended"]["plugins"]
        ]
    source = tmp_path / "사용자 kit.json"
    source.write_text(json.dumps(kit))
    before = source.read_bytes()
    args = ["import", "--from", str(source), "--json"]
    assert apps_cli._main(pilot, args + ["--dry-run"]) == 0
    report = capsys.readouterr().out
    assert "private-kit" not in report and json.loads(report)[0]["state"] == "PIN_CHANGED"
    for flags, expected in [([], ["notepad++"]), (["--include-plugins"],
                            ["compareplus", "jsontools", "notepad++"] if version == 2 else ["notepad++"])]:
        out = tmp_path / f"profile-{len(flags)}.json"
        assert apps_cli._main(pilot, args + ["--save-profile", str(out), *flags]) == 0
        capsys.readouterr()
        assert json.loads(out.read_bytes())["requested"] == expected
        assert "private-kit" not in out.read_text() and host["sha256"] not in out.read_text()
        assert apps_cli._main(pilot, ["plan", "--profile", str(out), "--offline", "--json"]) == 6
        assert {a["id"] for a in json.loads(capsys.readouterr().out)["body"]["actions"]} == set(expected)
    assert source.read_bytes() == before and not (pilot / store.STATE).exists()


def test_portakit_saved_kit_preserves_pending_tools(pilot, tmp_path, capsys):
    import json
    from core import apps_cli

    kit = {"schemaVersion": 1, "name": "old", "tools": ["7zip", "7zr", "winps", "winmerge"],
           "lockedPins": {k: {"version": "1", "sha256": "a" * 64, "dest": k}
                          for k in ("7zip", "winmerge")},
           "researchOnly": ["7zr"], "osBuiltins": ["winps"]}
    source, out = tmp_path / "kit.json", tmp_path / "profile.json"
    source.write_text(json.dumps(kit))
    args = ["import", "--from", str(source), "--save-profile", str(out), "--json"]
    assert apps_cli._main(pilot, args) == 3
    assert json.loads(out.read_bytes())["requested"] == ["winmerge"]
    states = {r["id"]: r["state"] for r in json.loads(capsys.readouterr().out)}
    assert states["7zip"] == "PENDING_DEPENDENCY"
    assert states["7zr"] == "RESEARCH_ONLY" and states["winps"] == "OS_BUILTIN"
    kit["researchOnly"].append("winmerge")
    source.write_text(json.dumps(kit))
    with pytest.raises(ValueError, match="kit"):
        apps_cli._main(pilot, args[:-2] + [str(tmp_path / "invalid.json")])
    assert not (tmp_path / "invalid.json").exists()


def test_compare_kit_after_move_update_and_rollback(pilot, tmp_path, capsys):
    import json
    from core import apps_cli

    key = "notepad++"
    editor(pilot, "8.7.5")
    plugin = plugin_plan(pilot, [("ComparePlus.dll", plugin_image())])
    store.apply(pilot, plugin, plugin["digest"])
    source = tmp_path / "original kit.json"
    lock = {"version": "0", "sha256": "a" * 64, "dest": key}
    source.write_text(json.dumps({"name": "private", "schemaVersion": 2, "tools": [key],
        "lockedPins": {key: lock}, "researchOnly": [], "osBuiltins": [],
        "pluginSelections": [{"host": key, "id": "compareplus", "status": "PINNED_METADATA_ONLY",
                              "lockedPin": dict(lock, dest="plugins/ComparePlus")}]}))
    root = pilot.rename(tmp_path / "이동 tools")

    def check(code):
        assert apps_cli._main(root, ["compare", "--from", str(source), "--json"]) == code
        raw = capsys.readouterr().out
        assert "private" not in raw and str(tmp_path) not in raw
        rows = json.loads(raw)
        assert rows[0]["selection"] == "PIN_CHANGED"
        return [row["status"] for row in rows]

    assert check(0) == ["CURRENT", "CURRENT"]
    editor(root, "8.7.6", "update")
    assert check(3) == ["CURRENT", "NOT_INSTALLED"]
    editor(root, operation="rollback")
    assert check(3) == ["OTHER_VERSION", "CURRENT"]
    store.location(root, key).write_bytes(b"changed")
    with pytest.raises(ValueError, match="changed"):
        check(3)


def test_T100_select_settings_without_copying_session(pilot, tmp_path, capsys):
    import json
    from core import apps_cli

    current = editor(pilot, "8.7.5")
    (current / "session.xml").write_bytes(b"local")
    source = tmp_path / "custom root"
    source.mkdir()
    for name in ("config.xml", "session.xml", "stylers.xml", "unknown.dll"):
        (source / name).write_text("legacy " + name)
    base = ["import-settings", "notepad++", "--from", str(source)]
    args = base + ["--setting", "config.xml", "--setting", "stylers.xml"]
    assert apps_cli._main(pilot, args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["keep"] == ["session.xml"]
    assert report["replace"] == ["config.xml"] and report["add"] == ["stylers.xml"]
    approve = ["--approve", report["digest"]]
    with pytest.raises(store.Stale):
        apps_cli._main(pilot, base + approve)
    for name in ("unknown.dll", "../config.xml", "shortcuts.xml"):
        with pytest.raises(ValueError):
            apps_cli._main(pilot, base + ["--setting", name])
    (source / "session.xml").write_bytes(b"unrelated edit")
    assert apps_cli._main(pilot, args + approve) == 0
    active = store.location(pilot, "notepad++").parent
    assert (active / "session.xml").read_bytes() == b"local"
    assert (active / "config.xml").read_bytes() == b"legacy config.xml"
    assert (active / "stylers.xml").read_bytes() == b"legacy stylers.xml"
    assert not (active / "unknown.dll").exists()
    assert (source / "session.xml").read_bytes() == b"unrelated edit"
    with pytest.raises(SystemExit):
        apps_cli._main(pilot, ["list", "--setting", "config.xml"])


def test_T103_failed_run_does_not_switch_or_overwrite_edits(pilot, tmp_path, monkeypatch, capsys):
    from core import apps_cli

    local(pilot)
    install(pilot)
    previous = store.location(pilot, "pandoc")
    local(pilot, b"second", pin="2")
    install(pilot, "update")
    active = store.location(pilot, "pandoc")
    registry = (pilot / store.STATE).read_bytes()
    edit = tmp_path / "new work.md"
    edit.write_bytes(b"unpublished changes")
    active.rename(active.with_suffix(".unavailable"))
    monkeypatch.setattr("subprocess.run", lambda *a, **kw: pytest.fail("unexpected fallback"))
    result = apps_cli.run({"sys_dir": pilot, "args": ["run", "pandoc", "--", str(edit)]})
    assert result["exit_code"] == 4
    assert "save new work separately" in capsys.readouterr().err
    assert (pilot / store.STATE).read_bytes() == registry
    assert previous.read_bytes() == b"first"
    assert edit.read_bytes() == b"unpublished changes"

from apps_pip_fixture import apply as pip_apply, mutable_original, offline_pip, pip_source
from apps_pip_fixture import receipt as environment_receipt
from apps_pip_fixture import preview as pip_preview, wheel as pip_wheel


@pytest.mark.timeout(180)
def test_legacy_pip_preview_stages_exact_runtime_with_empty_versioned_store(offline_pip):
    from core import apps_environment_ops, python_registry
    root, _, _ = offline_pip
    assert python_registry.inventory(root)["registry"] is None
    envelope = pip_preview(offline_pip)
    assert envelope["body"]["status"] == "READY"
    assert not (root / "data/apps/environments").exists()
    assert store.apply(root, envelope, envelope["digest"])["phase"] == "COMMITTED"
    target = environment_receipt(root)["sample"]["generations"]["1"]
    assert str(root) in str(apps_environment_ops.generation_path(root, "sample", target))


@pytest.mark.timeout(180)
def test_pip_replay_installs_pinned_wheelhouse_without_resolving_dependency_urls(offline_pip):
    from core import apps_environment_ops
    root, _, index = offline_pip
    envelope = pip_preview(offline_pip)
    index.rename(index.with_name("unavailable-index"))
    store.apply(root, envelope, envelope["digest"])
    target = environment_receipt(root)["sample"]["generations"]["1"]
    assert sorted(target["packages"]) == ["greeting", "helper", "pip"]


@pytest.mark.timeout(180)
def test_pip_takeover_add_update_and_offline_rollback_to_generation_one(offline_pip, capfd):
    from core import apps_cli, apps_environment_ops
    root, original, index = offline_pip
    original_seal = apps_environment_ops.generation_digests(original)["digest"]
    pip_apply(offline_pip)
    pip_wheel(index, "extra", "1.0")
    pip_apply(offline_pip, operation="add", requirements=["extra"])
    pip_wheel(index, "greeting", "2.0", ("helper>=1",), entry=True)
    pip_apply(offline_pip, operation="update", requirements=["greeting"])
    assert store.location(root, "sample:hello").stem == "hello"
    assert apps_cli._main(root, ["run", "sample:hello"]) == 0
    assert "hello 2.0" in capfd.readouterr().out
    index.rename(index.with_name("disconnected"))
    pip_apply(offline_pip, operation="rollback", generation="1")
    assert apps_cli._main(root, ["run", "sample:hello"]) == 0
    assert "hello 1.0" in capfd.readouterr().out
    assert apps_environment_ops.generation_digests(original)["digest"] == original_seal


@pytest.mark.timeout(180)
def test_damaged_generation_rebuilds_offline_from_retained_wheels(offline_pip, capfd):
    from core import apps_cli, apps_environment_ops

    root, _, index = offline_pip
    pip_apply(offline_pip)
    row = environment_receipt(root)["sample"]["generations"]["1"]
    abandoned = apps_environment_ops.generation_path(root, "sample", row)
    (abandoned / "pyvenv.cfg").unlink()
    index.rename(index.with_name("disconnected"))
    (root / "data/temp/apps-resolver").rename(root / "data/temp/disconnected-resolver")
    pip_apply(offline_pip, operation="rollback", generation="1")
    rebuilt = environment_receipt(root)["sample"]["generations"]["1"]
    assert rebuilt["path"] != row["path"]
    assert abandoned.is_dir()
    assert apps_cli._main(root, ["run", "sample:hello"]) == 0
    assert "hello 1.0" in capfd.readouterr().out


@pytest.mark.timeout(180)
def test_original_rollback_requires_matching_payload_and_runtime(mutable_original):
    root, original, _ = mutable_original
    pip_apply(mutable_original)
    approved = pip_preview(mutable_original, operation="rollback", generation="original")
    assert approved["body"]["status"] == "READY"
    (original / "pyvenv.cfg").unlink()
    with pytest.raises(ValueError, match="pyvenv.cfg"):
        store.apply(root, approved, approved["digest"])
    assert pip_preview(mutable_original, operation="rollback", generation="original")["body"]["status"] == "BLOCKED"


@pytest.mark.timeout(180)
def test_generation_one_runs_after_runtime_update_repair_and_tidy(offline_pip, capfd):
    from core import apps_cli, env_manifest, python_registry, repair, tidy_temp
    from test_python_registry import candidate

    root, _, index = offline_pip
    pip_apply(offline_pip)
    env_manifest.write_manifest(root, {"schema_version": 1, "install_id": "fixture-install",
                                       "root": {"physical": str(root.parent), "logical": str(root.parent)}})
    registry = candidate()
    registry["environments"] = {}
    registry["bindings"].pop("demo")
    assert python_registry.publish(root, 0, registry)["phase"] == "COMMITTED"
    first = registry["builds"]["build-a"]
    first["state"] = "RETAINED"
    registry["series"]["3.14"]["active_build"] = "build-b"
    registry["builds"]["build-b"] = {**first, "version": "3.14.11", "state": "ACTIVE",
                                    "executable_rel": "env/python-versions/3.14/build-b/python.exe"}
    registry["revision"] += 1
    assert python_registry.publish(root, 1, registry)["phase"] == "COMMITTED"
    ctx = {"sys_dir": root, "base_dir": root.parent}
    assert repair.repair_main({**ctx, "args": ["--only", "python-envs", "--offline", "--dry-run"]})["status"] == "success"
    former = (tidy_temp.ROOT, tidy_temp._SYS_DIR, tidy_temp._SYS_DIR_EXPLICIT)
    try:
        assert tidy_temp.run({**ctx, "args": ["--only", "data_temp,pip_cache", "--apply", "--yes"]})["status"] == "success"
    finally:
        tidy_temp.configure_paths(root=former[0], sys_dir=former[1], explicit_sys_dir=former[2])
    index.rename(index.with_name("disconnected"))
    pip_apply(offline_pip, operation="rollback", generation="1")
    assert apps_cli._main(root, ["run", "sample:hello"]) == 0
    assert "hello 1.0" in capfd.readouterr().out


@pytest.mark.timeout(180)
def test_preview_build_and_switch_never_start_package_code(offline_pip, monkeypatch):
    from core import apps_cli
    root, _, _ = offline_pip
    marker = root / "ran"
    monkeypatch.setenv("TEST_PACKAGE_STARTUP", str(marker))
    pip_apply(offline_pip)
    assert not marker.exists()
    assert apps_cli._main(root, ["run", "sample:hello"]) == 0
    assert marker.exists()


@pytest.mark.timeout(180)
def test_candidate_digest_change_prevents_publication(offline_pip, monkeypatch):
    from core import apps_environment_ops
    root, _, _ = offline_pip
    build = apps_environment_ops.build_generation
    def change(*args, **kwargs):
        result = build(*args, **kwargs)
        args[0].joinpath("pyvenv.cfg").write_text("changed", encoding="utf-8")
        return result
    monkeypatch.setattr(apps_environment_ops, "build_generation", change)
    with pytest.raises(ValueError, match="changed"):
        pip_apply(offline_pip)
    assert not environment_receipt(root)


@pytest.mark.timeout(180)
def test_approval_rejects_changed_target_before_build(mutable_original):
    root, original, _ = mutable_original
    plan = pip_preview(mutable_original)
    (original / "pyvenv.cfg").write_text("changed", encoding="utf-8")
    with pytest.raises(ValueError, match="changed"):
        store.apply(root, plan, plan["digest"])
    assert env_ops.active_journal(root) is None
    assert not (root / "data/apps/environments").exists()


@pytest.mark.timeout(180)
def test_replay_inputs_are_retained_only_after_build_start(offline_pip, monkeypatch):
    from core import apps_environment_ops
    root, _, _ = offline_pip
    retain = apps_environment_ops.retain_inputs
    def interrupt(*args, **kwargs):
        assert env_ops.active_journal(root)["data"]["attempt"]["inputs"]
        args[0].mkdir(parents=True)
        (args[0] / "partial").touch()
        raise env_ops.SimulatedCrash()
    monkeypatch.setattr(apps_environment_ops, "retain_inputs", interrupt)
    with pytest.raises(env_ops.SimulatedCrash):
        pip_apply(offline_pip)
    partial = env_ops.active_journal(root)["data"]["attempt"]["inputs"]
    monkeypatch.setattr(apps_environment_ops, "retain_inputs", retain)
    assert env_ops.resume(root, lambda journal: store.recovery_steps(root, journal))["status"] == "success"
    assert (root / partial / "partial").is_file()


@pytest.mark.timeout(180)
def test_retirement_rename_alone_records_retired_generation(offline_pip, capsys):
    from core import apps_cli, apps_environment_ops
    root, _, index = offline_pip
    pip_apply(offline_pip)
    pip_wheel(index, "extra", "1.0")
    pip_apply(offline_pip, operation="add", requirements=["extra"])
    pip_apply(offline_pip, operation="rollback", generation="1")
    before = environment_receipt(root)
    with pytest.raises(ValueError):
        apps_environment_ops.retire_generation(root, "sample", "1")
    folder = apps_environment_ops.generation_path(root, "sample", before["sample"]["generations"]["2"])
    assert apps_cli._main(root, ["environment", "retire", "sample", "2"]) == 0
    assert folder.is_dir()
    assert "keep its files" in capsys.readouterr().out
    assert apps_cli._main(root, ["environment", "retire", "sample", "2", "--apply"]) == 0
    retired, = folder.parent.glob(f"retired-{folder.name}-*")
    assert apps_environment_ops._adapter("pip").cleanup_packages(retired) >= {("extra", "1.0")}
    assert environment_receipt(root) == before
    assert pip_preview(offline_pip, operation="rollback", generation="2")["body"]["status"] == "BLOCKED"


@pytest.mark.timeout(180)
def test_resume_uses_fresh_path_with_live_abandoned_child(offline_pip, monkeypatch):
    import subprocess
    import sys
    from core import apps_environment_ops
    root, _, _ = offline_pip
    build = apps_environment_ops.build_generation
    def interrupt(folder, *args):
        folder.mkdir()
        (folder / "held").write_text("preserve", encoding="utf-8")
        raise env_ops.SimulatedCrash()
    monkeypatch.setattr(apps_environment_ops, "build_generation", interrupt)
    with pytest.raises(env_ops.SimulatedCrash):
        pip_apply(offline_pip)
    first = root / env_ops.active_journal(root)["data"]["attempt"]["candidate"]
    monkeypatch.setattr(apps_environment_ops, "build_generation", build)
    with subprocess.Popen(
        [sys.executable, "-I", "-S", "-c",
         "import sys; f=open(sys.argv[1]); print('held', flush=True); input()", str(first / "held")],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    ) as child:
        try:
            assert child.stdout and child.stdout.readline().strip() == "held"
            assert env_ops.resume(root, lambda j: store.recovery_steps(root, j))["status"] == "success"
        finally:
            if child.stdin:
                child.stdin.close()
            child.wait(timeout=15)
    assert (first / "held").read_text("utf-8") == "preserve"
    row = environment_receipt(root)["sample"]["generations"]["1"]
    assert apps_environment_ops.generation_path(root, "sample", row) != first


@pytest.mark.timeout(180)
def test_recovery_preserves_foreign_candidate_and_holds_unknown_receipt(offline_pip, monkeypatch):
    from core import apps_environment_ops
    root, _, _ = offline_pip
    publish = apps_environment_ops.publish
    def interrupt(*args):
        raise env_ops.SimulatedCrash()
    monkeypatch.setattr(apps_environment_ops, "publish", interrupt)
    with pytest.raises(env_ops.SimulatedCrash):
        pip_apply(offline_pip)
    first = root / env_ops.active_journal(root)["data"]["attempt"]["candidate"]
    (first / "foreign").touch()
    publish(root, {}, {"different": {}})
    monkeypatch.setattr(apps_environment_ops, "publish", publish)
    with pytest.raises(env_ops.JournalError, match="receipt"):
        env_ops.resume(root, lambda j: store.recovery_steps(root, j))
    assert (first / "foreign").is_file()


@pytest.mark.timeout(180)
def test_resume_undoes_switch_when_after_image_fails_static_verification(offline_pip, monkeypatch):
    from core import apps_environment_ops
    root, _, _ = offline_pip
    publish = apps_environment_ops.publish
    def interrupt(*args):
        publish(*args)
        raise env_ops.SimulatedCrash()
    monkeypatch.setattr(apps_environment_ops, "publish", interrupt)
    with pytest.raises(env_ops.SimulatedCrash):
        pip_apply(offline_pip)
    path = root / env_ops.active_journal(root)["data"]["attempt"]["candidate"]
    (path / "pyvenv.cfg").write_text("changed", encoding="utf-8")
    with pytest.raises(env_ops.SimulatedCrash):
        env_ops.resume(root, lambda j: store.recovery_steps(root, j))
    assert not environment_receipt(root)
    monkeypatch.setattr(apps_environment_ops, "publish", publish)
    assert env_ops.resume(root, lambda j: store.recovery_steps(root, j))["phase"] == "ROLLED_BACK"


@pytest.mark.timeout(180)
def test_rollback_recovers_with_generation_history_larger_than_journal_limit(offline_pip):
    from core import apps_environment_ops as environments

    root, _, _ = offline_pip
    pip_apply(offline_pip)
    before = environments._index(root)
    record = before["sample"]
    history = {str(number): {"metadata": "x" * (128 << 10)} for number in range(2, 70)}
    expanded = {"sample": {**record, "active": "original", "generations": record["generations"] | history}}
    environments.publish(root, before, expanded)
    assert (root / environments.ENVIRONMENT_STATE).stat().st_size > 8 << 20
    approved = pip_preview(offline_pip, operation="rollback", generation="1")
    with pytest.raises(env_ops.SimulatedCrash):
        store.apply(root, approved, approved["digest"], crash_after="environment-switch")
    assert env_ops.journal_path(root).stat().st_size < 16 << 10
    assert env_ops.rollback(root, lambda j: store.recovery_steps(root, j))["phase"] == "ROLLED_BACK"
    assert environments._index(root) == expanded
