import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

from core import apps_cli, provisioner


def put(root, path, data):
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8", newline="")


def package(prefix, path, name, **fields):
    put(prefix, f"node_modules/{path}/package.json", {"name": name, "version": "1.2.3", **fields})


def assert_text_rows(result, output):
    assert result["update_guidance"] in output
    for field in ("declarations", "packages", "launchers", "bindings", "leftovers", "obstructions"):
        rows = result[field]
        if not rows:
            assert f"{field.capitalize()}: none" in output
            continue
        section = output.split(f"\n{field.capitalize()}:\n", 1)[1].splitlines()
        columns = [label.replace(" ", "_") for label in section[0].strip().split(" | ")]
        assert {key for row in rows for key in row} <= set(columns)
        assert section[1:1 + len(rows)] == [
            "  " + " | ".join("-" if row.get(key) is None else str(row[key]) for key in columns) for row in rows
        ]


def test_npm_preview_bin_forms_and_actual_spelling(tmp_path, capsys):
    prefix = provisioner.npm_global_dir(tmp_path)
    put(tmp_path, "tool-catalog.v1.json", {"tools": [{"tool_id": "demo",
        "source": {"discovery_id": "@scope/demo"}, "install": {"mechanism": "npm_peer", "bin": "demo.cmd"}}]})
    put(prefix, "NODE_MODULES/@Scope/Demo/Package.JSON", {
        "name": "@scope/demo", "version": "1.0.0", "bin": "./entry.js",
        "dependencies": {"LIST": "*", "blocked": "*", "Child": "*"},
    })
    put(prefix, "NODE_MODULES/@Scope/Demo/Entry.JS", "")
    put(prefix, "DEMO.CMD", "")
    put(prefix, "NODE_MODULES/List/package.json", {"name": "list", "version": "1.0.0",
        "bin": ["other/array.js", r"bin\array.js"]})
    put(prefix, "NODE_MODULES/List/Bin/Array.JS", "")
    put(prefix, "BIN/ARRAY.JS.PS1", "")
    put(prefix, "NODE_MODULES/BLOCKED", "")
    put(prefix, "NODE_MODULES/@Scope/Demo/Node_Modules/CHILD/package.json", {
        "name": "child", "version": "1.0.0", "bin": {r"discard\custom:ChildBin": "bin/../entry.js"},
    })
    put(prefix, "NODE_MODULES/@Scope/Demo/Node_Modules/CHILD/entry.js", "")
    put(prefix, "NODE_MODULES/@Scope/Demo/Node_Modules/.BIN/ChildBin", "")
    assert apps_cli._main(tmp_path, ["environment", "preview", "npm", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    rows = {row["path"]: row for row in result["launchers"]}
    for launcher, target in {
        "DEMO.CMD": "NODE_MODULES/@Scope/Demo/Entry.JS",
        "NODE_MODULES/@Scope/Demo/Node_Modules/.BIN/ChildBin":
            "NODE_MODULES/@Scope/Demo/Node_Modules/CHILD/entry.js",
    }.items():
        assert rows[launcher]["status"] == "present"
        assert rows[launcher]["targets"] == {target: "present"}
    assert rows["array.js.ps1"]["status"] == "missing"
    assert rows["array.js.ps1"]["targets"] == {"NODE_MODULES/List/Bin/Array.JS": "present"}
    assert rows["DEMO.CMD"]["catalog_declared"]
    assert {row["name"]: row["target"] for row in result["bindings"]} == {
        "LIST": "NODE_MODULES/List", "blocked": "NODE_MODULES/BLOCKED",
        "Child": "NODE_MODULES/@Scope/Demo/Node_Modules/CHILD",
    }
    assert {row["path"] for row in result["leftovers"]} == {"NODE_MODULES/BLOCKED", "BIN/ARRAY.JS.PS1"}


def test_npm_preview_cli(tmp_path, capsys, monkeypatch):
    prefix = provisioner.npm_global_dir(tmp_path)
    put(tmp_path, "defaults/tool-catalog.v1.json", {"tools": [{"tool_id": "example",
        "version": "2.0.0", "source": {"discovery_id": "@fixture/example"},
        "install": {"mechanism": "npm_peer", "bin": "example.cmd"}}]})
    package(prefix, "@fixture/example", "@fixture/example", bin={"example": "bin/entry.js"},
            dependencies={"helper": "^1", "local": "1"}, optionalDependencies={"future": "*"},
            peerDependencies={"shared": "^2"}, peerDependenciesMeta={"shared": {"optional": True}})
    package(prefix, "@fixture/example/node_modules/local", "local")
    package(prefix, "helper", "helper", bin={"example": "missing.js", "unused": "unused.js"})
    put(prefix, "node_modules/@fixture/example/bin/entry.js", "// fixture")
    put(prefix, "example.cmd", "")
    put(prefix, "example.ps1", "")
    put(prefix, "extra", "")
    (prefix / "node_modules/.orphan").mkdir()
    (prefix / "node_modules/@fixture/example/node_modules/.old").mkdir()
    (prefix / "node_modules/odd folder").mkdir()
    put(prefix, "node_modules/unreadable/package.json", "{}")
    original = Path.open

    def open_file(path, *args, **kwargs):
        if path.parent.name == "unreadable":
            raise PermissionError("fixture")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_file)
    assert apps_cli._main(tmp_path, ["environment", "preview", "npm", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    packages = {row["path"]: row for row in result["packages"]}
    example = packages["node_modules/@fixture/example"]
    assert example["version"] == "1.2.3" and example["catalog"]["pin"] == "2.0.0"
    assert packages["node_modules/helper"]["catalog"] is None
    assert packages["node_modules/@fixture/example/node_modules/local"]["root"] == example["path"]
    edges = {row["name"]: row for row in result["bindings"]}
    assert edges["helper"]["target"] == "node_modules/helper"
    assert edges["helper"]["cross_root"] and not edges["local"]["cross_root"]
    assert edges["local"]["target"].endswith("/node_modules/local")
    assert edges["future"]["target"] is None and edges["future"]["kind"] == "optional"
    assert edges["shared"]["target"] is None and edges["shared"]["kind"] == "optional peer"
    launchers = {row["path"]: row for row in result["launchers"]}
    targets = {"node_modules/@fixture/example/bin/entry.js": "present", "node_modules/helper/missing.js": "missing"}
    assert launchers["example.cmd"]["targets"] == launchers["example.ps1"]["targets"] == targets
    assert launchers["example.cmd"]["catalog_declared"]
    assert launchers["example.cmd"]["packages"] == ["node_modules/@fixture/example", "node_modules/helper"]
    assert launchers["example.ps1"]["status"] == "present"
    assert launchers["unused"]["status"] == "missing"
    assert {row["path"] for row in result["leftovers"]} >= {
        "node_modules/.orphan", "node_modules/@fixture/example/node_modules/.old", "extra"}
    assert {row["path"] for row in result["obstructions"]} >= {
        "node_modules/unreadable/package.json", "node_modules/odd folder", "example"}
    package(prefix, "future", "future")
    package(prefix, "shared", "shared")
    assert apps_cli._main(tmp_path, ["environment", "preview", "npm", "--json"]) == 0
    changed = json.loads(capsys.readouterr().out)
    assert next(row for row in changed["bindings"] if row["name"] == "future")["target"] == "node_modules/future"
    assert next(row for row in changed["bindings"] if row["name"] == "shared")["target"] == "node_modules/shared"
    assert apps_cli._main(tmp_path, ["environment", "preview", "npm"]) == 0
    output = capsys.readouterr().out
    assert all(item in output for item in ("@fixture/example", "odd folder", "No supported catalog updater", "not available"))
    assert output.count("Whether they work is untested.") == 1
    assert_text_rows(changed, output)
    with pytest.raises(SystemExit, match="0"):
        apps_cli._main(tmp_path, ["environment", "preview", "npm", "--help"])
    assert "Whether they work is untested." in " ".join(capsys.readouterr().out.split())
    with pytest.raises(SystemExit, match="2"):
        apps_cli._main(tmp_path, ["environment", "preview", "npm", "--write-plan", "plan.json"])


def test_npm_preview_no_side_effects(tmp_path):
    prefix = provisioner.npm_global_dir(tmp_path)
    package(prefix, "demo", "demo")
    sys_dir = Path(__file__).resolve().parents[2]
    put(tmp_path, "dispatch.json", (sys_dir / "dispatch.json").read_text(encoding="utf-8"))
    outside = tmp_path / "outside"
    outside.mkdir()
    link = prefix / "node_modules/linked"
    if os.name == "nt":
        subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(link), str(outside)],
                       check=True, capture_output=True)
    else:
        link.symlink_to(outside, target_is_directory=True)
    guard = r"""
import json, os, sys
from pathlib import Path
from core import dispatcher

def protect(event, args):
    if event.startswith(("socket.", "os.exec", "os.spawn")) or event in {
        "subprocess.Popen", "_winapi.CreateProcess", "os.system", "os.mkdir", "os.remove", "os.rename", "os.rmdir"
    }:
        raise AssertionError(event)
    if event in {"open", "os.scandir", "os.listdir"} and isinstance(args[0], (str, bytes)):
        assert not {"outside", "linked"}.intersection(Path(os.fsdecode(args[0])).parts)
        if event == "open":
            assert not args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)

sys.addaudithook(protect)
dispatcher.sys_dir = Path(sys.argv[1])
raise SystemExit(dispatcher.main(["engram", "apps", "environment", "preview", "npm", *sys.argv[2:]]))
"""
    command = [sys.executable, "-B", "-c", guard, str(tmp_path)]
    result = subprocess.run([*command, "--json"],
                            cwd=sys_dir, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    body = json.loads(result.stdout)
    assert [row["name"] for row in body["packages"]] == ["demo"]
    assert any(row["path"] == "node_modules/linked" for row in body["obstructions"])
    result = subprocess.run(command, cwd=sys_dir, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert_text_rows(body, result.stdout)


def test_npm_preview_thousand_packages(tmp_path, capsys, monkeypatch):
    prefix = provisioner.npm_global_dir(tmp_path)
    count = 1000
    for index in range(count):
        name = f"package-{index:04}"
        package(prefix, name, name, bin="entry.js")
        put(prefix, name + ".cmd", "arbitrary launcher contents")
    operations = Counter()
    open_file, lstat, scandir = Path.open, Path.lstat, os.scandir

    def count_open(path, *args, **kwargs):
        operations["open"] += 1
        return open_file(path, *args, **kwargs)

    def count_lstat(path, *args, **kwargs):
        operations["lstat"] += 1
        return lstat(path, *args, **kwargs)

    def count_scandir(path):
        operations["scandir"] += 1
        return scandir(path)

    monkeypatch.setattr(Path, "open", count_open)
    monkeypatch.setattr(Path, "lstat", count_lstat)
    monkeypatch.setattr(os, "scandir", count_scandir)
    assert apps_cli._main(tmp_path, ["environment", "preview", "npm", "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)["packages"]) == count
    assert operations["open"] == count
    assert operations["scandir"] == count + 2
    assert operations["lstat"] <= (len(prefix.parts) + 5) * (count + 1)


def test_npm_preview_launcher_presence_without_opening_files(tmp_path, capsys, monkeypatch):
    prefix = provisioner.npm_global_dir(tmp_path)
    package(prefix, "first", "first", bin={"shared": "entry.js"})
    package(prefix, "second", "second", bin={"SHARED": "missing.js", "other": "entry.js"})
    put(prefix, "node_modules/first/entry.js", "")
    (prefix / "SHARED.CMD").write_bytes(b"\xff")
    (prefix / "shared.ps1").mkdir()
    open_file = Path.open

    def metadata_only(path, *args, **kwargs):
        assert path.name == "package.json", path.name
        return open_file(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", metadata_only)
    assert apps_cli._main(tmp_path, ["environment", "preview", "npm", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    launchers = {row["path"]: row for row in result["launchers"]}
    assert launchers["SHARED.CMD"]["status"] == "present"
    assert launchers["SHARED.CMD"]["targets"] == {
        "node_modules/first/entry.js": "present", "node_modules/second/missing.js": "missing"}
    assert launchers["SHARED.CMD"]["packages"] == ["node_modules/first", "node_modules/second"]
    assert "target" not in launchers["SHARED.CMD"]
    assert launchers["shared.ps1"]["status"] == "missing"
    assert launchers["other.cmd"]["status"] == "missing"
    assert launchers["other.cmd"]["targets"] == {"node_modules/second/entry.js": "missing"}
    assert any(row["path"] == "SHARED.CMD" and row["reason"] == "Package launcher collision"
               for row in result["obstructions"])
    assert any(row["path"] == "shared.ps1" and row["reason"] == "Launcher path is occupied by a non-file entry"
               for row in result["obstructions"])


def test_npm_preview_residue_in_each_launcher_folder(tmp_path, capsys):
    prefix = provisioner.npm_global_dir(tmp_path)
    package(prefix, "demo", "demo")
    package(prefix, "demo/node_modules/child", "child", bin={"child": "entry.js"})
    nested = "node_modules/demo/node_modules/.BIN"
    expected = set()
    for folder in ("", "BIN/", nested + "/"):
        for name in (".hidden", "empty"):
            (prefix / (folder + name)).mkdir(parents=True)
            expected.add(folder + name)
        for name in ("notes.txt", "orphan.cmd", "program.exe"):
            put(prefix, folder + name, "arbitrary contents")
            expected.add(folder + name)
    put(prefix, nested + "/CHILD.CMD", "")
    assert apps_cli._main(tmp_path, ["environment", "preview", "npm", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert {row["path"] for row in result["leftovers"]} == expected
    assert any(row["path"] == nested + "/CHILD.CMD" and row["status"] == "present"
               for row in result["launchers"])


def test_npm_preview_alias_dependency_identity(tmp_path, capsys):
    prefix = provisioner.npm_global_dir(tmp_path)
    package(prefix, "demo", "demo", dependencies={
        "alias": "npm:@scope/actual@^1", "wrong": "npm:different@^1", "plain": "^1"})
    package(prefix, "demo/node_modules/alias", "@scope/actual")
    for name in ("plain", "wrong"):
        package(prefix, name, "actual")
    assert apps_cli._main(tmp_path, ["environment", "preview", "npm", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    edges = {row["name"]: row for row in result["bindings"]}
    assert edges["alias"]["target"] == "node_modules/demo/node_modules/alias"
    assert (edges["alias"]["identity"], edges["alias"]["version"]) == ("@scope/actual", "1.2.3")
    assert all((edges[name]["identity"], edges[name]["version"]) == ("unknown", None)
               for name in ("plain", "wrong"))
    alias = next(row for row in result["packages"] if row["path"] == edges["alias"]["target"])
    assert alias["identity"] == "alias"
    assert all(row["path"] != alias["path"] + "/package.json" for row in result["obstructions"])


def test_npm_preview_directories_bin(tmp_path, capsys):
    prefix = provisioner.npm_global_dir(tmp_path)
    package(prefix, "demo", "demo", directories={"bin": "./tools"})
    put(prefix, "node_modules/demo/tools/from-dir", "")
    put(prefix, "node_modules/demo/tools/another", "")
    put(prefix, "node_modules/demo/tools/nested/another", "")
    put(prefix, "node_modules/demo/tools/.hidden", "")
    put(prefix, "node_modules/demo/tools/.hidden-dir/ignored", "")
    package(prefix, "second", "second", bin={"from-dir": "entry.js"}, directories={"bin": "tools"})
    put(prefix, "node_modules/second/tools/ignored", "")
    for suffix in ("", ".cmd", ".ps1"):
        put(prefix, "from-dir" + suffix, "")

    assert apps_cli._main(tmp_path, ["environment", "preview", "npm", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    rows = {row["path"]: row for row in result["launchers"]}
    for suffix in ("", ".cmd", ".ps1"):
        path = "from-dir" + suffix
        assert rows[path]["status"] == "present"
        assert rows[path]["targets"] == {
            "node_modules/demo/tools/from-dir": "present", "node_modules/second/entry.js": "missing"}
        assert any(row["path"] == path and row["reason"] == "Package launcher collision"
                   for row in result["obstructions"])
    assert rows["another.cmd"]["targets"] == {"node_modules/demo/tools/nested/another": "present"}
    assert rows["nested.cmd"]["targets"] == {"node_modules/demo/tools/nested": "missing"}
    assert rows.keys() == {
        name + suffix for name in ("from-dir", "another", "nested") for suffix in ("", ".cmd", ".ps1")}
    assert not result["leftovers"]


def test_npm_preview_moved_global_launcher(tmp_path, capsys):
    prefix = provisioner.npm_global_dir(tmp_path)
    package(prefix, "demo", "demo", bin={"from-dir": "tools/from-dir"})
    put(prefix, "node_modules/demo/tools/from-dir", "")
    put(prefix, "bin/from-dir.cmd", "")

    assert apps_cli._main(tmp_path, ["environment", "preview", "npm", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    rows = {row["path"]: row for row in result["launchers"]}
    assert rows["from-dir.cmd"]["status"] == "missing"
    assert rows["from-dir.cmd"]["targets"] == {"node_modules/demo/tools/from-dir": "present"}
    assert "bin/from-dir.cmd" not in rows
    assert {row["path"] for row in result["leftovers"]} == {"bin/from-dir.cmd"}


@pytest.mark.parametrize("name", ["real", "@scope/real"])
def test_npm_preview_bare_alias(tmp_path, capsys, name):
    prefix = provisioner.npm_global_dir(tmp_path)
    package(prefix, "demo", "demo", dependencies={"alias": f"npm:{name}"})
    package(prefix, "demo/node_modules/alias", name, version="2.3.4")

    assert apps_cli._main(tmp_path, ["environment", "preview", "npm", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    edge, = result["bindings"]
    assert (edge["identity"], edge["version"], edge["requirement"]) == (name, "2.3.4", f"npm:{name}")
    assert any(row["path"] == edge["target"] and row["identity"] == "alias" for row in result["packages"])
    assert not any(row["path"] == edge["target"] + "/package.json" for row in result["obstructions"])


def test_npm_preview_empty_scope_residue(tmp_path, capsys):
    prefix = provisioner.npm_global_dir(tmp_path)
    package(prefix, "demo", "demo")
    package(prefix, "@populated/demo", "@populated/demo")
    package(prefix, "demo/node_modules/@populated/child", "@populated/child")
    empty = {"node_modules/@empty", "node_modules/demo/node_modules/@empty"}
    for path in empty:
        (prefix / path).mkdir()

    assert apps_cli._main(tmp_path, ["environment", "preview", "npm", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert {row["path"] for row in result["leftovers"]} == empty
    assert {row["name"] for row in result["packages"]} == {"demo", "@populated/demo", "@populated/child"}
    assert not any(row["path"] in empty for row in result["obstructions"])
    assert apps_cli._main(tmp_path, ["environment", "preview", "npm"]) == 0
    assert_text_rows(result, capsys.readouterr().out)


def test_npm_preview_missing_prefix_and_invalid_declarations(tmp_path, capsys):
    put(tmp_path, "tool-catalog.v1.json", {"tools": [
        {"tool_id": "bad", "source": {"discovery_id": "bad"}, "install": {"mechanism": "npm_peer", "bin": []}},
        {"tool_id": "good", "source": {"discovery_id": "good"}, "install": {"mechanism": "npm_peer"}},
    ]})
    assert apps_cli._main(tmp_path, ["environment", "preview", "npm", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "missing" and not result["packages"]
    assert [row["path"] for row in result["launchers"]] == ["good.cmd"]
    assert any("bad" in row["reason"] for row in result["obstructions"])


def test_npm_preview_update_identity_and_text_rows(tmp_path, capsys, monkeypatch):
    prefix = provisioner.npm_global_dir(tmp_path)
    tools = [{"tool_id": tool, "version": "2.0.0", "source": {"discovery_id": name},
              "install": {"mechanism": "npm_peer"}} for tool, name in
             (("codex", "@openai/codex"), ("claude", "other"), ("demo", "empty"))]
    put(tmp_path, "tool-catalog.v1.json", {"tools": [*tools, None]})
    package(prefix, "@openai/codex", "@openai/codex", bin={"dup": "codex.js"},
            dependencies={"empty": "*", "conflicting": "*", "unreadable": "*", "absent": "*", "bad name": 1})
    package(prefix, "other", "other", bin={"dup": "other.js", "bad": "../escape"})
    package(prefix, "malformed-bin", "malformed-bin", bin=[])
    package(prefix, "conflicting", "other")
    put(prefix, "node_modules/empty/package.json", {})
    put(prefix, "node_modules/unreadable/package.json", "{")
    put(prefix, "node_modules/missing/file", "")
    put(prefix, "node_modules/odd folder/file", "")
    put(prefix, "node_modules/other/node_modules", "")
    put(prefix, "dup.cmd", "")
    (prefix / "node_modules/blocked").mkdir()
    scandir = os.scandir

    def reject_blocked_directory(path):
        if Path(path).name == "blocked":
            raise PermissionError("fixture")
        return scandir(path)

    monkeypatch.setattr(os, "scandir", reject_blocked_directory)
    assert apps_cli._main(tmp_path, ["environment", "preview", "npm", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    packages = {row["path"]: row for row in result["packages"]}
    assert packages["node_modules/empty"]["name"] is None
    assert any(row["path"] == "node_modules/empty/package.json" and "malformed" in row["reason"]
               for row in result["obstructions"])
    assert {"path": "node_modules/blocked", "reason": "Cannot enumerate directory"} in result["obstructions"]
    edges = {row["name"]: row for row in result["bindings"]}
    assert {name: edges[name]["identity"] for name in ("empty", "conflicting", "unreadable", "absent")} == {
        "empty": "unknown", "conflicting": "unknown", "unreadable": "unknown", "absent": None}
    assert all(edges[name]["version"] is None for name in ("empty", "conflicting", "unreadable"))
    assert "engram update --manual --only codex" in result["update_guidance"]
    assert "--only demo" not in result["update_guidance"] and "--only claude" not in result["update_guidance"]
    assert "No supported catalog updater" in result["update_guidance"]
    assert apps_cli._main(tmp_path, ["environment", "preview", "npm"]) == 0
    assert_text_rows(result, capsys.readouterr().out)
