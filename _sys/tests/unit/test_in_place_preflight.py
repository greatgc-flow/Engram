"""WP3 contract tests. All roots and child, runtime and sharing evidence are synthetic."""
from dataclasses import dataclass
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import zipfile

import pytest


REPO = Path(__file__).resolve().parents[3]
TOOLS = REPO / "tools" / "in_place_update"
FIXTURES = Path(__file__).parent / "fixtures" / "in_place_preflight"
MANIFEST = "_sys/core/release-manifest.json"
VERSION = "_sys/core/version.json"
DEFAULTS = "_sys/env.json"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encoded(value):
    return json.dumps(value, sort_keys=True).encode()


def payload(version):
    return {
        "Engram.exe": b"fixture wrapper",
        "engram.cmd": b"fixture launcher",
        "_sys/core/dispatch.bat": b"fixture dispatch",
        "_sys/core/updater.py": b"fixture updater",
        "_sys/core/layout_migration.py": b"fixture maintenance",
        "_sys/core/core_update_helper.ps1": b"fixture helper",
        "_sys/dispatch.json": b"{}",
        VERSION: encoded({"version": version}),
        DEFAULTS: (FIXTURES / "env.json").read_bytes(),
    }


def write_zip(path, version, members, *, extras=()):
    manifest = encoded({"version": version, "files": {
        name: digest(data) for name, data in members.items()
    }})
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
        archive.writestr(MANIFEST, manifest)
        for name, data in extras:
            archive.writestr(name, data)
    return manifest


def load_module(name, monkeypatch):
    qualified = f"tools.in_place_update.{name}"
    spec = importlib.util.spec_from_file_location(qualified, TOOLS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, qualified, module)
    spec.loader.exec_module(module)
    return module


@dataclass
class ImportResult:
    status: str
    actions: dict | None
    counts: dict
    review_digest: str | None
    unresolved_codes: tuple = ()


IMPORT_OUTCOMES = {
    "ready": (),
    "review_required": ("REVIEW_REQUIRED",),
    "refused": ("INVALID_SCHEMA",),
}


class FakeProbes:
    held = False
    ready = True
    idle = True
    free = 32 * 1024**3

    def external(self, forbidden):
        return {"revision": "fixture", "environment_allowlist_sha256": digest(b"fixture")}

    def runtime(self, root, sys_dir):
        if not self.ready:
            return None
        return (sys_dir / "env" / "runtime.receipt",)

    def coverage(self, root, sys_dir, run_dir, baseline, candidate):
        return {
            "write_paths": (f"{sys_dir.name}/data/state/layout.json",),
            "probe_paths": (f"{sys_dir.name}/data/logs/probe.log",),
            "sentinels": (f"{sys_dir.name}/tools/inventory.receipt",),
            "gaps": ("tool-descendants",),
            "target_bytes": 8192,
            "external_bytes": 4096,
        }

    def quiescent(self, root, run_dir):
        return self.idle

    def shareable(self, path):
        return not (self.held and path.name == "Engram.exe")

    def volume_space(self, path):
        return ("fixture-volume", self.free)


@pytest.fixture
def plan_tree(tmp_path, monkeypatch):
    def setup():
        plan = load_module("preflight", monkeypatch)
        probes = FakeProbes()
        monkeypatch.setattr(plan, "_PROBES", probes)

        def review(baseline, live, candidate, override, review_path):
            row = json.loads((FIXTURES / "review.json").read_bytes())
            row["inputs"] = {
                name: digest(path.read_bytes()) if path.exists() else None
                for name, path in zip(row["inputs"], (baseline, live, candidate, override), strict=True)
            }
            row_bytes = encoded(row)
            review_path.write_bytes(row_bytes)
            return ImportResult("ready", None, {
                "add": 0, "replace": 0, "delete": 0, "path_replacement": 0, "dormant": 0
            }, digest(row_bytes))

        monkeypatch.setattr(plan, "_review_import", review)
        root = tmp_path / "installation"
        external = tmp_path / "external"
        external.mkdir()
        baseline = external / "trusted.zip"
        candidate = external / "candidate.zip"
        base = payload("8.4.7")
        base["_sys/core/obsolete.py"] = b"old"
        base_manifest = write_zip(baseline, "8.4.7", base)
        for name, data in {**base, MANIFEST: base_manifest}.items():
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        for name in ("env/runtime.receipt", "tools/inventory.receipt"):
            target = root / "_sys" / name
            target.parent.mkdir()
            target.write_bytes(b"fixture receipt")
        current = payload("8.4.8")
        current["_sys/core/new.py"] = b"new"
        write_zip(candidate, "8.4.8", current)
        return plan, probes, root, candidate, baseline, external / "run"

    return setup


def make_plan(plan, root, candidate, baseline, run_dir, *, sha=None):
    return plan.make_plan(root, candidate, sha or digest(candidate.read_bytes()), baseline, run_dir)


def assert_refusal(result, code):
    assert result.exit_code == 3
    assert result.reason_codes == (code,)
    assert result.plan_path is None and result.plan_id is None


def test_plan_read_only_and_recheck(plan_tree):
    plan, probes, root, candidate, baseline, run_dir = plan_tree()

    def snapshot():
        return {path.relative_to(root): path.read_bytes() if path.is_file() else None
                for path in root.rglob("*")}

    before = snapshot()
    result = make_plan(plan, root, candidate, baseline, run_dir)
    assert result.exit_code == 0 and result.reason_codes == ()
    record = json.loads(result.plan_path.read_bytes())
    assert record["schema"] == 1 and record["plan_id"] == result.plan_id
    assert record["bindings"]["target_inputs"]["_sys/core/new.py"] is None
    assert record["bindings"]["retirement"]["paths"] == ["_sys/core/obsolete.py"]
    assert "_sys/data/state/env-overrides.json" not in record["bindings"]["write_paths"]
    assert snapshot() == before
    assert plan.recheck_plan(result.plan_path, result.plan_id).exit_code == 0
    assert plan.recheck_plan(result.plan_path, "0" * 64).reason_codes == ("PLAN_MISMATCH",)
    probes.held = True
    assert plan.recheck_plan(result.plan_path, result.plan_id).reason_codes == ("TARGET_BUSY",)
    probes.held = False
    assert snapshot() == before
    updater = root / "_sys/core/updater.py"
    original = updater.read_bytes()
    updater.write_bytes(b"changed bytes")
    assert plan.recheck_plan(result.plan_path, result.plan_id).reason_codes == ("PLAN_MISMATCH",)
    assert updater.read_bytes() == b"changed bytes"
    updater.write_bytes(original)
    (root / "_sys/core/new.py").write_bytes(b"unexpected")
    assert plan.recheck_plan(result.plan_path, result.plan_id).reason_codes == ("PLAN_MISMATCH",)


@pytest.mark.parametrize("problem", [
    "traversal", "device", "ads", "archive-case", "file-parent", "trailing",
    "zip-symlink", "zip-nul", "historical", "competing-sys", "hardlink", "collision",
])
def test_plan_refuses_unsafe_paths(plan_tree, problem):
    plan, _, root, candidate, baseline, run_dir = plan_tree()
    candidates = {
        "traversal": "_sys/../escape",
        "device": "_sys/core/COM1.txt",
        "ads": "_sys/core/file:stream",
        "archive-case": "_sys/core/UPDATER.py",
        "file-parent": "_sys/core/updater.py/child",
        "trailing": "_sys/core/trailing.",
        "zip-nul": "_sys/core/file@truncated",
    }
    if problem in candidates:
        members = payload("8.4.8")
        members[candidates[problem]] = b"extra"
        write_zip(candidate, "8.4.8", members)
        if problem == "zip-nul":
            candidate.write_bytes(candidate.read_bytes().replace(b"file@truncated", b"file\x00truncated"))
    elif problem == "zip-symlink":
        link = zipfile.ZipInfo("_sys/core/extra.py")
        link.create_system = 3
        link.external_attr = 0o120777 << 16
        write_zip(candidate, "8.4.8", payload("8.4.8"), extras=[(link, b"link")])
    elif problem == "historical":
        path = root / "_sys/core/release-manifests/8.2.1.json"
        path.parent.mkdir()
        path.write_bytes(encoded({"version": "8.2.1", "files": {"../escape": "0" * 64}}))
    elif problem == "competing-sys":
        path = root / "alternate/core/dispatch.bat"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"fixture")
    elif problem == "hardlink":
        os.link(root / "_sys/core/updater.py", root / "another-name")
    else:
        (root / "_sys/core/new.py").write_bytes(b"local collision")
    assert_refusal(make_plan(plan, root, candidate, baseline, run_dir),
                   "TARGET_DRIFT" if problem == "collision" else "UNSAFE_PATH")


@pytest.mark.parametrize(("problem", "expected"), [
    ("held", "TARGET_BUSY"), ("space", "SPACE_UNAVAILABLE"),
    ("runtime", "RUNTIME_UNREADY"), ("journals", "TARGET_BUSY"),
    ("staging", "TARGET_BUSY"), ("not-idle", "TARGET_BUSY"),
    ("internal-run", "UNSAFE_PATH"), ("internal-zip", "UNSAFE_PATH"),
])
def test_plan_refuses_unready_target(plan_tree, problem, expected):
    plan, probes, root, candidate, baseline, run_dir = plan_tree()
    if problem == "held":
        probes.held = True
    elif problem == "runtime":
        probes.ready = False
    elif problem == "space":
        probes.free = 256 * 1024**2
    elif problem in {"journals", "staging"}:
        relative = "state/env-op.journal.jsonl" if problem == "journals" else "temp/core-update"
        path = root / "_sys/data" / relative
        if problem == "journals":
            path.parent.mkdir(parents=True)
            path.write_bytes(encoded({"status": "unknown"}) + b"\n")
        else:
            path.mkdir(parents=True)
    elif problem == "not-idle":
        probes.idle = False
    elif problem == "internal-run":
        run_dir = root / "run"
    else:
        candidate = root / "candidate.zip"
        write_zip(candidate, "8.4.8", payload("8.4.8"))
    assert_refusal(make_plan(plan, root, candidate, baseline, run_dir), expected)


def test_plan_bounds_protected_tree(plan_tree, monkeypatch):
    plan, _, root, candidate, baseline, run_dir = plan_tree()
    tools = root / "_sys/tools"
    deep = tools / "hidden" / "more"
    deep.mkdir(parents=True)
    ignored = deep / "large.bin"
    ignored.write_bytes(b"fixture protected data")

    real_iterdir = Path.iterdir

    def no_protected_walk(path):
        assert not path.is_relative_to(tools)
        return real_iterdir(path)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "iterdir", no_protected_walk)
        result = make_plan(plan, root, candidate, baseline, run_dir)
        assert result.exit_code == 0
        assert plan.recheck_plan(result.plan_path, result.plan_id).exit_code == 0
        record = json.loads(result.plan_path.read_bytes())
        assert record["bindings"]["protected"]["gaps"] == ["tool-descendants"]
    assert ignored.read_bytes() == b"fixture protected data"
    (tools / "inventory.receipt").write_bytes(b"new receipt")
    assert plan.recheck_plan(result.plan_path, result.plan_id).reason_codes == ("PLAN_MISMATCH",)


def test_fixture_archive_has_no_override_member(tmp_path):
    """Regression guard for the existing portable package filter."""
    from tools.winget.build_package import collect_package_files

    override = tmp_path / "_sys/data/state/env-overrides.json"
    override.parent.mkdir(parents=True)
    override.write_bytes(encoded({"schema": 1}))
    (tmp_path / DEFAULTS).write_bytes((FIXTURES / "env.json").read_bytes())
    names = {name for _, name in collect_package_files(tmp_path)}
    assert DEFAULTS in names
    assert "_sys/data/state/env-overrides.json" not in names


@pytest.mark.parametrize("state", IMPORT_OUTCOMES)
def test_plan_binds_private_settings_review(plan_tree, monkeypatch, state):
    plan, _, root, candidate, baseline, run_dir = plan_tree()

    def review(baseline_defaults, live, candidate_defaults, override, review_path):
        assert baseline_defaults.is_file() and candidate_defaults.is_file()
        assert not override.exists()
        data = (FIXTURES / "review.json").read_bytes()
        review_path.write_bytes(data)
        if state != "ready":
            return ImportResult(state, None, {}, digest(data), IMPORT_OUTCOMES[state])
        return ImportResult(state, {"schema": 1, "path_entries": []}, {
            "add": 0, "replace": 0, "delete": 0, "path_replacement": 1, "dormant": 0
        }, digest(data))

    monkeypatch.setattr(plan, "_review_import", review)
    result = make_plan(plan, root, candidate, baseline, run_dir)
    if state != "ready":
        assert_refusal(result, "SETTINGS_REFUSED")
        assert not (run_dir / "plan.json").exists()
        assert (run_dir / "settings-review.json").is_file()
        return
    assert result.exit_code == 0
    content = json.loads(result.plan_path.read_bytes())
    settings = content["bindings"]["settings"]
    artifact = run_dir / settings["override_artifact"]
    assert settings["override_sha256"] == digest(artifact.read_bytes())
    assert not (root / "_sys/data/state/env-overrides.json").exists()
    assert plan.recheck_plan(result.plan_path, result.plan_id).exit_code == 0
    artifact.write_bytes(b"{}")
    assert plan.recheck_plan(result.plan_path, result.plan_id).reason_codes == ("PLAN_MISMATCH",)


def test_terminal_env_journal_is_bound(plan_tree):
    import zlib

    plan, _, root, candidate, baseline, run_dir = plan_tree()
    relative = "_sys/data/state/env-op.journal.jsonl"
    journal = root / relative
    journal.parent.mkdir(parents=True)
    events = [
        {"event": "PHASE", "name": "PLANNED", "op_id": "fixture", "kind": "fixture"},
        {"event": "POSTS", "names": ["receipt"]},
        {"event": "PHASE", "name": "COMMITTED"},
        {"event": "POST", "name": "receipt", "state": "done"},
    ]
    rows = []
    for event in events:
        data = json.dumps(event, sort_keys=True, separators=(",", ":")).encode()
        rows.append(encoded({**event, "crc": f"{zlib.crc32(data):08x}"}))
    journal.write_bytes(b"\n".join(rows) + b"\n")
    result = make_plan(plan, root, candidate, baseline, run_dir)
    assert result.exit_code == 0
    record = json.loads(result.plan_path.read_bytes())
    assert record["bindings"]["target_inputs"][relative] == digest(journal.read_bytes())
    assert plan.recheck_plan(result.plan_path, result.plan_id).exit_code == 0
    journal.write_bytes(b"\n".join(rows[:-1]) + b"\n")
    assert plan.recheck_plan(result.plan_path, result.plan_id).reason_codes == ("TARGET_BUSY",)


def test_externality_does_not_probe_an_inherited_target_temp(plan_tree, monkeypatch):
    plan, _, root, _, _, _ = plan_tree()
    with monkeypatch.context() as patch:
        for key in tuple(os.environ):
            if key.upper().startswith(plan._REDIRECT_PREFIXES) or key.upper() in {"PATH", "TEMP", "TMP"}:
                patch.delenv(key)
        patch.setenv("TEMP", str(root))

        def writes_probe():
            pytest.fail("tempfile.gettempdir() can write before checking containment")

        patch.setattr(plan.tempfile, "gettempdir", writes_probe)
        with pytest.raises(ValueError, match="^UNSAFE_PATH$"):
            plan._FilesystemProbes().external((root,))

@pytest.mark.parametrize("relation", (-1, 0, 1))
def test_plan_candidate_version_order(plan_tree, relation):
    plan, _, root, candidate, baseline, run_dir = plan_tree()
    version = f"8.4.{7 + relation}"
    write_zip(candidate, version, payload(version))
    result = make_plan(plan, root, candidate, baseline, run_dir)
    if relation > 0:
        assert result.exit_code == 0
        bindings = json.loads(result.plan_path.read_bytes())["bindings"]
        assert set(bindings["candidate"]) == {"path", "version", "zip_sha256", "manifest_sha256", "identity"}
        assert "source_commit" not in bindings and "exclude_roots" not in bindings
    else:
        assert_refusal(result, "INELIGIBLE_VERSION")


@pytest.mark.parametrize("problem", ("digest", "extra", "member-hash", "embedded-version", "replacement"))
def test_plan_checks_exact_zip(plan_tree, problem):
    plan, _, root, candidate, baseline, run_dir = plan_tree()
    expected = "BAD_DIGEST"
    if problem == "replacement":
        result = make_plan(plan, root, candidate, baseline, run_dir)
        assert result.exit_code == 0
        changed = payload("8.4.8")
        changed["Engram.exe"] = b"different wrapper"
        write_zip(candidate, "8.4.8", changed)
        assert plan.recheck_plan(result.plan_path, result.plan_id).reason_codes == ("PLAN_MISMATCH",)
        return
    if problem == "extra":
        write_zip(candidate, "8.4.8", payload("8.4.8"), extras=[("_sys/core/extra", b"extra")])
    elif problem == "member-hash":
        with zipfile.ZipFile(candidate) as archive:
            members = {name: archive.read(name) for name in archive.namelist()}
        members["Engram.exe"] = b"changed wrapper"
        with zipfile.ZipFile(candidate, "w") as archive:
            for name, data in members.items():
                archive.writestr(name, data)
    elif problem == "embedded-version":
        write_zip(candidate, "8.4.8", payload("8.4.9"))
        expected = "INELIGIBLE_VERSION"
    sha = "0" * 64 if problem == "digest" else None
    assert_refusal(make_plan(plan, root, candidate, baseline, run_dir, sha=sha), expected)


@pytest.mark.parametrize("member", (MANIFEST, VERSION, DEFAULTS, "Engram.exe"))
@pytest.mark.parametrize("extra", (True, False), ids=("overrun", "short"))
@pytest.mark.parametrize("archive_role", ("candidate", "baseline"))
def test_plan_bounds_bytes_read_from_archive(plan_tree, monkeypatch, member, extra, archive_role):
    plan, _, root, candidate, baseline, run_dir = plan_tree()
    open_member = zipfile.ZipFile.open
    archive_path = candidate if archive_role == "candidate" else baseline

    def altered_member(archive, name, *args, **kwargs):
        stream = open_member(archive, name, *args, **kwargs)
        if name == member and Path(archive.fp.name) == archive_path:
            with stream:
                data = stream.read()
            return io.BytesIO(data + b"extra bytes" if extra else data[:-1])
        return stream

    monkeypatch.setattr(zipfile.ZipFile, "open", altered_member)
    expected = "BAD_DIGEST" if archive_role == "candidate" else "UNTRUSTED_BASELINE"
    assert_refusal(make_plan(plan, root, candidate, baseline, run_dir), "COVERAGE_UNKNOWN" if extra else expected)


def test_plan_checks_root_length_before_other_paths(plan_tree, monkeypatch):
    plan, _, root, candidate, baseline, run_dir = plan_tree()
    checked = []
    check_length = plan._length

    def record_length(path):
        checked.append(path)
        check_length(path)

    monkeypatch.setattr(plan, "_length", record_length)
    monkeypatch.setattr(plan, "MAX_WINDOWS_PATH_UNITS", len(str(root).encode("utf-16-le")) // 2 - 1)
    assert_refusal(make_plan(plan, root, candidate, baseline, run_dir), "UNSAFE_PATH")
    assert checked == [root]


@pytest.mark.parametrize("history", (None, "canonical", "physical"))
def test_plan_refuses_mapped_state_retirement(plan_tree, history):
    plan, _, root, candidate, baseline, run_dir = plan_tree()
    result = make_plan(plan, root, candidate, baseline, run_dir)
    physical = root / "system" if history != "canonical" else root / "_sys"
    if physical.name != "_sys":
        (root / "_sys").rename(physical)
    override = physical / "data/state/env-overrides.json"
    override.parent.mkdir(parents=True)
    override.write_bytes(b'{"schema":1}')
    if history is not None:
        manifest = physical / "core/release-manifests/8.3.1.json"
        manifest.parent.mkdir()
        name = f"{'system' if history == 'canonical' else physical.name}/data/state/env-overrides.json"
        manifest.write_bytes(encoded({"version": "8.3.1", "files": {name: digest(override.read_bytes())}}))
    assert_refusal(make_plan(plan, root, candidate, baseline, run_dir), "UNSAFE_PATH")
    assert plan.recheck_plan(result.plan_path, result.plan_id).reason_codes == ("UNSAFE_PATH",)
    assert override.read_bytes() == b'{"schema":1}'


def fields(node, prefix=()):
    for name, value in node.items():
        path = (*prefix, name)
        yield path
        if isinstance(value, dict):
            yield from fields(value, path)


def test_recheck_compares_every_schema_binding(plan_tree):
    plan, _, root, candidate, baseline, run_dir = plan_tree()
    result = make_plan(plan, root, candidate, baseline, run_dir)
    record = json.loads(result.plan_path.read_bytes())

    for field in fields(record["bindings"]):
        changed = json.loads(encoded(record["bindings"]))
        parent = changed
        for name in field[:-1]:
            parent = parent[name]
        parent.pop(field[-1])
        body = {"schema": 1, "bindings": changed}
        plan_id = digest(json.dumps(body, sort_keys=True, separators=(",", ":")).encode())
        result.plan_path.write_bytes(encoded({**body, "plan_id": plan_id}))
        assert plan.recheck_plan(result.plan_path, plan_id).reason_codes == ("PLAN_MISMATCH",), field


@pytest.mark.parametrize(
    "field", tuple(fields(json.loads((FIXTURES / "baseline-receipt.json").read_bytes()))),
    ids=lambda field: ".".join(field),
)
def test_plan_accepts_baseline_receipt_and_binds_every_field(plan_tree, field):
    plan, _, root, candidate, baseline, run_dir = plan_tree()
    receipt = baseline.with_name("baseline-receipt.json")
    data = json.loads((FIXTURES / receipt.name).read_bytes())
    with zipfile.ZipFile(baseline) as archive:
        for key, member in (("manifest", MANIFEST), ("defaults", DEFAULTS)):
            content = archive.read(member)
            receipt.with_name(data[key]["path"]).write_bytes(content)
            data[key]["sha256"] = digest(content)
    receipt.write_bytes(encoded(data))
    result = make_plan(plan, root, candidate, receipt, run_dir)
    assert result.exit_code == 0
    assert plan.recheck_plan(result.plan_path, result.plan_id).exit_code == 0
    parent = data
    for name in field[:-1]:
        parent = parent[name]
    parent.pop(field[-1])
    receipt.write_bytes(encoded(data))
    assert_refusal(make_plan(plan, root, candidate, receipt, run_dir), "UNTRUSTED_BASELINE")
    assert plan.recheck_plan(result.plan_path, result.plan_id).reason_codes == ("PLAN_MISMATCH",)


EVIDENCE_FIELDS = tuple(json.loads((FIXTURES / "evidence.json").read_bytes()))


@pytest.mark.parametrize("field", (None, *EVIDENCE_FIELDS))
def test_plan_binds_reviewed_coverage_evidence(plan_tree, monkeypatch, field):
    plan, probes, root, candidate, baseline, run = plan_tree()
    real = plan._FilesystemProbes()
    monkeypatch.setattr(probes, "coverage", real.coverage)
    monkeypatch.setattr(probes, "quiescent", real.quiescent)
    evidence = json.loads((FIXTURES / "evidence.json").read_bytes())
    info = root.stat()
    evidence["root_identity"] = [info.st_dev, info.st_ino]
    evidence["baseline_manifest_sha256"] = digest((root / MANIFEST).read_bytes())
    evidence["candidate_zip_sha256"] = digest(candidate.read_bytes())
    for group in ("sentinels", "runtime_inputs"):
        evidence[group] = {name: digest((root / name).read_bytes()) for name in evidence[group]}
    run.mkdir()
    path = run / "preflight-evidence.json"
    path.write_bytes(encoded(evidence))
    result = make_plan(plan, root, candidate, baseline, run)
    assert result.exit_code == 0
    assert plan.recheck_plan(result.plan_path, result.plan_id).exit_code == 0
    if field is None:
        path.unlink()
    else:
        evidence.pop(field)
        path.write_bytes(encoded(evidence))
    assert_refusal(make_plan(plan, root, candidate, baseline, run), "COVERAGE_UNKNOWN")
    assert plan.recheck_plan(result.plan_path, result.plan_id).reason_codes == ("COVERAGE_UNKNOWN",)


def test_plan_seals_trusted_historical_retirement(plan_tree, monkeypatch):
    plan, probes, root, candidate, baseline, run = plan_tree()
    history = "_sys/core/release-manifests/8.3.1.json"
    obsolete = "_sys/core/legacy/old.py"
    obsolete_path = root / obsolete
    obsolete_path.parent.mkdir()
    obsolete_path.write_bytes(b"retire me")
    history_path = root / history
    history_path.parent.mkdir()
    history_path.write_bytes(encoded({"version": "8.3.1", "files": {
        obsolete: digest(obsolete_path.read_bytes()).upper(),
        "_sys/data/state/env-overrides.json": "a" * 64,
    }}))
    original = probes.coverage

    def coverage(*args):
        return original(*args) | {"historical_manifests": {history: digest(history_path.read_bytes())}}

    monkeypatch.setattr(probes, "coverage", coverage)
    result = make_plan(plan, root, candidate, baseline, run)
    assert result.exit_code == 0
    bindings = json.loads(result.plan_path.read_bytes())["bindings"]
    assert obsolete in bindings["retirement"]["paths"]
    assert "_sys/core/legacy" in bindings["retirement"]["empty_parents"]
    assert "_sys/data/state/env-overrides.json" not in bindings["retirement"]["paths"]
    assert obsolete_path.read_bytes() == b"retire me"


def test_failed_plan_record_write_leaves_no_partial_file(plan_tree, monkeypatch):
    plan, _, root, candidate, baseline, run = plan_tree()
    replace = os.replace

    def fail_plan(source, destination):
        if destination.name == "plan.json":
            raise OSError("fixture write failure")
        replace(source, destination)

    monkeypatch.setattr(plan.os, "replace", fail_plan)
    assert_refusal(make_plan(plan, root, candidate, baseline, run), "RECORD_IO")
    assert not (run / "plan.json").exists()
    assert not list(run.glob(".wp3-*"))

def test_noncanonical_historical_state_refuses_without_coverage(plan_tree, monkeypatch):
    plan, probes, root, candidate, baseline, run = plan_tree()
    historical = root / "_sys/core/release-manifests/8.3.1.json"
    historical.parent.mkdir()
    historical.write_bytes(encoded({"version": "8.3.1", "files": {
        "_sys/DATA/state/env-overrides.json": "a" * 64,
    }}))
    monkeypatch.setattr(probes, "coverage", lambda *_: None)
    assert_refusal(make_plan(plan, root, candidate, baseline, run), "UNSAFE_PATH")


@pytest.mark.parametrize("protected", ("override", "runtime", "sentinel"))
def test_plan_refuses_coverage_writes_to_protected_inputs(plan_tree, monkeypatch, protected):
    plan, probes, root, candidate, baseline, run = plan_tree()
    original = probes.coverage

    def coverage(*args):
        item = original(*args)
        path = {
            "override": "_sys/data/state/env-overrides.json",
            "runtime": "_sys/data/state/python-origin.json",
            "sentinel": "_sys/data/state/session.json",
        }[protected]
        if protected != "override":
            target = root / path
            target.parent.mkdir(parents=True)
            target.write_bytes(b"protected fixture")
            if protected == "sentinel":
                item["sentinels"] = (path,)
            else:
                item["runtime_inputs"] = {path: digest(target.read_bytes())}
        return item | {"write_paths": (path,)}

    monkeypatch.setattr(probes, "coverage", coverage)
    assert_refusal(make_plan(plan, root, candidate, baseline, run), "UNSAFE_PATH")


def test_plan_refuses_managed_winget_root(plan_tree, tmp_path, monkeypatch):
    plan, _, root, candidate, baseline, run = plan_tree()
    local = tmp_path / "profile-data"
    package = local / "Microsoft/WinGet/Packages" / root.name
    package.parent.mkdir(parents=True)
    root.rename(package)
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    assert_refusal(make_plan(plan, package, candidate, baseline, run), "UNTRUSTED_BASELINE")


def test_plan_replan_clears_stale_override_and_binds_noop(plan_tree, monkeypatch):
    plan, _, root, candidate, baseline, run = plan_tree()
    original = plan._review_import
    private_value = "invented-setting-for-redaction"
    def review(*args):
        result = original(*args)
        result.actions = {"schema": 1, "env_vars": {"FIXTURE": {"op": "add", "value": private_value}}}
        result.counts["add"] = 1
        return result

    with monkeypatch.context() as patch:
        patch.setattr(plan, "_review_import", review)
        staged = make_plan(plan, root, candidate, baseline, run)
        assert staged.exit_code == 0
        assert private_value.encode() not in staged.plan_path.read_bytes()
    new = make_plan(plan, root, candidate, baseline, run)
    assert new.exit_code == 0
    artifact = run / "approved-env-overrides.json"
    assert not artifact.exists()
    assert plan.recheck_plan(new.plan_path, new.plan_id).exit_code == 0
    artifact.write_bytes(b"{}")
    assert plan.recheck_plan(new.plan_path, new.plan_id).reason_codes == ("PLAN_MISMATCH",)

def test_plan_binds_installed_handoff_footprint(plan_tree):
    plan, _, root, candidate, baseline, run = plan_tree()
    result = make_plan(plan, root, candidate, baseline, run)
    assert result.exit_code == 0
    bindings = json.loads(result.plan_path.read_bytes())["bindings"]
    assert {"Engram.exe.old", "_sys/data/state/env-op.lock"} <= set(bindings["write_paths"])
    stage = Path(bindings["backups"]["helper"]).parent.relative_to(root).as_posix()
    with zipfile.ZipFile(candidate) as bundle:
        overlay = set(bundle.namelist())
    expected = {f"{stage}/{name}" for name in (
        "update.zip", "plan.json", "journal.json", "core_update_helper.ps1",
    )}
    expected.update(f"{stage}/staged/{name}" for name in overlay)
    expected.update(f"{stage}/backup/{name}" for name in overlay if (root / name).is_file())
    assert set(bindings["helper_write_paths"]) == expected
    assert expected.isdisjoint(bindings["write_paths"])
    assert all(bindings["target_inputs"][name] is None for name in expected)
    assert all(not (root / name).exists() for name in expected)


def test_plan_leaves_only_approved_settings_records(plan_tree):
    plan, _, root, candidate, baseline, run = plan_tree()
    result = make_plan(plan, root, candidate, baseline, run)
    assert result.exit_code == 0
    assert {path.name for path in run.iterdir()} == {"plan.json", "settings-review.json"}

WINDOWS_PATH_CASES = {
    "absolute": ("/absolute", "C:/drive", "//server/share", r"\?\C:\device"),
    "relative": ("_sys/../escape", "_sys/./dot", "_sys//empty"),
    "trailing": ("_sys/core/trailing.", "_sys/core/trailing "),
    "wildcard": tuple(f"_sys/core/file{token}tail" for token in '*?[]`'),
    "special-character": tuple(f"_sys/core/file{token}tail" for token in '<>:"\\|'),
    "device": tuple(
        f"_sys/core/{name}.txt" for name in
        ("CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
         *(f"{prefix}{suffix}" for prefix in ("COM", "LPT") for suffix in "0123456789¹²³"))
    ),
}


@pytest.mark.parametrize(("category", "name"), [
    (category, name) for category, names in WINDOWS_PATH_CASES.items() for name in names
])
def test_plan_refuses_windows_path_categories(plan_tree, category, name):
    assert name in WINDOWS_PATH_CASES[category]
    plan, _, root, candidate, baseline, run = plan_tree()
    raw_name = name.replace(chr(92), "@")
    write_zip(candidate, "8.4.8", payload("8.4.8"), extras=[(raw_name, b"unsafe")])
    if raw_name != name:
        candidate.write_bytes(candidate.read_bytes().replace(raw_name.encode(), name.encode()))
    assert_refusal(make_plan(plan, root, candidate, baseline, run), "UNSAFE_PATH")


def test_plan_rejects_candidate_historical_manifest(plan_tree):
    plan, _, root, candidate, baseline, run = plan_tree()
    members = payload("8.4.8")
    members["_sys/core/release-manifests/8.3.1.json"] = encoded({
        "version": "8.3.1", "files": {"system/data/state/env-overrides.json": "a" * 64},
    })
    write_zip(candidate, "8.4.8", members)
    assert_refusal(make_plan(plan, root, candidate, baseline, run), "UNSAFE_PATH")

def test_plan_applies_all_lifecycle_anchor_guards(plan_tree):
    plan, _, root, candidate, baseline, run = plan_tree()
    result = make_plan(plan, root, candidate, baseline, run)
    for relative in sorted(plan._STAGE_ANCHORS):
        path = root / relative
        absent = [parent for parent in path.parents if not parent.exists()]
        path.mkdir(parents=True)
        assert_refusal(make_plan(plan, root, candidate, baseline, run), "TARGET_BUSY")
        assert plan.recheck_plan(result.plan_path, result.plan_id).reason_codes == ("TARGET_BUSY",)
        path.rmdir()
        for parent in absent:
            parent.rmdir()


@pytest.mark.parametrize("shared", (False, True))
@pytest.mark.parametrize("delta", (-1, 0, 1))
@pytest.mark.parametrize("limited", ("target", "external"))
def test_preflight_rechecks_space_at_the_declared_threshold(plan_tree, monkeypatch, shared, delta, limited):
    plan, probes, root, candidate, baseline, run = plan_tree()
    result = make_plan(plan, root, candidate, baseline, run)
    assert result.exit_code == 0
    space = json.loads(result.plan_path.read_bytes())["bindings"]["rules"]["space"]
    requirements = {name: space[f"{name}_bytes"] + space["margin_bytes"] for name in ("target", "external")}
    if shared:
        requirements = dict.fromkeys(requirements, sum(requirements.values()) - space["margin_bytes"])
    requirements[limited] += delta

    def volume_space(path):
        name = "target" if path == root else "external"
        return ("shared" if shared else name), requirements[name]

    monkeypatch.setattr(probes, "volume_space", volume_space)
    expected = ("SPACE_UNAVAILABLE",) if delta < 0 else ()
    assert plan.recheck_plan(result.plan_path, result.plan_id).reason_codes == expected
    assert make_plan(plan, root, candidate, baseline, run).reason_codes == expected
