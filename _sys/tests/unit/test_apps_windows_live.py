"""Pinned vendor smoke test for disposable Windows app-manager runners."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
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
@pytest.mark.timeout(300)
def test_windows_vendor_launch(tmp_path):
    hosted = (
        os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
        and os.getenv("GITHUB_EVENT_NAME") == "pull_request"
        and os.getenv("GITHUB_HEAD_REF", "").startswith("feat/app-manager-")
    )
    if sys.platform != "win32" or not (hosted or os.getenv("ENGRAM_LIVE_APPS") == "1"):
        pytest.skip("Requires an opted-in disposable Windows runner")
    root = tmp_path / "이관 test" / "_sys"
    paths = _install(root)
    version = subprocess.check_output([paths["pandoc"], "--version"], cwd=root, timeout=20)
    assert version.splitlines()[0] == b"pandoc 3.14"
    _exercise_editor(paths)
    assert apps_store.location(root, "notepad++") == paths["notepad++"]
