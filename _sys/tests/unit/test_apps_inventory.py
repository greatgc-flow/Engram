import json
import os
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
        "_sys/env/venv/pyvenv.cfg": '',
        "_sys/env/venv/Lib/site-packages/sample-1.dist-info/METADATA": 'Name: sample\nVersion: 1\n',
        "backup/backups/env/pyvenv.cfg": '',
        "cache/env/pyvenv.cfg": '',
        "tmp/env/pyvenv.cfg": '',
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
    assert "project/declared" not in environments
    assert {row["placement"] for row in environments.values()} >= {"backup", "cache", "staged"}
    assert {row["path"] for row in report["limits"]} >= {"denied", "linked", "long"}
    assert "hidden.exe" not in json.dumps(report)
    assert all(row["reason"] and "actions" in row for row in report["components"] + report["environments"])
    assert inventory(root)["exit_code"] == 0
    assert "project/.venv" in capsys.readouterr().out


def test_inventory_starts_no_program_resolves_nothing_and_writes_only_report(tmp_path, monkeypatch, capsys):
    import subprocess

    from core import apps_plan

    root = tmp_path / "installation"
    put(root, "_sys/env/venv/pyvenv.cfg", "home = never-read")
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
        assert path.name not in {".npmrc", "pyvenv.cfg", "direct_url.json"}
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
    assert (user_prefix["eligibility"], user_prefix["package_count"]) == ("first", 3)
    packages = {row["name"]: row for row in report["components"] if row["role"] == "package"}
    assert packages["@example/peer"]["owner"] == "provisioner:peer"
    assert packages["@example/unverified"]["owner"] == "unknown"
    assert packages["user-tool"]["owner"] == "user npm"
    assert packages["@example/peer"]["reason"] != packages["user-tool"]["reason"]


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
