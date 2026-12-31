import json
import subprocess
import sys
from pathlib import Path

import pytest
from apps_pip_fixture import receipt as environment_receipt

ROOT = Path(__file__).resolve().parents[2]


def cli(*args):
    return subprocess.run(
        [sys.executable, "-B", str(ROOT / "core/dispatcher.py"), "apps", *args],
        capture_output=True,
        check=False,
        text=True,
        input="",
        timeout=15,
    )


def test_T030_no_implicit_approval():
    assert cli().returncode == 2
    out = cli("list", "--json")
    assert len(json.loads(out.stdout)) == 52


def test_T031_cancel():
    from core.apps_catalog import load
    from core.apps_cli import select

    answers = iter(["1", "q"])
    assert select(load(ROOT), lambda prompt: next(answers)) is None


def test_T034_explicit_export(tmp_path):
    fn = tmp_path / "plan.json"
    out = cli("plan", "--add", "poppler", "--write-plan", str(fn), "--json")
    assert out.returncode == 0, out
    p = json.loads(out.stdout)
    assert json.loads(fn.read_text()) == p
    assert p["body"]["actions"][0]["id"] == "poppler"
    assert cli("plan", "--add", "fd", "--write-plan", str(fn)).returncode != 0
    assert json.loads(fn.read_text()) == p


def test_T018_alternatives():
    assert cli("plan", "--add", "@editor").returncode == 3
    assert (
        "notepad++"
        in cli("plan", "--add", "@editor", "--choose", "editor=notepad++").stdout
    )
    assert "tesseract" in cli("plan", "--feature", "ocr-ko").stdout
    assert "fd" in cli("why", "everything").stdout


def test_T028_task_and_profile(capsys):
    from core import apps_catalog, apps_cli

    answers = iter(["?", ":pk.nw", ":ocr-ko", ":@editor", ""])
    selected = apps_cli.select(apps_catalog.load(ROOT), lambda prompt: next(answers))
    assert selected == ["@editor", "ocr-ko", "pk.nw"]
    text = capsys.readouterr().out
    assert "pk.all-curated" in text and "pack-pair" in text and "editor" in text


def test_T039_fresh_root_disclosure():
    cmd = (ROOT.parent / "engram.cmd").read_text(encoding="utf-8")
    setup = cmd.split("\n:check_setup\n")[1].split("\n:managed_python_missing\n")[0]
    assert 'if /i "%SUBCMD%"=="apps"' in setup
    assert "full setup" in setup and "engram apps --help" in setup


def test_T082_manual_guides():
    assert "pip" in cli("plan", "--add", "faster-whisper").stdout
    assert "npm" in cli("plan", "--add", "mermaid-cli").stdout


def test_T088_portable_profile(tmp_path):
    file = tmp_path / "demo.json"
    out = cli(
        "plan",
        "--add",
        "@editor",
        "--choose",
        "editor=notepad++",
        "--offline",
        "--save-profile",
        str(file),
        "--json",
    )
    assert out.returncode == 6, out
    data = json.loads(file.read_bytes())
    assert set(data) == {"requested", "features", "choices", "portable_only", "offline"}
    assert data["choices"] == [{"group": "editor", "selected": "notepad++"}]
    reloaded = cli("plan", "--profile", str(file), "--json")
    assert json.loads(out.stdout) == json.loads(reloaded.stdout)
    data.update(token="redacted", path="C:/outside")
    file.write_text(json.dumps(data))
    assert cli("plan", "--profile", str(file)).returncode != 0
    assert cli("apply", "--profile", str(file)).returncode != 0


def test_T009_T010_T011_shadow_comparison(tmp_path):
    from core.apps_catalog import load

    c = load(ROOT)
    p = tmp_path / ".portakit-state.json"
    state = {}
    for key in ["fd", "jq", "yq", "bat"]:
        old = next(v for v in c["items"][key]["variants"] if "portakit" in v["sources"])
        state[key] = {
            "version": old["pin"],
            "dest": key,
            "sha256": old["integrity"][7:],
        }
    p.write_text(json.dumps(state))
    result = cli("review-portakit", str(p), "--json")
    assert result.returncode == 3, result
    rows = {r["id"]: r for r in json.loads(result.stdout)}
    assert rows["bat"]["state"] == "SAME_PIN"
    assert rows["fd"]["state"] == "REVIEW_VARIANT"
    assert "msvc" in rows["fd"]["legacy"] and "gnu" in rows["fd"]["candidate"]
    assert "yq_windows_amd64.exe" in rows["yq"]["legacy"]
    assert "yq.exe" in rows["yq"]["candidate"]
    assert "1.7.1" in rows["jq"]["legacy"] and "1.8.2" in rows["jq"]["candidate"]
    assert json.loads(p.read_text()) == state
    state["fd"]["sha256"] = "1" * 64
    p.write_text(json.dumps(state))
    assert cli("review-portakit", str(p)).returncode == 4
    assert (
        cli("review-portakit", str(p), "--write-plan", str(tmp_path / "out")).returncode
        == 2
    )
    assert not (tmp_path / "out").exists()


def test_T002_unmapped_receipt(tmp_path):
    p = tmp_path / "sample.json"
    p.write_text(json.dumps({"unknown-app": {"dest": "private", "version": "1"}}))
    result = cli("review-portakit", str(p))
    assert (
        result.returncode == 4
        and "unknown-app" in result.stdout
        and "private" not in result.stdout
    )


def test_T083_local_model_files(tmp_path):
    from hashlib import sha256

    folder = tmp_path / "models"
    manifest = folder / "manifests/registry.ollama.ai/library/demo/small"
    manifest.parent.mkdir(parents=True)
    (folder / "blobs").mkdir()

    def blob(data):
        digest = sha256(data).hexdigest()
        (folder / "blobs" / ("sha256-" + digest)).write_bytes(data)
        return {"digest": "sha256:" + digest, "size": len(data)}

    layer = blob(b"weights")
    manifest.write_bytes(
        json.dumps(
            {"schemaVersion": 2, "config": blob(b"config"), "layers": [layer]}
        ).encode()
    )
    stack = tmp_path / "stack.toml"
    stack.write_text(
        'schema=1\n[models]\nprimary="demo:small"\nprimary_digest="'
        + sha256(manifest.read_bytes()).hexdigest()
        + '"\n'
    )
    args = (
        "verify-model",
        "primary",
        "--overlay",
        str(stack),
        "--from",
        str(folder),
        "--json",
    )
    result = cli(*args)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["status"] == "FILES_VERIFIED" and report["blobs"] == 2
    assert report["hardware"]["logical_cpus"] >= 1
    assert report["hardware"]["gpu_inference"] == "NOT_RUN"
    assert report["hardware"]["blob_bytes"] == len(b"weightsconfig")
    (folder / "blobs" / layer["digest"].replace(":", "-")).write_bytes(b"changed")
    assert cli(*args).returncode == 4


def test_T029_required_selection(capsys):
    from core import apps_catalog, apps_cli

    c = apps_catalog.load(ROOT)
    answers = iter(["/compareplus", "1", "/notepad++", "1", "", ""])
    assert apps_cli.select(c, lambda prompt: next(answers)) == ["compareplus"]
    assert "Required by: compareplus" in capsys.readouterr().out
    answers = iter(
        ["/compareplus", "1", "/notepad++", "1", "REMOVE", "/pandoc", "1", ""]
    )
    assert apps_cli.select(c, lambda prompt: next(answers)) == ["pandoc"]


def test_T031_back_from_filter(capsys):
    from core import apps_catalog, apps_cli

    answers = iter(["/pandoc", "1", "/tesseract", "1", "\x1b", "\x1b"])
    assert (
        apps_cli.select(apps_catalog.load(ROOT), lambda prompt: next(answers)) is None
    )
    assert "Filter: all | Selected: pandoc, tesseract" in capsys.readouterr().out


def test_T039_minimal_boot_path():
    cmd = (ROOT.parent / "engram.cmd").read_text()
    assert "engram apps init" in cmd
    assert "apps-python" in (ROOT / "core/dispatch.bat").read_text()
    assert "--apps-only" in (ROOT / "core/bootstrap.bat").read_text()


def test_T039_windows_offline_init(tmp_path):
    import encodings
    import hashlib
    import os
    import shutil
    import zipfile

    import pytest

    if sys.platform != "win32":
        pytest.skip("Windows command launcher")
    target = tmp_path / "fresh" / "_sys"
    shutil.copytree(
        ROOT / "core",
        target / "core",
        ignore=shutil.ignore_patterns("__pycache__", "pack-verifier"),
    )
    shutil.copytree(ROOT / "defaults", target / "defaults")
    shutil.copyfile(ROOT / "dispatch.json", target / "dispatch.json")
    shutil.copyfile(ROOT.parent / "engram.cmd", target.parent / "engram.cmd")

    def launch(*args, answer=""):
        env = dict(os.environ)
        env.pop("ENGRAM_SYS_DIR", None)
        return subprocess.run(
            ["cmd.exe", "/d", "/c", r".\engram.cmd", *args],
            check=False,
            cwd=target.parent,
            env=env,
            input=answer,
            text=True,
            capture_output=True,
            timeout=90,
            errors="replace",
        )

    assert launch("apps").returncode == 1
    assert launch("apps", "init", answer="n\n").returncode != 0
    missing = launch("apps", "init", "--offline", answer="y\n")
    assert missing.returncode == 1 and "Offline cache miss" in missing.stdout
    assert "engram apps init --offline" in missing.stdout
    assert not (target / "env").exists() and not (target / "data").exists()
    version = ".".join(map(str, sys.version_info[:3]))
    archive = target / f"data/setup-files/python-{version}-embed-amd64.zip"
    archive.parent.mkdir(parents=True)
    base = Path(sys._base_executable).parent
    stem = f"python{sys.version_info.major}{sys.version_info.minor}"
    stdlib = Path(encodings.__file__).parents[1]
    with zipfile.ZipFile(archive, "w") as z:
        z.write(base / "python.exe", "python.exe")
        for pattern in ("*.dll", "*.pyd"):
            for binary in base.glob(pattern):
                z.write(binary, binary.name)
        if stdlib.is_file():
            z.write(stdlib, stdlib.name)
            paths = [stdlib.name]
        else:
            paths = [str(stdlib), str(base / "DLLs")]
        z.writestr(stem + "._pth", "\n".join([*paths, ".", ""]))
    cfg = target / "defaults/runtimes.json"
    doc = json.loads(cfg.read_bytes())
    doc["runtimes"]["python"].update(
        version=version, sha256=hashlib.sha256(archive.read_bytes()).hexdigest()
    )
    cfg.write_text(json.dumps(doc), encoding="utf-8")
    verified = archive.rename(archive.with_suffix(".verified"))
    archive.write_bytes(b"incomplete")
    damaged = launch("apps", "init", "--offline", answer="y\n")
    assert damaged.returncode == 1 and archive.name in damaged.stdout
    assert "Move the suspect ZIP aside" in damaged.stdout
    assert "engram apps init --offline" in damaged.stdout
    assert archive.read_bytes() == b"incomplete" and not (target / "env").exists()
    archive.rename(archive.with_suffix(".suspect"))
    verified.rename(archive)
    result = launch("apps", "init", "--offline", answer="y\n")
    assert result.returncode == 0, (result.stdout, result.stderr)
    preview = launch("apps", "plan", "--add", "pandoc", "--json")
    assert preview.returncode == 0, (preview.stdout, preview.stderr)
    assert json.loads(preview.stdout)["body"]["status"] == "READY"
    assert [p.name for p in (target / "env").iterdir()] == ["apps-python"]
    assert not (target / "data/state").exists()
    assert launch("doctor").returncode == 1


def test_T034_read_only_preview(tmp_path):
    import os
    import shutil

    import pytest

    if os.name != "posix" or os.geteuid() == 0:
        pytest.skip("Requires unprivileged POSIX directory permissions")
    root = tmp_path / "_sys"
    shutil.copytree(
        ROOT / "core",
        root / "core",
        ignore=shutil.ignore_patterns("__pycache__", "pack-verifier"),
    )
    shutil.copytree(ROOT / "defaults", root / "defaults")
    shutil.copyfile(ROOT / "dispatch.json", root / "dispatch.json")
    paths = list(root.rglob("*")) + [root]
    try:
        for path in paths:
            path.chmod(0o555 if path.is_dir() else 0o444)
        with pytest.raises(PermissionError):
            (root / "probe").touch()
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-S",
                "-B",
                str(root / "core/dispatcher.py"),
                "apps",
                "plan",
                "--add",
                "pandoc",
                "--json",
            ],
            cwd=root,
            capture_output=True,
            check=True,
            timeout=30,
        )
        assert json.loads(result.stdout)["body"]["status"] == "READY"
        assert set(root.rglob("*")) == set(paths) - {root}
    finally:
        for path in paths:
            if path.is_dir():
                path.chmod(0o755)


def test_portakit_import_excludes_different_pin(tmp_path):
    from core.apps_catalog import load

    c = load(ROOT)
    state = {}
    old = tmp_path / "old"
    for key in ("notepad++", "jq"):
        v = next(v for v in c["items"][key]["variants"] if "portakit" in v["sources"])
        state[key] = {"version": v["pin"], "dest": key, "sha256": v["integrity"][7:]}
        (old / key).mkdir(parents=True)
        (old / key / v["bins"][0]).write_bytes(b"external")
    (old / ".portakit-state.json").write_text(json.dumps(state))
    profile = tmp_path / "apps.json"
    result = cli("import", "--from", str(old), "--save-profile", str(profile), "--json")
    assert result.returncode == 3
    rows = {r["id"]: r for r in json.loads(result.stdout)}
    assert rows["jq"]["state"] == "REVIEW_VARIANT"
    assert rows["notepad++"]["state"] == "PIN_ONLY"
    assert json.loads(profile.read_bytes())["requested"] == ["notepad++"]
    assert cli("run", "notepad++", "--from", str(old)).returncode == 2


def test_T011_portakit_switch_preview(tmp_path):
    from core import apps_catalog

    c = apps_catalog.load(ROOT)
    old = c["items"]["jq"]["variants"][1]
    marker = tmp_path / ".portakit-state.json"
    state = {
        "jq": {"version": old["pin"], "dest": "jq", "sha256": old["integrity"][7:]}
    }
    marker.write_text(json.dumps(state))
    args = ["plan", "--from", str(tmp_path), "--add", "jq"]
    assert cli(*args).returncode == 2
    result = cli(*args, "--update", "--json")
    assert result.returncode == 3
    row = json.loads(result.stdout)["body"]["actions"][0]
    assert row["operation"] == "guide" and "1.7.1 -> jq-1.8.2" in row["reason"]
    assert "engram update --check" in row["reason"]
    assert json.loads(marker.read_text()) == state
    state["jq"]["sha256"] = "0" * 64
    marker.write_text(json.dumps(state))
    assert cli(*args, "--update").returncode == 4


def test_T021_profile_switch(tmp_path, monkeypatch, capsys):
    from core import apps_cli, apps_plan

    old, new = tmp_path / "original.json", tmp_path / "new.json"
    apps_cli._save_selection(
        old, apps_plan.intent(["@editor"], choices={"editor": "notepad++"})
    )
    original = old.read_bytes()
    c = apps_cli.apps_catalog.load(ROOT)
    installed = {
        k: apps_plan.digest(c["items"][k]["variants"][0])
        for k in ("vscode", "notepad++")
    }
    monkeypatch.setattr(
        apps_cli.apps_store, "observe", lambda root, c: {"installed": installed.copy()}
    )
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt: "vscode")
    args = [
        "plan",
        "--profile",
        str(old),
        "--choose",
        "editor",
        "--save-profile",
        str(new),
        "--json",
    ]
    assert apps_cli._main(ROOT, args) == 0
    actions = json.loads(capsys.readouterr().out)["body"]["actions"]
    assert [(x["id"], x["operation"]) for x in actions] == [("vscode", "retain")]
    assert old.read_bytes() == original
    assert json.loads(new.read_bytes())["choices"] == [
        {"group": "editor", "selected": "vscode"}
    ]
    assert (
        cli("plan", "--profile", str(new), "--choose", "editor=notepad++").returncode
        == 0
    )
    assert cli("plan", "--profile", str(new), "--choose", "editor=fd").returncode != 0


def test_T037_local_owner_digest(tmp_path, monkeypatch, capsys):
    import hashlib

    from core import apps_catalog, apps_cli

    c = apps_catalog.load(ROOT)
    monkeypatch.setattr(apps_catalog, "load", lambda root: c)
    payload = tmp_path / "payload"
    for key, algo in (("sqlite", "sha3_256"), ("agy", "sha512")):
        payload.write_bytes(b"fixture")
        v = c["items"][key]["variants"][0]
        assert v["integrity"].startswith(algo + ":")
        v["integrity"] = algo + ":" + hashlib.new(algo, b"fixture").hexdigest()
        args = ["check", "--add", key, "--from", str(payload), "--json"]
        assert apps_cli._main(ROOT, args) == 0
        assert json.loads(capsys.readouterr().out)["algorithm"] == algo
        payload.write_bytes(b"changed")
        assert apps_cli._main(ROOT, args) == 4
        assert json.loads(capsys.readouterr().out)["status"] == "MISMATCH"


def test_T028_korean_terminal(capsys):
    import unicodedata
    from core import apps_catalog, apps_cli

    c = apps_catalog.load(ROOT)
    c["items"]["notepad++"]["category"] = "편집기" * 40
    answers = iter(["/편집", "1", "", "q"])
    assert apps_cli.select(c, lambda _: next(answers)) == ["notepad++"]
    screen = capsys.readouterr().out.splitlines()[-4:]
    assert any("[x] P notepad++" in s and "편집기" in s and "..." in s for s in screen)
    for line in screen:
        assert sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in line) < 80


def test_T018_picker_shows_resolved_provider(capsys):
    from core import apps_catalog, apps_cli

    answers = iter([":@editor", "/notepad++", "1", "", ""])
    selected = apps_cli.select(apps_catalog.load(ROOT), lambda _: next(answers),
                               choices={"editor": "notepad++"})
    assert selected == ["@editor"]
    assert "Required by: @editor" in capsys.readouterr().out


def test_manual_exit_is_an_exclusive_public_option():
    from core import apps_cli, cli_help

    flags = {flag for action in apps_cli._parser()._actions for flag in action.option_strings}
    assert flags | {"-h", "--help"} == cli_help.option_names("apps")
    for args in (["list"], ["detach-system", "espeak-ng"],
                 ["system-result", "espeak-ng", "--from", "file"]):
        assert cli(*args, "--exit-code", "0").returncode == 2


def test_T038_reviewed_npm_tarball(tmp_path):
    import base64
    import hashlib
    from core import apps_catalog

    catalog = apps_catalog.load(ROOT)
    payload = tmp_path / "package.tgz"
    lock = tmp_path / "package-lock.json"
    data = b"local package fixture"
    sri = "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()
    for key, name in (("codex", "@openai/codex"), ("claude", "@anthropic-ai/claude-code")):
        payload.write_bytes(data)
        v = catalog["items"][key]["variants"][0]
        entry = {"version": v["pin"], "resolved": v["origin"], "integrity": sri}
        args = ["check", "--add", key, "--from", str(payload), "--lock", str(lock),
                "--offline", "--json"]
        for changes in ({"version": "0"}, {"resolved": "https://example.org/tool"},
                        {"integrity": ""}, {}):
            doc = {"lockfileVersion": 3, "packages": {"node_modules/" + name: entry | changes}}
            lock.write_text(json.dumps(doc))
            out = cli(*args)
            assert out.returncode == (4 if changes else 0), out
        assert json.loads(out.stdout)["status"] == "MATCH"
        payload.write_bytes(b"changed")
        out = cli(*args)
        assert out.returncode == 4 and json.loads(out.stdout)["status"] == "MISMATCH"
        assert cli("plan", "--add", key, "--lock", str(lock)).returncode == 2
        assert cli("check", "--add", "agy", "--from", str(payload),
                   "--lock", str(lock)).returncode == 4


def test_T038_manual_peer_update_guides():
    for key in ("claude", "codex", "agy"):
        out = cli("plan", "--update", "--add", key, "--offline")
        assert "Manual update only" in out.stdout
        assert "engram update --check" not in out.stdout
        assert ("--lock" in out.stdout) == (key != "agy")


def test_picker_edits_profile_without_applying_or_overwriting(tmp_path, monkeypatch, capsys):
    from core import apps_cli, apps_plan

    original = tmp_path / "imported.json"
    updated = tmp_path / "edited.json"
    apps_cli._save_selection(original, apps_plan.intent(
        ["@editor", "compareplus"], choices={"editor": "notepad++"}, portable_only=True
    ))
    before = original.read_bytes()
    answers = iter(["/notepad++", "1", "", "/pandoc", "1", ""])
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    args = ["--profile", str(original), "--save-profile", str(updated)]
    assert apps_cli._main(ROOT, args) == 0
    output = capsys.readouterr().out
    assert "Required by: @editor, compareplus" in output
    assert original.read_bytes() == before
    assert json.loads(updated.read_bytes()) == dict(
        json.loads(before), requested=["choose.editor", "compareplus", "pandoc"]
    )
    cancelled = tmp_path / "cancelled.json"
    answers = iter(["q"])
    assert apps_cli._main(ROOT, [*args[:-1], str(cancelled)]) == 0
    assert not cancelled.exists()


def test_picker_filters_routes_and_shows_dependency_review(capsys):
    from core import apps_catalog, apps_cli

    c = apps_catalog.load(ROOT)
    screens = []
    answers = iter(["/@P compareplus", "1", "/@selected", "?2", "/@s", "?1",
                    "/@M mermaid", "/@s pandoc", "back", ""])

    def ask(prompt):
        screens.append(capsys.readouterr().out)
        return next(answers)

    assert apps_cli.select(c, ask) == ["compareplus"]
    assert "[x] P compareplus" in screens[3] and "[+] P notepad++" in screens[3]
    assert c["items"]["notepad++"]["variants"][0]["pin"] in screens[4] and "vscode" in screens[4]
    assert "S espeak-ng" in screens[5] and "P notepad++" not in screens[5]
    assert "handoff" in screens[6] and "espeak-ng-data" in screens[6]
    assert "M mermaid-cli" in screens[7] and "M faster-whisper" not in screens[7]
    assert "No matches" in screens[8]
    assert "Filter: all | Selected: compareplus" in screens[9]


def test_picker_browses_profiles_without_adding_them(capsys):
    from core import apps_catalog, apps_cli

    screens = []
    answers = iter(["/@pk.minimal", "/@pk.system", "/@PK.TEXT ripgrep", "1", ""])

    def ask(prompt):
        screens.append(capsys.readouterr().out)
        return next(answers)

    assert apps_cli.select(apps_catalog.load(ROOT), ask) == ["ripgrep"]
    assert "P notepad++" in screens[1] and "C winmerge" in screens[1]
    assert "ripgrep" not in screens[1] and "No matches" in screens[2]
    assert "P ripgrep" in screens[3] and "notepad++" not in screens[3]


def test_picker_none_clears_hidden_selections_and_dependencies(capsys):
    from core import apps_catalog, apps_cli

    screens = []
    answers = iter(["/@selected notepad++", "none", "", "/pandoc", "1", ""])

    def ask(prompt):
        screens.append(capsys.readouterr().out)
        return next(answers)

    initial = ["pk.files", "compareplus"]
    assert apps_cli.select(apps_catalog.load(ROOT), ask, initial=initial) == ["pandoc"]
    assert "[+] P notepad++" in screens[1]
    assert "Filter: @selected notepad++ | Selected: none" in screens[2]
    assert "No matches" in screens[2]
    assert initial == ["pk.files", "compareplus"]


def test_offline_pack_launcher_is_explicit_and_uses_only_pinned_cache(tmp_path, monkeypatch):
    import hashlib
    import zipfile

    from core import apps_cli, env_manifest, python_registry

    root = tmp_path / "_sys"
    engine = root / "env/apps-python/python.exe"
    engine.parent.mkdir(parents=True)
    engine.touch()
    archive = root / "data/setup-files/python-3.14.1-embed-amd64.zip"
    archive.parent.mkdir(parents=True)
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("python.exe", b"fixture")
    payload = archive.read_bytes()
    declaration = {"version": "3.14.1", "sha256": hashlib.sha256(payload).hexdigest()}
    (root / "defaults").mkdir()
    (root / "defaults/runtimes.json").write_text(json.dumps({"runtimes": {"python": declaration}}))

    def invoke():
        return apps_cli.run({"sys_dir": root, "args": ["enable-packs", "--offline"]})["exit_code"]

    launcher = root / "env/python"
    manifest = env_manifest.manifest_path(root)
    archive.write_bytes(b"damaged")
    assert invoke() != 0
    assert not launcher.exists() and not manifest.exists()
    assert archive.read_bytes() == b"damaged"
    archive.write_bytes(payload)
    old = root / "data/state/install.state.json"
    old.parent.mkdir(exist_ok=True, parents=True)
    old.write_text("{}")
    assert invoke() != 0
    assert not launcher.exists() and not manifest.exists()
    old.rename(old.with_suffix(".saved"))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(
        a, 0, stdout="Python 3.14.1", stderr=""))
    assert invoke() == 0
    assert (launcher / "python.exe").read_bytes() == b"fixture"
    assert (launcher / ".packs-only").is_file()
    assert not (root / "env/venv").exists()
    identity = python_registry._installation(root)
    assert invoke() == 0
    assert python_registry._installation(root) == identity
    assert not (root / "data/state/package-registry.json").exists()


@pytest.mark.parametrize("mode", ["resume", "rollback"])
@pytest.mark.parametrize("point", ["planned", "paths", "torn", "build", "published", "undone"])
def test_apps_recover_environment_journal(tmp_path, capsys, monkeypatch, mode, point):
    from core import apps_cli, env_ops
    from apps_environment_recovery_cases import interrupted_environment

    before, after = interrupted_environment(tmp_path, monkeypatch, point)
    forward = mode == "resume" and point in ("build", "published")
    expected_exit = 12 if mode == "resume" and point == "undone" else 0
    assert apps_cli._main(tmp_path, ["recover", mode]) == expected_exit
    assert ("COMMITTED" if forward else "ROLLED_BACK") in capsys.readouterr().out
    assert environment_receipt(tmp_path) == (after if forward else before)
    assert env_ops.active_journal(tmp_path) is None


def test_apps_recover_keeps_legacy_file_journal(tmp_path):
    from core import apps_cli, apps_store, env_ops
    with pytest.raises(env_ops.SimulatedCrash):
        env_ops.execute(
            tmp_path, apps_store.KIND, apps_store._steps(tmp_path, False),
            prepare_once=lambda: {"before": {}, "after": {}}, crash_after="apps-switch",
        )
    assert apps_cli._main(tmp_path, ["recover", "rollback"]) == 0
    assert env_ops.active_journal(tmp_path) is None
