"""Tests for provisioner.py's D10 ensure_tool/ensure_peer_cli auto-install path.

All filesystem operations happen under tmp_path (never the real _sys/tools).
Only the network boundary (_secure_download) and npm subprocess calls are
mocked; extraction, flattening, checksum, and manifest logic run for real.
"""
import json
import os
import shutil
import subprocess
import sys
import zipfile
import pytest
from pathlib import Path

from _sys.core.root import find_root

SYS_DIR = find_root(__file__)  # _sys/
sys.path.insert(0, str(SYS_DIR / "core"))
import provisioner as pv  # noqa: E402


def _make_sys_dir(tmp_path: Path, tools: dict | None = None, peers: dict | None = None, catalog_tools: list | None = None) -> Path:
    sys_dir = tmp_path / "_sys"
    sys_dir.mkdir(parents=True, exist_ok=True)
    (sys_dir / "runtimes.json").write_text(
        json.dumps({"_comment": "test", "runtimes": {}, "tools": tools or {}}), encoding="utf-8"
    )
    if catalog_tools is not None:
        (sys_dir / "tool-catalog.v1.json").write_text(
            json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", "tools": catalog_tools}), encoding="utf-8"
        )
    elif peers:
        converted = []
        for p_id, p_cfg in peers.items():
            t_cfg = (tools or {}).get(p_id, {})
            mech = t_cfg.get("install_mechanism")
            if not mech:
                mech = "exe_tool" if "native_binary" in p_cfg else "npm_peer"
            converted.append({
                "tool_id": p_id,
                "enabled": True,
                "aliases": [p_id] + (p_cfg.get("node_ids") or []),
                "version": t_cfg.get("version"),
                "source": {

                    "url": t_cfg.get("url", ""),
                    "discovery_provider": "npm" if mech == "npm_peer" else "manual",
                    "discovery_id": p_cfg.get("npm_package") or t_cfg.get("discovery_id"),
                },
                "install": {
                    "mechanism": mech,
                    "bin": f"{p_id}.cmd" if mech == "npm_peer" else f"{p_id}.exe",
                    "install_subdir": f"tools/{p_id}",
                },
                "canary": t_cfg.get("canary"),
            })
        (sys_dir / "tool-catalog.v1.json").write_text(
            json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", "tools": converted}), encoding="utf-8"
        )
    else:
        (sys_dir / "tool-catalog.v1.json").write_text(
            json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", "tools": []}), encoding="utf-8"
        )
    (sys_dir / "tools").mkdir(parents=True, exist_ok=True)
    (sys_dir / "data" / "setup-files").mkdir(parents=True, exist_ok=True)
    return sys_dir



def _make_fixture_zip(dest: Path, exe_name: str, nested: bool = True) -> None:
    with zipfile.ZipFile(dest, "w") as zf:
        arcname = f"{exe_name}-1.0.0/{exe_name}" if nested else exe_name
        zf.writestr(arcname, b"fake binary contents")


@pytest.mark.parametrize("kept", [None, [], ["npm-global/node_modules/@openai"], ["npm-global"],
                                  ["npm-global/node_modules/@openai", "npm-global", "other", "extra"]])
def test_node_swap_checks_the_paths_it_preserves(tmp_path, monkeypatch, kept):
    root = tmp_path / "_sys"
    shutil.copytree(SYS_DIR / "defaults", root / "defaults")
    runtimes = json.loads((root / "defaults/runtimes.json").read_text(encoding="utf-8"))
    cfg = runtimes["runtimes"]["nodejs"]
    cfg.pop("sha256")
    cfg["preserve_paths"].append("other")
    (root / "defaults/runtimes.json").write_text(json.dumps(runtimes))
    if kept is not None:
        cfg["preserve_paths"] = kept
    (root / "runtimes.json").write_text(json.dumps(runtimes))
    policy = root / "data/state/tool-consumers.json"
    policy.parent.mkdir(parents=True)
    policy.write_text(json.dumps({"Example": {"npm:@openai/codex@npm": {"hold": "review"}}}))

    prefix = pv.npm_global_dir(root)
    package = prefix / "node_modules/@openai/codex"
    package.mkdir(parents=True)
    (prefix / "unrelated").mkdir()
    (prefix / "codex.cmd").write_bytes(b"original launcher")
    (package / "cli.js").write_bytes(b"original peer")
    node = prefix.parent / "node.exe"
    (prefix.parent / "other").write_bytes(b"other retained content")
    node.write_bytes(b"original node")
    monkeypatch.setattr(pv, "_secure_download", lambda _, path: _make_fixture_zip(path, "node.exe"))
    monkeypatch.setattr(pv, "_is_component_in_use", lambda *_: False)
    monkeypatch.setattr(pv, "_run_canary", lambda *_, **__: (True, "fixture"))

    result = pv.ensure_runtime("nodejs", sys_dir=root, automatic=False)
    assert (package / "cli.js").read_bytes() == b"original peer"
    assert (prefix / "codex.cmd").read_bytes() == b"original launcher"
    if kept is None or "other" in kept:
        assert result["status"] == "success" and node.read_bytes() == b"fake binary contents"
    else:
        assert result["status"] == "error" and "npm:@openai/codex@npm" in result["detail"]
        assert "other" in result["detail"]
        if "npm-global" not in kept:
            assert "keeping npm-global" in result["detail"]
        assert node.read_bytes() == b"original node"
    assert (prefix.parent / "other").read_bytes() == b"other retained content"


@pytest.mark.parametrize("automatic", [False, True])
def test_policy_checks_and_keeps_the_verified_launcher_after_rename(tmp_path, monkeypatch, automatic):
    root = tmp_path / "_sys"
    shutil.copytree(SYS_DIR / "defaults", root / "defaults")
    runtimes = json.loads((root / "defaults/runtimes.json").read_text(encoding="utf-8"))
    runtimes["tools"]["jq"].update(version="2.0.0", bin="jq-new.exe")
    (root / "runtimes.json").write_text(json.dumps(runtimes))
    policy = root / "data/state/tool-consumers.json"
    policy.parent.mkdir(parents=True)
    policy.write_text(json.dumps({"Example": {"provisioner:jq@shared":
                                             {"hold": "review"} if automatic else {"pin": "2.0.0"}}}))
    binary = root / "tools/jq/jq.exe"
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"original jq")
    monkeypatch.setattr(pv, "_secure_download", lambda *_: pytest.fail("Protected launcher would be replaced"))

    result = pv.ensure_tool("jq", sys_dir=root, isolated=True, automatic=automatic)
    assert result["status"] == ("kept" if automatic else "error")
    if automatic:
        assert Path(result["launcher"]) == binary
        installed, deferred, failed = [], [], []
        pv._record_deploy_outcome("jq", result, lambda: pytest.fail("Kept tool checked against new declaration"),
                                  installed, deferred, failed)
        assert installed == ["jq"] and not failed and pv._exit_code(result) == 0
    assert binary.read_bytes() == b"original jq"


@pytest.mark.parametrize("automatic", [False, True])
def test_crossed_native_claims_refuse_or_keep(tmp_path, monkeypatch, capsys, automatic):
    spec = {"version": "2", "url": "https://example.test/first.exe", "install_mechanism": "exe_tool"}
    root = _make_sys_dir(tmp_path, {"first": dict(spec, install_subdir="tools/second"),
                                    "second": dict(spec, install_subdir="tools/first")})
    binary = root / "tools/first/first.exe"
    binary.parent.mkdir()
    binary.write_bytes(b"old")
    policy = root / "data/state/tool-consumers.json"
    policy.parent.mkdir()
    policy.write_text(json.dumps({"Example": {"provisioner:first@shared": {"hold": "review"}}}))
    monkeypatch.setattr(pv, "_secure_download", lambda url, path: path.write_bytes(b"new"))

    result = pv.ensure_tool("first", sys_dir=root, isolated=True, automatic=automatic)

    assert (result["status"], binary.read_bytes()) == ("kept" if automatic else "error", b"old")
    assert "two entries claim tools/first: first and second" in result["detail"]
    assert len(capsys.readouterr().err.splitlines()) == int(automatic)


def test_unrelated_invalid_binding_does_not_block_native_install(tmp_path, monkeypatch):
    spec = {"version": "2", "url": "https://example.test/first.exe", "install_mechanism": "exe_tool"}
    root = _make_sys_dir(tmp_path, {"first": spec, "other": dict(spec, install_subdir="C:/other")})
    policy = root / "data/state/tool-consumers.json"
    policy.parent.mkdir()
    policy.write_text(json.dumps({"Example": {"other@shared": {"hold": "review"}}}))
    monkeypatch.setattr(pv, "_secure_download", lambda url, path: path.write_bytes(b"new"))

    assert pv.ensure_tool("first", sys_dir=root, isolated=True, automatic=False)["status"] == "success"
    assert (root / "tools/first/first.exe").read_bytes() == b"new"


@pytest.mark.parametrize("populated,exact,expected", [(False, (), "success"), (True, (), "kept"),
                                                     (True, ("provisioner:sample@shared=2",), "success")])
def test_native_pin_uses_nonempty_folder(tmp_path, monkeypatch, capsys, populated, exact, expected):
    spec = {"version": "2", "url": "https://example.test/sample.exe", "install_mechanism": "exe_tool"}
    root = _make_sys_dir(tmp_path, {"sample": spec})
    tree = root / "tools/sample"
    tree.mkdir()
    if populated:
        (tree / "custom.exe").write_bytes(b"old")
    policy = root / "data/state/tool-consumers.json"
    policy.parent.mkdir()
    policy.write_text(json.dumps({"Example": {"sample@shared": {"pin": "2"}}}))
    monkeypatch.setattr(pv, "_secure_download", lambda url, path: path.write_bytes(b"new"))

    result = pv.ensure_tool("sample", sys_dir=root, isolated=True, exact=exact)
    assert result["status"] == expected
    assert (tree / "sample.exe").is_file() == (expected == "success")
    message = capsys.readouterr().err
    if expected == "kept":
        assert "launcher" not in result
        assert (tree / "custom.exe").read_bytes() == b"old"
        assert "The declared launcher 'sample.exe' is unavailable" in message
    else:
        assert not message


@pytest.mark.parametrize("pin,expected", [(None, "already_current"), ("1", "error"), ("2", "error")])
def test_runtime_current_receipt_requires_launcher_with_policy(tmp_path, pin, expected):
    root = _make_sys_dir(tmp_path)
    git = {"version": "2", "url": "https://example.test/git.exe", "install_mechanism": "sfx_exe"}
    (root / "runtimes.json").write_text(json.dumps({"runtimes": {"git": git}, "tools": {}}))
    tree = root / "env/git"
    tree.mkdir(parents=True)
    (tree / ".install_manifest.json").write_text(json.dumps({
        "runtime": "git", "declared_version": "2", "source_config_hash": pv._canon_hash(git),
    }))
    if pin:
        policy = root / "data/state/tool-consumers.json"
        policy.parent.mkdir()
        policy.write_text(json.dumps({"Example": {"git@shared": {"pin": pin}}}))

    assert pv.ensure_runtime("git", sys_dir=root, review=True)["status"] == expected


@pytest.mark.parametrize("package_present,expected", [(False, "success"), (True, "kept")])
def test_npm_pin_uses_nonempty_package_and_never_selects_foreign_shim(tmp_path, monkeypatch, capsys,
                                                                   package_present, expected):
    root = _make_sys_dir(tmp_path, {"sample": {"version": "2", "install_mechanism": "npm_peer"}},
                         {"sample": {"npm_package": "sample-pkg"}})
    prefix = pv.npm_global_dir(root)
    foreign = prefix / "node_modules/elsewhere"
    foreign.mkdir(parents=True)
    (foreign / "package.json").write_text(json.dumps({"name": "elsewhere", "version": "1",
                                                      "bin": {"sample": "cli.js"}}))
    (foreign / "cli.js").touch()
    (prefix / "sample.cmd").write_text('"%_prog%" "%dp0%\\node_modules\\elsewhere\\cli.js" %*\n')
    (prefix.parent / "node.exe").touch()
    if package_present:
        package = prefix / "node_modules/sample-pkg"
        package.mkdir()
        (package / "custom.js").write_bytes(b"old")
    policy = root / "data/state/tool-consumers.json"
    policy.parent.mkdir()
    policy.write_text(json.dumps({"Example": {"sample@npm": {"pin": "2"}}}))
    calls = []

    def npm(argv, **kwargs):
        calls.append(argv[2])
        return subprocess.CompletedProcess(argv, 0, stdout='"integrity"')

    monkeypatch.setattr(pv.subprocess, "run", npm)
    result = pv.ensure_peer_cli("sample", sys_dir=root, isolated=True)
    assert result["status"] == expected and "launcher" not in result
    assert calls == ([] if package_present else ["view", "install"])
    assert ("The declared launcher 'sample.cmd' is unavailable" in capsys.readouterr().err) == package_present


@pytest.mark.parametrize("held", [False, True])
def test_launch_vscode_preserves_pinned_settings_and_still_starts(tmp_path, monkeypatch, capsys, held):
    from core import launcher

    root = _make_sys_dir(tmp_path)
    (root / "runtimes.json").write_text(json.dumps({"runtimes": {"vscode": {"version": "1"}}, "tools": {}}))
    binary = pv.vscode_exe(root)
    binary.parent.mkdir(parents=True)
    binary.touch()
    settings = binary.parent / "data/user-data/User/settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text('{"editor.fontSize": 12}')
    if held:
        policy = root / "data/state/tool-consumers.json"
        policy.parent.mkdir()
        policy.write_text(json.dumps({"Example": {"provisioner:vscode@shared": {"hold": "review"}}}))
    calls = []
    monkeypatch.setattr(launcher, "build_env", lambda *a: {})
    monkeypatch.setattr(launcher.os, "chdir", lambda *a: None)
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda argv, **kwargs: calls.append(argv))

    launcher._launch({"base_dir": tmp_path, "sys_dir": root, "args": [str(tmp_path)]}, {},
                     hidden=True, log_dir=tmp_path, log=lambda _: None)

    assert calls == [[str(binary), "."]]
    assert json.loads(settings.read_text()) == ({"editor.fontSize": 12} if held else
                                               {"editor.fontSize": 12, "update.mode": "none"})
    assert ("Example (hold review)" in capsys.readouterr().err) == held


@pytest.mark.parametrize("policy,installed,late,expected", [
    ({"pin": "1", "tell_first": True}, True, False, "kept"),
    ({"hold": "release"}, True, True, "kept"),
    (None, True, False, "kept"),
    ({"pin": "1"}, False, False, "error"),
    ({"pin": "2"}, False, False, "success"),
])
def test_consumer_safe_automatic_native_start(tmp_path, monkeypatch, capsys, policy, installed, late, expected):
    cfg = {"version": "2", "url": "https://example.com/sample.exe", "install_mechanism": "exe_tool"}
    root = _make_sys_dir(tmp_path, {"sample": cfg})
    binary = root / "tools/sample/sample.exe"
    if installed:
        binary.parent.mkdir()
        binary.write_bytes(b"old")
    consumers = root / "data/state/tool-consumers.json"
    consumers.parent.mkdir()

    def declare():
        consumers.write_text(json.dumps({"Example": {"sample@shared": policy}}) if policy else "{")

    def download(url, path):
        if late:
            declare()
        path.write_bytes(b"new")

    if not late:
        declare()
    monkeypatch.setattr(pv, "_secure_download", download)
    assert pv.ensure_tool("sample", sys_dir=root, isolated=True)["status"] == expected
    assert (binary.read_bytes() if binary.exists() else None) == (
        b"old" if installed else b"new" if expected == "success" else None
    )
    if installed:
        lines = capsys.readouterr().err.splitlines()
        assert " | " not in "\n".join(lines)
        if policy and os.name == "nt":
            assert [line.split(": ", 1)[0] for line in lines[1:]] == ["cmd", "PowerShell"]
        else:
            assert len(lines) == 1


@pytest.mark.parametrize("exact,allowed", [("npm:sample-pkg@npm=2", True), ("npm:sample-pkg@npm=3", False),
                                          ("sample@npm=2", False), (None, False)])
def test_consumer_npm_alias_and_exact_version(tmp_path, monkeypatch, exact, allowed):
    root = _make_sys_dir(tmp_path, {"sample": {"version": "2", "install_mechanism": "npm_peer"}},
                         {"sample": {"npm_package": "sample-pkg", "node_ids": ["alias"]}})
    node = root / "env/nodejs/node.exe"
    node.parent.mkdir(parents=True)
    node.touch()
    prefix = pv.npm_global_dir(root)
    prefix.mkdir()
    (prefix / "sample.cmd").touch()
    consumers = root / "data/state/tool-consumers.json"
    consumers.parent.mkdir()
    consumers.write_text(json.dumps({"Example": {"alias@npm": {"hold": "release"}}}))
    calls = []

    def npm(argv, **kwargs):
        calls.append(argv[2])
        return pv.subprocess.CompletedProcess(argv, 0, stdout='"integrity"')

    monkeypatch.setattr(pv.subprocess, "run", npm)
    monkeypatch.setattr(pv, "_run_canary", lambda *a, **kw: (True, ""))
    result = pv.ensure_peer_cli("alias", sys_dir=root, isolated=True, automatic=False,
                                exact=[exact] if exact else ())
    assert result["status"] == ("success" if allowed else "error")
    assert calls == (["view", "install"] if allowed else [])


def test_consumer_blocks_delegated_update_after_version_probe(tmp_path, monkeypatch):
    root = _make_sys_dir(tmp_path, catalog_tools=[{
        "tool_id": "sample", "aliases": ["alias"], "version": "2",
        "install": {"mechanism": "exe_tool"}, "update": {"mechanism": "self_update"},
    }])
    binary = root / "tools/sample/sample.exe"
    binary.parent.mkdir()
    binary.touch()
    policy = root / "data/state/tool-consumers.json"
    policy.parent.mkdir()

    def runner(argv, **kwargs):
        assert argv[1:] == ["--version"]
        policy.write_text(json.dumps({"Example": {"alias@shared": {"pin": "1"}}}))
        return pv.subprocess.CompletedProcess(argv, 0, stdout="1", stderr="")

    monkeypatch.setattr(pv, "_is_component_in_use", lambda *a: False)
    monkeypatch.setattr(pv.subprocess, "run", runner)
    assert pv.self_update_peer("alias", root, preview=True)["status"] == "success"
    result = pv.self_update_peer("alias", root)
    assert result["status"] == "consumer_refused"
    assert "Example (pin 1). No command" in result["detail"]


@pytest.mark.parametrize("case", ["shipped-alias", "retry-limit", "foreign-shim", "unknown-shim"])
def test_installed_peer_binding_controls_consumer_policy(tmp_path, monkeypatch, case):
    npm = {"tool_id": "sample", "aliases": [], "version": "2", "source": {"discovery_id": "sample-pkg"},
           "install": {"mechanism": "npm_peer"}}
    delegated = {"tool_id": "delegate", "version": "2", "install": {"mechanism": "exe_tool"},
                 "update": {"mechanism": "self_update"}}
    root = _make_sys_dir(tmp_path, catalog_tools=[npm, delegated])
    shipped = root / "defaults/tool-catalog.v1.json"
    shipped.parent.mkdir()
    shipped.write_text(json.dumps({"tools": [dict(npm, aliases=["shipped"]), delegated]}))
    prefix = pv.npm_global_dir(root)
    package = prefix / "node_modules/sample-pkg"
    (package / "bin").mkdir(parents=True)
    (package / "package.json").write_text(json.dumps({"name": "sample-pkg", "version": "1", "bin": {
        "delegate": "bin/sample.js", "sample": "bin/sample.js"}}))
    (package / "bin/sample.js").touch()
    for name in ("delegate", "sample"):
        shim = prefix / f"{name}.cmd"
        shim.write_text('@echo off\nENDLOCAL & GOTO #_undefined_# 2>NUL || TITLE %COMSPEC% & '
                        '"%_prog%" "%dp0%\\node_modules\\sample-pkg\\bin\\sample.js" %*\n'
                        if case != "unknown-shim" else "@exit /b 0\n")
    (prefix.parent / "node.exe").touch()
    if case == "retry-limit":
        pv._save_deferred(root, {"peer:sample": {"version": "2", "attempts": pv.MAX_NPM_INSTALL_RETRIES}})
    policy = root / "data/state/tool-consumers.json"
    policy.parent.mkdir(exist_ok=True)
    key = "shipped@npm" if case == "shipped-alias" else "npm:sample-pkg@npm"
    policy.write_text(json.dumps({"Example": {key: {"pin": "1"}}}))
    monkeypatch.setattr(pv, "_is_component_in_use", lambda *a: False)
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        return pv.subprocess.CompletedProcess(argv, 0, stdout='"integrity"', stderr="")
    monkeypatch.setattr(pv.subprocess, "run", run)
    if case.endswith("shim"):
        result = pv.self_update_peer("delegate", root)
        assert result["status"] == "consumer_refused"
        assert ("Example (pin 1)" if case == "foreign-shim" else "Unresolved") in result["detail"]
    else:
        result = pv.ensure_peer_cli("sample", sys_dir=root, isolated=True)
        assert result["status"] == "kept"
    assert not calls


def test_policy_retry_command_runs_from_another_folder(tmp_path):
    root = _make_sys_dir(tmp_path, {"sample": {"version": "2", "url": "https://example.test/sample.exe",
                                              "install_mechanism": "exe_tool"}})
    shutil.copytree(SYS_DIR / "core", root / "core", ignore=shutil.ignore_patterns("__pycache__"))
    policy = root / "data/state/tool-consumers.json"
    policy.parent.mkdir()
    policy.write_text(json.dumps({"Example": {"sample@shared": {"hold": "freeze"}}}))
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    outside = tmp_path / "outside"
    outside.mkdir()
    argv = [sys.executable, str(root / "core/provisioner.py"), "ensure-tool", "sample", "--force"]
    first = subprocess.run(argv, cwd=outside, env=env, capture_output=True, text=True)
    assert first.returncode == 1 and not first.stderr
    detail = json.loads(first.stdout)["detail"]
    command = (next(line.removeprefix("cmd: ") for line in detail.splitlines() if line.startswith("cmd: "))
               if os.name == "nt" else detail.split("). ", 1)[1])
    # Refuse again after replacing the hold with a different exact target. The retry must
    # parse from this directory, preserve --force, and reach policy without downloading.
    policy.write_text(json.dumps({"Example": {"sample@shared": {"pin": "3"}}}))
    assert "--force" in command
    retry = subprocess.run(command, cwd=outside, env=env, shell=True, capture_output=True, text=True)
    assert retry.returncode == 1 and "Example (pin 3)" in retry.stdout and not retry.stderr


@pytest.mark.parametrize("kind", ["runtime", "tool", "peer"])
@pytest.mark.parametrize("case", ["pin", "hold", "live", "shipped", "other-owner", "exact", "wrong", "damage",
                                  "free", "late", "absent", "absent-at-pin"])
def test_native_install_write_set(tmp_path, monkeypatch, kind, case):
    cfg = {"version": "2", "url": "https://example.test/sample.exe", "install_mechanism": "exe_tool",
           "bin": "sample.exe", "aliases": ["live"]}
    peer = {"tool_id": "sample", "version": "2", "source": {"url": cfg["url"]},
            "install": {"mechanism": "exe_tool", "bin": "sample.exe"}, "aliases": ["live"]}
    root = _make_sys_dir(tmp_path, {"sample": cfg} if kind == "tool" else {},
                         catalog_tools=[peer] if kind == "peer" else [])
    if kind == "runtime":
        (root / "runtimes.json").write_text(json.dumps({"runtimes": {"sample": cfg}, "tools": {}}))
    filename = "tool-catalog.v1.json" if kind == "peer" else "runtimes.json"
    shipped = root / "defaults" / filename
    shipped.parent.mkdir()
    doc = json.loads((root / filename).read_text())
    entry = (doc["tools"][0] if kind == "peer" else
             doc["runtimes" if kind == "runtime" else "tools"]["sample"])
    entry["aliases"] = ["shipped"]
    shipped.write_text(json.dumps(doc))
    binary = root / ("env" if kind == "runtime" else "tools") / "sample/sample.exe"
    if not case.startswith("absent"):
        binary.parent.mkdir(parents=True)
        binary.write_bytes(b"old")
    consumers = root / "data/state/tool-consumers.json"
    consumers.parent.mkdir()
    key = {"live": "live@shared", "shipped": "shipped@shared", "other-owner": "file:sample@shared"}.get(
        case, "provisioner:sample@shared")
    policy = {"hold": "review"} if case == "hold" else {"pin": "2" if case == "absent-at-pin" else "1"}

    def declare():
        consumers.write_text("{" if case == "damage" else json.dumps({"Example": {key: policy}}))

    def download(url, path):
        if case == "late":
            declare()
        path.write_bytes(b"new")

    if case not in {"free", "late"}:
        declare()
    monkeypatch.setattr(pv, "_is_component_in_use", lambda *a: False)
    monkeypatch.setattr(pv, "_secure_download", download)
    ensure = {"runtime": pv.ensure_runtime, "tool": pv.ensure_tool, "peer": pv.ensure_peer_cli}[kind]
    exact = [f"provisioner:sample@shared={'2' if case == 'exact' else '1'}"] if case in {"exact", "wrong"} else []
    allowed = case in {"free", "exact", "other-owner", "absent-at-pin"}
    options = {} if case == "free" else {"exact": exact, "automatic": False}
    assert ensure("sample", sys_dir=root, **options)["status"] == ("success" if allowed else "error")
    assert (binary.read_bytes() if binary.exists() else None) == (b"new" if allowed else None if case == "absent" else b"old")


@pytest.mark.parametrize("case", ["pin", "hold", "live", "foreign-prefix", "damage", "free", "late", "absent", "absent-at-pin"])
def test_npm_install_checks_actual_package_at_manager_launch(tmp_path, monkeypatch, case):
    root = _make_sys_dir(tmp_path, {"sample": {"version": "2", "install_mechanism": "npm_peer"}},
                         {"sample": {"npm_package": "sample-pkg", "node_ids": ["live"]}})
    prefix = pv.npm_global_dir(root)
    prefix.parent.mkdir(parents=True)
    (prefix.parent / "node.exe").touch()
    if not case.startswith("absent"):
        prefix.mkdir()
        (prefix / "sample.cmd").touch()
    policy = root / "data/state/tool-consumers.json"
    policy.parent.mkdir()
    key = {"live": "live@npm", "foreign-prefix": "provisioner:sample@shared"}.get(case, "npm:sample-pkg@npm")

    def declare():
        rule = {"hold": "release"} if case == "hold" else {"pin": "2" if case == "absent-at-pin" else "1"}
        policy.write_text("{" if case == "damage" else json.dumps({"Example": {key: rule}}))

    calls = []
    def run(argv, **kwargs):
        calls.append(argv[2:])
        if case == "late" and argv[2] == "view":
            declare()
        return pv.subprocess.CompletedProcess(argv, 0, stdout='"integrity"', stderr="")

    if case not in {"free", "late"}:
        declare()
    monkeypatch.setattr(pv.subprocess, "run", run)
    allowed = case in {"free", "foreign-prefix", "absent-at-pin"}
    options = {} if case == "free" else {"automatic": False}
    assert pv.ensure_peer_cli("sample", sys_dir=root, isolated=True, **options)["status"] == ("success" if allowed else "error")
    assert [call[0] for call in calls] == (["view", "install"] if allowed else ["view"] if case == "late" else [])
    assert (root / "tools/sample/.install_manifest.json").exists() == allowed


@pytest.mark.parametrize("case", ["pin", "hold", "live", "shipped", "damage", "free", "absent"])
def test_delegated_write_checks_native_binding(tmp_path, monkeypatch, case):
    peer = {"tool_id": "sample", "version": "2", "install": {"mechanism": "exe_tool"},
            "update": {"mechanism": "self_update"}, "aliases": ["live"]}
    root = _make_sys_dir(tmp_path, catalog_tools=[peer])
    shipped = root / "defaults/tool-catalog.v1.json"
    shipped.parent.mkdir()
    shipped.write_text(json.dumps({"tools": [dict(peer, aliases=["shipped"])]}))
    binary = root / "tools/sample/sample.exe"
    if case != "absent":
        binary.parent.mkdir()
        binary.touch()
    policy = root / "data/state/tool-consumers.json"
    policy.parent.mkdir()
    key = {"live": "live@shared", "shipped": "shipped@shared"}.get(case, "provisioner:sample@shared")
    if case != "free":
        rule = {"hold": "review"} if case == "hold" else {"pin": "1"}
        policy.write_text("{" if case == "damage" else json.dumps({"Example": {key: rule}}))
    calls = []
    def run(argv, **kwargs):
        calls.append(argv[1:])
        return pv.subprocess.CompletedProcess(argv, 0, stdout="1", stderr="")
    monkeypatch.setattr(pv.subprocess, "run", run)
    monkeypatch.setattr(pv, "_is_component_in_use", lambda *a: False)
    result = pv.self_update_peer("sample", root)
    assert result["status"] == {"free": "already_current", "absent": "error"}.get(case, "consumer_refused")
    assert calls == ([["--version"], ["update"], ["--version"]] if case == "free" else [])
    assert (binary.parent / ".install_manifest.json").exists() == (case == "free")


def _make_deploy_ctx(tmp_path: Path, runtimes: dict) -> tuple[Path, dict]:
    sys_dir = _make_sys_dir(tmp_path, {})
    (sys_dir / "runtimes.json").write_text(
        json.dumps({"runtimes": runtimes, "tools": {}}), encoding="utf-8"
    )
    venv_py = sys_dir / "env" / "venv" / "Scripts" / "python.exe"
    venv_py.parent.mkdir(parents=True)
    venv_py.write_bytes(b"fake venv python")
    return sys_dir, {
        "base_dir": tmp_path,
        "sys_dir": sys_dir,
        "args": [],
        "state": {},
    }


class TestDeployOutcomeTruthfulness:
    @pytest.mark.parametrize("returncode", [0, 0xC0000135, -1073741515])
    def test_windows_canary_diagnoses_missing_runtime(self, monkeypatch, tmp_path, returncode):
        monkeypatch.setattr(pv.sys, "platform", "win32")
        monkeypatch.setattr(pv.subprocess, "run", lambda *args, **kwargs:
                            pv.subprocess.CompletedProcess(args, returncode, b"", b""))
        ok, detail = pv._run_canary(tmp_path, {"argv": ["fixture.exe"]})
        assert ok is (returncode == 0)
        if returncode:
            assert "Microsoft Visual C++ v14 Redistributable (x64)" in detail
            assert "0xC0000135" in detail

    def test_scoped_current_tool_does_not_require_system_dlls(self, monkeypatch, tmp_path):
        sys_dir, ctx = _make_deploy_ctx(tmp_path, {})
        (sys_dir / "runtimes.json").write_text(json.dumps({
            "runtimes": {}, "tools": {"fixture": {
                "version": "1", "windows_runtime_dlls": ["vcruntime140_1.dll"],
            }},
        }), encoding="utf-8")
        dest = sys_dir / "tools/fixture"
        dest.mkdir(parents=True)
        (dest / "fixture.exe").touch()
        (dest / "vcruntime140_1.dll").touch()
        ctx["only"] = ["fixture"]
        monkeypatch.setattr(pv.sys, "platform", "win32")
        monkeypatch.setenv("SystemRoot", str(tmp_path))
        monkeypatch.setattr(pv, "_already_current", lambda *args: True)
        monkeypatch.setattr(pv, "_install_atomic", lambda *args, **kwargs: pytest.fail("started install"))
        assert pv.deploy(ctx)["status"] == "success"

    def test_success_result_with_missing_postcondition_fails_deploy(self, monkeypatch, tmp_path):
        sys_dir, ctx = _make_deploy_ctx(tmp_path, {
            "nodejs": {"version": "1.0.0", "url": "https://example/node.zip"}
        })
        monkeypatch.setattr(
            pv, "ensure_runtime",
            lambda *_args, **_kwargs: {"status": "success", "detail": "reported success"},
        )
        monkeypatch.setattr(
            pv.subprocess, "run",
            lambda *args, **kwargs: type("R", (), {"returncode": 0})(),
        )

        result = pv.deploy(ctx)

        assert result["status"] == "failed"
        assert result["failed"] == [{
            "component": "nodejs",
            "status": "postcondition_failed",
            "detail": "installer reported success but the expected installed path is absent",
        }]
        assert ctx["state"]["failed"] == result["failed"]
        assert not (sys_dir / "env" / "nodejs" / "node.exe").exists()

    def test_deferred_only_deploy_remains_nonfatal(self, monkeypatch, tmp_path):
        _sys_dir, ctx = _make_deploy_ctx(tmp_path, {
            "nodejs": {"version": "1.0.0", "url": "https://example/node.zip"}
        })
        monkeypatch.setattr(
            pv, "ensure_runtime",
            lambda *_args, **_kwargs: {"status": "in_use_deferred", "detail": "active lease"},
        )
        monkeypatch.setattr(
            pv.subprocess, "run",
            lambda *args, **kwargs: type("R", (), {"returncode": 0})(),
        )

        result = pv.deploy(ctx)

        assert result["status"] == "deferred"
        assert result["failed"] == []
        assert result["deferred"] == [{
            "component": "nodejs",
            "status": "in_use_deferred",
            "detail": "active lease",
        }]
        assert pv._exit_code(result) == 0


class TestEnsureToolZip:
    def test_missing_tool_installs_and_flattens_nested_zip(self, monkeypatch, tmp_path):
        sys_dir = _make_sys_dir(tmp_path, {
            "ripgrep": {
                "version": "15.1.0",
                "url": "https://example/ripgrep.zip",
                "install_mechanism": "zip_tool",
                "bin": "rg.exe",
            }
        })

        def fake_download(url, dest_path):
            _make_fixture_zip(dest_path, "rg.exe", nested=True)

        monkeypatch.setattr(pv, "_secure_download", fake_download)

        res = pv.ensure_tool("ripgrep", sys_dir=sys_dir)

        assert res["status"] == "success"
        active_exe = sys_dir / "tools" / "ripgrep" / "rg.exe"
        assert active_exe.exists()
        assert active_exe.read_bytes() == b"fake binary contents"

        manifest = json.loads((sys_dir / "tools" / "ripgrep" / ".install_manifest.json").read_text(encoding="utf-8"))
        assert manifest["declared_version"] == "15.1.0"
        assert manifest["checksum_source"] == "computed_tls_trust"

        # temp dirs are gone, no _extract/_tmp leftovers
        leftovers = [p.name for p in (sys_dir / "tools").iterdir() if p.name != "ripgrep"]
        assert leftovers == []

    def test_already_current_skips_download(self, monkeypatch, tmp_path):
        cfg = {"version": "15.1.0", "url": "https://example/ripgrep.zip", "install_mechanism": "zip_tool"}
        sys_dir = _make_sys_dir(tmp_path, {"ripgrep": cfg})
        dest_dir = sys_dir / "tools" / "ripgrep"
        dest_dir.mkdir()
        (dest_dir / "ripgrep.exe").write_bytes(b"already installed")
        (dest_dir / ".install_manifest.json").write_text(
            json.dumps({"declared_version": "15.1.0", "source_config_hash": pv._canon_hash(cfg)}),
            encoding="utf-8",
        )

        called = []
        monkeypatch.setattr(pv, "_secure_download", lambda url, dest: called.append(url))

        res = pv.ensure_tool("ripgrep", sys_dir=sys_dir)

        assert res["status"] == "already_current"
        assert called == []

    def test_already_current_reinstalls_when_source_config_hash_changed(self, monkeypatch, tmp_path):
        """D11: a URL/checksum/canary change with no version bump must still
        be detected and trigger a reinstall (the version-only check used to
        miss this)."""
        cfg = {"version": "15.1.0", "url": "https://example/ripgrep-NEW.zip", "install_mechanism": "zip_tool"}
        sys_dir = _make_sys_dir(tmp_path, {"ripgrep": cfg})
        dest_dir = sys_dir / "tools" / "ripgrep"
        dest_dir.mkdir()
        (dest_dir / "ripgrep.exe").write_bytes(b"already installed")
        (dest_dir / ".install_manifest.json").write_text(
            json.dumps({"declared_version": "15.1.0", "source_config_hash": "stale-hash-from-old-url"}),
            encoding="utf-8",
        )

        def fake_download(url, dest_path):
            with zipfile.ZipFile(dest_path, "w") as zf:
                zf.writestr("ripgrep.exe", b"reinstalled")

        monkeypatch.setattr(pv, "_secure_download", fake_download)

        res = pv.ensure_tool("ripgrep", sys_dir=sys_dir)

        assert res["status"] == "success"
        assert (dest_dir / "ripgrep.exe").read_bytes() == b"reinstalled"

    def test_already_current_reinstalls_when_binary_missing(self, monkeypatch, tmp_path):
        """D11: a manually-deleted binary must not be silently reported as
        already_current just because the manifest still matches."""
        cfg = {"version": "15.1.0", "url": "https://example/ripgrep.zip", "install_mechanism": "zip_tool"}
        sys_dir = _make_sys_dir(tmp_path, {"ripgrep": cfg})
        dest_dir = sys_dir / "tools" / "ripgrep"
        dest_dir.mkdir()
        (dest_dir / ".install_manifest.json").write_text(
            json.dumps({"declared_version": "15.1.0", "source_config_hash": pv._canon_hash(cfg)}),
            encoding="utf-8",
        )
        # ripgrep.exe deliberately NOT created - simulates manual deletion

        def fake_download(url, dest_path):
            with zipfile.ZipFile(dest_path, "w") as zf:
                zf.writestr("ripgrep.exe", b"reinstalled")

        monkeypatch.setattr(pv, "_secure_download", fake_download)

        res = pv.ensure_tool("ripgrep", sys_dir=sys_dir)

        assert res["status"] == "success"
        assert (dest_dir / "ripgrep.exe").read_bytes() == b"reinstalled"

    def test_checksum_mismatch_is_governance_required_and_cleans_up(self, monkeypatch, tmp_path):
        sys_dir = _make_sys_dir(tmp_path, {
            "ripgrep": {
                "version": "15.1.0",
                "url": "https://example/ripgrep.zip",
                "install_mechanism": "zip_tool",
                "sha256": "0" * 64,
            }
        })

        def fake_download(url, dest_path):
            dest_path.write_bytes(b"not the real file")

        monkeypatch.setattr(pv, "_secure_download", fake_download)

        res = pv.ensure_tool("ripgrep", sys_dir=sys_dir)

        assert res["status"] == "governance_required"
        assert "Checksum mismatch" in res["detail"]
        assert list((sys_dir / "tools").iterdir()) == []

    def test_unknown_tool_errors(self, tmp_path):
        sys_dir = _make_sys_dir(tmp_path, {})
        res = pv.ensure_tool("nonexistent", sys_dir=sys_dir)
        assert res["status"] == "error"


class TestEnsureToolExe:
    def test_exe_tool_mechanism_installs(self, monkeypatch, tmp_path):
        sys_dir = _make_sys_dir(tmp_path, {
            "jq": {
                "version": "1.8.1",
                "url": "https://example/jq-windows-amd64.exe",
                "install_mechanism": "exe_tool",
                "bin": "jq.exe",
            }
        })

        def fake_download(url, dest_path):
            dest_path.write_bytes(b"fake jq binary")

        monkeypatch.setattr(pv, "_secure_download", fake_download)

        res = pv.ensure_tool("jq", sys_dir=sys_dir)

        assert res["status"] == "success"
        assert (sys_dir / "tools" / "jq" / "jq.exe").read_bytes() == b"fake jq binary"


class TestEnsurePeerCliNativeBinary:
    def test_antigravity_installs_exe_from_catalog(self, monkeypatch, tmp_path):
        catalog = [{
            "tool_id": "agy",
            "enabled": True,
            "aliases": ["agy", "ag", "antigravity"],
            "version": "1.0.7",
            "source": {"url": "https://example/agy.exe"},
            "install": {"mechanism": "exe_tool", "bin": "agy.exe"},
        }]
        sys_dir = _make_sys_dir(tmp_path, catalog_tools=catalog)

        monkeypatch.setattr(pv, "_secure_download", lambda url, dest: dest.write_bytes(b"fake agy exe"))

        res = pv.ensure_peer_cli("antigravity", sys_dir=sys_dir)
        assert res["status"] == "success"
        assert (sys_dir / "tools" / "agy" / "agy.exe").read_bytes() == b"fake agy exe"

    def test_resolves_via_node_id(self, monkeypatch, tmp_path):
        catalog = [{
            "tool_id": "agy",
            "enabled": True,
            "aliases": ["agy", "ag", "antigravity"],
            "version": "1.0.7",
            "source": {"url": "https://example/agy.exe"},
            "install": {"mechanism": "exe_tool", "bin": "agy.exe"},
        }]
        sys_dir = _make_sys_dir(tmp_path, catalog_tools=catalog)

        monkeypatch.setattr(pv, "_secure_download", lambda url, dest: dest.write_bytes(b"fake agy exe"))

        res = pv.ensure_peer_cli("ag", sys_dir=sys_dir)
        assert res["status"] == "success"
        assert (sys_dir / "tools" / "agy" / "agy.exe").read_bytes() == b"fake agy exe"

    def test_unknown_peer_errors(self, tmp_path):
        sys_dir = _make_sys_dir(tmp_path, catalog_tools=[])
        res = pv.ensure_peer_cli("nope", sys_dir=sys_dir)
        assert res["status"] == "error"



class TestEnsurePeerCliNpm:
    def _setup_npm_env(self, sys_dir: Path) -> None:
        node_exe = sys_dir / "env" / "nodejs" / "node.exe"
        node_exe.parent.mkdir(parents=True, exist_ok=True)
        node_exe.write_bytes(b"fake node")

    def test_npm_peer_installs_pinned_version(self, monkeypatch, tmp_path):
        sys_dir = _make_sys_dir(
            tmp_path,
            tools={"claude": {"version": "2.1.206", "discovery_id": "@anthropic-ai/claude-code", "install_mechanism": "npm_peer"}},
            peers={"claude": {"npm_package": "@anthropic-ai/claude-code", "node_ids": ["cc", "ca"]}},
        )
        self._setup_npm_env(sys_dir)

        calls = []

        class FakeCompleted:
            def __init__(self, stdout):
                self.stdout = stdout

        def fake_run(argv, **kwargs):
            calls.append(argv)
            if "view" in argv:
                return FakeCompleted('"sha512-fakeintegrity"')
            return FakeCompleted("")

        monkeypatch.setattr(pv.subprocess, "run", fake_run)

        res = pv.ensure_peer_cli("claude", sys_dir=sys_dir)

        assert res["status"] == "success"
        install_call = [c for c in calls if "install" in c][0]
        assert f"@anthropic-ai/claude-code@2.1.206" in install_call

        manifest = json.loads((sys_dir / "tools" / "claude" / ".install_manifest.json").read_text(encoding="utf-8"))
        assert manifest["declared_version"] == "2.1.206"
        assert manifest["checksum_source"] == "registry_integrity"

    def test_npm_peer_already_current_uses_peer_key_cmd_not_node_id(self, monkeypatch, tmp_path):
        catalog_entry = {
            "tool_id": "claude",
            "enabled": True,
            "aliases": ["claude", "cc", "ca"],
            "version": "2.1.206",
            "source": {
                "discovery_id": "@anthropic-ai/claude-code",
            },
            "install": {
                "mechanism": "npm_peer",
                "bin": "claude.cmd",
                "install_subdir": "tools/claude",
            },
        }
        sys_dir = _make_sys_dir(tmp_path, catalog_tools=[catalog_entry])
        self._setup_npm_env(sys_dir)

        npm_global = sys_dir / "env" / "nodejs" / "npm-global"
        npm_global.mkdir(parents=True)
        (npm_global / "claude.cmd").write_text("@echo off\n", encoding="utf-8")

        manifest_dir = sys_dir / "tools" / "claude"
        manifest_dir.mkdir(parents=True)
        (manifest_dir / ".install_manifest.json").write_text(
            json.dumps({"declared_version": "2.1.206", "source_config_hash": pv._canon_hash(catalog_entry)}),
            encoding="utf-8",
        )

        subprocess_calls = []

        def fail_if_called(*args, **kwargs):
            subprocess_calls.append((args, kwargs))
            raise AssertionError("already-current peer CLI must not invoke npm")

        monkeypatch.setattr(pv.subprocess, "run", fail_if_called)


        res = pv.ensure_peer_cli("claude", sys_dir=sys_dir)

        assert res["status"] == "already_current"
        assert subprocess_calls == []
        assert (npm_global / "claude.cmd").exists()
        assert not (npm_global / "cc.cmd").exists()

    def test_npm_peer_without_nodejs_errors(self, tmp_path):
        sys_dir = _make_sys_dir(
            tmp_path,
            tools={"claude": {"version": "2.1.206", "install_mechanism": "npm_peer"}},
            peers={"claude": {"npm_package": "@anthropic-ai/claude-code", "node_ids": ["cc"]}},
        )
        res = pv.ensure_peer_cli("claude", sys_dir=sys_dir)
        assert res["status"] == "error"
        assert "Node.js" in res["detail"]

    def test_npm_peer_without_declared_version_errors(self, tmp_path):
        sys_dir = _make_sys_dir(
            tmp_path,
            tools={},
            peers={"claude": {"npm_package": "@anthropic-ai/claude-code", "node_ids": ["cc"]}},
        )
        self._setup_npm_env(sys_dir)
        res = pv.ensure_peer_cli("claude", sys_dir=sys_dir)
        assert res["status"] == "error"
        assert "No version declared" in res["detail"]


class TestDeferredRetry:
    def test_add_load_remove_roundtrip(self, tmp_path):
        sys_dir = _make_sys_dir(tmp_path, {})
        pv._add_deferred(sys_dir, "ripgrep", "tool")
        data = pv._load_deferred(sys_dir)
        assert data == {"tool:ripgrep": {"kind": "tool", "name": "ripgrep"}}

        pv._remove_deferred(sys_dir, "ripgrep", "tool")
        assert pv._load_deferred(sys_dir) == {}


class TestDeferredDrainDispatch:
    def test_lazy_drain_processes_and_clears_queue(self, monkeypatch, tmp_path):
        sys_dir = _make_sys_dir(tmp_path, {})
        pv._add_deferred(sys_dir, "ripgrep", "tool")

        calls = []
        monkeypatch.setattr(pv, "ensure_tool", lambda name, orch=None, sys_dir=None, force=False: calls.append(name))

        pv._drain_deferred_lazy(None, sys_dir)

        assert calls == ["ripgrep"]
        assert pv._load_deferred(sys_dir) == {}

    def test_lazy_drain_dispatches_runtime_kind(self, monkeypatch, tmp_path):
        sys_dir = _make_sys_dir(tmp_path, {})
        pv._add_deferred(sys_dir, "nodejs", "runtime")

        calls = []
        monkeypatch.setattr(pv, "ensure_runtime", lambda name, orch=None, sys_dir=None, force=False: calls.append(name))

        pv._drain_deferred_lazy(None, sys_dir)

        assert calls == ["nodejs"]
        assert pv._load_deferred(sys_dir) == {}


class TestEnsureRuntime:
    def test_python_matches_running_interpreter_is_already_current(self, tmp_path):
        sys_dir = _make_sys_dir(tmp_path, {})
        running_version = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
        (sys_dir / "runtimes.json").write_text(json.dumps({
            "runtimes": {"python": {"version": running_version, "url": "https://example/python.zip"}},
            "tools": {},
        }), encoding="utf-8")

        res = pv.ensure_runtime("python", sys_dir=sys_dir)

        assert res["status"] == "already_current"
        manifest = json.loads((sys_dir / "env" / "python" / ".install_manifest.json").read_text(encoding="utf-8"))
        assert manifest["declared_version"] == running_version

    def test_python_version_mismatch_errors_without_touching_disk(self, tmp_path):
        sys_dir = _make_sys_dir(tmp_path, {})
        (sys_dir / "runtimes.json").write_text(json.dumps({
            "runtimes": {"python": {"version": "99.99.99", "url": "https://example/python.zip"}},
            "tools": {},
        }), encoding="utf-8")

        res = pv.ensure_runtime("python", sys_dir=sys_dir)

        assert res["status"] == "error"
        assert "mismatch" in res["detail"]
        assert not (sys_dir / "env" / "python").exists()

    def test_preserve_tree_strip_components_1_unwraps_nodejs_style_zip(self, monkeypatch, tmp_path):
        sys_dir = _make_sys_dir(tmp_path, {})
        (sys_dir / "runtimes.json").write_text(json.dumps({
            "runtimes": {"nodejs": {
                "version": "22.22.3",
                "url": "https://example/node.zip",
                "install_mechanism": "zip_tool",
                "archive_layout": "preserve_tree",
                "strip_components": 1,
            }},
            "tools": {},
        }), encoding="utf-8")

        def fake_download(url, dest_path):
            with zipfile.ZipFile(dest_path, "w") as zf:
                zf.writestr("node-v22.22.3-win-x64/node.exe", b"fake node")
                zf.writestr("node-v22.22.3-win-x64/node_modules/npm/package.json", b"{}")

        monkeypatch.setattr(pv, "_secure_download", fake_download)

        res = pv.ensure_runtime("nodejs", sys_dir=sys_dir)

        assert res["status"] == "success"
        dest_dir = sys_dir / "env" / "nodejs"
        assert (dest_dir / "node.exe").read_bytes() == b"fake node"
        assert (dest_dir / "node_modules" / "npm" / "package.json").exists()

    def test_preserve_tree_strip_components_0_keeps_flat_layout(self, monkeypatch, tmp_path):
        sys_dir = _make_sys_dir(tmp_path, {})
        (sys_dir / "runtimes.json").write_text(json.dumps({
            "runtimes": {"vscode": {
                "version": "1.100.2",
                "url": "https://example/vscode.zip",
                "install_mechanism": "zip_tool",
                "archive_layout": "preserve_tree",
                "strip_components": 0,
            }},
            "tools": {},
        }), encoding="utf-8")

        def fake_download(url, dest_path):
            with zipfile.ZipFile(dest_path, "w") as zf:
                zf.writestr("Code.exe", b"fake code")
                zf.writestr("resources/app/package.json", b"{}")

        monkeypatch.setattr(pv, "_secure_download", fake_download)

        res = pv.ensure_runtime("vscode", sys_dir=sys_dir)

        assert res["status"] == "success"
        dest_dir = sys_dir / "env" / "vscode"
        assert (dest_dir / "Code.exe").read_bytes() == b"fake code"
        assert (dest_dir / "resources" / "app" / "package.json").exists()

    def test_sfx_exe_mechanism_runs_installer_with_o_and_y_flags(self, monkeypatch, tmp_path):
        sys_dir = _make_sys_dir(tmp_path, {})
        (sys_dir / "runtimes.json").write_text(json.dumps({
            "runtimes": {"git": {
                "version": "2.49.0",
                "url": "https://example/PortableGit.7z.exe",
                "install_mechanism": "sfx_exe",
            }},
            "tools": {},
        }), encoding="utf-8")

        def fake_download(url, dest_path):
            dest_path.write_bytes(b"fake sfx installer")

        sfx_calls = []

        def fake_run(argv, **kwargs):
            sfx_calls.append(argv)
            dest_arg = argv[1]
            assert dest_arg.startswith("-o")
            assert argv[2] == "-y"
            dest_path = Path(dest_arg[2:])
            (dest_path / "cmd").mkdir(parents=True, exist_ok=True)
            (dest_path / "cmd" / "git.exe").write_bytes(b"fake git")
            return type("Completed", (), {"returncode": 0})()

        monkeypatch.setattr(pv, "_secure_download", fake_download)
        monkeypatch.setattr(pv.subprocess, "run", fake_run)

        res = pv.ensure_runtime("git", sys_dir=sys_dir)

        assert res["status"] == "success"
        assert len(sfx_calls) == 1
        assert (sys_dir / "env" / "git" / "cmd" / "git.exe").read_bytes() == b"fake git"

    def test_force_bypasses_already_current(self, monkeypatch, tmp_path):
        cfg = {"version": "22.22.3", "url": "https://example/node.zip", "archive_layout": "preserve_tree", "strip_components": 1}
        sys_dir = _make_sys_dir(tmp_path, {})
        (sys_dir / "runtimes.json").write_text(json.dumps({"runtimes": {"nodejs": cfg}, "tools": {}}), encoding="utf-8")

        dest_dir = sys_dir / "env" / "nodejs"
        dest_dir.mkdir(parents=True)
        (dest_dir / "node.exe").write_bytes(b"old node")
        (dest_dir / ".install_manifest.json").write_text(
            json.dumps({"declared_version": "22.22.3", "source_config_hash": pv._canon_hash({**cfg, "install_mechanism": "zip_tool", "preserve_paths": ["npm-global"]})}),
            encoding="utf-8",
        )

        downloads = []

        def fake_download(url, dest_path):
            downloads.append(url)
            with zipfile.ZipFile(dest_path, "w") as zf:
                zf.writestr("node-v22.22.3-win-x64/node.exe", b"new node")

        monkeypatch.setattr(pv, "_secure_download", fake_download)

        res_skip = pv.ensure_runtime("nodejs", sys_dir=sys_dir, force=False)
        assert res_skip["status"] == "already_current"
        assert downloads == []

        res_force = pv.ensure_runtime("nodejs", sys_dir=sys_dir, force=True)
        assert res_force["status"] == "success"
        assert downloads == [cfg["url"]]
        assert (dest_dir / "node.exe").read_bytes() == b"new node"

    def test_unknown_runtime_errors(self, tmp_path):
        sys_dir = _make_sys_dir(tmp_path, {})
        res = pv.ensure_runtime("nonexistent", sys_dir=sys_dir)
        assert res["status"] == "error"


class TestPreservePathsMigration:
    @pytest.mark.parametrize("fault", ["identity", "restore-marker", "commit-marker", "rollback-locked"])
    def test_tool_update_keeps_settings_after_backup_error(self, monkeypatch, tmp_path, fault):
        from core import backups

        sys_dir = _make_sys_dir(tmp_path, {"demo": {
            "version": "2", "url": "https://example.invalid/demo.exe",
            "install_mechanism": "exe_tool", "preserve_paths": ["data"],
        }})
        active = sys_dir / "tools" / "demo"
        settings = active / "data" / "settings.txt"
        settings.parent.mkdir(parents=True)
        settings.write_text("original settings", encoding="utf-8")
        (active / "demo.exe").write_bytes(b"old")
        monkeypatch.setattr(pv, "_secure_download", lambda url, path: path.write_bytes(b"new"))
        identity = backups._identity
        write_meta = backups._write_meta
        rename = pv._safe_rename
        failed = []

        def read_identity(path):
            if fault != "commit-marker" and path.name == backups.PAYLOAD and path.is_dir() and not failed:
                failed.append("identity")
                raise PermissionError("post-move identity read")
            return identity(path)

        def write_marker(path, meta, **kwargs):
            if (fault, meta["state"]) in {("restore-marker", "restored"), ("commit-marker", "committed")}:
                failed.append("marker")
                raise PermissionError("post-move marker write")
            return write_meta(path, meta, **kwargs)

        def rename_tool(source, target):
            if fault == "rollback-locked" and source.name == backups.PAYLOAD and target == active:
                failed.append("rollback")
                raise PermissionError("post-move rollback locked")
            return rename(source, target)

        with monkeypatch.context() as inject:
            inject.setattr(backups, "_identity", read_identity)
            inject.setattr(backups, "_write_meta", write_marker)
            inject.setattr(pv, "_safe_rename", rename_tool)
            result = pv.ensure_tool("demo", sys_dir=sys_dir, isolated=True)
        assert failed == {
            "identity": ["identity"], "restore-marker": ["identity", "marker"], "commit-marker": ["marker"],
            "rollback-locked": ["identity", "rollback"],
        }[fault]
        assert "post-move" in result["detail"]
        assert (result["status"] == "success") == (fault == "rollback-locked")
        assert settings.read_text(encoding="utf-8") == "original settings"
        assert pv.ensure_tool("demo", sys_dir=sys_dir, isolated=True)["status"] in {"success", "already_current"}
        assert (active / "demo.exe").read_bytes() == b"new"
        assert settings.read_text(encoding="utf-8") == "original settings"

    def test_nodejs_update_preserves_npm_global(self, monkeypatch, tmp_path):
        """The critical D11 fix: a routine nodejs version bump must not
        destroy npm-global (where claude/codex actually live)."""
        sys_dir = _make_sys_dir(tmp_path, {})
        (sys_dir / "runtimes.json").write_text(json.dumps({
            "runtimes": {"nodejs": {
                "version": "22.22.4",
                "url": "https://example/node-new.zip",
                "install_mechanism": "zip_tool",
                "archive_layout": "preserve_tree",
                "strip_components": 1,
                "preserve_paths": ["npm-global"],
            }},
            "tools": {},
        }), encoding="utf-8")

        old_dir = sys_dir / "env" / "nodejs"
        old_dir.mkdir(parents=True)
        (old_dir / "node.exe").write_bytes(b"old node")
        npm_global = old_dir / "npm-global"
        npm_global.mkdir()
        (npm_global / "claude.cmd").write_text("@echo off\n", encoding="utf-8")
        (old_dir / ".install_manifest.json").write_text(
            json.dumps({"declared_version": "22.22.3", "source_config_hash": "stale"}), encoding="utf-8"
        )

        def fake_download(url, dest_path):
            with zipfile.ZipFile(dest_path, "w") as zf:
                zf.writestr("node-v22.22.4-win-x64/node.exe", b"new node")

        monkeypatch.setattr(pv, "_secure_download", fake_download)

        res = pv.ensure_runtime("nodejs", sys_dir=sys_dir)

        assert res["status"] == "success"
        new_dir = sys_dir / "env" / "nodejs"
        assert (new_dir / "node.exe").read_bytes() == b"new node"
        assert (new_dir / "npm-global" / "claude.cmd").exists(), "npm-global (installed peer CLIs) must survive the swap"


class TestInUseGate:
    """The install/update interlock now observes real OS process ownership.

    Session/lease bookkeeping moved to the separately-installed peerhub
    package with the Engram/peerhub separation, so the provisioner no longer
    reads .ai/leases.json -- it checks whether the binary it is about to
    replace is actually running inside THIS portable install.
    """

    def _fake_proc(self, name, exe):
        class _P:
            info = {"name": name, "exe": exe}
        return _P()

    def test_in_use_true_when_peer_process_runs_inside_this_install(self, monkeypatch, tmp_path):
        sys_dir = tmp_path / "_sys"
        sys_dir.mkdir()
        running = self._fake_proc("codex.exe", str(sys_dir / "env" / "nodejs" / "codex.exe"))
        monkeypatch.setattr(
            pv, "psutil",
            type("m", (), {"process_iter": staticmethod(lambda attrs=None: [running]),
                           "NoSuchProcess": Exception, "AccessDenied": Exception})(),
            raising=False,
        )
        import sys as _sys
        monkeypatch.setitem(_sys.modules, "psutil", pv.psutil)
        assert pv._is_peer_leased(sys_dir, "cx") is True

    def test_in_use_false_for_unrelated_host_process(self, monkeypatch, tmp_path):
        sys_dir = tmp_path / "_sys"
        sys_dir.mkdir()
        # Same executable name, but living outside this portable install.
        running = self._fake_proc("codex.exe", r"C:\Program Files\other\codex.exe")
        fake = type("m", (), {"process_iter": staticmethod(lambda attrs=None: [running]),
                              "NoSuchProcess": Exception, "AccessDenied": Exception})()
        import sys as _sys
        monkeypatch.setitem(_sys.modules, "psutil", fake)
        assert pv._is_peer_leased(sys_dir, "cx") is False

    def test_in_use_false_when_nothing_runs(self, monkeypatch, tmp_path):
        sys_dir = tmp_path / "_sys"
        sys_dir.mkdir()
        fake = type("m", (), {"process_iter": staticmethod(lambda attrs=None: []),
                              "NoSuchProcess": Exception, "AccessDenied": Exception})()
        import sys as _sys
        monkeypatch.setitem(_sys.modules, "psutil", fake)
        assert pv._is_peer_leased(sys_dir, "cx") is False

    def test_unknown_tool_is_never_reported_in_use(self, tmp_path):
        sys_dir = tmp_path / "_sys"
        sys_dir.mkdir()
        assert pv._is_peer_leased(sys_dir, "some-unknown-tool") is False

    def test_no_longer_reads_ai_leases_json(self, tmp_path):
        """Regression guard: .ai/leases.json is peerhub's concern, not Engram's."""
        sys_dir = tmp_path / "_sys"
        sys_dir.mkdir()
        ai_dir = tmp_path / ".ai"
        ai_dir.mkdir()
        future = (pv.datetime.datetime.now() + pv.datetime.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")
        (ai_dir / "leases.json").write_text(json.dumps({
            "11111111-1111-1111-1111-111111111111":
                {"peer_id": "cx", "status": "open", "expires_at": future}
        }), encoding="utf-8")
        # An open lease file must NOT by itself gate the install anymore.
        assert pv._is_peer_leased(sys_dir, "cx") is False

    def test_in_use_agy_process(self, monkeypatch, tmp_path):
        sys_dir = tmp_path / "_sys"
        sys_dir.mkdir()
        running = self._fake_proc("agy.exe", str(sys_dir / "tools" / "agy" / "agy.exe"))
        fake = type("m", (), {"process_iter": staticmethod(lambda attrs=None: [running]),
                              "NoSuchProcess": Exception, "AccessDenied": Exception})()
        import sys as _sys
        monkeypatch.setitem(_sys.modules, "psutil", fake)
        assert pv._is_peer_leased(sys_dir, "agy") is True
        assert pv._is_peer_leased(sys_dir, "ag") is True
        assert pv._is_peer_leased(sys_dir, "antigravity") is True

    def test_in_use_false_for_sibling_dir_sharing_prefix(self, monkeypatch, tmp_path):
        base_dir = tmp_path / "engram"
        sys_dir = base_dir / "_sys"
        sys_dir.mkdir(parents=True)
        sibling_dir = tmp_path / "engram-other" / "_sys"
        running = self._fake_proc("agy.exe", str(sibling_dir / "tools" / "agy" / "agy.exe"))
        fake = type("m", (), {"process_iter": staticmethod(lambda attrs=None: [running]),
                              "NoSuchProcess": Exception, "AccessDenied": Exception})()
        import sys as _sys
        monkeypatch.setitem(_sys.modules, "psutil", fake)
        # Because sibling_dir shares the prefix 'engram', a naive startswith would match.
        # Boundary matching with trailing separator must return False!
        assert pv._is_peer_leased(sys_dir, "agy") is False



class TestNpmPeerCanaryAndRetry:
    def _base_setup(self, tmp_path, declared_version="2.1.206", canary=None):
        catalog_entry = {
            "tool_id": "claude",
            "enabled": True,
            "aliases": ["claude", "cc", "ca"],
            "version": declared_version,
            "source": {
                "url": f"https://example/claude-{declared_version}.tgz",
                "discovery_id": "@anthropic-ai/claude-code",
                "discovery_provider": "npm",
            },
            "install": {
                "mechanism": "npm_peer",
                "bin": "claude.cmd",
                "install_subdir": "tools/claude",
            },
        }
        if canary:
            catalog_entry["canary"] = canary
        sys_dir = _make_sys_dir(tmp_path, catalog_tools=[catalog_entry])
        node_exe = sys_dir / "env" / "nodejs" / "node.exe"
        node_exe.parent.mkdir(parents=True, exist_ok=True)
        node_exe.write_bytes(b"fake node")
        return sys_dir, catalog_entry

    def test_canary_runs_after_install_before_manifest_write(self, monkeypatch, tmp_path):
        sys_dir, _ = self._base_setup(tmp_path, canary={"argv": ["claude.cmd", "--version"], "expect_regex": "2\\.1\\.206"})

        npm_global = sys_dir / "env" / "nodejs" / "npm-global"

        def fake_run(argv, **kwargs):
            if "view" in argv:
                return type("R", (), {"stdout": '"sha512-fake"', "returncode": 0})()
            if "install" in argv:
                npm_global.mkdir(parents=True, exist_ok=True)
                (npm_global / "claude.cmd").write_text("@echo 2.1.206\n", encoding="utf-8")
                return type("R", (), {"returncode": 0})()
            if argv[0].endswith("claude.cmd"):
                return type("R", (), {"stdout": b"2.1.206", "stderr": b"", "returncode": 0})()
            raise AssertionError(f"unexpected call: {argv}")

        monkeypatch.setattr(pv.subprocess, "run", fake_run)

        res = pv.ensure_peer_cli("claude", sys_dir=sys_dir)

        assert res["status"] == "success"
        manifest = json.loads((sys_dir / "tools" / "claude" / ".install_manifest.json").read_text(encoding="utf-8"))
        assert manifest["canary_output"]

    def test_bootstrap_canary_failure_is_hard_error_no_manifest(self, monkeypatch, tmp_path):
        sys_dir, _ = self._base_setup(tmp_path, canary={"argv": ["claude.cmd", "--version"], "expect_regex": "NEVER_MATCHES"})

        npm_global = sys_dir / "env" / "nodejs" / "npm-global"

        def fake_run(argv, **kwargs):
            if "view" in argv:
                return type("R", (), {"stdout": '"sha512-fake"', "returncode": 0})()
            if "install" in argv:
                npm_global.mkdir(parents=True, exist_ok=True)
                (npm_global / "claude.cmd").write_text("@echo off\n", encoding="utf-8")
                return type("R", (), {"returncode": 0})()
            if argv[0].endswith("claude.cmd"):
                return type("R", (), {"stdout": b"", "stderr": b"", "returncode": 0})()
            raise AssertionError(f"unexpected call: {argv}")

        monkeypatch.setattr(pv.subprocess, "run", fake_run)

        res = pv.ensure_peer_cli("claude", sys_dir=sys_dir)

        assert res["status"] == "npm_canary_failed"
        assert not (sys_dir / "tools" / "claude" / ".install_manifest.json").exists()

    def test_update_canary_failure_rolls_back_to_old_version(self, monkeypatch, tmp_path):
        sys_dir, _tool_cfg = self._base_setup(tmp_path, declared_version="3.0.0", canary={"argv": ["claude.cmd", "--version"], "expect_regex": "\\d+\\.\\d+\\.\\d+"})

        manifest_dir = sys_dir / "tools" / "claude"
        manifest_dir.mkdir(parents=True)
        (manifest_dir / ".install_manifest.json").write_text(
            json.dumps({"declared_version": "2.1.206", "source_config_hash": "irrelevant-old-hash"}), encoding="utf-8"
        )

        npm_global = sys_dir / "env" / "nodejs" / "npm-global"
        install_calls = []
        current_version = {"v": None}

        def fake_run(argv, **kwargs):
            if "view" in argv:
                return type("R", (), {"stdout": '"sha512-fake"', "returncode": 0})()
            if "install" in argv:
                pkg_at_version = argv[argv.index("install") + 2]
                install_calls.append(pkg_at_version)
                current_version["v"] = pkg_at_version.split("@")[-1]
                npm_global.mkdir(parents=True, exist_ok=True)
                (npm_global / "claude.cmd").write_text("@echo off\n", encoding="utf-8")
                return type("R", (), {"returncode": 0})()
            if argv[0].endswith("claude.cmd"):
                if current_version["v"] == "3.0.0":
                    # simulate a broken 3.0.0 build that fails its version check
                    return type("R", (), {"stdout": b"", "stderr": b"fatal error", "returncode": 1})()
                return type("R", (), {"stdout": current_version["v"].encode("utf-8"), "stderr": b"", "returncode": 0})()
            raise AssertionError(f"unexpected call: {argv}")

        monkeypatch.setattr(pv.subprocess, "run", fake_run)

        res = pv.ensure_peer_cli("claude", sys_dir=sys_dir)

        assert res["status"] == "error"
        assert "rolled back to 2.1.206" in res["detail"]
        assert install_calls == ["@anthropic-ai/claude-code@3.0.0", "@anthropic-ai/claude-code@2.1.206"]

    def test_npm_install_failure_classified_as_retry_deferred_not_lock_specific(self, monkeypatch, tmp_path):
        sys_dir, _ = self._base_setup(tmp_path)

        def fake_run(argv, **kwargs):
            if "view" in argv:
                return type("R", (), {"stdout": '"sha512-fake"', "returncode": 0})()

            if "install" in argv:
                raise pv.subprocess.CalledProcessError(1, argv)
            raise AssertionError(f"unexpected call: {argv}")

        monkeypatch.setattr(pv.subprocess, "run", fake_run)

        res = pv.ensure_peer_cli("claude", sys_dir=sys_dir)

        assert res["status"] == "npm_install_retry_deferred"
        deferred = pv._load_deferred(sys_dir)
        entry = deferred["peer:claude"]
        assert entry["attempts"] == 1
        assert entry["version"] == "2.1.206"
        assert entry["last_exit_code"] == 1

    def test_npm_install_hard_fails_after_max_retries(self, monkeypatch, tmp_path):
        sys_dir, _ = self._base_setup(tmp_path)

        def fake_run(argv, **kwargs):
            if "view" in argv:
                return type("R", (), {"stdout": '"sha512-fake"', "returncode": 0})()
            if "install" in argv:
                raise pv.subprocess.CalledProcessError(1, argv)
            raise AssertionError(f"unexpected call: {argv}")

        monkeypatch.setattr(pv.subprocess, "run", fake_run)

        for _ in range(pv.MAX_NPM_INSTALL_RETRIES - 1):
            res = pv.ensure_peer_cli("claude", sys_dir=sys_dir)
            assert res["status"] == "npm_install_retry_deferred"

        res_final = pv.ensure_peer_cli("claude", sys_dir=sys_dir)
        assert res_final["status"] == "npm_install_failed"

        # further calls short-circuit without even attempting npm view/install
        calls_after = []

        def fail_if_called(*a, **k):
            calls_after.append(a)
            raise AssertionError("should not be called")

        monkeypatch.setattr(pv.subprocess, "run", fail_if_called)
        res_blocked = pv.ensure_peer_cli("claude", sys_dir=sys_dir)
        assert res_blocked["status"] == "error"
        assert "npm_install_failed" in res_blocked["detail"]
        assert calls_after == []

    def test_declared_version_change_resets_retry_counter(self, monkeypatch, tmp_path):
        sys_dir, _ = self._base_setup(tmp_path, declared_version="2.1.206")

        def fake_run_fail(argv, **kwargs):
            if "view" in argv:
                return type("R", (), {"stdout": '"sha512-fake"', "returncode": 0})()
            if "install" in argv:
                raise pv.subprocess.CalledProcessError(1, argv)
            raise AssertionError(f"unexpected call: {argv}")

        monkeypatch.setattr(pv.subprocess, "run", fake_run_fail)
        for _ in range(pv.MAX_NPM_INSTALL_RETRIES):
            pv.ensure_peer_cli("claude", sys_dir=sys_dir)

        deferred = pv._load_deferred(sys_dir)
        assert deferred["peer:claude"]["attempts"] == pv.MAX_NPM_INSTALL_RETRIES

        # bump declared_version in tool-catalog.v1.json - counter must reset
        catalog_path = sys_dir / "tool-catalog.v1.json"
        raw = json.loads(catalog_path.read_text(encoding="utf-8"))
        raw["tools"][0]["version"] = "2.2.0"
        catalog_path.write_text(json.dumps(raw), encoding="utf-8")


        npm_global = sys_dir / "env" / "nodejs" / "npm-global"

        def fake_run_succeed(argv, **kwargs):
            if "view" in argv:
                return type("R", (), {"stdout": '"sha512-fake"', "returncode": 0})()
            if "install" in argv:
                npm_global.mkdir(parents=True, exist_ok=True)
                (npm_global / "claude.cmd").write_text("@echo off\n", encoding="utf-8")
                return type("R", (), {"returncode": 0})()
            raise AssertionError(f"unexpected call: {argv}")

        monkeypatch.setattr(pv.subprocess, "run", fake_run_succeed)
        res = pv.ensure_peer_cli("claude", sys_dir=sys_dir)
        assert res["status"] == "success"

    def test_canary_direct_binary_claude_bypasses_cmd_exe(self, monkeypatch, tmp_path):
        monkeypatch.setattr(sys, "platform", "win32")
        sys_dir, _ = self._base_setup(tmp_path, canary={"argv": ["claude.cmd", "--version"], "expect_regex": "2\\.1\\.206"})
        npm_global = sys_dir / "env" / "nodejs" / "npm-global"
        real_exe = npm_global / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"

        recorded_canary = {}

        def fake_run(argv, **kwargs):
            if "view" in argv:
                return type("R", (), {"stdout": '"sha512-fake"', "returncode": 0})()
            if "install" in argv:
                npm_global.mkdir(parents=True, exist_ok=True)
                (npm_global / "claude.cmd").write_text("@echo off\n", encoding="utf-8")
                real_exe.parent.mkdir(parents=True, exist_ok=True)
                real_exe.write_bytes(b"fake claude.exe binary")
                return type("R", (), {"returncode": 0})()
            if argv[0] == str(real_exe):
                recorded_canary["argv"] = list(argv)
                recorded_canary["shell"] = kwargs.get("shell")
                return type("R", (), {"stdout": b"2.1.206", "stderr": b"", "returncode": 0})()
            raise AssertionError(f"unexpected call: {argv}")

        monkeypatch.setattr(pv.subprocess, "run", fake_run)
        res = pv.ensure_peer_cli("claude", sys_dir=sys_dir)

        assert res["status"] == "success"
        assert recorded_canary["argv"] == [str(real_exe), "--version"]
        assert recorded_canary["shell"] is False

    def test_canary_direct_binary_codex_bypasses_cmd_exe(self, monkeypatch, tmp_path):
        monkeypatch.setattr(sys, "platform", "win32")
        catalog_entry = {
            "tool_id": "codex",
            "enabled": True,
            "aliases": ["codex", "cx"],
            "version": "0.144.6",
            "source": {
                "url": "https://example/codex-0.144.6.tgz",
                "discovery_id": "@openai/codex",
                "discovery_provider": "npm",
            },
            "install": {
                "mechanism": "npm_peer",
                "bin": "codex.cmd",
                "install_subdir": "tools/codex",
            },
            "canary": {
                "argv": ["codex.cmd", "--version"],
                "expect_regex": "0\\.144\\.6",
            },
        }
        sys_dir = _make_sys_dir(tmp_path, catalog_tools=[catalog_entry])
        node_exe = sys_dir / "env" / "nodejs" / "node.exe"
        node_exe.parent.mkdir(parents=True, exist_ok=True)
        node_exe.write_bytes(b"fake node")

        npm_global = sys_dir / "env" / "nodejs" / "npm-global"
        codex_js = npm_global / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"

        recorded_canary = {}

        def fake_run(argv, **kwargs):
            if "view" in argv:
                return type("R", (), {"stdout": '"sha512-fake"', "returncode": 0})()
            if "install" in argv:
                npm_global.mkdir(parents=True, exist_ok=True)
                (npm_global / "codex.cmd").write_text("@echo off\n", encoding="utf-8")
                codex_js.parent.mkdir(parents=True, exist_ok=True)
                codex_js.write_text("// fake codex.js", encoding="utf-8")
                return type("R", (), {"returncode": 0})()
            if argv[0] == str(node_exe) and argv[1] == str(codex_js):
                recorded_canary["argv"] = list(argv)
                recorded_canary["shell"] = kwargs.get("shell")
                return type("R", (), {"stdout": b"0.144.6", "stderr": b"", "returncode": 0})()
            raise AssertionError(f"unexpected call: {argv}")

        monkeypatch.setattr(pv.subprocess, "run", fake_run)
        res = pv.ensure_peer_cli("codex", sys_dir=sys_dir)

        assert res["status"] == "success"
        assert recorded_canary["argv"] == [str(node_exe), str(codex_js), "--version"]
        assert recorded_canary["shell"] is False

    def test_canary_direct_binary_fallback_when_underlying_missing(self, monkeypatch, tmp_path):
        monkeypatch.setattr(sys, "platform", "win32")
        sys_dir, _ = self._base_setup(tmp_path, canary={"argv": ["claude.cmd", "--version"], "expect_regex": "2\\.1\\.206"})
        npm_global = sys_dir / "env" / "nodejs" / "npm-global"

        recorded_canary = {}

        def fake_run(argv, **kwargs):
            if "view" in argv:
                return type("R", (), {"stdout": '"sha512-fake"', "returncode": 0})()
            if "install" in argv:
                npm_global.mkdir(parents=True, exist_ok=True)
                (npm_global / "claude.cmd").write_text("@echo 2.1.206\n", encoding="utf-8")
                return type("R", (), {"returncode": 0})()
            if argv[0] == "claude.cmd":
                recorded_canary["argv"] = list(argv)
                recorded_canary["shell"] = kwargs.get("shell")
                return type("R", (), {"stdout": b"2.1.206", "stderr": b"", "returncode": 0})()
            raise AssertionError(f"unexpected call: {argv}")

        monkeypatch.setattr(pv.subprocess, "run", fake_run)
        res = pv.ensure_peer_cli("claude", sys_dir=sys_dir)

        assert res["status"] == "success"
        assert recorded_canary["argv"] == ["claude.cmd", "--version"]
        assert recorded_canary["shell"] is True

    def test_resolve_canary_direct_binary_unit(self, monkeypatch, tmp_path):
        monkeypatch.setattr(sys, "platform", "win32")
        target = tmp_path / "claude.cmd"
        target.write_text("@echo off\n", encoding="utf-8")

        # 1. Missing underlying binary -> None
        assert pv._resolve_canary_direct_binary(target, ["claude.cmd", "--version"]) is None

        # 2. claude.exe exists -> resolves directly
        real_exe = tmp_path / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
        real_exe.parent.mkdir(parents=True, exist_ok=True)
        real_exe.write_bytes(b"MZfake")
        res = pv._resolve_canary_direct_binary(target, ["claude.cmd", "--version"])
        assert res == [str(real_exe), "--version"]

        # 3. codex.cmd + codex.js + node.exe -> resolves [node.exe, codex.js, --version]
        target_codex = tmp_path / "codex.cmd"
        target_codex.write_text("@echo off\n", encoding="utf-8")
        codex_js = tmp_path / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
        codex_js.parent.mkdir(parents=True, exist_ok=True)
        codex_js.write_text("// codex", encoding="utf-8")
        node_dir = tmp_path / "nodejs"
        node_dir.mkdir()
        node_exe = node_dir / "node.exe"
        node_exe.write_bytes(b"node")

        res_codex = pv._resolve_canary_direct_binary(
            target_codex, ["codex.cmd", "--version"], nodejs_dir=node_dir
        )
        assert res_codex == [str(node_exe), str(codex_js), "--version"]

        # 4. Unrecognized command -> None
        target_other = tmp_path / "other.cmd"
        target_other.write_text("@echo off\n", encoding="utf-8")
        assert pv._resolve_canary_direct_binary(target_other, ["other.cmd", "--version"]) is None


def test_deploy_respects_only_filter(monkeypatch, tmp_path):
    base_dir = tmp_path / "install"
    sys_dir = base_dir / "_sys"
    sys_dir.mkdir(parents=True)
    runtimes_file = sys_dir / "runtimes.json"
    runtimes_file.write_text(json.dumps({
        "runtimes": {"nodejs": {"version": "22.0.0"}},
        "tools": {
            "ripgrep": {"version": "14.0.0", "install_mechanism": "exe_tool"},
            "bat": {"version": "0.24.0", "install_mechanism": "exe_tool"},
        }
    }), encoding="utf-8")
    (sys_dir / "tool-catalog.v1.json").write_text(json.dumps({"tools": []}), encoding="utf-8")

    called_runtimes = []
    called_tools = []
    monkeypatch.setattr(pv, "ensure_runtime", lambda name, **kw: called_runtimes.append(name) or {"status": "success"})
    monkeypatch.setattr(pv, "ensure_tool", lambda name, **kw: called_tools.append(name) or {"status": "success"})
    monkeypatch.setattr(pv, "_runtime_postcondition", lambda *a: lambda: True)
    monkeypatch.setattr(pv, "_tool_postcondition", lambda *a: lambda: True)
    monkeypatch.setattr(pv, "_check_python_version", lambda *a: None)

    ctx = {
        "base_dir": base_dir,
        "sys_dir": sys_dir,
        "args": [],
        "state": {},
        "only": {"ripgrep"},
    }
    pv.deploy(ctx)
    assert called_tools == ["ripgrep"]
    assert "nodejs" not in called_runtimes


def test_drain_deferred_lazy_respects_active_only_filter(tmp_path, monkeypatch):
    """When _ACTIVE_ONLY_FILTER is active, unrelated deferred items remain in queue and are not retried."""
    sys_dir = tmp_path / "_sys"
    def_file = pv._get_deferred_path(sys_dir)
    def_file.parent.mkdir(parents=True, exist_ok=True)

    # Pre-populate deferred items: ripgrep and sqlite
    deferred_initial = {
        "tool:ripgrep": {"kind": "tool", "name": "ripgrep", "attempts": 1},
        "tool:sqlite": {"kind": "tool", "name": "sqlite", "attempts": 1},
    }
    def_file.write_text(json.dumps(deferred_initial), encoding="utf-8")

    called_tools = []
    monkeypatch.setattr(pv, "ensure_tool", lambda name, *a, **kw: called_tools.append(name) or {"status": "success"})

    # Set active filter to only sqlite
    monkeypatch.setattr(pv, "_ACTIVE_ONLY_FILTER", {"sqlite"})
    monkeypatch.setattr(pv, "_LAZY_DRAINING", False)

    pv._drain_deferred_lazy(None, sys_dir)

    # Only sqlite should be drained/called
    assert called_tools == ["sqlite"]

    # ripgrep must remain in deferred queue
    remaining = json.loads(def_file.read_text(encoding="utf-8"))
    assert "tool:ripgrep" in remaining
    assert "tool:sqlite" not in remaining


def test_ensure_runtime_python_mismatch_uses_canonical_verbs(tmp_path, monkeypatch):
    """ensure_runtime('python') mismatch must recommend canonical engram verbs, never internal batch scripts."""
    sys_dir = tmp_path / "_sys"
    sys_dir.mkdir(parents=True)
    (sys_dir / "runtimes.json").write_text(json.dumps({
        "runtimes": {"python": {"version": "99.99.99"}}
    }), encoding="utf-8")

    res = pv.ensure_runtime("python", sys_dir=sys_dir)
    assert res.get("status") == "error"
    detail = res.get("detail", "").lower()
    assert "engram" in detail
    assert ".bat" not in detail


def test_safe_rename_retries_transient_error(tmp_path, monkeypatch):
    """_safe_rename retries on transient OSError and succeeds once lock clears."""
    src = tmp_path / "src_dir"
    dst = tmp_path / "dst_dir"
    src.mkdir()

    attempts = 0
    orig_rename = Path.rename

    def flaky_rename(self, target):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise OSError(5, "Access is denied (transient mock lock)")
        return orig_rename(self, target)

    monkeypatch.setattr(Path, "rename", flaky_rename)
    pv._safe_rename(src, dst, max_retries=5, initial_delay=0.001)

    assert dst.exists()
    assert not src.exists()
    assert attempts == 3


def test_safe_rename_raises_after_max_retries(tmp_path, monkeypatch):
    """_safe_rename raises OSError if all retries are exhausted."""
    src = tmp_path / "src_dir"
    dst = tmp_path / "dst_dir"
    src.mkdir()

    def always_fail(self, target):
        raise OSError(5, "Persistent access denied")

    monkeypatch.setattr(Path, "rename", always_fail)
    import pytest
    with pytest.raises(OSError) as exc:
        pv._safe_rename(src, dst, max_retries=3, initial_delay=0.001)
    assert "Persistent access denied" in str(exc.value)


def test_install_atomic_swap_locked_defers_and_rolls_back(tmp_path, monkeypatch):
    """When swap to active is locked, _install_atomic restores old_dir and returns in_use_retry_at_session_boundary."""
    sys_dir = tmp_path / "_sys"
    target_root = sys_dir / "tools"
    target_root.mkdir(parents=True)

    tool_dir = target_root / "test_tool"
    tool_dir.mkdir()
    (tool_dir / "bin.exe").write_text("old_content")

    monkeypatch.setattr(pv, "_secure_download", lambda url, dest: dest.write_text("dummy"))
    monkeypatch.setattr(pv, "_hash_file", lambda path, algo: "hash123")
    monkeypatch.setattr(pv, "_run_canary", lambda tmp_dir, canary: (True, "v1.0"))

    # Mock _safe_rename so that renaming tmp_dir to active_dir raises OSError
    orig_safe_rename = pv._safe_rename
    def mock_safe_rename(src, dst, *args, **kwargs):
        if "tmp" in src.name and dst == tool_dir:
            raise OSError(5, "Mock Windows lock on swap")
        return orig_safe_rename(src, dst, *args, **kwargs)

    monkeypatch.setattr(pv, "_safe_rename", mock_safe_rename)

    cfg = {
        "url": "https://example.com/tool.zip",
        "version": "2.0.0",
        "install_mechanism": "exe_tool",
        "bin": "bin.exe",
    }
    manifest_path = target_root / "test_tool" / ".install_manifest.json"

    res = pv._install_atomic("test_tool", cfg, manifest_path, target_root, sys_dir)

    assert res["status"] == "in_use_retry_at_session_boundary"
    assert "Swap to active locked" in res["detail"]

    # Active dir must have been safely restored from old_dir
    assert tool_dir.exists()
    assert (tool_dir / "bin.exe").read_text() == "old_content"

    # Component must have been added to deferred retries
    deferred = pv._load_deferred(sys_dir)
    assert "tool:test_tool" in deferred


@pytest.mark.parametrize("fault", ["first_rename_locked", "backup_rename", "guided_restore", "settings_rename", "swap_rename",
                                   "locked_return", "locked_settings"])
def test_node_update_keeps_complete_npm_global_outside_stage(tmp_path, monkeypatch, fault):
    from core import backups

    sys_dir = _make_sys_dir(tmp_path)
    active = sys_dir / "env/nodejs"
    stage = active.with_name("nodejs_v2_tmp")
    settings = active / "npm-global/node_modules/example/package.json"
    settings.parent.mkdir(parents=True)
    settings.write_bytes(b'{"name":"example"}')
    cfg = {"url": "https://example.invalid/node.exe", "version": "2",
           "install_mechanism": "exe_tool", "bin": "node.exe"}
    (sys_dir / "runtimes.json").write_text(json.dumps({"runtimes": {"nodejs": cfg}}))
    monkeypatch.setattr(pv, "_secure_download", lambda url, dest: dest.write_bytes(b"new Node"))
    rename, move = pv._safe_rename, pv.shutil.move

    def interrupt_rename(src, dst, *args, **kwargs):
        if fault == "first_rename_locked" and dst.name == backups.PAYLOAD:
            raise PermissionError("first rename locked")
        if fault == "locked_return" and (src == stage or src.name == backups.PAYLOAD):
            raise PermissionError("swap and backup restore locked")
        if fault == "locked_settings" and src.name == "npm-global":
            raise PermissionError("settings restore locked")
        rename(src, dst, *args, **kwargs)
        if ((fault in {"backup_rename", "guided_restore"} and dst.name == backups.PAYLOAD)
                or (fault == "settings_rename" and src.name == "npm-global")
                or (fault == "swap_rename" and src == stage)):
            raise SystemExit("interrupted after rename")

    def interrupt_legacy_move(src, dst):
        if Path(src).parent == stage and fault == "locked_return":
            raise PermissionError("legacy settings return locked")
        move(src, dst)
        if fault == "settings_rename" and Path(src).name == "npm-global":
            raise SystemExit("interrupted after settings rename")

    with monkeypatch.context() as faults:
        faults.setattr(pv, "_safe_rename", interrupt_rename)
        faults.setattr(pv.shutil, "move", interrupt_legacy_move)
        if fault in {"first_rename_locked", "locked_return", "locked_settings"}:
            assert pv.ensure_runtime("nodejs", sys_dir=sys_dir, force=True)["status"] != "success"
        else:
            with pytest.raises(SystemExit, match="interrupted"):
                pv.ensure_runtime("nodejs", sys_dir=sys_dir, force=True)

    ref, = backups.scan(sys_dir).valid
    kept = ref.path / backups.PAYLOAD / settings.relative_to(active)
    assert settings.is_file() or kept.is_file()
    if fault == "guided_restore":
        blocked = pv.ensure_runtime("nodejs", sys_dir=sys_dir, force=True)
        assert f"engram snapshots restore {ref.path.name} --apply" in blocked["detail"]
        backups.restore(ref)
        assert not kept.exists()
    if kept.exists():
        assert ref.meta["pinned"]
        retry = pv.ensure_runtime("nodejs", sys_dir=sys_dir, force=True)
        assert retry["status"] == "error"
        assert str(ref.path / backups.PAYLOAD / "npm-global") in retry["detail"]
        assert kept.read_bytes() == b'{"name":"example"}'
    else:
        assert settings.read_bytes() == b'{"name":"example"}'
        assert pv.ensure_runtime("nodejs", sys_dir=sys_dir, force=True)["status"] == "success"
        assert settings.read_bytes() == b'{"name":"example"}'
        reviewed = next(entry for entry in backups.scan(sys_dir).valid if entry.path == ref.path)
        assert not reviewed.meta["pinned"]


def test_seed_vscode_default_settings_disables_update_mode(tmp_path):
    vscode_dir = tmp_path / "env" / "vscode"
    pv.seed_vscode_default_settings(vscode_dir)

    settings_path = vscode_dir / "data" / "user-data" / "User" / "settings.json"
    assert settings_path.exists()
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    assert settings["update.mode"] == "none"


def test_seed_vscode_default_settings_merges_missing_update_mode(tmp_path):
    vscode_dir = tmp_path / "env" / "vscode"
    settings_path = vscode_dir / "data" / "user-data" / "User" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text('{"editor.fontSize": 16}', encoding="utf-8")

    pv.seed_vscode_default_settings(vscode_dir)

    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    assert settings == {"editor.fontSize": 16, "update.mode": "none"}


def test_seed_vscode_default_settings_preserves_explicit_update_mode(tmp_path):
    vscode_dir = tmp_path / "env" / "vscode"
    settings_path = vscode_dir / "data" / "user-data" / "User" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    original = '{"editor.fontSize": 16, "update.mode": "manual"}'
    settings_path.write_text(original, encoding="utf-8")

    pv.seed_vscode_default_settings(vscode_dir)

    assert settings_path.read_text(encoding="utf-8") == original


def test_seed_vscode_default_settings_preserves_malformed_existing_file(tmp_path, capsys):
    vscode_dir = tmp_path / "env" / "vscode"
    settings_path = vscode_dir / "data" / "user-data" / "User" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    original = '{"editor.fontSize": 16'
    settings_path.write_text(original, encoding="utf-8")

    pv.seed_vscode_default_settings(vscode_dir)

    assert settings_path.read_text(encoding="utf-8") == original
    assert "[WARNING] Could not parse existing VS Code settings" in capsys.readouterr().out


def test_resolve_declared_config_live_priority(tmp_path):
    sys_dir = tmp_path / "_sys"
    defaults_dir = sys_dir / "defaults"
    defaults_dir.mkdir(parents=True)
    live_file = sys_dir / "runtimes.json"
    default_file = defaults_dir / "runtimes.json"
    live_file.write_text('{"source": "live"}', encoding="utf-8")
    default_file.write_text('{"source": "default"}', encoding="utf-8")

    assert pv.resolve_declared_config(sys_dir, "runtimes.json") == live_file


def test_resolve_declared_config_defaults_fallback(tmp_path):
    sys_dir = tmp_path / "_sys"
    defaults_dir = sys_dir / "defaults"
    defaults_dir.mkdir(parents=True)
    default_file = defaults_dir / "runtimes.json"
    default_file.write_text('{"source": "default"}', encoding="utf-8")

    assert pv.resolve_declared_config(sys_dir, "runtimes.json") == default_file


def test_resolve_declared_config_missing(tmp_path):
    sys_dir = tmp_path / "_sys"
    sys_dir.mkdir(parents=True)

    assert pv.resolve_declared_config(sys_dir, "nonexistent.json") == sys_dir / "nonexistent.json"


def test_load_tool_catalog_and_runtimes_defaults_fallback(tmp_path):
    sys_dir = tmp_path / "_sys"
    defaults_dir = sys_dir / "defaults"
    defaults_dir.mkdir(parents=True)
    (defaults_dir / "tool-catalog.v1.json").write_text('{"tools": [{"tool_id": "test_tool"}]}', encoding="utf-8")
    (defaults_dir / "runtimes.json").write_text(json.dumps({
        "runtimes": {"python": {"version": "3.14.5"}},
        "tools": {"test_tool": {}},
    }), encoding="utf-8")

    cat = pv._load_tool_catalog(sys_dir)
    assert cat.get("tools", [])[0]["tool_id"] == "test_tool"

    V, URLS, tools = pv._load_runtimes(sys_dir)
    assert V["Python"] == "3.14.5"
    assert "test_tool" in tools


class TestRequiredPayload:
    @pytest.mark.parametrize("code,output,expected", [(7, b"tool 1.0", False),
                                                        (0, b"wrong", False),
                                                        (0, b"tool 1.0", True)])
    def test_canary_requires_exit_zero_and_matching_output(self, tmp_path, monkeypatch, code, output, expected):
        import subprocess
        monkeypatch.setattr(pv.subprocess, "run", lambda *a, **k:
                            subprocess.CompletedProcess(a, code, output, b""))
        ok, detail = pv._run_canary(tmp_path, {"argv": ["tool.exe"], "expect_regex": "tool"})
        assert ok is expected
        if code:
            assert str(code) in detail

    def test_required_directory_install_and_damage(self, tmp_path, monkeypatch):
        cfg = {"version": "1", "url": "https://example/tool.zip", "bin": "tool.exe",
               "install_mechanism": "zip_tool", "archive_layout": "preserve_tree",
               "strip_components": 0, "required_paths": ["payload"]}
        sd = _make_sys_dir(tmp_path, {"tool": cfg})
        def download(url, dest):
            with zipfile.ZipFile(dest, "w") as z:
                z.writestr("tool.exe", b"exe")
                z.writestr("payload/lib.dll", b"dependency")
        monkeypatch.setattr(pv, "_secure_download", download)
        assert pv.ensure_tool("tool", sys_dir=sd)["status"] == "success"
        root = sd / "tools/tool"
        manifest = root / ".install_manifest.json"
        assert (root / "payload/lib.dll").read_bytes() == b"dependency"
        assert pv._already_current(root, manifest, cfg, "1", "tool.exe")
        import shutil
        shutil.rmtree(root / "payload")
        assert not pv._already_current(root, manifest, cfg, "1", "tool.exe")
        (root / "payload").write_text("damaged: directory replaced by file")
        assert not pv._already_current(root, manifest, cfg, "1", "tool.exe")

    def test_incomplete_staging_preserves_active_install(self, tmp_path, monkeypatch):
        cfg = {"version": "2", "url": "https://example/tool.zip", "bin": "tool.exe",
               "install_mechanism": "zip_tool", "archive_layout": "preserve_tree",
               "required_paths": ["payload"]}
        sd = _make_sys_dir(tmp_path, {"tool": cfg})
        active = sd / "tools/tool"
        active.mkdir()
        (active / "tool.exe").write_bytes(b"old")
        monkeypatch.setattr(pv, "_secure_download", lambda url, dest:
                            _make_fixture_zip(dest, "tool.exe", nested=False))
        result = pv.ensure_tool("tool", sys_dir=sd)
        assert result["status"] == "error"
        assert "required" in result["detail"].lower()
        assert (active / "tool.exe").read_bytes() == b"old"


class TestShippedCanaryPatterns:
    """Real `--version` output of each added tool (captured from the pinned releases) must satisfy its canary regex."""

    SAMPLES = {
        "exiftool": "perl: warning: Setting locale failed.\n13.59\n",
        "yq": "yq (https://github.com/mikefarah/yq/) version v4.54.1\n",
        "sd": "sd 1.0.0\n",
        "hyperfine": "hyperfine 2.0.0\n",
        "dust": "Dust 1.2.6\n",
        "ouch": "ouch 0.8.3\n",
    }

    @pytest.mark.parametrize("name", sorted(SAMPLES))
    def test_sample_output_matches_canary_regex(self, name):
        import re
        tools = json.loads((SYS_DIR / "defaults" / "runtimes.json").read_text(encoding="utf-8"))["tools"]
        assert re.search(tools[name]["canary"]["expect_regex"], self.SAMPLES[name])


def test_official_exiftool_archive_keeps_runtime_and_command(tmp_path, monkeypatch):
    import hashlib
    import shutil

    cfg = json.loads((SYS_DIR / "defaults/runtimes.json").read_bytes())["tools"]["exiftool"]
    archive = tmp_path / "vendor.zip"
    prefix = f"exiftool-{cfg['version']}_64/"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr(prefix + "exiftool(-k).exe", b"launcher")
        z.writestr(prefix + "exiftool_files/perl.exe", b"runtime")
    cfg["sha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
    system = _make_sys_dir(tmp_path, {"exiftool": cfg})
    monkeypatch.setattr(pv, "_secure_download", lambda url, path: shutil.copyfile(archive, path))
    monkeypatch.setattr(pv, "_run_canary", lambda folder, canary: (
        (folder / canary["argv"][0]).is_file(), "fixture"))
    result = pv.ensure_tool("exiftool", sys_dir=system)
    assert result["status"] == "success", result
    installed = system / "tools/exiftool"
    assert (installed / "ExifTool.exe").read_bytes() == b"launcher"
    assert (installed / "exiftool_files/perl.exe").read_bytes() == b"runtime"


def test_exiftool_mirror_preserves_exact_https_asset():
    from urllib.request import Request
    from urllib.error import URLError

    asset = "/project/exiftool/exiftool-13.70_64.zip"
    request = Request("https://downloads.sourceforge.net" + asset)
    handler = pv._SameHostRedirectHandler()
    mirror = "https://example.dl.sourceforge.net" + asset
    assert handler.redirect_request(request, None, 302, "", {}, mirror).full_url == mirror
    for other in (mirror + ".exe", mirror.replace("https:", "http:"),
                  mirror.replace(".dl.sourceforge.net", ".dl.sourceforge.net.invalid")):
        with pytest.raises(URLError):
            handler.redirect_request(request, None, 302, "", {}, other)


@pytest.mark.parametrize("status,recovers", [(503, True), (503, False), (403, False)])
def test_download_retries_one_transient_http_failure_before_writing(tmp_path, monkeypatch, status, recovers):
    from io import BytesIO
    from unittest.mock import Mock
    from urllib.error import HTTPError

    url = "https://downloads.sourceforge.net/project/exiftool/exiftool-13.70_64.zip"
    target = tmp_path / "tool.zip"
    target.write_bytes(b"previous")
    response = BytesIO(b"verified later")
    response.headers = {"Content-Length": "14"}
    opener = Mock()
    errors = [HTTPError(url, status, "unavailable", {}, None) for _ in range(2)]
    opener.open.side_effect = [errors[0], response if recovers else errors[1]]
    monkeypatch.setattr(pv.urllib.request, "build_opener", lambda handler: opener)
    delays = []
    monkeypatch.setattr(pv.time, "sleep", delays.append)
    if recovers:
        assert pv._secure_download(url, target) == {"bytes_written": 14, "expected_length": 14}
        assert target.read_bytes() == b"verified later"
    else:
        with pytest.raises(HTTPError):
            pv._secure_download(url, target)
        assert target.read_bytes() == b"previous"
    assert [call.args[0].full_url for call in opener.open.call_args_list] == [url] * (2 if status == 503 else 1)
    assert len(delays) == (1 if status == 503 else 0)


@pytest.mark.parametrize("reason,attempts", [(ConnectionResetError(10054, "reset"), 2),
                                             ("redirect refused", 1)])
def test_download_retry_distinguishes_reset_from_policy_failure(tmp_path, monkeypatch, reason, attempts):
    from unittest.mock import Mock
    from urllib.error import URLError

    target = tmp_path / "sqlite.zip"
    target.write_bytes(b"prior")
    opener = Mock()
    opener.open.side_effect = URLError(reason)
    monkeypatch.setattr(pv.urllib.request, "build_opener", lambda handler: opener)
    monkeypatch.setattr(pv.time, "sleep", lambda seconds: None)
    with pytest.raises(URLError):
        pv._secure_download("https://www.sqlite.org/2026/sqlite-tools-win-x64-3550000.zip", target)
    assert opener.open.call_count == attempts
    assert target.read_bytes() == b"prior"
