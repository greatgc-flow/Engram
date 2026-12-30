"""Prove that the public primary snapshots can be restored without legacy remotes."""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


def restore(dest, *args, script=ROOT / "packs/restore_sources.py"):
    return subprocess.run(
        [sys.executable, "-I", "-B", str(script), str(dest), *args],
        check=False,
        capture_output=True,
        text=True,
        timeout=90,
    )


def test_T093_offline_sources_and_legacy_payloads(tmp_path):
    out = tmp_path / "export"
    result = restore(out)
    assert result.returncode == 0, result.stderr
    for repo, count in (("ContentFlow", 213), ("portakit", 206), ("releases", 20)):
        assert sum(p.is_file() for p in (out / repo).rglob("*")) == count
    assert (out / "portakit/assets/aegis/Aegis-4.1.0-ps2.zip").read_bytes() == (
        ROOT / "packs/aegis/Aegis-4.1.0-ps2.zip"
    ).read_bytes()
    # Preserve historical bytes independently from updated development pins.
    name = "contentflow/tools.json"
    manifest = json.loads((ROOT / "packs/recovery/ContentFlow.json").read_bytes())
    raw = (out / "ContentFlow" / name).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == manifest["files"][name]["sha256"]
    current = json.loads((ROOT / "packs/contentflow" / name).read_bytes())
    assert {x["id"] for x in json.loads(raw)} == {x["id"] for x in current}
    assert restore(out).returncode != 0


def test_T095_reject_damaged_snapshot(tmp_path):
    import shutil

    root = tmp_path / "packs"
    root.mkdir()
    shutil.copyfile(ROOT / "packs/restore_sources.py", root / "restore_sources.py")
    shutil.copytree(ROOT / "packs/recovery", root / "recovery")
    next((root / "recovery").glob("*.zip")).write_bytes(b"broken")
    out = tmp_path / "restored"
    result = subprocess.run(
        [sys.executable, "-I", "-B", str(root / "restore_sources.py"), str(out)],
        capture_output=True,
        check=False,
    )
    assert result.returncode != 0 and not out.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="PortaKit requires Windows msvcrt")
@pytest.mark.timeout(940)
def test_restored_portakit_offline_regressions(tmp_path):
    out = tmp_path / "replay"
    result = restore(out)
    assert result.returncode == 0, result.stderr
    replay = subprocess.run(
        [sys.executable, "-I", "-B", "-m", "unittest", "discover", "-s", "tests"],
        cwd=out / "portakit",
        capture_output=True,
        check=False,
        timeout=900,
    )
    summary = replay.stderr.decode("utf-8", errors="replace")
    assert replay.returncode == 0, summary[-6000:]
    assert "Ran " in summary and "Ran 0 tests" not in summary and "OK" in summary


def test_T093_release_only_rescue(tmp_path, monkeypatch):
    import json

    from core import pack_artifact, pack_installed

    out = tmp_path / "rescue"
    result = restore(out, "--releases-only")
    assert result.returncode == 0, result.stderr
    assert [entry.name for entry in out.iterdir()] == ["releases"]
    assert "HOLD" in result.stdout
    assert sum(p.is_file() for p in out.rglob("*")) == 20
    host = ROOT / "_sys"
    catalog = json.loads((host / "defaults/packages/update-catalog.json").read_bytes())

    def unavailable(*args, **kwargs):
        raise OSError("original source unavailable")

    monkeypatch.setattr(pack_artifact, "download_exact", unavailable)
    for ref in catalog["releases"]:
        release = pack_installed._release(host, ref)
        root = tmp_path / ref["package_id"]
        root.mkdir()
        with pytest.raises(ValueError, match="download failed"):
            pack_artifact.ensure_artifact(root, release)
        monkeypatch.setattr(
            pack_artifact,
            "download_exact",
            lambda *a, **kw: pytest.fail("offline network"),
        )
        with pytest.raises(ValueError, match="--from"):
            pack_artifact.ensure_artifact(root, release, offline=True)
        source = out / "releases" / release.source_url.split("/download/")[1]
        target = pack_artifact.ensure_artifact(
            root, release, source=source, offline=True
        )
        assert target.read_bytes() == source.read_bytes()
        assert pack_artifact.ensure_artifact(root, release, offline=True) == target
        monkeypatch.setattr(pack_artifact, "download_exact", unavailable)


@pytest.mark.parametrize("extra", ["private-pr.json", "unapproved.gguf"])
def test_T094_reject_unlisted_export(tmp_path, extra):
    import hashlib
    import json
    import shutil
    import zipfile

    packs = tmp_path / "packs"
    recovery = packs / "recovery"
    recovery.mkdir(parents=True)
    for name in (
        "restore_sources.py",
        "releases.json",
        "recovery/releases.json",
        "recovery/releases.zip",
    ):
        shutil.copyfile(ROOT / "packs" / name, packs / name)
    archive = recovery / "releases.zip"
    index = recovery / "releases.json"
    doc = json.loads(index.read_bytes())
    with zipfile.ZipFile(archive, "a") as z:
        z.writestr(extra, b"fixture")
    doc["files"][extra] = {"sha256": hashlib.sha256(b"fixture").hexdigest(), "bytes": 7}
    doc["archive_sha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
    index.write_text(json.dumps(doc))
    out = tmp_path / "blocked"
    result = restore(out, "--releases-only", script=packs / "restore_sources.py")
    assert result.returncode != 0 and "Unapproved release inventory" in result.stderr
    assert not out.exists() and archive.exists()


RELEASE_BYTES = b"disposable replacement"
RELEASE_SHA256 = hashlib.sha256(RELEASE_BYTES).hexdigest()


@pytest.fixture
def replacement(tmp_path):
    path = tmp_path / "private replacement.zip"
    path.write_bytes(RELEASE_BYTES)
    return path


def release_fields(gate):
    fields = {}
    if gate in ("released_clients", "downstream", "support_window"):
        fields["release_sha256"] = RELEASE_SHA256
    if gate == "released_clients":
        fields.update(guide_reference="fixture", original_blocked=True, empty_cache=True)
    if gate in ("support_window", "downstream"):
        fields["supported_callers"] = []
    if gate == "downstream":
        fields["verified_routes"] = {}
    return fields


def test_T104_reject_mixed_release_evidence(tmp_path, replacement):
    from packs.review_migration import review

    packet = tmp_path / "packet.json"
    identity = dict(source="contentflow", revision="a" * 40)
    for gate in ("released_clients", "downstream", "support_window"):
        proof = dict(identity, gate=gate, result="PASS", reference="fixture", **release_fields(gate))

        def accepted(**change):
            raw = json.dumps(proof | change).encode()
            (tmp_path / gate).write_bytes(raw)
            packet.write_text(json.dumps(dict(identity, release_sha256=RELEASE_SHA256,
                                              evidence={gate: hashlib.sha256(raw).hexdigest()})))
            result = review(packet, release=replacement)
            assert RELEASE_SHA256 not in json.dumps(result)
            return gate not in result["missing"]

        assert accepted()
        assert not accepted(release_sha256="c" * 64)
        if gate == "released_clients":
            assert not accepted(guide_reference="")
            assert not accepted(original_blocked=False)
            assert not accepted(empty_cache=False)


def test_T104_downstream_requires_a_verified_route_for_every_caller(tmp_path, replacement):
    from packs.review_migration import review

    identity = dict(source="contentflow", revision="a" * 40)
    route = dict(route="reinstall", result="PASS", reference="local-proof")
    packet = tmp_path / "packet.json"

    def missing(routes):
        receipt = dict(identity, gate="downstream", release_sha256=RELEASE_SHA256, result="PASS", reference="local-inventory",
                       supported_callers=["interactive", "scheduled"], verified_routes=routes)
        raw = json.dumps(receipt).encode()
        (tmp_path / "downstream").write_bytes(raw)
        evidence = {"downstream": hashlib.sha256(raw).hexdigest()}
        packet.write_text(json.dumps(dict(identity, release_sha256=RELEASE_SHA256, evidence=evidence)), encoding="utf-8")
        result = review(packet, release=replacement)
        assert "scheduled" not in json.dumps(result)
        return "downstream" in result["missing"]

    assert missing({"interactive": route})
    assert missing({"interactive": route, "unknown": route})
    assert missing({"interactive": route, "scheduled": route | {"result": "NOT_RUN"}})
    assert missing({"interactive": route, "scheduled": route | {"reference": " "}})
    assert not missing({"interactive": route, "scheduled": route})


def test_T087_T095_T096_migration_evidence(tmp_path, replacement):
    import hashlib
    import json
    import runpy

    script = ROOT / "packs/review_migration.py"
    review = runpy.run_path(str(script))
    source = "portakit"
    gates = review["GATES"]
    receipt = tmp_path / "review.json"

    def check(*, with_file=True):
        receipt.write_text(json.dumps(doc))
        result = subprocess.run([sys.executable, "-I", str(script), str(receipt),
                                 *(["--release", str(replacement)] if with_file else [])],
                                capture_output=True, text=True, check=True)
        for private in (replacement.name, RELEASE_SHA256, RELEASE_BYTES.decode()):
            assert private not in result.stdout + result.stderr
        return json.loads(result.stdout)

    doc = {"source": source, "revision": "a" * 40, "release_sha256": RELEASE_SHA256, "evidence": {}, "outside_writes": ["profile"]}
    assert check(with_file=False)["portable"] == "CONDITIONAL"
    assert check(with_file=False)["retirement"] == "HOLD"
    for key in gates:
        fields = release_fields(key)
        raw = json.dumps({"source": source, "revision": doc["revision"], "gate": key,
                          "result": "PASS", "reference": "fixture", **fields}).encode()
        (tmp_path / key).write_bytes(raw)
        doc["evidence"][key] = hashlib.sha256(raw).hexdigest()
    blocked = ["released_clients", "downstream", "support_window"]
    assert check(with_file=False)["missing"] == blocked
    for data in (b"", b"other replacement"):
        replacement.write_bytes(data)
        result = check()
        assert result["retirement"] == "HOLD" and result["missing"] == blocked
    replacement.write_bytes(RELEASE_BYTES)
    assert check()["retirement"] == "ARCHIVE_CANDIDATE"
    for key in ("issues", "tags", "sidecars", "restore"):
        proof = tmp_path / key
        raw = proof.read_bytes()
        proof.unlink()
        assert check()["missing"] == [key]
        proof.write_bytes(b"changed")
        assert check()["retirement"] == "HOLD"
        proof.write_bytes(raw)


def test_T104_recover_documented_3132_inputs(tmp_path):
    """Check each documented legacy command against actual files from the public export."""
    guide = (ROOT / "docs/design/app-manager/README.md").read_text(encoding="utf-8")
    out = tmp_path / "Engram Rescue"
    result = restore(out, "--releases-only")
    assert result.returncode == 0, result.stderr
    catalog = json.loads((ROOT / "_sys/defaults/packages/update-catalog.json").read_bytes())
    for ref in catalog["releases"]:
        source = out / "releases" / ref["source_url"].split("/download/")[1]
        manifest = source.with_suffix(".manifest.json").read_bytes()
        assert hashlib.sha256(manifest).hexdigest() == ref["manifest_sha256"]
        assert source.is_file()
        path = str(source.relative_to(tmp_path)).replace("/", "\\")
        command = f'.\\engram.cmd pack install {ref["package_id"]} --from "D:\\{path}"'
        assert command in guide.splitlines()
        assert command + " --verify-only" in guide.splitlines()


def test_T104_standalone_rescue_kit(tmp_path):
    from zipfile import ZipFile

    first = tmp_path / "first.zip"
    other = tmp_path / "repeat.zip"
    for dest in (first, other):
        result = restore(dest, "--rescue-3132")
        assert result.returncode == 0, result.stderr
    assert first.read_bytes() == other.read_bytes()
    from tools.feasibility.windows_pack_recovery import RESCUE_SHA256
    assert hashlib.sha256(first.read_bytes()).hexdigest() == RESCUE_SHA256
    assert restore(first, "--rescue-3132").returncode != 0
    with ZipFile(first) as kit, ZipFile(ROOT / "packs/recovery/releases.zip") as source:
        selected = [p for p in source.namelist() if p.startswith(("contentflow-v0.2.1/", "ai-v0.1.0/"))]
        assert len(selected) == 10
        # Match Windows ordering even on case-sensitive build hosts.
        ordered = sorted(selected, key=lambda name: (not name.startswith("contentflow-"), name.casefold()))
        assert kit.namelist() == ["README.md"] + ["releases/" + name for name in ordered]
        for name in selected:
            assert kit.read("releases/" + name) == source.read(name)
        guide = kit.read("README.md").decode("utf-8")
        assert "--verify-only" in guide and "restore_sources.py" not in guide
        assert "3.13.2" in guide and "3.12" in guide


def test_T101_private_restore_requires_distinct_hosts_and_both_probes(tmp_path, replacement):
    from packs.review_migration import GATES, review

    identity = {"source": "private-fixture", "revision": "a" * 40}
    packet = tmp_path / "packet.json"
    evidence = {}

    def record(gate, **fields):
        raw = json.dumps(dict(identity, gate=gate, result="PASS", reference="local-only", **fields)).encode()
        (tmp_path / gate).write_bytes(raw)
        evidence[gate] = hashlib.sha256(raw).hexdigest()
        packet.write_text(json.dumps(dict(identity, release_sha256=RELEASE_SHA256, evidence=evidence)), encoding="utf-8")

    for gate in GATES:
        record(gate, **release_fields(gate))
    assert review(packet, release=replacement)["missing"] == ["restore"]
    backup = tmp_path / "private-copy"
    payload = b"local test backup"
    backup.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    answer = tmp_path / "private-result"
    expected = b"stable-record-id"
    answer.write_bytes(expected)
    expected_digest = hashlib.sha256(expected).hexdigest()
    output = tmp_path / "local-inference.json"
    model = "b" * 64
    response = dict(schema_version=1, provider="ollama", model="local:fixture", model_digest=model,
                    response="private synthetic output")
    output.write_text(json.dumps(response))
    proof = dict(expected_model_sha256=model, inference_sha256=hashlib.sha256(output.read_bytes()).hexdigest(),
                 expected_retrieval_sha256=expected_digest, source_host="alpha", target_host="beta", backup_sha256=digest,
                 verified_sha256=digest, original_detached=True, inference="PASS", retrieval="PASS")
    for change in ({"target_host": "alpha"}, {"original_detached": False}, {"inference": "NOT_RUN"},
                   {"retrieval": "FAIL"}, {"verified_sha256": "d" * 64}, {"expected_retrieval_sha256": None}):
        record("restore", **(proof | change))
        assert review(packet, backup, answer, release=replacement, inference=output)["retirement"] == "HOLD"
    record("restore", **proof)
    assert review(packet, release=replacement, inference=output)["missing"] == ["restore"]
    assert review(packet, backup, release=replacement, inference=output)["missing"] == ["restore"]
    assert review(packet, backup, answer, release=replacement)["missing"] == ["restore"]
    for change in ({"model_digest": "c" * 64}, {"response": "  "}, {"status": "FAIL"}):
        output.write_text(json.dumps(response | change))
        record("restore", **(proof | {"inference_sha256": hashlib.sha256(output.read_bytes()).hexdigest()}))
        assert review(packet, backup, answer, release=replacement, inference=output)["missing"] == ["restore"]
    record("restore", **proof)
    output.write_text(json.dumps(response | {"response": "substituted"}))
    assert review(packet, backup, answer, release=replacement, inference=output)["missing"] == ["restore"]
    output.write_text(json.dumps(response))
    assert not review(packet, backup, answer, release=replacement, inference=output)["missing"]
    answer.write_bytes(b"wrong-record-id")
    assert review(packet, backup, answer, release=replacement, inference=output)["missing"] == ["restore"]
    answer.write_bytes(expected)
    record("restore", **(proof | {"expected_retrieval_sha256": digest}))
    assert review(packet, backup, backup, release=replacement, inference=output)["missing"] == ["restore"]
    record("restore", **proof)
    # Even a separate file cannot prove recovery by copying the public replacement.
    for role in ("backup", "retrieval"):
        copy = tmp_path / "release-copy"
        copy.write_bytes(replacement.read_bytes())
        if role == "backup":
            record("restore", **(proof | {"backup_sha256": RELEASE_SHA256, "verified_sha256": RELEASE_SHA256}))
            result = review(packet, copy, answer, release=replacement, inference=output)
        else:
            record("restore", **(proof | {"expected_retrieval_sha256": RELEASE_SHA256}))
            result = review(packet, backup, copy, release=replacement, inference=output)
        assert result["missing"] == ["restore"]
        # The declared public digest still cannot count as private data before delivery.
        pending = review(packet, copy if role == "backup" else backup,
                         copy if role == "retrieval" else answer, inference=output)
        assert "restore" in pending["missing"] and "released_clients" in pending["missing"]
        # A stale packet cannot turn the actual replacement into a private backup or query result.
        doc = json.loads(packet.read_bytes())
        doc["release_sha256"] = "d" * 64
        packet.write_text(json.dumps(doc), encoding="utf-8")
        stale = review(packet, copy if role == "backup" else backup, copy if role == "retrieval" else answer,
                       release=replacement, inference=output)
        assert "restore" in stale["missing"] and "released_clients" in stale["missing"]
    record("restore", **proof)
    backup.write_bytes(b"different copy")
    assert review(packet, backup, answer, release=replacement, inference=output)["missing"] == ["restore"]
    backup.write_bytes(payload)
    checked = subprocess.run(
        [sys.executable, "-I", str(ROOT / "packs/review_migration.py"), str(packet),
         "--backup", str(backup), "--retrieval", str(answer), "--inference", str(output),
         "--release", str(replacement)], capture_output=True, text=True, timeout=30, check=True,
    )
    for private in (backup.name, digest, answer.name, expected.decode(), expected_digest, output.name,
                    model, response["response"], response["model"], proof["inference_sha256"]):
        assert private not in checked.stdout + checked.stderr
    result = json.loads(checked.stdout)
    assert result["retirement"] == "ARCHIVE_CANDIDATE"
    assert all(value not in json.dumps(result) for value in ("alpha", "beta", "private-fixture", "local-only"))
    absent = tmp_path / "private-fixture.json"
    failed = subprocess.run([sys.executable, "-I", str(ROOT / "packs/review_migration.py"), str(absent)],
                            capture_output=True, text=True, timeout=30)
    assert failed.returncode == 1 and "HOLD" in failed.stderr
    assert "private-fixture" not in failed.stdout + failed.stderr


def test_T104_reject_substituted_client_before_extracting(tmp_path):
    from tools.feasibility.windows_pack_recovery import extract_released_client
    from zipfile import ZipFile

    snapshot = tmp_path / "portable.zip"
    target = tmp_path / "client"
    with ZipFile(snapshot, "w") as fixture:
        fixture.writestr("engram.cmd", "unreviewed")
    with pytest.raises(ValueError, match="3.13.2"):
        extract_released_client(snapshot, target)
    assert not target.exists()


def test_history_comparison_includes_unmerged_pulls(tmp_path):
    source = tmp_path / "private-source.git"
    copy = tmp_path / "restored.git"

    def git(repo, *args):
        return subprocess.check_output(
            ["git", "-C", str(repo), "-c", "user.name=Fixture",
             "-c", "user.email=fixture@example.invalid", *args], text=True,
        ).strip()

    def compare(other, *options):
        result = subprocess.run(
            [sys.executable, "-I", str(ROOT / "packs/review_migration.py"),
             "--compare-history", str(source), str(other), *options],
            capture_output=True, text=True, timeout=30,
        )
        assert source.name not in result.stdout + result.stderr
        return result

    git(tmp_path, "init", "--bare", "-b", "main", str(source))
    tree = git(source, "write-tree")
    base = git(source, "commit-tree", tree, "-m", "base")
    tip = git(source, "commit-tree", tree, "-p", base, "-m", "unmerged")
    git(source, "update-ref", "refs/heads/main", base)
    git(source, "tag", "-a", "v1", "-m", "release", base)
    git(source, "update-ref", "refs/pull/7/head", tip)
    git(tmp_path, "clone", "--mirror", "--no-local", str(source), str(copy))
    result = compare(copy)
    assert result.returncode == 0
    assert json.loads(result.stdout) == {
        "git_history": "PASS", "branches": 1, "tags": 1, "pull_heads": 1,
        "commits": 2, "retirement": "HOLD",
    }
    inventory = tmp_path / "private-refs"
    rows = git(tmp_path, "ls-remote", "--refs", str(source), "refs/heads/*", "refs/tags/*", "refs/pull/*/head")
    inventory.write_text(rows, encoding="utf-8")
    verified = compare(copy, "--advertised-refs", str(inventory))
    assert verified.returncode == 0
    assert json.loads(verified.stdout)["advertised_refs"] == "PASS"
    bundle = tmp_path / "private.bundle"
    git(source, "bundle", "create", str(bundle), "HEAD", "--branches", "--tags", "--glob=refs/pull/*/head")

    def replay():
        result = subprocess.run(
            [sys.executable, "-I", str(ROOT / "packs/review_migration.py"), "--check-bundle",
             str(bundle), "--advertised-refs", str(inventory)],
            capture_output=True, text=True, timeout=30,
        )
        assert not any(value in result.stdout + result.stderr for value in (tip, bundle.name, inventory.name))
        return result

    assert json.loads(replay().stdout) == json.loads(verified.stdout)
    # Both local copies omit an advertised PR head.
    inventory.write_text(rows + f"\n{tip}\trefs/pull/8/head\n", encoding="utf-8")
    assert replay().returncode == 1
    inventory.write_text(rows, encoding="utf-8")
    bundle.write_bytes(bundle.read_bytes()[:32])
    assert replay().returncode == 1
    inventory.write_text(rows + f"\n{tip}\trefs/pull/8/head\n", encoding="utf-8")
    incomplete = compare(copy, "--advertised-refs", str(inventory))
    assert incomplete.returncode == 1 and "HOLD" in incomplete.stderr
    for private in (inventory.name, tip, "refs/pull/8/head"):
        assert private not in incomplete.stdout + incomplete.stderr
    assert compare(source).returncode == 1
    assert compare(tmp_path / "missing").returncode == 1
    git(copy, "update-ref", "-d", "refs/pull/7/head")
    assert compare(copy).returncode == 1
    git(copy, "update-ref", "refs/pull/7/head", tip)
    git(copy, "tag", "-f", "v1", base)
    assert compare(copy).returncode == 1


def test_T104_changed_rescue_never_starts_client(tmp_path):
    from tools.feasibility import windows_pack_recovery as drill

    media = tmp_path / "readonly"
    media.mkdir()
    kit = media / "Engram-3.13.2-Lite-Rescue.zip"
    kit.write_bytes(b"changed")
    with pytest.raises(ValueError, match="rescue ZIP digest"):
        drill.rehearse_legacy_rescue(tmp_path, tmp_path / "python", media)
    assert not (tmp_path / "client").exists()
    assert kit.read_bytes() == b"changed"


@pytest.mark.parametrize("damage", ["settings", "entry", "missing-ai", "early-install"])
def test_T104_partial_rescue_requires_retained_contentflow(tmp_path, damage):
    from tools.feasibility import windows_pack_recovery as drill

    registry = tmp_path / "registry.json"
    marker = tmp_path / "setting.txt"
    original = {"package_id": "contentflow", "active_generation": "first", "state": "INSTALLED"}
    ai = {"package_id": "ai", "state": "INSTALLED"}
    marker.write_bytes(b"retained settings")
    entries = [dict(original)]
    if damage == "settings":
        marker.write_bytes(b"reset")
    if damage == "entry":
        entries[0]["active_generation"] = "different"
    if damage != "missing-ai":
        entries.append(ai)
    registry.write_text(json.dumps({"entries": entries}), encoding="utf-8")
    with pytest.raises(ValueError, match="partial rescue"):
        drill.check_partial_rescue(registry, marker, original, installed=damage != "early-install")


def test_T104_reconcile_routes_with_independent_support_inventory(tmp_path, replacement):
    from packs.review_migration import GATES, review

    packet = tmp_path / "review.json"
    identity = dict(source="portakit", revision="a" * 40)
    evidence = {}

    def record(gate, **changes):
        row = dict(identity, gate=gate, result="PASS", reference="fixture", **release_fields(gate))
        raw = json.dumps(row | changes).encode()
        (tmp_path / gate).write_bytes(raw)
        evidence[gate] = hashlib.sha256(raw).hexdigest()
        packet.write_text(json.dumps(dict(identity, release_sha256=RELEASE_SHA256, evidence=evidence)))

    def check():
        result = review(packet, release=replacement)
        assert "private-job" not in json.dumps(result)
        return result

    for gate in GATES:
        record(gate)
    record("support_window", supported_callers=["private-job", "desktop"])
    route = dict(route="reinstall", result="PASS", reference="local-proof")
    # Both fields agree internally but omit the same supported job.
    record("downstream", supported_callers=["desktop"], verified_routes={"desktop": route})
    assert check()["retirement"] == "HOLD"
    assert check()["missing"] == ["downstream"]
    record("downstream", supported_callers=["desktop", "private-job"],
           verified_routes={"desktop": route, "private-job": route})
    assert check()["retirement"] == "ARCHIVE_CANDIDATE"
    for invalid in (None, ["desktop", "desktop", "private-job"], ["desktop", " "]):
        record("support_window", supported_callers=invalid)
        assert "support_window" in check()["missing"]


@pytest.mark.parametrize("retained,missing", [("ai", "contentflow"), ("contentflow", "ai")])
def test_T104_partial_rescue_accepts_either_installed_pack(tmp_path, retained, missing):
    from tools.feasibility import windows_pack_recovery as drill

    registry = tmp_path / "registry.json"
    marker = tmp_path / "setting.txt"
    marker.write_bytes(b"retained settings")
    original = {"package_id": retained, "active_generation": "first", "state": "INSTALLED"}
    entries = [dict(original)]
    registry.write_text(json.dumps({"entries": entries}), encoding="utf-8")
    drill.check_partial_rescue(registry, marker, original, installed=False)
    entries.append({"package_id": missing, "state": "INSTALLED"})
    registry.write_text(json.dumps({"entries": entries}), encoding="utf-8")
    drill.check_partial_rescue(registry, marker, original, installed=True)
    entries[0]["active_generation"] = "changed"
    registry.write_text(json.dumps({"entries": entries}), encoding="utf-8")
    with pytest.raises(ValueError, match="partial rescue"):
        drill.check_partial_rescue(registry, marker, original, installed=True)


def test_T104_hosted_records_cover_each_git_pull_and_discussion(tmp_path):
    from packs.review_migration import check_records

    refs = {b"refs/pull/7/head": b"a" * 40}
    records = {
        "pulls": [{"number": 7, "head": {"sha": "a" * 40}}],
        "issues": [{"number": 7, "pull_request": {}, "comments": 0}, {"number": 8, "comments": 1}],
        "issues_comments": [{"id": 10, "issue_url": "https://example.invalid/issues/8"}],
        "reviews": {"7": []},
    }

    def write(name, value):
        (tmp_path / (name + ".json")).write_text(json.dumps(value), encoding="utf-8")

    for name, value in records.items():
        write(name, value)
    assert check_records(tmp_path, refs) == {"issues": 1, "pulls": 1, "comments": 1, "reviews": 0}
    for key, damaged in (("reviews", {}), ("pulls", []), ("issues_comments", []),
                         ("pulls", [{"number": 7, "head": {"sha": "b" * 40}}])):
        write(key, damaged)
        with pytest.raises(ValueError):
            check_records(tmp_path, refs)
        write(key, records[key])
    with pytest.raises(ValueError):
        check_records(tmp_path, {**refs, b"refs/pull/9/head": b"b" * 40})


@pytest.mark.parametrize("damage", ["activated", "partial", "wrong-error", "success", None])
def test_T104_released_download_must_fail_cleanly_before_rescue(tmp_path, damage):
    from tools.feasibility import windows_pack_recovery as drill

    registry, cache = tmp_path / "registry", tmp_path / "cache"
    cache.mkdir()
    if damage == "activated":
        registry.write_bytes(b"state")
    if damage == "partial":
        (cache / "payload.zip.partial").write_bytes(b"incomplete")
    result = subprocess.CompletedProcess([], 0 if damage == "success" else 1, b"",
                                         b"Wrong policy" if damage == "wrong-error" else b"Pack download failed (URLError).")
    if damage:
        with pytest.raises(ValueError, match="download"):
            drill.check_blocked_download(result, registry, cache)
    else:
        drill.check_blocked_download(result, registry, cache)


@pytest.mark.parametrize("damage", ["registry", "previous", "new", "partial", None])
def test_T104_failed_second_download_preserves_working_pack(tmp_path, damage):
    from tools.feasibility import windows_pack_recovery as drill

    registry = tmp_path / "registry"
    registry.write_bytes(b"previous registry")
    previous = tmp_path / "installed.zip"
    previous.write_bytes(b"known good")
    before = drill.rescue_state(registry, tmp_path)
    if damage == "registry":
        registry.write_bytes(b"changed")
    elif damage == "previous":
        previous.write_bytes(b"changed")
    elif damage == "new":
        (tmp_path / "new.zip").write_bytes(b"partial")
    elif damage == "partial":
        (tmp_path / "new.zip.partial").touch()
    result = subprocess.CompletedProcess([], 1, b"Pack download failed", b"")
    if damage:
        with pytest.raises(ValueError, match="download"):
            drill.check_blocked_download(result, registry, tmp_path, before)
    else:
        drill.check_blocked_download(result, registry, tmp_path, before)


def test_T104_supplied_rescue_kit_is_never_regenerated(tmp_path, monkeypatch):
    from tools.feasibility import windows_pack_recovery as drill

    kit = tmp_path / "received.zip"
    assert restore(kit, "--rescue-3132").returncode == 0
    payload = kit.read_bytes()
    calls = []

    def fetch(args, **kwargs):
        assert args[0] == "curl.exe" and args[-1].name == "client.zip"
        calls.append(args)

    monkeypatch.setattr(drill.subprocess, "run", fetch)
    staged = drill.stage_legacy_rescue(tmp_path / "legacy", rescue_kit=kit)
    assert (staged / drill.RESCUE_NAME).read_bytes() == payload == kit.read_bytes()
    assert len(calls) == 1
    kit.write_bytes(payload[:-1])
    with pytest.raises(ValueError, match="rescue ZIP digest"):
        drill.stage_legacy_rescue(tmp_path / "damaged", rescue_kit=kit)
    assert not (tmp_path / "damaged").exists() and len(calls) == 1


def test_T104_bad_supplied_kit_stops_before_preparation(tmp_path):
    from tools.feasibility import windows_pack_recovery as drill

    broken = tmp_path / "truncated.zip"
    broken.write_bytes(b"not the reviewed kit")
    result = subprocess.run([sys.executable, "-I", "-B", drill.__file__, "--disconnected",
                             "--rescue-kit", broken], capture_output=True, timeout=30)
    assert result.returncode and b"rescue ZIP digest" in result.stderr
    assert broken.read_bytes() == b"not the reviewed kit"


@pytest.mark.parametrize("damaged", [None, "portakit.py", "catalog.json", "Aegis-4.1.0-ps2.zip"])
def test_T104_portakit_rescue_uses_engram_mirror(tmp_path, damaged):
    from tools.feasibility import windows_pack_recovery as drill

    kit = tmp_path / "rescue"
    drill.stage_portakit(kit)
    assert {p.name for p in kit.iterdir()} == {"portakit.py", "catalog.json", "Aegis-4.1.0-ps2.zip"}
    if damaged:
        (kit / damaged).write_bytes(b"interrupted transfer")
        with pytest.raises(ValueError, match="PortaKit"):
            drill.check_portakit(kit)
        return
    archive = drill.check_portakit(kit)
    assert archive.read_bytes() == (ROOT / "packs/aegis" / archive.name).read_bytes()
    catalog = json.loads((kit / "catalog.json").read_bytes())["tools"]
    dependent = [t["id"] for t in catalog if "/greatgc-flow/portakit/" in t["url"].lower()]
    assert dependent == ["aegis"]


@pytest.mark.parametrize("damage", ["download", "transfer", None])
def test_T104_empty_cache_recovery_from_pinned_engram_archive(tmp_path, monkeypatch, damage):
    from tools.feasibility import windows_pack_recovery as drill

    payload = (ROOT / "packs/recovery/releases.zip").read_bytes()
    fetched = []

    def fetch(args, **kwargs):
        assert args[0] == "curl.exe"
        target = args[-1]
        assert not target.exists()
        fetched.append(args[-3])
        target.write_bytes(payload[:-1] if damage == "download" else payload)

    monkeypatch.setattr(drill.subprocess, "run", fetch)
    inputs = tmp_path / "legacy"
    if damage == "download":
        with pytest.raises(ValueError, match="Engram releases ZIP digest"):
            drill.stage_legacy_rescue(inputs, mirror=True)
        assert not (inputs / drill.RESCUE_NAME).exists()
        return
    drill.stage_legacy_rescue(inputs, mirror=True)
    assert fetched == [
        "https://github.com/greatgc-flow/Engram/releases/download/v3.13.2/Engram-v3.13.2-portable-x64.zip",
        "https://raw.githubusercontent.com/greatgc-flow/Engram/6340c7ba536a1854c27f138aa8050e37cd87fc0d/packs/recovery/releases.zip",
    ]
    assert {p.name for p in inputs.iterdir()} == {"client.zip", "releases.zip"}
    if damage == "transfer":
        (inputs / "releases.zip").write_bytes(payload[:-1])
        with pytest.raises(ValueError, match="Engram releases ZIP digest"):
            drill.rehearse_legacy_rescue(tmp_path, tmp_path / "cache", inputs, disconnected=True)
        assert not (tmp_path / "contentflow").exists()
        return
    media = tmp_path / "Engram Rescue"
    drill.extract_rescue_media(media, drill.read_legacy_media(inputs))
    for tag in ("ai-v0.1.0", "contentflow-v0.2.1"):
        archive = media / "releases" / tag / (tag.replace("-v", "-") + ".zip")
        assert archive.is_file()
