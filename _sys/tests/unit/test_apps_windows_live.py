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


def _install(root, cache=None):
    shutil.copytree(Path(__file__).resolve().parents[2] / "defaults", root / "defaults")
    catalog = apps_catalog.load(root)
    keys = ["notepad++", "compareplus", "jsontools", "pandoc"]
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
    restore = Path(__file__).resolve().parents[3] / "packs/restore_sources.py"
    subprocess.run([sys.executable, "-I", "-B", restore, recovered], check=True, timeout=60)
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
    required = {paths[key].resolve() for key in ("compareplus", "jsontools")}
    with subprocess.Popen([exe, "-multiInst", "-nosession"],
                          cwd=exe.parent) as child:
        try:
            process = psutil.Process(child.pid)
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                assert child.poll() is None, "Editor exited before plugin checks"
                window = _editor_window(child.pid)
                if window:
                    loaded = {Path(m.path) for m in process.memory_maps() if m.path}
                    if required <= loaded:
                        break
                time.sleep(0.5)
            else:
                pytest.fail("Editor window or pinned plugin mappings missing")
            assert ctypes.windll.user32.PostMessageW(window, 0x0010, 0, 0)  # WM_CLOSE
            assert child.wait(timeout=20) == 0
        finally:
            if child.poll() is None:
                child.kill()


@pytest.mark.network
@pytest.mark.timeout(480)
def test_windows_vendor_launch():
    hosted = (
        os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
        and os.getenv("GITHUB_EVENT_NAME") == "pull_request"
        and os.getenv("GITHUB_HEAD_REF", "").startswith("feat/app-manager-")
    )
    if sys.platform != "win32" or not (hosted or os.getenv("ENGRAM_LIVE_APPS") == "1"):
        pytest.skip("Requires an opted-in disposable Windows runner")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        root = work / "이관 test" / "_sys"
        keys = list(_install(root))
        _migrate(root, work)
        moved = root.rename(work / "이동 moved")
        paths = {key: apps_store.location(moved, key) for key in keys}
        version = subprocess.check_output([paths["pandoc"], "--version"], cwd=moved, timeout=20)
        assert version.splitlines()[0] == b"pandoc 3.14"
        _exercise_editor(paths)
        assert apps_store.location(moved, "notepad++") == paths["notepad++"]
