import sys
import hashlib
from pathlib import Path

import pytest
from core import apps_artifact, apps_catalog
from core import apps_handoff as handoff


def test_T053_host_candidates():
    c = apps_catalog.load(Path(__file__).resolve().parents[2])
    assert set(handoff.candidates(c)) == {"tesseract", "espeak-ng", "libreoffice"}
    for v in handoff.candidates(c).values():
        assert v["origin"].lower().endswith((".exe", ".msi"))
        assert len(apps_artifact.sha(v)) == 64


def test_T054_direct_only(tmp_path):
    src = tmp_path / "payload"
    src.write_bytes(b"fixture")
    v = {
        "pin": "1",
        "integrity": "sha256:" + hashlib.sha256(b"fixture").hexdigest(),
        "origin": "https://github.com/example/test.msi",
        "max_bytes": 12,
    }
    p = handoff.stage(tmp_path, "demo", v, source=src, offline=True)
    assert p.name == "test.msi" and p.read_bytes() == src.read_bytes()
    assert "system" in p.parts
    src.write_bytes(b"bad")
    p.write_bytes(b"drift")
    with pytest.raises(ValueError):
        handoff.stage(tmp_path, "demo", v, offline=True)


@pytest.mark.parametrize(
    "rc,expected",
    [
        (0, "RECHECK"),
        (1602, "CANCELLED"),
        (3010, "REBOOT_PENDING"),
        (1641, "REBOOT_PENDING"),
        (1234, "UNCONFIRMED"),
    ],
)
def test_T057_T059_no_implicit_completion(rc, expected):
    assert handoff.outcome("msi", rc) == expected
    assert handoff.outcome("exe", rc) == "UNCONFIRMED"


def test_T064_origin_restriction():
    for url in [
        "http://github.com/file",
        "https://invalid.test/file",
        "https://github.com@invalid.test/file",
    ]:
        with pytest.raises(ValueError):
            apps_artifact.check_url(url, True)


def test_T054_exact_size_for_each_installer():
    c = apps_catalog.load(Path(__file__).resolve().parents[2])
    assert {k: v["exact_bytes"] for k, v in handoff.candidates(c).items()} == {
        "espeak-ng": 12765862,
        "tesseract": 20531742,
        "libreoffice": 376360960,
    }


@pytest.mark.parametrize(
    "fields",
    [
        {"integrity": "TBD"},
        {"origin": "https://github.com/example/"},
        {"exact_bytes": None},
        {"winget_blob": "TBD"},
    ],
)
def test_T053_bad_handoff_is_guide_only(fields):
    from core import apps_plan

    c = apps_catalog.load(Path(__file__).resolve().parents[2])
    c["items"]["tesseract"]["variants"][0].update(fields)
    assert "tesseract" not in handoff.candidates(c)
    row = apps_plan.resolve(c, apps_plan.intent(["tesseract"]), {})["actions"][0]
    assert row["operation"] == "guide" and "stage-system" not in row["reason"]


def test_T054_staged_receipt_only(tmp_path, monkeypatch, capsys):
    import json
    import shutil
    import subprocess

    from core import apps_cli

    root = tmp_path / "_sys"
    shutil.copytree(Path(__file__).resolve().parents[2] / "defaults", root / "defaults")
    p = root / "defaults/apps.json"
    raw = apps_catalog.read(p)
    v = next(v for v in raw["records"] if v["id"] == "espeak-ng")
    src = tmp_path / "fixture.msi"
    src.write_bytes(b"fixture")
    v.update(
        integrity="sha256:" + hashlib.sha256(src.read_bytes()).hexdigest(),
        exact_bytes=7,
    )
    p.write_text(json.dumps(raw))
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("process"))
    assert (
        apps_cli._main(
            root, ["stage-system", "espeak-ng", "--offline", "--from", str(src)]
        )
        == 0
    )
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "STAGED"
    assert Path(result["path"]).read_bytes() == src.read_bytes()


@pytest.mark.parametrize(
    "key,name,banner,feature,signal",
    [
        (
            "tesseract",
            "tesseract.exe",
            "tesseract v5.5.6.20261219",
            "--list-langs",
            "List of available languages (2):\neng\nkor",
        ),
        (
            "libreoffice",
            "soffice.com",
            "LibreOffice 26.8.4.1",
            "--help",
            "  --convert-to pdf",
        ),
        (
            "espeak-ng",
            "espeak-ng.exe",
            "eSpeak NG text-to-speech: 1.52.0 Data at: example",
            "--voices",
            "Pty Language Age/Gender VoiceName File\n 5 en M English en",
        ),
    ],
)
def test_T055_T059_external(
    tmp_path, monkeypatch, capsys, key, name, banner, feature, signal
):
    import json
    import subprocess

    from core import apps_cli

    root = Path(__file__).resolve().parents[2]
    exe = tmp_path / name
    exe.touch()
    (tmp_path / "espeak-ng-data").mkdir()
    calls = []

    def run(cmd, **kw):
        assert cmd[0] == str(exe) and not kw.get("shell") and kw["timeout"] <= 15
        calls.append(cmd[-1])
        return subprocess.CompletedProcess(
            cmd, 0, (banner if cmd[-1] == "--version" else signal).encode()
        )

    monkeypatch.setattr(subprocess, "run", run)

    def verify(rc):
        assert (
            apps_cli._main(root, ["check-system", key, "--from", str(exe), "--json"])
            == rc
        )
        return json.loads(capsys.readouterr().out)["status"]

    assert verify(0) == "EXTERNAL"
    assert calls == ["--version", feature]
    signal = ""
    assert verify(3) == "UNCONFIRMED"
    banner = "unrelated 1.0"
    assert verify(3) == "UNCONFIRMED"
    assert calls[-1] == "--version"
    exe = tmp_path / "setup.exe"
    exe.touch()
    assert verify(3) == "UNCONFIRMED"
    assert len(calls) == 5


def test_T064_redirect_is_scoped_to_source():
    from urllib.request import Request

    redirect = apps_artifact._Redirect()
    req = Request("https://github.com/a/b/releases/download/v1/tool.zip")
    for target in ("https://github.com/other/b/releases/download/v1/tool.zip",
                   "https://huggingface.co/a/b", "https://storage.googleapis.com/other",
                   "http://github.com/a/b/releases/download/v1/tool.zip"):
        with pytest.raises(ValueError):
            redirect.redirect_request(req, None, 302, "", {}, target)
    link = "https://release-assets.githubusercontent.com/github-production-release-asset/1/file?sig=x"
    assert redirect.redirect_request(req, None, 302, "", {}, link).full_url == link


@pytest.mark.parametrize("code, status", [(1602, "CANCELLED"), (3010, "REBOOT_PENDING"),
                                          (1641, "REBOOT_PENDING"), (0, "RECHECK")])
def test_T057_T058_T059_T061_manual_record(tmp_path, monkeypatch, capsys, code, status):
    import json
    import shutil
    import subprocess
    from core import apps_cli, apps_store

    root = tmp_path / "_sys"
    shutil.copytree(Path(__file__).resolve().parents[2] / "defaults", root / "defaults")
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("launch"))

    def run(*args):
        result = apps_cli._main(root, list(args))
        return result, json.loads(capsys.readouterr().out)["status"]

    cmd = ("system-result", "espeak-ng")
    assert run(*cmd, "--exit-code", str(code)) == (9, status)
    assert run(*cmd) == (9, status)
    with monkeypatch.context() as m:
        m.setattr(apps_store.platform, "node", lambda: "new-host")
        assert run(*cmd) == (9, "UNCONFIRMED")
    external = tmp_path / "espeak-ng.exe"
    assert run(*cmd, "--from", str(external)) == (9, "UNCONFIRMED")
    assert apps_cli._main(root, ["plan", "--feature", "tts", "--json"]) == 3
    body = json.loads(capsys.readouterr().out)["body"]
    assert body["status"] == "MANUAL_REQUIRED"
    assert next(a for a in body["actions"] if a["id"] == "espeak-ng")["operation"] == "guide"
    external.write_bytes(b"keep")
    monkeypatch.setattr(handoff, "check_system", lambda *args: {"status": "EXTERNAL"})
    assert run(*cmd, "--from", str(external)) == (0, "EXTERNAL")
    assert run(*cmd) == (9, "RECHECK")
    assert run("detach-system", "espeak-ng") == (0, "DETACHED")
    assert run(*cmd) == (9, "UNCONFIRMED")
    assert external.read_bytes() == b"keep"


@pytest.mark.parametrize("action", ["cancel", "expire", "host", "bytes", "approve"])
def test_T056_T057_interactive_review(tmp_path, monkeypatch, capsys, action):
    import json
    import platform
    import shutil
    import sys
    from core import apps_cli, apps_store

    root = tmp_path / "_sys"
    shutil.copytree(Path(__file__).resolve().parents[2] / "defaults", root / "defaults")
    catalog = root / "defaults/apps.json"
    doc = apps_catalog.read(catalog)
    variant = next(v for v in doc["records"] if v["id"] == "espeak-ng")
    src = tmp_path / "local.msi"
    src.write_bytes(b"fixture")
    variant.update(integrity="sha256:" + hashlib.sha256(src.read_bytes()).hexdigest(),
                   exact_bytes=7)
    catalog.write_text(json.dumps(doc))
    key = "espeak-ng"
    v = handoff.candidates(apps_catalog.load(root))[key]
    path = handoff.stage(root, key, v, offline=True, source=src)
    clock = [1]
    shown = []
    monkeypatch.setattr(handoff, "_reveal", shown.append)
    monkeypatch.setattr(handoff, "_clock", lambda: clock[0])
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)

    def confirm(message):
        assert v["integrity"] in message and str(path) in message
        if action == "expire":
            clock[0] += 600
        if action == "host":
            monkeypatch.setattr(platform, "node", lambda: "other-machine")
        if action == "bytes":
            path.write_bytes(b"changed")
        return action != "cancel"

    closed = []
    if action == "cancel" and sys.platform == "win32":
        # Send Cancel only to this test thread's own native review dialog.
        import ctypes
        import threading
        import time
        from ctypes import wintypes

        user = ctypes.windll.user32
        thread = threading.get_native_id()
        title = ctypes.create_unicode_buffer(128)

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def cancel(hwnd, _):
            handle = wintypes.HWND(hwnd)
            user.GetWindowTextW(handle, title, len(title))
            if title.value == "Engram installer review":
                if user.PostMessageW(handle, 0x111, 2, 0):  # WM_COMMAND, IDCANCEL
                    closed.append(True)
                    return False
            return True

        def dismiss():
            for _ in range(200):
                user.EnumThreadWindows(thread, cancel, 0)
                if closed:
                    return
                time.sleep(0.05)

        closer = threading.Thread(target=dismiss, daemon=True)
        closer.start()
    else:
        monkeypatch.setattr(handoff, "_confirm", confirm)
    args = ["review-system", key]
    if action in ("expire", "host", "bytes"):
        with pytest.raises((apps_store.Stale, ValueError)):
            apps_cli._main(root, args)
    elif action == "approve":
        assert apps_cli._main(root, args) == 9
        assert json.loads(capsys.readouterr().out)["status"] == "AWAITING_USER"
    else:
        assert apps_cli._main(root, args) == 9
        if sys.platform == "win32":
            closer.join(2)
            assert closed
        capsys.readouterr()
        assert apps_cli._main(root, ["system-result", key]) == 9
        assert json.loads(capsys.readouterr().out)["status"] == "CANCELLED"
    assert shown == ([path.parent] if action == "approve" else [])


@pytest.mark.parametrize("change", ["bytes", "expiry", "host", "copy", "purpose", "valid"])
def test_T056_one_use_review_ticket(tmp_path, monkeypatch, change):
    import platform
    import shutil
    from core import apps_store

    root = tmp_path / "_sys"
    shutil.copytree(Path(__file__).resolve().parents[2] / "defaults", root / "defaults")
    key = "espeak-ng"
    variant = handoff.candidates(apps_catalog.load(root))[key]
    source = tmp_path / "dummy.msi"
    source.write_bytes(b"fixture")
    variant.update(integrity="sha256:" + hashlib.sha256(b"fixture").hexdigest(), exact_bytes=7)
    path = handoff.stage(root, key, variant, source=source, offline=True)
    clock = [1]
    monkeypatch.setattr(handoff, "_clock", lambda: clock[0])
    ticket = handoff._ReviewTicket(root, key, variant, "assist")
    launches = []

    def dispatch():
        action = "reveal" if change == "purpose" else "assist"
        launches.append(ticket.consume(root, key, variant, action))

    if change == "bytes":
        path.write_bytes(b"changed")
    elif change == "expiry":
        clock[0] += 600
    elif change == "host":
        monkeypatch.setattr(platform, "node", lambda: "replacement-host")
    elif change == "copy":
        root = shutil.copytree(root, tmp_path / "copy")
    if change == "valid":
        dispatch()
        assert launches == [path]
    else:
        with pytest.raises(ValueError):
            dispatch()
        assert not launches
    with pytest.raises(apps_store.Stale, match="consumed"):
        dispatch()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Installer UI")
def test_T057_windows_installer_cancel(tmp_path, monkeypatch, capsys):
    import json
    import shutil
    import subprocess
    import sys
    from core import apps_cli

    root = tmp_path / "_sys"
    shutil.copytree(Path(__file__).resolve().parents[2] / "defaults", root / "defaults")
    script = Path(__file__).with_name("msi_cancel_fixture.py")
    try:
        result = subprocess.run(
            [sys.executable, "-I", str(script)], cwd=tmp_path, timeout=30,
            capture_output=True, text=True,
        )
    except subprocess.TimeoutExpired as exc:
        pytest.fail(f"MSI dialog timed out: {exc.stderr!r}")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "1602"
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("retry"))
    args = ["system-result", "espeak-ng"]
    for extra in (["--exit-code", result.stdout.strip()], [], []):
        assert apps_cli._main(root, args + extra) == 9
        assert json.loads(capsys.readouterr().out)["status"] == "CANCELLED"
