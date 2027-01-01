import json
import shutil
import subprocess
from hashlib import sha256
from pathlib import Path
from threading import Event
from urllib.error import URLError

import pytest

from core import apps_catalog, apps_cli, provisioner


def test_pin_outside_writer_coverage_is_labeled(installation, capsys):
    path = provisioner.npm_global_dir(installation) / "node_modules/sample/package.json"
    write_json(path, {"name": "sample", "version": "1.0"})
    write_json(installation / "data/state/tool-consumers.json", {"Example": {"npm:sample@npm": {"pin": "1.0"}}})
    assert apps_cli._main(installation, ["check", "--offline"]) == 0
    assert "not enforced yet" in capsys.readouterr().out


def test_absent_known_copy_has_policy_and_names_uncovered_routes(installation, capsys):
    policy = {"pin": "1.0"}
    write_json(installation / "data/state/tool-consumers.json", {"Example": {"jq@shared": policy}})
    rows = check(installation, capsys, "--offline")["rows"]
    row = next(row for row in rows if row["key"] == "provisioner:jq@shared")
    assert row["state"] == "absent" and row["consumers"] == {"Example": policy}
    assert "not enforced yet" in row["blocked"]
    assert "backup restore" in row["uncovered_routes"]


def test_python_view_names_both_uncovered_publishers(installation, capsys):
    write_json(installation / "data/state/tool-consumers.json",
               {"Example": {"provisioner:python@shared": {"pin": "3.15.3"}}})
    rows = check(installation, capsys, "--offline")["rows"]
    row = next(row for row in rows if row["key"] == "provisioner:python@shared")
    assert {"apps enable-packs", "portable bootstrap"} <= set(row["uncovered_routes"])


def test_view_without_consumer_file_uses_shipped_rows_and_aliases(installation, capsys):
    defaults = apps_catalog.read(installation / "defaults/runtimes.json")
    defaults["tools"]["ripgrep"]["aliases"] = ["shipped"]
    write_json(installation / "defaults/runtimes.json", defaults)
    defaults["tools"]["ripgrep"]["aliases"] = ["live"]
    defaults["tools"]["live-only"] = defaults["tools"]["ripgrep"]
    write_json(installation / "runtimes.json", defaults)

    rows = check(installation, capsys, "--offline", "--all")["rows"]

    assert not any(row["id"] == "live-only" for row in rows)
    assert next(row for row in rows if row["id"] == "ripgrep")["aliases"] == ["shipped"]


def test_view_resolves_alias_without_overwriting_another_package(installation, capsys):
    modules = provisioner.npm_global_dir(installation) / "node_modules"
    for name, version in [("@openai/codex", "1.2.3"), ("codex", "9.8.7")]:
        write_json(modules / name / "package.json", {"name": name, "version": version})
    write_json(installation / "data/state/tool-consumers.json", {
        "Example": {"@openai/codex@npm": {"pin": "1.2.3"},
                    "codex@npm": {"hold": "review"}, "missing@npm": {"pin": "1.0"}}})
    rows = check(installation, capsys, "--offline")["rows"]
    installed = {row["installed"]: row for row in rows if row["scope"] == "npm"}
    assert installed["1.2.3"]["consumers"] == {"Example": {"pin": "1.2.3"}}
    assert not installed["9.8.7"]["consumers"]
    assert sum(row["reason"] == "not found: matches nothing" for row in rows) == 2


def test_view_isolates_bad_records_and_bounds_output(installation, capsys):
    modules = provisioner.npm_global_dir(installation) / "node_modules"
    write_json(modules / "broken/package.json", {"name": "broken", "version": "1.0/private-marker"})
    write_json(modules / "ready/package.json", {"name": "ready", "version": "2.0"})
    from core import env_ops
    journal = env_ops.journal_path(installation)
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text("broken", encoding="utf-8")
    assert apps_cli._main(installation, ["check", "--offline", "--json"]) == 4
    out, err = capsys.readouterr()
    assert not err and "private-marker" not in out
    report = json.loads(out)
    assert report["changes_blocked"] and report["status"] == "incomplete"
    assert any(row["installed"] == "2.0" for row in report["rows"])
    assert apps_cli._main(installation, ["check", "--off"]) == 4
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) < 10 and max(map(len, lines)) <= 80
    assert sum("changes are blocked" in line for line in lines) == 1


def test_bundled_npm_and_retained_pip_are_independent(installation, capsys):
    from core import apps_environment_ops, apps_pip_runtime

    prefix = provisioner.npm_global_dir(installation)
    write_json(prefix.parent / "node_modules/npm/package.json", {"name": "npm", "version": "10.8.7"})
    generations = {str(n): {"path": f"g{n}-" + "0" * 32} for n in (1, 2)}
    for record in generations.values():
        folder = installation / apps_environment_ops.ENVIRONMENT_HOME / "lab" / record["path"]
        exe = apps_pip_runtime._env_python(folder)
        exe.parent.mkdir(parents=True)
        exe.touch()
        (folder / "pyvenv.cfg").write_text("version = 3.13.4\n", encoding="utf-8")
        apps_pip_runtime._site(folder, "3.13.4").mkdir(parents=True)
    write_json(installation / apps_environment_ops.ENVIRONMENT_STATE,
               {"lab": {"active": "2", "generations": generations}})
    rows = check(installation, capsys, "--offline")["rows"]
    assert any(row["installed"] == "10.8.7" and row["state"] == "bundled" for row in rows)
    assert {(row["scope"], row["state"]) for row in rows if row["installed"] == "3.13.4"} == {
        ("lab", "active"), ("lab~1", "kept")}


def test_view_rejects_relative_escape_and_continues_after_a_bad_receipt(installation, capsys):
    catalog = json.loads((installation / "defaults/tool-catalog.v1.json").read_bytes())
    next(row for row in catalog["tools"] if row["tool_id"] == "agy")["install"]["install_subdir"] = "../outside"
    write_json(installation / "tool-catalog.v1.json", catalog)
    outside = installation.parent / "outside"
    write_json(outside / ".install_manifest.json", {"tool": "agy", "declared_version": "9.8.7"})
    (outside / "agy.exe").touch()
    for name in ("jq", "ripgrep"):
        write_json(installation / f"tools/{name}/.install_manifest.json", {"tool": name, "declared_version": "1.2.3"})
    (installation / "tools/jq/jq.exe").mkdir()
    (installation / "tools/ripgrep/rg.exe").touch()
    rows = {row["id"]: row for row in check(installation, capsys, "--offline", expected=4)["rows"]}
    assert rows["agy"]["installed"] == rows["jq"]["installed"] == "unknown"
    assert rows["ripgrep"]["installed"] == "1.2.3"


def test_view_keeps_ready_local_sources_when_a_reader_stalls(installation, monkeypatch):
    from core import apps_check
    from time import monotonic

    unhang = Event()
    monkeypatch.setattr(apps_check, "file_copies", lambda *_: unhang.wait(5))
    write_json(provisioner.npm_global_dir(installation) / "node_modules/ready/package.json",
               {"name": "ready", "version": "2.3.4"})
    try:
        start = monotonic()
        report = apps_check.inspect(installation, offline=True, timeout=0.5)
        assert monotonic() - start < 1
        assert any(row["installed"] == "2.3.4" for row in report["rows"])
        assert [(row["id"], row["reason"]) for row in report["rows"] if row["reason"]] == [("apps", "deadline")]
    finally:
        unhang.set()


def test_view_distinguishes_pending_from_damaged_journal(installation, capsys):
    from core import env_ops

    path = env_ops.journal_path(installation)
    record = {"event": "PHASE", "name": "PLANNED", "op_id": "example"}
    record["crc"] = env_ops._compute_crc(record)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(record) + "\n", encoding="utf-8")
    report = check(installation, capsys, "--offline")
    assert report["changes_blocked"] and report["rows"][0]["reason"] == "journal-pending"
    assert apps_cli._main(installation, ["check", "--add", "jq", "--offline"]) == 14
    with path.open("ab") as stream:
        stream.write(b"{")
    report = check(installation, capsys, "--offline", expected=4)
    assert report["changes_blocked"] and report["rows"][0]["reason"] == "journal-unreadable"


def test_view_keeps_interpreter_when_pip_metadata_is_damaged(installation, capsys):
    from core import apps_pip_runtime

    exe = provisioner.venv_python_exe(installation)
    exe.parent.mkdir(parents=True)
    exe.touch()
    folder = exe.parents[1]
    (folder / "pyvenv.cfg").write_text("version = 3.15.3\n", encoding="utf-8")
    site = apps_pip_runtime._site(folder, "3.15.3")
    for name, headers in (("python", "Name: python\nVersion: 1.0\nVersion: 8.0\n"),
                          ("ready", "Name: ready\nVersion: 1.0\n")):
        marker = site / f"{name}-1.0.dist-info/METADATA"
        marker.parent.mkdir(parents=True)
        marker.write_text(headers, encoding="utf-8")
    rows = check(installation, capsys, "--offline", expected=4)["rows"]
    assert {(row["installed"], row["reason"]) for row in rows if row["id"] == "python"} == {
        ("3.15.3", None), ("unknown", "malformed"),
    }
    assert next(row for row in rows if row["id"] == "ready")["installed"] == "1.0"


def test_view_uses_distinct_consumer_keys_for_python(installation, capsys):
    from core import apps_pip_runtime

    exe = provisioner.venv_python_exe(installation)
    exe.parent.mkdir(parents=True)
    exe.touch()
    folder = exe.parents[1]
    (folder / "pyvenv.cfg").write_text("version = 3.15.3\n", encoding="utf-8")
    site = apps_pip_runtime._site(folder, "3.15.3")
    metadata = site / "python-7.0.dist-info/METADATA"
    metadata.parent.mkdir(parents=True)
    metadata.write_text("Name: python\nVersion: 7.0\n", encoding="utf-8")
    policies = {"main:python@main": {"pin": "3.15.3"}, "pip-package:main:python@main": {"pin": "7.0"},
                "python@main": {"hold": "ambiguous"}}
    write_json(installation / "data/state/tool-consumers.json", {"Example": policies})
    rows = check(installation, capsys, "--offline")["rows"]
    assert {row["key"]: row["consumers"]["Example"] for row in rows if row["installed"] != "unknown"} == {
        key: policy for key, policy in policies.items() if "pin" in policy}
    assert next(row for row in rows if row.get("match") == "ambiguous")["declaration"] == {
        "Example": policies["python@main"]}
    assert apps_cli._main(installation, ["check", "--offline"]) == 0
    table = capsys.readouterr().out
    assert all(key in table for key in policies if ":" in key)


def test_view_resolves_non_npm_peer_alias(installation, capsys):
    tool = installation / "tools/agy"
    write_json(tool / ".install_manifest.json", {"tool": "agy", "declared_version": "1.6.4"})
    (tool / "agy.exe").touch()
    policy = {"hold": "review"}
    write_json(installation / "data/state/tool-consumers.json", {"Example": {"ag@shared": policy}})
    rows = check(installation, capsys, "--offline")["rows"]
    assert next(row for row in rows if row["id"] == "agy")["consumers"] == {"Example": policy}


def test_view_rejects_flat_dist_info_but_accepts_flat_egg_info(installation, capsys):
    from core import apps_pip_runtime

    exe = provisioner.venv_python_exe(installation)
    exe.parent.mkdir(parents=True)
    exe.touch()
    (exe.parents[1] / "pyvenv.cfg").write_text("version = 3.15.3\n", encoding="utf-8")
    site = apps_pip_runtime._site(exe.parents[1], "3.15.3")
    site.mkdir(parents=True)
    for name, suffix in (("flat", "dist-info"), ("legacy", "egg-info")):
        (site / f"{name}-1.0.{suffix}").write_text(f"Name: {name}\nVersion: 1.0\n", encoding="utf-8")
    rows = {row["id"]: row for row in check(installation, capsys, "--offline", expected=4)["rows"]}
    assert (rows["flat"]["installed"], rows["flat"]["reason"]) == ("unknown", "malformed")
    assert (rows["legacy"]["installed"], rows["legacy"]["reason"]) == ("1.0", None)


def test_view_resolves_only_verified_pip_copies(installation, capsys):
    from core import apps_pip_runtime

    exe = provisioner.venv_python_exe(installation)
    exe.parent.mkdir(parents=True)
    exe.touch()
    (exe.parents[1] / "pyvenv.cfg").write_text("version = 3.15.3\n", encoding="utf-8")
    site = apps_pip_runtime._site(exe.parents[1], "3.15.3")
    site.mkdir(parents=True)
    (site / "demo-1.0.egg-info").write_text("Name: demo\nVersion: 1.0\n", encoding="utf-8")
    (site / "demo-2.0.dist-info").write_text("Name: demo\nVersion: 2.0\n", encoding="utf-8")
    key = "pip-package:main:demo@main"
    policy = {"pin": "1.0"}
    write_json(installation / "data/state/tool-consumers.json", {"Example": {key: policy}})

    rows = check(installation, capsys, "--offline", expected=4)["rows"]
    [verified] = [row for row in rows if row["key"] == key]
    assert (verified["reason"], verified["consumers"]) == (None, {"Example": policy})
    [damaged] = [row for row in rows if row["id"] == "demo" and row["reason"] == "malformed"]
    assert damaged["key"] is None and not damaged["consumers"]

    (site / "demo-3.0.egg-info").write_text("Name: demo\nVersion: 3.0\n", encoding="utf-8")
    rows = check(installation, capsys, "--offline", expected=4)["rows"]
    assert {(row["installed"], row["reason"]) for row in rows if row["key"] == key} == {
        ("1.0", "duplicate-copy"), ("3.0", "duplicate-copy")}
    [declaration] = [row for row in rows if row.get("match") == "ambiguous"]
    assert declaration["declaration"] == {"Example": policy}


@pytest.mark.parametrize("duplicate_hint", [False, True])
def test_view_binds_known_absent_npm_pin(installation, capsys, duplicate_hint):
    key = "npm:@openai/codex@npm"
    policy = {"pin": "1.2.3"}
    write_json(installation / "data/state/tool-consumers.json", {"Example": {key: policy}})
    manifest = provisioner.npm_global_dir(installation) / "node_modules/@openai/codex/package.json"
    if duplicate_hint:
        catalog = apps_catalog.read(installation / "defaults/tool-catalog.v1.json")
        codex = next(row for row in catalog["tools"] if row["tool_id"] == "codex")
        catalog["tools"].append(dict(codex, tool_id="second-codex", aliases=["alternate"]))
        write_json(installation / "tool-catalog.v1.json", catalog)

    rows = check(installation, capsys, "--offline")["rows"]
    [copy] = [row for row in rows if row["id"] == "@openai/codex"]
    assert (copy["reason"], copy["state"], copy["key"], copy["consumers"]) == (
        "not installed", "absent", key, {"Example": policy})
    assert not any(row.get("match") for row in rows)
    if duplicate_hint:
        assert {"codex", "second-codex", "alternate"} <= set(copy["aliases"])
    assert apps_cli._main(installation, ["check", "--offline"]) == 0
    assert "Example (pin 1.2.3)" in capsys.readouterr().out

    write_json(manifest, {"name": "@openai/codex", "version": "invalid"})
    rows = check(installation, capsys, "--offline", "--all", expected=4)["rows"]
    [copy] = [row for row in rows if row["id"] == "@openai/codex"]
    assert (copy["reason"], copy["key"], copy["blocked"]) == ("malformed", None, [])
    [declaration] = [row for row in rows if row.get("match") == "unknown"]
    assert declaration["declaration"] == {"Example": policy}

    write_json(manifest, {"name": "@openai/codex", "version": "1.2.3"})
    rows = check(installation, capsys, "--offline", "--all")["rows"]
    [verified] = [row for row in rows if row["id"] == "@openai/codex"]
    assert (verified["key"], verified["consumers"]) == (key, {"Example": policy})


def test_view_table_summarizes_all_policies_and_points_to_json(installation, capsys):
    tool = installation / "tools/jq"
    write_json(tool / ".install_manifest.json", {"tool": "jq", "declared_version": "1.7"})
    (tool / "jq.exe").touch()
    write_json(installation / "data/state/tool-consumers.json", {
        "First": {"jq@shared": {"hold": "a" * 100}},
        "Second": {"jq@shared": {"pin": "1.7", "tell_first": True}}})
    assert apps_cli._main(installation, ["check", "--offline"]) == 0
    details = capsys.readouterr().out.splitlines()[-1]
    assert len(details) <= 80
    assert all(flag in details for flag in ("hold", "pin", "tell first", "+2 more, see --json"))


@pytest.fixture
def installation(tmp_path):
    root = tmp_path / "_sys"
    shutil.copytree(Path(provisioner.__file__).parents[1] / "defaults", root / "defaults")
    return root


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def check(root, capsys, *args, expected=0):
    result = apps_cli._main(root, ["check", "--json", *args])
    output = json.loads(capsys.readouterr().out)
    assert result == expected, [(row["id"], row["reason"]) for row in output["rows"] if row["reason"]][:15]
    return output


def test_apps_check_offline_versions_and_consumers(installation, capsys, monkeypatch):
    root = installation
    tool = root / "tools/jq"
    write_json(tool / ".install_manifest.json", {"tool": "jq", "declared_version": "1.7"})
    (tool / "jq.exe").touch()
    modules = provisioner.npm_global_dir(root) / "node_modules"
    write_json(modules / "@openai/codex/package.json", {"name": "@openai/codex", "version": "1.2.3"})
    write_json(modules / "example-check/package.json", {"name": "example-check", "version": "2.4"})
    main = provisioner.venv_python_exe(root)
    main.parent.mkdir(parents=True)
    main.touch()
    (main.parents[1] / "pyvenv.cfg").write_text("version = 3.15.2\n", encoding="utf-8")
    site = main.parents[1] / "Lib/site-packages/example_check-2.4.dist-info"
    site.mkdir(parents=True)
    (site / "METADATA").write_text("Name: example-check\nVersion: 2.4\n", encoding="utf-8")
    consumer = {"pin": "1.7", "tell_first": True, "hold": "release rehearsal"}
    write_json(root / "data/state/tool-consumers.json", {"Example project": {"jq@shared": consumer}})
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}

    def forbidden(*args, **kwargs):
        pytest.fail("The offline view started a process or attempted network access")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr("urllib.request.urlopen", forbidden)
    report = check(root, capsys, "--offline", "--all")
    rows = {(row["id"], row["scope"]): row for row in report["rows"]}
    assert len(rows) == len(report["rows"])
    assert set(apps_catalog.load(root)["items"]) - {"codex", "claude"} <= {key for key, _ in rows}
    assert rows["jq", "shared"]["installed"] == "1.7"
    assert rows["jq", "shared"]["consumers"] == {"Example project": consumer}
    assert rows["jq", "shared"]["blocked"]
    assert rows["@openai/codex", "npm"]["installed"] == "1.2.3"
    assert rows["example-check", "npm"]["installed"] == "2.4"
    assert rows["python", "main"]["installed"] == "3.15.2"
    assert rows["example-check", "main"]["installed"] == "2.4"
    assert all(row["available"] == "unknown" for row in rows.values())
    assert before == {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    assert apps_cli._main(root, ["check", "--offline"]) == 0
    assert "Example project (pin 1.7, hold release rehearsal, tell first)" in capsys.readouterr().out


@pytest.mark.parametrize("content", [
    '[]', '{"Example": {"jq@shared": {"tell_first": "yes"}}}',
    '{"Example": {"jq@shared": {"pin": "latest version"}}}',
    '{"Example": {"JQ@shared": {"pin": "1"}}}',
    '{"Example": {"jq@shared": {"pin": "1", "pin": "2"}}}',
])
def test_apps_check_invalid_consumers_and_broken_tool(installation, capsys, content):
    root = installation
    manifest = root / "tools/jq/.install_manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text("{", encoding="utf-8")
    path = root / "data/state/tool-consumers.json"
    path.parent.mkdir(parents=True)
    assert check(root, capsys, "--offline", expected=4)["consumer_error"] is None
    path.write_text(content, encoding="utf-8")
    report = check(root, capsys, "--offline", expected=4)
    assert "tool-consumers.json" in report["consumer_error"]
    assert len([row for row in report["rows"] if row["kind"] == "consumers"]) == 1
    jq = next(row for row in report["rows"] if row["id"] == "jq")
    assert jq["installed"] == "unknown" and jq["reason"]


@pytest.mark.parametrize("selection", [("--add", "jq"), ("--feature", "ocr-ko")])
def test_apps_check_keeps_selected_plan(installation, capsys, selection):
    rc = apps_cli._main(installation, ["check", *selection, "--json", "--offline"])
    envelope = json.loads(capsys.readouterr().out)
    assert rc == 3
    assert set(envelope) == {"body", "digest"}
    assert envelope["body"]["actions"]


def test_apps_check_pack_uses_local_metadata_only(installation, capsys, monkeypatch):
    from core import python_registry

    root = installation
    monkeypatch.setattr(python_registry, "_installation", lambda _, **options: "test-owner")
    catalog = json.loads((root / "defaults/packages/update-catalog.json").read_bytes())
    release = next(row for row in catalog["releases"] if row["package_id"] == "ai")
    manifest = release["manifest_sha256"]
    slot = root / "AI"
    receipt = slot / "state/ownership.json"
    write_json(receipt, {"installation_id": "test-owner", "package_id": "ai", "slot_rel": "AI"})
    generation = "gen-" + manifest
    (slot / "app/generations" / generation).mkdir(parents=True)
    write_json(root / "data/state/package-registry.json", {
        "fixture_only": False, "schema_version": "1.0", "revision": 1, "installation_id": "test-owner",
        "entries": [{"package_id": "ai", "profile": release["profile"], "slot_rel": "AI",
                     "ownership_receipt_sha256": sha256(receipt.read_bytes()).hexdigest(),
                     "state": "INSTALLED", "active_generation": generation, "previous_generation": None,
                     "release_manifest_sha256": manifest, "runtime_binding_ids": []}],
    })

    def forbidden(*args, **kwargs):
        pytest.fail("The pack inspection started a program")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    registry = root / "data/state/package-registry.json"
    contents = json.loads(registry.read_bytes())
    contents["entries"].append({"package_id": "contentflow", "state": "invalid"})
    write_json(registry, contents)
    report = check(root, capsys, "--offline", expected=4)
    pack = next(row for row in report["rows"] if row["id"] == "ai")
    assert pack["kind"] == "pack" and pack["reason"] == "program-missing", pack
    assert any(row["id"] == "package-registry.json" and row["reason"] == "malformed" for row in report["rows"])


def test_apps_check_managed_pip_and_unreadable_scope(installation, capsys):
    from core import apps_environment_ops, apps_pip_runtime

    root = installation
    generation = "g1-" + "0" * 32
    live = root / apps_environment_ops.ENVIRONMENT_HOME / "example-lab" / generation
    exe = apps_pip_runtime._env_python(live)
    exe.parent.mkdir(parents=True)
    exe.touch()
    (live / "pyvenv.cfg").write_text("version_info = 3.13.4.final.0\n", encoding="utf-8")
    site = apps_pip_runtime._site(live, "3.13.4") / "example_check-2.4.dist-info"
    site.mkdir(parents=True)
    (site / "METADATA").write_text("Name: example-check\nVersion: 2.4\n", encoding="utf-8")
    write_json(root / apps_environment_ops.ENVIRONMENT_STATE, {
        "example-lab": {"active": "1", "generations": {"1": {"path": generation}}},
        "example-damaged": {"active": "1", "generations": {"1": {"path": "../elsewhere"}}},
    })
    report = check(root, capsys, "--offline", expected=4)
    rows = {(row["id"], row["scope"]): row for row in report["rows"]}
    assert rows["python", "example-lab"]["installed"] == "3.13.4"
    assert rows["example-check", "example-lab"]["installed"] == "2.4"
    assert rows["python", "example-damaged"]["reason"]


def test_available_lookup_is_concurrent_and_has_a_deadline(installation, monkeypatch):
    from core import apps_check

    expired = Event()

    def lookup(target, timeout):
        if target[1] != "jqlang/jq":
            expired.wait(5)
        return "2.5"

    monkeypatch.setattr(apps_check, "_latest", lookup)
    try:
        from time import monotonic

        start = monotonic()
        report = apps_check.inspect(installation, offline=False, show_all=True, timeout=0.5)
        assert monotonic() - start < 1
        available = {row["id"]: row["available"] for row in report["rows"]}
        assert available["jq"] == "2.5" and available["nodejs"] == "unknown"
    finally:
        expired.set()


def test_apps_check_uses_public_http_without_cache_or_programs(installation, capsys, monkeypatch):
    from core import version_resolver

    class Release:
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def getcode(self):
            return 200

        def read(self, limit):
            assert limit <= 2_000_001
            return json.dumps({"tag_name": "jq-1.9", "assets": [
                {"name": "jq-windows-amd64.exe", "browser_download_url": "https://example.invalid/jq.exe"},
            ]}).encode()

    def urlopen(request, *, timeout):
        assert 0 < timeout <= 2
        if request.full_url == "https://api.github.com/repos/jqlang/jq/releases/latest":
            return Release()
        raise URLError("simulated offline provider")

    def forbidden(*args, **kwargs):
        pytest.fail("The lookup attempted to start a program or read or write the update cache")

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(version_resolver, "_load_cache", forbidden)
    monkeypatch.setattr(version_resolver, "_save_cache", forbidden)
    report = check(installation, capsys, "--all")
    rows = {row["id"]: row for row in report["rows"]}
    assert rows["jq"]["available"] == "1.9"
    assert rows["nodejs"]["available"] == "unknown"
