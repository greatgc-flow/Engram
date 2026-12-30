import json
import os
from contextlib import contextmanager
from pathlib import Path

import pytest
from core import apps_catalog as catalog

ROOT = Path(__file__).resolve().parents[2]


def put(root, path, content=""):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target


def inventory(root, *args):
    from core import apps_cli

    return apps_cli.run({"sys_dir": root / "_sys", "args": ["inventory", *args]})


def test_lists_all_roles_and_environment_counts_with_action_reasons(tmp_path, monkeypatch, capsys):
    root = tmp_path / "installation"
    files = {
        "_sys/core/version.json": '{}',
        "_sys/env/python/python.exe": '',
        "_sys/env/python/.install_manifest.json": '{"runtime":"python","declared_version":"3.13"}',
        "_sys/tools/example/example.exe": '',
        "_sys/tools/example/.install_manifest.json": '{"tool":"example","declared_version":"1"}',
        "packs/example/example.zip": '',
        "project/skills/example/SKILL.md": '',
        "project/plugins/addon.dll": '',
        "models/example.gguf": '',
        "bin/example.cmd": '',
        "services/example.service": '',
        "project/.venv/pyvenv.cfg": '',
        "project/.venv/Lib/site-packages/sample-1.dist-info/METADATA": 'Name: sample\nVersion: 1\n',
        "_sys/env/venv/pyvenv.cfg": 'home = python\n',
        "_sys/env/venv/Scripts/python.exe": '',
        "_sys/env/venv/Lib/site-packages/sample-1.dist-info/METADATA": 'Name: sample\nVersion: 1\n',
        "_sys/data/backups/env/pyvenv.cfg": '',
        "_sys/data/cache/env/pyvenv.cfg": '',
        "_sys/data/temp/env/pyvenv.cfg": '',
        "_sys/data/temp/env/payload.bin": 'payload',
        "project/backup/venv/pyvenv.cfg": '',
        "project/cache/venv/pyvenv.cfg": '',
        "project/winget/README.txt": '',
        "standalone/node.exe": '',
        "project/node/pnpm-lock.yaml": '',
        "project/node/node_modules/.pnpm/sample@1/node_modules/sample/package.json": '{"name":"sample","version":"1"}',
        "project/declared/package-lock.json": '{}',
        "denied/unreadable.exe": '',
        "long/unreadable.exe": '',
        "unknown/mystery.exe": '',
    }
    for path, value in files.items():
        put(root, path, value)
    outside = put(tmp_path, "outside/hidden.exe").parent
    linked = root / "linked"
    try:
        linked.symlink_to(outside, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        import subprocess

        subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(linked), str(outside)],
                       check=True, capture_output=True)
    scandir = os.scandir

    def scan(path):
        assert Path(path).name not in {"linked", "outside"}
        if Path(path).name == "denied":
            raise PermissionError(13, "denied")
        if Path(path).name == "long":
            raise OSError(36, "too long")
        return scandir(path)

    monkeypatch.setattr(os, "scandir", scan)
    assert inventory(root, "--json")["exit_code"] == 0
    report = json.loads(capsys.readouterr().out)["installations"][0]
    assert {row["role"] for row in report["components"]} >= {
        "core", "runtime", "portable", "pack", "skill", "plugin", "model",
        "launcher", "service", "package", "unknown",
    }
    environments = {row["path"]: row for row in report["environments"]}
    assert environments["_sys/env/venv"]["package_count"] == 1
    assert environments["_sys/env/venv"]["eligibility"] == "first"
    assert environments["project/.venv"]["package_count"] == 1
    assert environments["project/.venv"]["eligibility"] == "held"
    assert environments["project/node"]["package_count"] == 1
    assert environments["project/node"]["manager"] == "pnpm"
    assert environments["standalone"]["role"] == "runtime candidate"
    assert environments["_sys/env/python"]["owner"] == "provisioner"
    assert environments["_sys/data/temp/env"]["size_bytes"] == 7
    assert environments["project/backup/venv"]["placement"] == "live"
    assert environments["project/cache/venv"]["placement"] == "live"
    assert environments["project/winget"]["role"] == "manager storage candidate"
    assert "guess" in environments["project/winget"]["reason"]
    assert "project/declared" not in environments
    assert {row["placement"] for row in environments.values()} >= {"backup", "cache", "staged"}
    assert {row["path"] for row in report["limits"]} >= {"denied", "linked", "long"}
    assert "hidden.exe" not in json.dumps(report)
    assert all(row["reason"] and "actions" in row for row in report["components"] + report["environments"])
    assert inventory(root)["exit_code"] == 0
    summary = capsys.readouterr().out
    assert "project/.venv" in summary
    assert "Future takeover" in summary and "Coverage limits" in summary
    assert "Engram temp and cache" in summary and "2 environments" in summary
    assert inventory(root, "--details")["exit_code"] == 0
    assert "Environment: project/.venv (pip)" in capsys.readouterr().out


def test_inventory_starts_no_program_resolves_nothing_and_writes_only_report(tmp_path, monkeypatch, capsys):
    import subprocess

    from core import apps_plan

    root = tmp_path / "installation"
    put(root, "_sys/env/venv/pyvenv.cfg", "home = never-export")
    put(root, "project/package.json", '{"name":"sample","version":"1","token":"never-export"}')
    put(root, "project/.npmrc", "never-read")
    put(root, "_sys/env/venv/Lib/site-packages/demo-1.dist-info/METADATA", "Name: demo\nVersion: 1\n")
    put(root, "_sys/env/venv/Lib/site-packages/demo-1.dist-info/direct_url.json", "never-read")
    before = sorted(root.rglob("*"))
    output = tmp_path / "report.json"
    original_open = Path.open

    def prohibited(*args, **kwargs):
        pytest.fail("Inventory executed a program or resolver")

    def guarded_open(path, mode="r", *args, **kwargs):
        if any(flag in mode for flag in "wax+"):
            assert Path(str(path).removeprefix("\\\\?\\")) == output
        assert path.name not in {".npmrc", "direct_url.json"}
        return original_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", prohibited)
    monkeypatch.setattr(os, "system", prohibited)
    monkeypatch.setattr(apps_plan, "resolve", prohibited)
    monkeypatch.setattr(Path, "open", guarded_open)
    assert inventory(root, "--json", "--write-report", str(output))["exit_code"] == 0
    assert capsys.readouterr().out == ""
    assert sorted(root.rglob("*")) == before
    assert "never-export" not in output.read_text(encoding="utf-8")
    assert inventory(root, "--json", "--write-report", str(output))["exit_code"] != 0


def test_dispatcher_inventory_with_startup_guards_and_long_path(tmp_path):
    import subprocess
    import sys

    root = tmp_path / "installation"
    output = tmp_path / "report.json"
    outside = put(tmp_path, "outside/hidden.exe").parent
    root.mkdir()
    link = root / "linked"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(link), str(outside)],
                       check=True, capture_output=True)
    native = Path("\\\\?\\" + str(root)) if os.name == "nt" else root
    long_path = "/".join(["nested" * 10] * 6 + ["café.gguf"])
    put(native, long_path)
    put(root, "_sys/env/nodejs/npm-global/node_modules/demo/package.json", '{"name":"demo","version":"1"}')
    guard = r"""
import os, runpy, sys
from pathlib import Path
dispatcher, root, report = sys.argv[1:]
def protect(event, args):
    if event in {"subprocess.Popen", "os.system", "socket.connect", "os.mkdir",
                 "os.remove", "os.rename", "os.rmdir"}:
        raise AssertionError(event)
    if event in {"open", "os.scandir", "os.listdir"} and isinstance(args[0], (str, bytes)):
        path = Path(os.fsdecode(args[0]).removeprefix("\\\\?\\"))
        assert "linked" not in path.parts and "outside" not in path.parts
        if path.is_relative_to(root):
            assert path.suffix != ".py"
        if event == "open" and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT):
            assert path == Path(report)
sys.addaudithook(protect)
sys.path.insert(0, str(Path(dispatcher).parent))
sys.argv = [dispatcher, "apps", "inventory", "--root", root, "--json", "--write-report", report]
runpy.run_path(dispatcher, run_name="__main__")
"""
    result = subprocess.run([sys.executable, "-B", "-c", guard, str(ROOT / "core/dispatcher.py"),
                             str(root), str(output)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    install = json.loads(output.read_text(encoding="utf-8"))["installations"][0]
    assert any(row["path"] == long_path for row in install["components"])
    assert any(row["path"] == "linked" for row in install["limits"])
    prefix = next(row for row in install["environments"] if row["role"] == "global prefix")
    assert prefix["eligibility"] == "held" and prefix["actions"] == ["inspect"]


@pytest.mark.skipif(os.name != "nt", reason="Windows batch launcher")
def test_inventory_through_disposable_launcher(tmp_path):
    import shutil
    import subprocess
    import sys

    engine = tmp_path / "engine"
    root = tmp_path / "target"
    output = tmp_path / "report.json"
    runtime = engine / "_sys/env/python"
    runtime.mkdir(parents=True)
    shutil.copyfile(ROOT.parent / "engram.cmd", engine / "engram.cmd")
    shutil.copyfile(ROOT / "dispatch.json", engine / "_sys/dispatch.json")
    shutil.copytree(ROOT / "core", engine / "_sys/core",
                    ignore=shutil.ignore_patterns("__pycache__"))
    base = Path(sys.base_prefix)
    executable = Path(sys._base_executable)
    shutil.copyfile(executable, runtime / "python.exe")
    for dll in executable.parent.glob("*.dll"):
        shutil.copyfile(dll, runtime / dll.name)
    version = f"python{sys.version_info.major}{sys.version_info.minor}"
    paths = [runtime, base / (version + ".zip"), base / "Lib", base / "DLLs", base]
    put(runtime, version + "._pth", "\n".join(str(path) for path in paths) + "\nimport site\n")
    long_prefix = "\\\\?\\"
    put(runtime, "sitecustomize.py", f"""
import os
import sys
from pathlib import Path
root = Path({str(root)!r})
report = Path({str(output)!r})
def guard(event, args):
    if event in {{"subprocess.Popen", "_winapi.CreateProcess", "os.system", "socket.connect",
                  "os.mkdir", "os.remove", "os.rename", "os.rmdir"}}:
        raise AssertionError(event)
    if event == "open" and isinstance(args[0], (str, bytes)):
        path = Path(os.fsdecode(args[0]).removeprefix({long_prefix!r}))
        if path.is_relative_to(root):
            assert path.suffix != ".py"
        if args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT):
            assert path == report
sys.addaudithook(guard)
print("Engine startup guard active", file=sys.stderr)
""")
    canary = "from pathlib import Path\nPath(__file__).with_suffix('.ran').touch()\n"
    put(root, "sitecustomize.py", canary)
    site = "_sys/env/venv/Lib/site-packages"
    put(root, f"{site}/target_canary.py", canary)
    put(root, f"{site}/startup.pth", "import target_canary\n")
    put(root, f"{site}/demo-1.dist-info/METADATA", "Name: demo\nVersion: 1\n")
    put(root, "_sys/env/venv/pyvenv.cfg")
    put(root, "_sys/data/state/python-registry.json", "{")
    put(root, "_sys/data/state/apps/active.json", "{")
    put(root, "_sys/env/nodejs/NPM-GLOBAL/node_modules/peer/package.json", '{"name":"peer","version":"1"}')
    put(root, "_sys/defaults/tool-catalog.v1.json",
        '{"tools":[{"tool_id":"peer","install":{"mechanism":"npm_peer"},"source":{"discovery_id":"peer"}}]}')
    put(root, "_sys/tools/PEER/.install_manifest.json", "{")
    before = {path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()}
    result = subprocess.run(["cmd", "/d", "/c", r".\engram.cmd", "apps", "inventory", "--root", str(root),
                             "--json", "--write-report", str(output)], cwd=engine, capture_output=True,
                            text=True, timeout=30, env={**os.environ, "PYTHONPATH": str(root)})
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stderr.strip() == "Engine startup guard active"
    assert {path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()} == before
    report = json.loads(output.read_text(encoding="utf-8"))["installations"][0]
    env = next(row for row in report["environments"] if row["path"] == "_sys/env/venv")
    assert env["eligibility"] == "held" and env["actions"] == ["inspect"]
    assert "interpreter" in env["reason"].lower()
    assert any(row["reason"] == "Python registry malformed" for row in report["limits"])
    assert "Active app owner record malformed" in env["reason"]
    prefix = next(row for row in report["environments"] if row["path"] == "_sys/env/nodejs/NPM-GLOBAL")
    assert prefix["candidate"] == "first" and prefix["eligibility"] == "held"
    assert "Provisioner npm peer receipt malformed" in prefix["reason"]


def test_user_npm_prefix_lists_provisioner_peers_under_current_owner(tmp_path, capsys):
    root = tmp_path / "installation"
    prefix = "_sys/env/nodejs/npm-global"
    for name in ("@example/peer", "@example/unverified", "user-tool"):
        put(root, f"{prefix}/node_modules/{name}/package.json", json.dumps({"name": name, "version": "1"}))
    put(root, "_sys/defaults/tool-catalog.v1.json", json.dumps({"tools": [
        {"tool_id": tool, "install": {"mechanism": "npm_peer"},
         "source": {"discovery_id": f"@example/{tool}"}}
        for tool in ("peer", "unverified")
    ]}))
    put(root, "_sys/tools/peer/.install_manifest.json", json.dumps({
        "tool": "peer", "url": "npm:@example/peer", "declared_version": "1",
    }))
    assert inventory(root, "--json")["exit_code"] == 0
    report = json.loads(capsys.readouterr().out)["installations"][0]
    user_prefix = next(row for row in report["environments"] if row["path"] == prefix)
    assert (user_prefix["eligibility"], user_prefix["package_count"]) == ("held", 3)
    assert user_prefix["actions"] == ["inspect"]
    assert "missing" in user_prefix["reason"]
    packages = {row["name"]: row for row in report["components"] if row["role"] == "package"}
    assert packages["@example/peer"]["owner"] == "provisioner:peer"
    assert packages["@example/unverified"]["owner"] == "unknown"
    assert packages["user-tool"]["owner"] == "user npm"
    assert packages["@example/peer"]["reason"] != packages["user-tool"]["reason"]


@pytest.mark.parametrize("record,content,status", [
    ("catalog", None, "missing"),
    ("catalog", "{", "malformed"),
    ("catalog", "unreadable", "unreadable"),
    ("receipt", '{"tool":"peer","url":"npm:peer"}', "malformed"),
    ("receipt", '{"tool":"peer","url":"npm:other","declared_version":"1"}', "conflicting"),
])
def test_npm_owner_evidence_holds_takeover(tmp_path, monkeypatch, capsys, record, content, status):
    prefix = "_sys/env/nodejs/npm-global"
    put(tmp_path, f"{prefix}/node_modules/peer/package.json", '{"name":"peer","version":"1"}')
    catalog = "_sys/defaults/tool-catalog.v1.json"
    receipt = "_sys/tools/peer/.install_manifest.json"
    data = {
        "catalog": (catalog, '{"tools":[{"tool_id":"peer","install":{"mechanism":"npm_peer"},'
                             '"source":{"discovery_id":"peer"}}]}'),
        "receipt": (receipt, '{"tool":"peer","url":"npm:peer","declared_version":"1"}'),
    }
    for key, (path, value) in data.items():
        value = content if key == record else value
        if value is not None:
            put(tmp_path, path, value)
    original_open = Path.open

    def guarded_open(path, *args, **kwargs):
        if content == "unreadable" and path.name == "tool-catalog.v1.json":
            raise PermissionError(13, "denied")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded_open)
    assert inventory(tmp_path, "--json")["exit_code"] == 0
    install = json.loads(capsys.readouterr().out)["installations"][0]
    row = next(row for row in install["environments"] if row["path"] == prefix)
    assert row["eligibility"] == "held" and row["actions"] == ["inspect"]
    assert status in row["reason"]
    assert any(status in limit["reason"] for limit in install["limits"])
    assert next(row for row in install["components"] if row["role"] == "package")["owner"] == "unknown"


def test_unconfirmed_packages_and_invalid_owner_records(tmp_path, capsys):
    for path, content in {
        "project/node_modules/empty/README.md": "",
        "project/node_modules/demo/package.json": '{"name":"demo","version":"1"}',
        "project/node_modules/demo/node_modules/demo/package.json": '{"name":"demo","version":"2"}',
        "project/venv/pyvenv.cfg": "",
        "project/venv/Lib/site-packages/guess-1.dist-info/METADATA": "broken\n",
        "project/venv/Lib/site-packages/demo-1.dist-info/METADATA": "Name: demo\nVersion: 2\n",
        "_sys/data/state/python-registry.json": '{"builds":{"bad":{"executable_rel":"project/demo.exe"}}}',
        "_sys/project/demo.exe": "",
        "_sys/tools/demo/demo.exe": "",
        "_sys/tools/demo/.install_manifest.json": '{"tool":"different","declared_version":"1"}',
    }.items():
        put(tmp_path, path, content)
    assert inventory(tmp_path, "--json")["exit_code"] == 0
    install = json.loads(capsys.readouterr().out)["installations"][0]
    rows = {row["path"]: row for row in install["environments"]}
    assert (rows["project"]["package_count"], rows["project"]["unconfirmed_package_count"]) == (2, 1)
    assert (rows["project/venv"]["package_count"], rows["project/venv"]["unconfirmed_package_count"]) == (0, 2)
    assert "_sys/project" not in rows
    assert any("Python registry" in row["reason"] for row in install["limits"])
    assert any("conflict" in row["reason"] for row in install["components"] if row["role"] == "package")
    assert next(row for row in install["components"] if row["path"] == "_sys/tools/demo/demo.exe")["owner"] == "unknown"


def test_site_layout_and_manager_records(tmp_path, capsys):
    site = "_sys/env/venv/Lib/site-packages"
    for path, content in {
        "_sys/env/venv/pyvenv.cfg": "home = python\n",
        "_sys/env/venv/Scripts/python.exe": "",
        f"{site}/example-1.0.post1.dist-info/METADATA": "Name: example\nVersion: 1.0-1\n",
        f"{site}/example/private/session/visible.gguf": "",
        f"{site}/startup.pth": "import target_canary",
        f"{site}/archived-1.egg": "unverified archive",
        "models/checkpoint.pth": "",
        "session/private.gguf": "",
        "broken/pipx_metadata.json": "{",
        "unverified/uv-receipt.toml": 'name = "other"',
        "tools/example/pipx_metadata.json": '{"main_package":{"package":"example","package_version":"1"}}',
        "tools/second/uv-receipt.toml": '[tool]\nrequirements = [{ name = "second" }]\nentrypoints = []',
    }.items():
        put(tmp_path, path, content)
    assert inventory(tmp_path, "--json")["exit_code"] == 0
    rows = json.loads(capsys.readouterr().out)["installations"][0]
    components = {row["path"]: row for row in rows["components"]}
    assert components[f"{site}/startup.pth"]["role"] == "Python startup file"
    assert components["models/checkpoint.pth"]["role"] == "model"
    assert components[f"{site}/archived-1.egg"]["identity"] == "inferred"
    assert components[f"{site}/example-1.0.post1.dist-info"]["identity"] == "confirmed"
    assert components[f"{site}/example-1.0.post1.dist-info"]["version"] == "1.0-1"
    assert f"{site}/example/private/session/visible.gguf" in components
    assert "session/private.gguf" not in components
    envs = {row["path"]: row for row in rows["environments"]}
    assert envs["_sys/env/venv"]["eligibility"] == "first"
    assert envs["broken"]["owner"] == envs["unverified"]["owner"] == "unknown"
    assert envs["tools/example"]["owner"] == "pipx"
    assert envs["tools/second"]["owner"] == "uv"
    assert {row["path"] for row in rows["limits"]} >= {"broken/pipx_metadata.json", "unverified/uv-receipt.toml"}
    assert inventory(tmp_path)["exit_code"] == 0
    summary = capsys.readouterr().out
    assert "Known owners" in summary and "Unknown owners" in summary
    assert "tools/example | pipx managed tool environment | 0 packages | pipx | Retain" in summary
    assert "broken | pipx managed tool candidate | 0 packages | unknown | Inspect" in summary


@pytest.mark.parametrize("blocked,eligible", [
    ("_sys/env/venv/Lib/site-packages/demo/private", True),
    ("_sys/data/temp/unrelated", True),
    ("_sys/env/venv/Lib/site-packages/demo-1.dist-info", False),
    ("_sys/env/venv/Lib/site-packages", False),
    ("_sys/data/state/python-registry.json", False),
    ("_sys/data/state/apps/active.json", False),
    ("_sys/env/venv/Scripts", False),
    ("_sys/env/venv/pyvenv.cfg", False),
])
def test_venv_checks_only_required_records(tmp_path, monkeypatch, capsys, blocked, eligible):
    for path, content in {
        "_sys/env/venv/pyvenv.cfg": "home = python\n",
        "_sys/env/venv/Scripts/python.exe": "",
        "_sys/env/venv/Lib/site-packages/demo/private/payload.gguf": "",
        "_sys/env/venv/Lib/site-packages/demo-1.dist-info/METADATA": "Name: demo\nVersion: 1\n",
        "_sys/data/temp/unrelated/payload.gguf": "",
    }.items():
        put(tmp_path, path, content)
    if blocked.endswith(".json"):
        put(tmp_path, blocked, "{")
    elif blocked.endswith("pyvenv.cfg"):
        put(tmp_path, blocked)
    scandir = os.scandir

    def scan(path):
        if Path(path).as_posix().endswith("/" + blocked):
            raise PermissionError(13, "denied")
        return scandir(path)

    monkeypatch.setattr(os, "scandir", scan)
    assert inventory(tmp_path, "--json")["exit_code"] == 0
    install = json.loads(capsys.readouterr().out)["installations"][0]
    env = next(row for row in install["environments"] if row["path"] == "_sys/env/venv")
    assert env["eligibility"] == ("first" if eligible else "held")
    assert any(row["path"] == blocked for row in install["limits"])


def test_npm_package_eligibility_is_independent_of_version_drift_and_unconfirmed_folders(tmp_path, capsys):
    prefix = "_sys/env/nodejs/NPM-GLOBAL" if os.name == "nt" else "_sys/env/nodejs/npm-global"
    for path, content in {
        "_sys/defaults/tool-catalog.v1.json": (
            '{"tools":[{"tool_id":"peer","install":{"mechanism":"npm_peer"},"source":{"discovery_id":"peer"}}]}'
        ),
        "_sys/tools/PEER/.install_manifest.json" if os.name == "nt" else "_sys/tools/peer/.install_manifest.json":
            '{"tool":"peer","url":"npm:peer","declared_version":"1"}',
        f"{prefix}/node_modules/peer/package.json": '{"name":"peer","version":"2"}',
        f"{prefix}/node_modules/user-tool/package.json": '{"name":"user-tool","version":"1"}',
        f"{prefix}/node_modules/peer/node_modules/empty/file.txt": "",
        f"{prefix}/node_modules/empty/file.txt": "",
    }.items():
        put(tmp_path, path, content)
    assert inventory(tmp_path, "--json")["exit_code"] == 0
    install = json.loads(capsys.readouterr().out)["installations"][0]
    env = next(row for row in install["environments"] if row["path"] == prefix)
    assert (env["candidate"], env["eligibility"], env["unconfirmed_package_count"]) == ("first", "first", 2)
    packages = {row["path"]: row for row in install["components"] if row["role"] == "package"}
    peer = packages[f"{prefix}/node_modules/peer"]
    assert peer["owner"] == "provisioner:peer"
    assert "version changed since the receipt" in peer["reason"].lower()
    assert packages[f"{prefix}/node_modules/user-tool"]["owner"] == "user npm"
    assert "takeover" in packages[f"{prefix}/node_modules/empty"]["reason"].lower()
    assert inventory(tmp_path)["exit_code"] == 0
    assert f"{prefix}/node_modules/empty | Unconfirmed top-level package" in capsys.readouterr().out
    put(tmp_path, "_sys/tools/peer/.install_manifest.json", "{")
    assert inventory(tmp_path, "--json")["exit_code"] == 0
    install = json.loads(capsys.readouterr().out)["installations"][0]
    env = next(row for row in install["environments"] if row["path"] == prefix)
    assert env["candidate"] == "first" and env["eligibility"] == "held"
    assert "receipt malformed" in env["reason"].lower()
    assert next(row for row in install["components"] if row["role"] == "package"
                and row["name"] == "peer")["owner"] == "unknown"


@pytest.mark.parametrize("record,status", [
    ("pipx_metadata.json", "valid"),
    ("_sys/data/state/python-registry.json", "missing"),
    (".install_manifest.json", "unreadable"),
    ("Lib/site-packages/demo-1.egg/EGG-INFO/PKG-INFO", "unreadable"),
])
def test_venv_verdict_uses_discovered_records(tmp_path, monkeypatch, capsys, record, status):
    venv = "_sys/env/venv"
    put(tmp_path, f"{venv}/pyvenv.cfg", "home = python\n")
    put(tmp_path, f"{venv}/Scripts/python.exe")
    put(tmp_path, f"{venv}/Lib/site-packages/demo-1.dist-info/METADATA", "Name: demo\nVersion: 1\n")
    path = record if record.startswith("_sys/") else f"{venv}/{record}"
    put(tmp_path, path, {
        "valid": '{"main_package":{"package":"demo","package_version":"1"}}',
        "missing": '{"schema_version":"1.0","revision":1,"installation_id":"demo","default_binding":"legacy-default",'
                   '"external_refs":[],"vendor_exceptions":[],"rollback_refs":[],"series":{},'
                   '"builds":{},"bindings":{},"environments":{}}',
        "unreadable": "Name: demo\nVersion: 1\n",
    }[status])
    original_scan = os.scandir
    original_lstat = Path.lstat

    class DeniedEntry:
        def __init__(self, entry):
            self.entry = entry

        def __getattr__(self, name):
            return getattr(self.entry, name)

        def stat(self, *args, **kwargs):
            raise PermissionError(13, "denied")

    @contextmanager
    def denied_scan(target):
        with original_scan(target) as entries:
            yield (DeniedEntry(entry) if Path(entry.path).as_posix().endswith("/" + path)
                   else entry for entry in entries)

    def denied_lstat(target, *args, **kwargs):
        if target.as_posix().endswith("/" + path):
            raise PermissionError(13, "denied")
        return original_lstat(target, *args, **kwargs)

    if status == "unreadable":
        monkeypatch.setattr(os, "scandir", denied_scan)
        monkeypatch.setattr(Path, "lstat", denied_lstat)
    assert inventory(tmp_path, "--json")["exit_code"] == 0
    install = json.loads(capsys.readouterr().out)["installations"][0]
    rows = [row for row in install["environments"] if row["path"] == venv]
    if status == "valid":
        assert all(row["owner"] == "pipx" and row["candidate"] is None for row in rows)
        assert any(row["manager"] == "pipx" for row in rows)
    else:
        row, = rows
        assert row["eligibility"] == "held"
        assert status in row["reason"]
        expected = "_sys/data/state/env.manifest.json" if status == "missing" else path
        assert any(limit["path"] == expected and status in limit["reason"] for limit in install["limits"])


def test_unreadable_npm_manifest_is_local_without_peer_evidence(tmp_path, monkeypatch, capsys):
    prefix = "_sys/env/nodejs/npm-global"
    ordinary = f"{prefix}/node_modules/ordinary/package.json"
    put(tmp_path, "_sys/defaults/tool-catalog.v1.json", '{"tools":[]}')
    put(tmp_path, f"{prefix}/node_modules/confirmed/package.json", '{"name":"confirmed","version":"1"}')
    put(tmp_path, ordinary, '{"name":"ordinary","version":"1"}')
    original_open = Path.open

    def denied_open(path, *args, **kwargs):
        if path.as_posix().endswith("/" + ordinary):
            raise PermissionError(13, "denied")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", denied_open)
    assert inventory(tmp_path, "--json")["exit_code"] == 0
    install = json.loads(capsys.readouterr().out)["installations"][0]
    row = next(row for row in install["environments"] if row["path"] == prefix)
    assert row["eligibility"] == "first"
    assert any(limit["path"] == ordinary and "unreadable" in limit["reason"] for limit in install["limits"])
    assert inventory(tmp_path)["exit_code"] == 0
    assert f"{ordinary.rpartition('/')[0]} | Unconfirmed top-level package" in capsys.readouterr().out
    put(tmp_path, "_sys/defaults/tool-catalog.v1.json",
        '{"tools":[{"tool_id":"ordinary","install":{"mechanism":"npm_peer"},'
        '"source":{"discovery_id":"ordinary"}}]}')
    assert inventory(tmp_path, "--json")["exit_code"] == 0
    install = json.loads(capsys.readouterr().out)["installations"][0]
    assert next(row for row in install["environments"] if row["path"] == prefix)["eligibility"] == "held"


def test_numeric_pip_local_versions_compare_by_value(tmp_path, capsys):
    pkg = "venv/Lib/site-packages/demo-1.0+1.dist-info"
    put(tmp_path, f"{pkg}/METADATA", "Name: demo\nVersion: 1.0+001\n")
    assert inventory(tmp_path, "--json")["exit_code"] == 0
    install = json.loads(capsys.readouterr().out)["installations"][0]
    row = next(row for row in install["components"] if row["path"] == pkg)
    assert (row["identity"], row["version"]) == ("confirmed", "1.0+001")


def test_T001_shared_payload():
    row = {
        "id": "demo",
        "pin": "1",
        "origin": "file.zip",
        "integrity": "sha256:" + "a" * 64,
    }
    items = catalog.normalize([dict(row, source="a"), dict(row, source="b")])
    assert list(items) == ["demo"]
    assert items["demo"][0]["sources"] == ["a", "b"]


def test_T001_public_projection():
    c = catalog.load(ROOT)
    assert len(c["items"]) == 52
    assert (
        sum(len(v["sources"]) for a in c["items"].values() for v in a["variants"]) == 61
    )
    assert c["items"]["sqlite"]["variants"][0]["integrity"].startswith("sha3_256:")
    assert c["items"]["agy"]["variants"][0]["integrity"].startswith("sha512:")


@pytest.mark.parametrize("bad", ["../name", "CON", "a/b", "Demo", "", "NUL.txt"])
def test_T002_invalid_identity(bad):
    with pytest.raises(ValueError):
        catalog.normalize(
            [{"id": bad, "source": "a", "pin": "1", "origin": "f", "integrity": ""}]
        )


def test_T004_legacy_profiles():
    import json
    from zipfile import ZipFile

    from core import apps_plan

    c = catalog.load(ROOT)

    with ZipFile(ROOT.parent / "packs/recovery/portakit.zip") as archive:
        source = json.loads(archive.read("toolsets.json"))
    groups = {item["id"]: set(item["tools"]) for item in source["categories"]}
    expected = dict(groups)
    for row in source["profiles"] + source["aliases"]:
        expected[row["id"]] = set(row.get("tools", [])).union(*(groups[k] for k in row["categories"]))
    assert len(expected) == 28
    assert {k: set(v) for k, v in c["profiles"].items()} == {"pk." + k: v for k, v in expected.items()}
    for key, members in expected.items():
        plan = apps_plan.resolve(c, apps_plan.intent(["pk." + key], offline=True), {})
        ids = [action["id"] for action in plan["actions"]]
        prerequisites = {"winps"} if "aegis" in members else set()
        assert set(ids) == members | prerequisites, key
        if "7zip" in members:
            assert ids.index("7zr") < ids.index("7zip")
    assert len(c["profiles"]["pk.all-curated"]) == 20
    assert c["profiles"]["pk.nw"] == []
    assert "compareplus" not in c["profiles"]["pk.all-curated"]


def test_T008_variants():
    c = catalog.load(ROOT)
    assert {k for k, v in c["items"].items() if len(v["variants"]) > 1} == {
        "jq",
        "fd",
        "yq",
    }
    assert "gnu" in c["items"]["fd"]["variants"][0]["origin"]
    assert "msvc" in c["items"]["fd"]["variants"][1]["origin"]


def test_T012_changed_digest():
    row = {
        "id": "demo",
        "pin": "1",
        "origin": "file.zip",
        "source": "a",
        "integrity": "a",
    }
    with pytest.raises(ValueError, match="conflicting"):
        catalog.normalize([row, dict(row, source="b", integrity="b")])


def test_T003_reconcile_override(tmp_path):
    import json
    import shutil

    from core import apps_plan

    shutil.copytree(ROOT / "defaults", tmp_path / "defaults")
    raw = catalog.read(tmp_path / "defaults/runtimes.json")
    original = raw["tools"]["jq"]["version"]
    raw["tools"]["jq"]["version"] = "fixture-pin"
    (tmp_path / "runtimes.json").write_text(json.dumps(raw))
    c = catalog.load(tmp_path)
    row = apps_plan.resolve(c, apps_plan.intent(["jq"], operation="update"), {})[
        "actions"
    ][0]
    assert row["operation"] == "guide"
    assert "fixture-pin" in row["variant"]
    assert original in row["reason"] and "override" in row["reason"]


def test_T007_alias_case_collision(tmp_path):
    import json
    import shutil

    shutil.copytree(ROOT / "defaults", tmp_path / "defaults")
    data = catalog.read(tmp_path / "defaults/tool-catalog.v1.json")
    data["tools"][1]["aliases"].append("CC")
    (tmp_path / "tool-catalog.v1.json").write_text(json.dumps(data))
    with pytest.raises(ValueError, match="ambiguous alias"):
        catalog.load(tmp_path)


def test_T008_six_shared_variants():
    c = catalog.load(ROOT)
    twins = {k for k, v in c["items"].items() if len(v["variants"][0]["sources"]) == 2}
    assert twins == {"ripgrep", "bat", "delta", "fzf", "sd", "hyperfine"}
    for key in twins:
        variants = c["items"][key]["variants"]
        assert len(variants) == 1 and set(variants[0]["sources"]) == {
            "Engram",
            "portakit",
        }


def test_T012_same_variant_reject_changed_mirror():
    row = {
        "id": "demo",
        "source": "test",
        "origin": "one",
        "pin": "1",
        "format": "zip",
        "integrity": "sha256:" + "1" * 64,
    }
    with pytest.raises(ValueError, match="conflicting"):
        catalog.normalize(
            [row, dict(row, origin="two", integrity="sha256:" + "2" * 64)]
        )


def test_T002_orphan_record(tmp_path):
    import json
    import shutil

    shutil.copytree(ROOT / "defaults", tmp_path / "defaults")
    path = tmp_path / "defaults/apps.json"
    data = catalog.read(path)
    data["records"].append(dict(data["records"][0], id="unmapped-item"))
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="unmapped-item"):
        catalog.load(tmp_path)
