"""Pinned vendor smoke test for disposable Windows app-manager runners."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

import pytest
from core import apps_artifact, apps_catalog, apps_plan, apps_store


def _legacy_catalog(root, recovered, *, pandoc_only=False):
    """Qualify the original pins before switching to the current catalog."""
    tools = apps_catalog.read(recovered / "portakit/catalog.json")["tools"]
    editor = next(x for x in tools if x["id"] == "notepad++")
    docs = apps_catalog.read(recovered / "ContentFlow/contentflow/tools.json")
    pandoc = next(x for x in docs if x["id"] == "pandoc")
    old = {x["id"]: x for x in (editor, *editor["recommended"]["plugins"], pandoc)}
    old.update({x["id"]: x for x in tools if x["id"] in ("7zr", "7zip", "winmerge")})
    config = root / "defaults/apps.json"
    doc = apps_catalog.read(config)
    for item in doc["records"]:
        if item["id"] in old and (not pandoc_only or item["id"] == "pandoc"):
            source = old[item["id"]]
            item.update(pin=source["version"], origin=source["url"],
                        integrity="sha256:" + source["sha256"])
            if item["id"] == "pandoc":
                item["bins"] = source["bins"]
    config.write_text(json.dumps(doc), encoding="utf-8")


def _install(root, cache=None, recovered=None, keys=("notepad++", "compareplus", "jsontools", "pandoc")):
    shutil.copytree(Path(__file__).resolve().parents[2] / "defaults", root / "defaults")
    if recovered:
        _legacy_catalog(root, recovered)
    catalog = apps_catalog.load(root)
    for key in keys:
        variant = catalog["items"][key]["variants"][0]
        source = cache / apps_artifact.sha(variant) if cache else None
        apps_artifact.acquire(root, variant, offline=bool(cache), source=source)
    request = apps_plan.intent(keys, offline=True)
    body = apps_plan.resolve(catalog, request, apps_store.observe(root, catalog))
    assert body["status"] == "READY"
    token = apps_plan.digest(body)
    apps_store.apply(root, {"body": body, "digest": token}, token)
    return {key: apps_store.location(root, key) for key in keys}


def _snapshot(folder):
    return {
        file.relative_to(folder): (file.stat().st_mtime_ns, apps_artifact.hashed(file))
        for file in folder.rglob("*") if file.is_file()
    }


def _migrate(root, work):
    """Run both restored owners with their original Windows locks and local archives."""
    from core import apps_import

    recovered = work / "recovered"
    legacy = work / "legacy"
    pk, cf = legacy / "portable", legacy / "tools"
    catalog = apps_catalog.load(root)
    archives = {}
    for key in ("notepad++", "compareplus", "jsontools"):
        variant = catalog["items"][key]["variants"][0]
        archives[variant["origin"]] = str(apps_artifact.cached_path(root, variant))
    pandoc = apps_artifact.cached_path(root, catalog["items"]["pandoc"]["variants"][0])
    adapter = """import json, shutil, sys
sys.path.insert(0, '.')
import portakit
archives = json.loads(sys.argv[1])
def cached(url, target):
    shutil.copyfile(archives[url], target)
sys.exit(portakit.main(['install', 'notepad++', '--recommended', '--root', sys.argv[2]], cached))
"""
    subprocess.run([sys.executable, "-I", "-B", "-c", adapter, json.dumps(archives), pk],
                   cwd=recovered / "portakit", check=True, timeout=60)
    subprocess.run([sys.executable, "-B", "-E", "-s", "-m", "contentflow", "tools",
                    "install", "pandoc", "--tools-dir", cf, "--from", pandoc],
                   cwd=recovered / "ContentFlow", check=True, timeout=90)
    source = pk / "notepad++"
    for name in ("langs", "stylers"):
        shutil.copyfile(source / (name + ".model.xml"), source / (name + ".xml"))
    (source / "userDefineLang.xml").write_bytes(b"<NotepadPlus/>")
    before = _snapshot(legacy)
    report, = apps_import.compare(root, pk)
    assert report["settings"]["stylers.xml"] == "MISSING"
    token = apps_store.import_settings(root, "notepad++", source, None)["digest"]
    apps_store.import_settings(root, "notepad++", source, token)
    for folder in (pk, cf):
        report, = apps_import.compare(root, folder)
        assert report["status"] == "MATCH", report
    assert before == _snapshot(legacy)


def _switch(root, operation, keys=("notepad++",)):
    catalog = apps_catalog.load(root)
    request = apps_plan.intent(keys, operation=operation, offline=True)
    body = apps_plan.resolve(catalog, request, apps_store.observe(root, catalog))
    assert body["status"] == "READY"
    assert body["actions"][0]["operation"] == operation
    token = apps_plan.digest(body)
    apps_store.apply(root, {"body": body, "digest": token}, token)
    if operation != "remove":
        return apps_store.location(root, next(iter(keys)))


def _cycle(root, paths, cache=None):
    """Change only the disposable catalog. Leave the shipping editor pin intact."""
    original = paths["notepad++"]
    baseline = apps_artifact.hashed(original)
    config = root / "defaults/apps.json"
    shutil.copyfile(Path(__file__).resolve().parents[2] / "defaults/apps.json", config)
    catalog = apps_catalog.load(root)
    for key in paths:
        item = catalog["items"][key]["variants"][0]
        source = cache / apps_artifact.sha(item) if cache else None
        apps_artifact.acquire(root, item, offline=bool(cache), source=source)
    before = apps_store._settings(original.parent)
    assert {"config.xml", "stylers.xml", "contextMenu.xml"} <= before.keys()
    updated = _switch(root, "update", paths)
    assert apps_artifact.hashed(updated) != baseline
    assert apps_store._settings(updated.parent) == before
    current = {key: apps_store.location(root, key) for key in paths}
    assert apps_artifact.hashed(current["jsontools"]) != apps_artifact.hashed(paths["jsontools"])
    if sys.platform == "win32":
        version = subprocess.check_output([current["pandoc"], "--version"], cwd=root, timeout=20)
        assert version.splitlines()[0] == b"pandoc 3.15"
        sample = root / "portable sample.md"
        sample.write_text("# Portable sample\n\nTest conversion.\n", encoding="utf-8")
        output = subprocess.check_output([current["pandoc"], str(sample), "-t", "html"], cwd=root, timeout=20)
        assert b"<h1" in output and b"<p>Test conversion.</p>" in output
        _exercise_editor(current)
    # A user edit made on the newer build must win over the previous generation.
    with (updated.parent / "stylers.xml").open("ab") as stream:
        stream.write(b"\n<!-- rollback preference -->\n")
    latest = apps_store._settings(updated.parent)
    assert latest["stylers.xml"] != before["stylers.xml"]
    restored = _switch(root, "rollback")
    assert apps_artifact.hashed(restored) == baseline
    assert apps_store._settings(restored.parent) == latest
    assert apps_store._settings(original.parent) == before
    for key in ("compareplus", "jsontools"):
        assert apps_artifact.hashed(apps_store.location(root, key)) == apps_artifact.hashed(paths[key])
    return {key: apps_store.location(root, key) for key in paths}


def _editor_window(pid):
    import ctypes
    from ctypes import wintypes as w

    user = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    def visit(hwnd, unused):
        owner = w.DWORD()
        user.GetWindowThreadProcessId(w.HWND(hwnd), ctypes.byref(owner))
        if owner.value == pid:
            name = ctypes.create_unicode_buffer(128)
            user.GetClassNameW(w.HWND(hwnd), name, len(name))
            if name.value == "Notepad++":
                found.append(w.HWND(hwnd))
        return True

    user.EnumWindows(visit, 0)
    return found[0] if found else None


def _exercise_editor(paths):
    import ctypes
    import psutil

    exe = paths["notepad++"]
    assert (exe.parent / "doLocalConf.xml").is_file()
    required = {paths[key].resolve() for key in ("compareplus", "jsontools") if key in paths}
    names = {dll.name.casefold() for dll in required}
    with subprocess.Popen([exe, "-multiInst", "-nosession"],
                          cwd=exe.parent) as child:
        try:
            process = psutil.Process(child.pid)
            loaded = set()
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                assert child.poll() is None, "Editor exited before plugin checks"
                window = _editor_window(child.pid)
                if window and ctypes.windll.user32.IsWindowVisible(window):
                    loaded = {Path(m.path).resolve() for m in process.memory_maps()
                              if m.path and Path(m.path).name.casefold() in names}
                    if required <= loaded:
                        break
                time.sleep(0.5)
            else:
                missing = sorted(p.name for p in required - loaded)
                pytest.fail(f"Editor window={bool(window)}, missing plugins={missing}")
            assert ctypes.windll.user32.PostMessageW(window, 0x0010, 0, 0)  # WM_CLOSE
            assert child.wait(timeout=20) == 0
        finally:
            if child.poll() is None:
                child.kill()


def _require_disposable_windows():
    hosted = (
        os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
        and os.getenv("GITHUB_EVENT_NAME") == "pull_request"
        and os.getenv("GITHUB_HEAD_REF", "").startswith("feat/app-manager-")
    )
    if sys.platform != "win32" or not (hosted or os.getenv("ENGRAM_LIVE_APPS") == "1"):
        pytest.skip("Requires an opted-in disposable Windows runner")


@pytest.mark.network
@pytest.mark.timeout(480)
def test_windows_vendor_launch():
    _require_disposable_windows()
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        root = work / "이관 test" / "_sys"
        recovered = work / "recovered"
        restore = Path(__file__).resolve().parents[3] / "packs/restore_sources.py"
        subprocess.run([sys.executable, "-I", "-B", restore, recovered], check=True, timeout=60)
        keys = list(_install(root, recovered=recovered))
        _migrate(root, work)
        moved = root.rename(work / "이동 moved")
        paths = {key: apps_store.location(moved, key) for key in keys}
        version = subprocess.check_output([paths["pandoc"], "--version"], cwd=moved, timeout=20)
        assert version.splitlines()[0] == b"pandoc 3.14"
        _exercise_editor(paths)
        first = apps_store._settings(paths["notepad++"].parent)
        _exercise_editor(paths)
        assert apps_store._settings(paths["notepad++"].parent)["stylers.xml"] == first["stylers.xml"]
        restored = _cycle(moved, paths)
        _exercise_editor(restored)
        assert apps_store.location(moved, "notepad++") == restored["notepad++"]
        _reinstall_editor(work, moved)


def _reinstall_editor(work, cache_root):
    """Repeat the first move through engram.cmd with the shipped embedded interpreter."""
    system = Path(__file__).resolve().parents[2]
    legacy = work / "legacy"
    source = legacy / "portable/notepad++"
    from xml.etree import ElementTree

    style = "GlobalStyles/WidgetStyle[@name='Default Style']"
    original = source / "stylers.xml"
    default = b'<WidgetStyle name="Default Style" styleID="32" fgColor="000000"'
    assert original.read_bytes().count(default) == 1
    original.write_bytes(original.read_bytes().replace(default, default.replace(b"000000", b"1256AB")))
    (source / "session.xml").write_bytes(b"<NotepadPlus><!-- legacy only --></NotepadPlus>")
    (legacy / "original.md").write_bytes(b"# Original document\n")
    kit = legacy / "kit.json"
    subprocess.run([sys.executable, "-I", "-B", "scripts/my_toolkit.py", "create",
                    "--name", "editor", "--tool", "notepad++", "--plugin", "compareplus",
                    "--out", kit], cwd=work / "recovered/portakit", check=True, timeout=60)
    before = _snapshot(legacy)
    media = work / "media"
    media.mkdir()
    pin = apps_catalog.read(system / "defaults/runtimes.json")["runtimes"]["python"]
    runtime = media / f"python-{pin['version']}-embed-amd64.zip"
    subprocess.run(["curl.exe", "-fsSL", "--retry", "2", pin["url"], "-o", runtime],
                   check=True, timeout=100)
    assert apps_artifact.hashed(runtime) == pin["sha256"]
    keys = ("notepad++", "compareplus")
    catalog = apps_catalog.load(cache_root)
    for key in (*keys, "pandoc"):
        variant = catalog["items"][key]["variants"][0]
        shutil.copyfile(apps_artifact.cached_path(cache_root, variant), media / (key + ".zip"))

    for mode in ("direct", "profile"):
        root = work / mode / "_sys"
        shutil.copytree(system / "core", root / "core",
                        ignore=shutil.ignore_patterns("__pycache__", "pack-verifier"))
        shutil.copytree(system / "defaults", root / "defaults")
        shutil.copyfile(system / "dispatch.json", root / "dispatch.json")
        shutil.copyfile(system.parent / "engram.cmd", root.parent / "engram.cmd")

        def apps(*args, answer="", code=0):
            env = dict(os.environ)
            env.pop("ENGRAM_SYS_DIR", None)
            run = subprocess.run(["cmd.exe", "/d", "/c", "engram.cmd", "apps", *args],
                                 cwd=root.parent, env=env, input=answer, capture_output=True,
                                 text=True, encoding="utf-8", errors="replace", timeout=90)
            assert run.returncode == code, (args, run.stdout, run.stderr)
            return run.stdout

        setup = root / "data/setup-files"
        setup.mkdir(parents=True)
        shutil.copyfile(runtime, setup / runtime.name)
        apps("init", "--offline", answer="y\n")
        selection = ["--add", "notepad++", "--add", "compareplus"]
        if mode == "profile":
            apps("import", "--from", kit, "--include-plugins", "--save-profile", "selected.json")
            selection = ["--profile", "selected.json"]
        args = ["plan", *selection, "--offline", "--json"]
        assert json.loads(apps(*args, code=6))["body"]["status"] == "OFFLINE_MISS"
        assert not (root / apps_store.STATE).exists()
        for key in keys:
            apps("cache", key, "--from", media / (key + ".zip"))
        plan = json.loads(apps(*args, "--write-plan", "review.json"))
        assert [a["id"] for a in plan["body"]["actions"]] == list(keys)
        apps("apply", "--plan", "review.json", "--approve", plan["digest"])
        if mode == "profile":
            settings = ["import-settings", "notepad++", "--from", source, "--setting", "stylers.xml"]
            review = json.loads(apps(*settings))
            assert review["add"] + review["replace"] == ["stylers.xml"]
            apps(*settings, "--approve", review["digest"])
        paths = {key: apps_store.location(root, key) for key in keys}
        editor = paths["notepad++"].parent
        styles = editor / "stylers.xml"
        if mode == "profile":
            assert styles.read_bytes() == original.read_bytes()
        for _ in range(2):
            _exercise_editor(paths)
            # The editor upgrades XML metadata and line endings on first use.
            color = ElementTree.parse(styles).find(style).get("fgColor")
            assert color.upper() == ("1256AB" if mode == "profile" else "000000")
            assert not (editor / "plugins/JsonTools/JsonTools.dll").exists()
            session = editor / "session.xml"
            assert not session.exists() or b"legacy only" not in session.read_bytes()
        payload = media / "pandoc.zip"
        if mode == "profile":
            _legacy_catalog(root, work / "recovered", pandoc_only=True)
            prior = apps_catalog.load(root)["items"]["pandoc"]["variants"][0]
            payload = media / "prior.zip"
            shutil.copyfile(apps_artifact.cached_path(cache_root, prior), payload)
        apps("cache", "pandoc", "--from", payload)
        conversion = json.loads(apps("plan", "--add", "pandoc", "--offline",
                                     "--write-plan", "convert.json", "--json"))
        apps("apply", "--plan", "convert.json", "--approve", conversion["digest"])
        html = apps("run", "pandoc", "--", legacy / "original.md", "-t", "html")
        assert "<h1" in html and ">Original document</h1>" in html
        if mode == "profile":
            _switch_callers(work, root, apps)
        assert _snapshot(legacy) == before


def _shortcut_start(link, expected):
    """Follow a real disposable shortcut. Only close the editor at the expected path."""
    import ctypes
    import psutil

    os.startfile(str(link))
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        for child in psutil.process_iter(["name", "exe"]):
            if (child.info["name"] or "").lower() != "notepad++.exe":
                continue
            if not child.info["exe"] or Path(child.info["exe"]) != expected:
                continue
            window = _editor_window(child.pid)
            if window and ctypes.windll.user32.IsWindowVisible(window):
                assert ctypes.windll.user32.PostMessageW(window, 0x0010, 0, 0)
                assert child.wait(timeout=20) == 0
                return
        time.sleep(0.5)
    pytest.fail("Shortcut did not open the editor in the selected root")


def _switch_callers(work, root, apps):
    """T102/T103: switch a shortcut and batch job, then fall back after a new edit."""
    from xml.etree import ElementTree

    callers = work / "test callers"
    callers.mkdir()
    link = callers / "Editor.lnk"
    job = callers / "convert.cmd"
    old, new = work / "direct", root.parent
    for folder in (old, new):
        (folder / "documents").mkdir()
        shutil.copyfile(work / "legacy/original.md", folder / "documents/input sample.md")

    def point(folder):
        env = dict(os.environ, LINK=str(link), TARGET=str(folder / "engram.cmd"),
                   DOCUMENTS=str(folder / "documents"))
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", """
            $ErrorActionPreference = 'Stop'
            $link = (New-Object -ComObject WScript.Shell).CreateShortcut($env:LINK)
            $link.TargetPath = $env:TARGET
            $link.Arguments = 'apps run notepad++ -- -multiInst -nosession'
            $link.WorkingDirectory = $env:DOCUMENTS
            $link.Save()
        """], check=True, env=env, timeout=30)
        job.write_text(f'@echo off\ncd /d "%~dp0..\\{folder.name}\\documents" || exit /b 1\n'
                       f'if "%~1"=="where" "%~dp0..\\{folder.name}\\engram.cmd" apps path pandoc\n'
                       f'"%~dp0..\\{folder.name}\\engram.cmd" apps run pandoc -- %*\n', encoding="ascii")

    def run(*args, code=0):
        result = subprocess.run(["cmd.exe", "/d", "/c", job.name, *args], cwd=callers,
                                capture_output=True, text=True, errors="replace", timeout=40)
        assert result.returncode == code, (result.stdout, result.stderr)
        return result.stdout if not code else result.stderr

    def check(folder, version, color):
        editor = apps_store.location(folder / "_sys", "notepad++")
        _shortcut_start(link, editor)
        style = ElementTree.parse(editor.parent / "stylers.xml").find(
            "GlobalStyles/WidgetStyle[@name='Default Style']")
        assert style.get("fgColor").upper() == color
        assert Path(run("where").strip()).resolve() == apps_store.location(folder / "_sys", "pandoc")
        assert run("--version").splitlines()[0] == f"pandoc {version}"
        assert ">Original document</h1>" in run("input sample.md", "-t", "html")

    point(old)
    check(old, "3.15", "000000")
    backup = work / "prior callers"
    shutil.copytree(callers, backup)
    point(new)
    check(new, "3.14", "1256AB")
    bindings = _snapshot(callers)
    prior = apps_store.location(root, "pandoc")
    shutil.copyfile(Path(__file__).resolve().parents[2] / "defaults/apps.json", root / "defaults/apps.json")
    apps("cache", "pandoc", "--from", work / "media/pandoc.zip")
    update = json.loads(apps("plan", "--update", "--add", "pandoc", "--offline",
                             "--write-plan", "update.json", "--json"))
    assert update["body"]["actions"][0]["operation"] == "update"
    apps("apply", "--plan", "update.json", "--approve", update["digest"])
    active = apps_store.location(root, "pandoc")
    assert active != prior and active.is_relative_to(root)
    check(new, "3.15", "1256AB")
    assert _snapshot(callers) == bindings

    document = new / "documents/input sample.md"
    document.write_bytes(b"# New edit after switch\n")
    active.rename(active.with_suffix(".unavailable"))
    assert "save new work separately" in run("input sample.md", "-t", "html", code=4)
    # All synchronous jobs and editor windows have exited. Preserve the divergent file first.
    rescue = work / "preserved edit.md"
    with rescue.open("xb") as stream:
        stream.write(document.read_bytes())
    assert apps_artifact.hashed(rescue) == apps_artifact.hashed(document)
    for original in backup.iterdir():
        shutil.copyfile(original, callers / original.name)
    check(old, "3.15", "000000")
    assert (old / "documents/input sample.md").read_bytes() == b"# Original document\n"
    assert document.read_bytes() == rescue.read_bytes() == b"# New edit after switch\n"


def _check_portakit_commands(root, work, label):
    from core import apps_cli
    from zipfile import ZipFile

    left = work / "left sample.txt"
    right = work / "right sample.txt"
    left.write_text("first line\n", encoding="utf-8")
    archive = work / f"{label}.zip"
    assert apps_cli._main(root, ["run", "7z", "--", "a", "-tzip", str(archive), str(left)]) == 0
    with ZipFile(archive) as zipped:
        assert zipped.read(left.name) == left.read_bytes()
    for code, content in enumerate((left.read_bytes(), b"other line\n")):
        right.write_bytes(content)
        report = work / f"{label}-{code}.html"
        args = ["run", "winmerge", "--", "/noninteractive", "/enableexitcode", "/noprefs", "/u",
                str(left), str(right), "/or", str(report)]
        assert apps_cli._main(root, args) == code
        assert report.stat().st_size >= 100


@pytest.mark.network
@pytest.mark.timeout(480)
def test_windows_portakit_archive_and_compare():
    """Move a managed copy away from legacy owners before exercising both launchers."""
    from core import apps_import

    _require_disposable_windows()
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        root, recovered, source = work / "_sys", work / "recovered", work / "portable"
        restore = Path(__file__).resolve().parents[3] / "packs/restore_sources.py"
        subprocess.run([sys.executable, "-I", "-B", restore, recovered], check=True, timeout=60)
        kit = work / "personal.json"
        subprocess.run([sys.executable, "-I", "-B", "scripts/my_toolkit.py", "create",
                        "--name", "portable", "--tool", "7zip", "--tool", "winmerge",
                        "--out", kit], cwd=recovered / "portakit", check=True, timeout=60)
        keys = ("7zr", "7zip", "winmerge")
        _install(root, recovered=recovered, keys=keys)
        catalog = apps_catalog.load(root)
        for key in keys:
            archive = apps_artifact.cached_path(root, catalog["items"][key]["variants"][0])
            cmd = [sys.executable, "-I", "-B", "portakit.py", "--archive", archive,
                   "install", key, "--root", source]
            subprocess.run(cmd, cwd=recovered / "portakit", check=True, timeout=90)
        subprocess.run([sys.executable, "-I", "-B", "portakit.py", "configure", "winmerge",
                        "--root", source], cwd=recovered / "portakit", check=True, timeout=60)
        before = _snapshot(source)
        settings = source / "winmerge"
        ini = (settings / "WinMerge.ini").read_bytes()
        assert b"Settings/ViewLineNumbers" in ini
        token = apps_store.import_settings(root, "winmerge", settings, None)["digest"]
        apps_store.import_settings(root, "winmerge", settings, token)
        reports = apps_import.compare(root, source)
        assert {r["id"]: r["status"] for r in reports} == dict.fromkeys(keys, "MATCH"), reports
        assert _snapshot(source) == before
        source.rename(work / "legacy offline")
        recovered.rename(work / "sources offline")
        moved = root.rename(work / "이동 tools")
        saved = apps_import.compare(moved, kit)
        assert {r["id"] for r in saved} == {"7zip", "winmerge"}
        assert all(r["selection"] == "SAME_PIN" and r["status"] == "CURRENT" for r in saved)
        _check_portakit_commands(moved, work, "legacy")
        shutil.copyfile(Path(__file__).resolve().parents[2] / "defaults/apps.json", moved / "defaults/apps.json")
        catalog = apps_catalog.load(moved)
        for key in keys:
            apps_artifact.acquire(moved, catalog["items"][key]["variants"][0])
        _switch(moved, "update", keys)
        assert (apps_store.location(moved, "winmerge").parent / "WinMerge.ini").read_bytes() == ini
        _switch(moved, "remove", ("7zr",))
        assert "7zr" not in apps_store.managed_rows(moved)
        updated = apps_import.compare(moved, kit)
        assert all(r["selection"] == "PIN_CHANGED" and r["status"] == "CURRENT" for r in updated)
        _check_portakit_commands(moved, work, "updated")
        assert _snapshot(work / "legacy offline") == before


def test_windows_portakit_personal_kit(tmp_path, capsys):
    """Use a recovered picker model to generate a synthetic kit with every choice."""
    from core import apps_cli

    _require_disposable_windows()
    recovered, root = tmp_path / "sources", tmp_path / "_sys"
    restore = Path(__file__).resolve().parents[3] / "packs/restore_sources.py"
    subprocess.run([sys.executable, "-I", "-B", restore, recovered], check=True, timeout=60)
    shutil.copytree(Path(__file__).resolve().parents[2] / "defaults", root / "defaults")
    script = """import sys
sys.path.insert(0, 'scripts')
import my_toolkit as kit
pins, _, _, known = kit.inventory()
data = kit.make_kit('synthetic', list(known), pins, known, plugins=list(kit.plugin_inventory(pins)))
kit.save_new(data, sys.argv[1])
kit.read_kit(sys.argv[1], pins, known)
"""
    source = tmp_path / "saved kit.json"
    subprocess.run([sys.executable, "-I", "-B", "-c", script, source],
                   cwd=recovered / "portakit", check=True, capture_output=True, timeout=60)
    before = source.read_bytes()
    profile = tmp_path / "selected.json"
    assert apps_cli._main(root, ["import", "--from", str(source), "--include-plugins",
                                "--save-profile", str(profile), "--json"]) == 3
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 158
    assert sum(r["state"] == "RESEARCH_ONLY" for r in rows) == 109
    assert sum(r["state"] == "OS_BUILTIN" for r in rows) == 27
    expected = set(json.loads(before)["lockedPins"]) | {"compareplus", "jsontools"}
    assert set(json.loads(profile.read_bytes())["requested"]) == expected
    assert source.read_bytes() == before and not (root / apps_store.STATE).exists()

@pytest.fixture
def retirement_candidate(tmp_path):
    if os.name != "nt":
        pytest.skip("Windows sharing")
    from core import apps_environment_ops
    root = tmp_path / "_sys"
    first = {"path": "g1-" + "1" * 32}
    second = {"path": "g2-" + "2" * 32}
    folder = apps_environment_ops.generation_path(root, "sample", second)
    folder.mkdir(parents=True)
    (folder / "pyvenv.cfg").touch()
    apps_environment_ops.publish(root, {}, {"sample": {"active": "1", "generations": {"1": first, "2": second}}})
    return root, folder


@pytest.mark.parametrize("hold_file", [False, True])
def test_retire_refuses_running_in_tree_interpreter(retirement_candidate, hold_file):
    from core import apps_environment_ops
    root, folder = retirement_candidate
    # Use a real executable inside the generation, independent of venv redirectors.
    source = Path(sys._base_executable)
    for name in (source.name, f"python{sys.version_info.major}{sys.version_info.minor}.dll",
                 f"python{sys.version_info.major}{sys.version_info.minor}.zip"):
        shutil.copyfile(source.with_name(name), folder / name)
    program = "import sys; held = open(sys.argv[1]) if sys.argv[1] else None; print('ready', flush=True); sys.stdin.read()"
    with subprocess.Popen(
        [str(folder / source.name), "-I", "-S", "-c", program, str(folder / "pyvenv.cfg") if hold_file else ""],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    ) as child:
        try:
            assert child.stdout and child.stdout.readline().strip() == "ready"
            try:
                retired = apps_environment_ops.retire_generation(root, "sample", "2")
            except ValueError as error:
                assert isinstance(error.__cause__, PermissionError)
                assert folder.is_dir()
            else:
                assert retired.is_dir() and not folder.exists()
                assert child.poll() is None
                assert not hold_file
                pytest.xfail("Windows allowed renaming the folder of a running interpreter without a blocking file handle.")
        finally:
            if child.stdin:
                child.stdin.close()
            child.wait(timeout=15)


@pytest.mark.parametrize("delete_sharing", [False, True])
def test_retire_refuses_open_file_without_delete_sharing(retirement_candidate, delete_sharing):
    import ctypes
    from ctypes import wintypes
    from core import apps_environment_ops
    root, folder = retirement_candidate
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    create.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = create(str(folder / "pyvenv.cfg"), 0x80000000, 7 if delete_sharing else 3, None, 3, 0, None)
    assert handle != ctypes.c_void_p(-1).value
    try:
        if delete_sharing:
            try:
                retired = apps_environment_ops.retire_generation(root, "sample", "2")
            except ValueError as error:
                assert isinstance(error.__cause__, PermissionError)
                assert folder.is_dir()
            else:
                assert retired.is_dir() and not folder.exists()
        else:
            with pytest.raises(ValueError, match="open|Close|sharing"):
                apps_environment_ops.retire_generation(root, "sample", "2")
            assert folder.is_dir()
    finally:
        kernel.CloseHandle(handle)


def test_retire_documents_external_runtime_and_delete_sharing_limits(tmp_path, capsys):
    from core import apps_cli
    with pytest.raises(SystemExit) as exit:
        apps_cli._main(tmp_path, ["environment", "retire", "--help"])
    assert exit.value.code == 0
    output = capsys.readouterr().out.lower()
    assert "external runtime" in output and "delete sharing" in output
