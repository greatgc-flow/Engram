"""Rehearse clean Lite installation and offline recovery in disposable Windows roots."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[2]
SYSTEM = ROOT / "_sys"
sys.path.insert(0, str(SYSTEM))

from core import apps_catalog, env_manifest, pack_cli, pack_install, pack_installed, pack_launch, python_cli, python_install, python_provider
from core.pack_update_catalog import verify_shipped_catalog
from core import bootstrap_pip

RELEASE_3132 = "dc672ed2ae8620fbbc0668caa059a8a8882d7565"
BASELINES = {
    "0.1.0": "395d36a7f68f0ba3142b81eab86da70296e41e0f",
    "0.2.0": "38026402f5bf6088dcf76a8640f706dcdbf51563",
}


def deny_network(event, args):
    if event in ("socket.connect", "socket.getaddrinfo"):
        raise RuntimeError("Unexpected online pack acquisition")


def archive(folder, version, package="contentflow"):
    name = f"{package}-{version}.zip"
    path = folder / name
    with ZipFile(ROOT / "packs/recovery/releases.zip") as recovery:
        path.write_bytes(recovery.read(f"{package}-v{version}/{name}"))
    return str(path)


def prepare_root(folder, cache, *, released=False):
    root = folder / "_sys"
    env_manifest.write_manifest(root, {"schema_version": env_manifest.SCHEMA_VERSION,
                                      "install_id": env_manifest.new_install_id(),
                                      "root": {"physical": str(folder), "logical": str(folder)}})
    result = python_cli.run({"sys_dir": root, "args": [
        "install", "3.12", "--offline", "--cache-dir", str(cache), "--yes", "--json"]})
    assert result["exit_code"] == 0, result
    if released:
        return root
    shutil.copytree(SYSTEM / "core/pack-verifier", root / "core/pack-verifier")
    defaults = root / "defaults/packages"
    shutil.copytree(SYSTEM / "defaults/packages/manifests", defaults / "manifests")

    return root


def check_reader(root, reader, draft, *, legacy):
    """Verify signed inputs first. Only exercise URL policy on the unsigned proposal."""
    module = runpy.run_path(str(reader))
    current = module["verify_shipped_catalog"](root, now=datetime.now(timezone.utc))
    expected = []
    for ref in current.candidates.values():
        url = ref["source_url"].replace("/greatgc-flow/ContentFlow/", "/greatgc-flow/Engram/")
        if url == ref["source_url"]:
            raise ValueError("unexpected baseline origin")
        expected.append(ref | {"source_url": url})
    if len(expected) != 2 or draft["releases"] != expected or draft["sequence"] != current.sequence + 1:
        raise ValueError("unexpected transition origin or release selection")
    for ref in expected:
        try:
            module["validate_source_url"](ref["source_url"])
        except ValueError as exc:
            if not legacy or str(exc) != "invalid pack source_url":
                raise
        else:
            if legacy:
                raise AssertionError("legacy reader accepted a proposed URL")


def rehearse_bridge(folder, root, draft):
    """Run the released Windows helper against a disposable, already populated root."""
    hashes = json.loads((SYSTEM / "core/release-manifests/3.13.2.json").read_bytes())["files"]

    def released(name):
        path = "_sys/core/" + name
        raw = subprocess.check_output(["git", "show", f"{RELEASE_3132}:{path}"], cwd=ROOT)
        windows = raw.replace(b"\n", b"\r\n")
        if sha256(windows).hexdigest().upper() != hashes[path]:
            raise ValueError(f"release manifest mismatch for {name}")
        return windows

    helper = folder / "core_update_helper.ps1"
    helper.write_bytes(released(helper.name))
    reader = root / "core/pack_update_catalog.py"
    reader.write_bytes(released(reader.name))
    check_reader(root, reader, draft, legacy=True)
    protected = [root / "data/state/package-registry.json", *(root / "defaults/packages").glob("update-*")]
    before = {p: p.read_bytes() for p in protected}
    staged = folder / "bridge"
    core = staged / "_sys/core"
    core.mkdir(parents=True)
    shutil.copyfile(SYSTEM / "core" / reader.name, core / reader.name)
    # Synthetic monotonic version for the helper's local handoff only.
    (root / "core/version.json").write_text('{"version":"3.13.2"}', encoding="ascii")
    (core / "version.json").write_text('{"version":"3.13.3"}', encoding="ascii")
    journal = folder / "journal.json"
    plan = folder / "plan.json"
    plan.write_text(json.dumps({"target_dir": str(root.parent), "staged_dir": str(staged),
                                "backup_dir": str(folder / "backup"), "journal_path": str(journal),
                                "skip_process_wait": True, "current_version": "3.13.2",
                                "target_version": "3.13.3"}), encoding="ascii")
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                    "-File", str(helper), "-PlanPath", str(plan)], check=True, timeout=60)
    assert json.loads(journal.read_text(encoding="utf-8-sig"))["status"] == "COMPLETED"
    assert reader.read_bytes() == (core / reader.name).read_bytes()
    assert before == {p: p.read_bytes() for p in protected}
    check_reader(root, reader, draft, legacy=False)
    print(json.dumps({"released_helper": "3.13.2", "legacy_urls_rejected": 2, "bridge_urls_accepted": 2,
                      "signed_catalog_and_registry_unchanged": True}))


def extract_released_client(snapshot, target):
    """Use only the reviewed public portable asset, including its own verifier and defaults."""
    payload = snapshot.read_bytes()
    if sha256(payload).hexdigest() != "a6e578d45af36a7bcdc822f4ce3654dc559c477f1012f496e3ab601527cb4ac7":
        raise ValueError("Engram 3.13.2 portable asset digest mismatch")
    with ZipFile(BytesIO(payload)) as archive:
        archive.extractall(target)


RESCUE_NAME = "Engram-3.13.2-Lite-Rescue.zip"
RESCUE_SHA256 = "05e22485b969e1782d1ae2b6a4b7732e71a1095abf4c81f980b8ee2f07ae599e"


def read_rescue_kit(path):
    payload = path.read_bytes()
    if sha256(payload).hexdigest() != RESCUE_SHA256:
        raise ValueError("Unexpected 3.13.2 rescue ZIP digest")
    return payload


RELEASES_URL = ("https://raw.githubusercontent.com/greatgc-flow/Engram/"
                "6340c7ba536a1854c27f138aa8050e37cd87fc0d/packs/recovery/releases.zip")
RELEASES_SHA256 = "e36457d0793c7fc0966b9b42f50f805317475d96af03ef73fb0641a5b120fa16"


def read_legacy_media(inputs):
    """Verify the transferred bytes before creating either client root."""
    archive = inputs / "releases.zip"
    if not archive.exists():
        return read_rescue_kit(inputs / RESCUE_NAME), "."
    payload = archive.read_bytes()
    if sha256(payload).hexdigest() != RELEASES_SHA256:
        raise ValueError("Unexpected Engram releases ZIP digest")
    return payload, "releases"


def extract_rescue_media(media, verified):
    payload, subdirectory = verified
    with ZipFile(BytesIO(payload)) as bundle:
        bundle.extractall(media / subdirectory)


def stage_legacy_rescue(inputs, *, rescue_kit=None, mirror=False):
    """Use the received kit verbatim when supplied. Never rebuild it on failure."""
    payload = read_rescue_kit(rescue_kit) if rescue_kit is not None else None
    inputs.mkdir()
    snapshot = inputs / "client.zip"
    url = "https://github.com/greatgc-flow/Engram/releases/download/v3.13.2/Engram-v3.13.2-portable-x64.zip"
    subprocess.run(["curl.exe", "-fsSL", "--retry", "2", url, "-o", snapshot], check=True, timeout=90)
    if mirror and payload is None:
        subprocess.run(["curl.exe", "-fsSL", "--retry", "2", RELEASES_URL, "-o", inputs / "releases.zip"],
                       check=True, timeout=90)
        read_legacy_media(inputs)
        print(json.dumps({"rescue_kit": "Engram mirror", "rescue_sha256": RELEASES_SHA256}), flush=True)
    elif payload is None:
        subprocess.run([sys.executable, "-I", "-B", ROOT / "packs/restore_sources.py",
                        inputs / RESCUE_NAME, "--rescue-3132"], check=True, timeout=90)
    else:
        (inputs / RESCUE_NAME).write_bytes(payload)
        print(json.dumps({"rescue_kit": "supplied", "rescue_sha256": RESCUE_SHA256}), flush=True)
    return inputs


_PORTAKIT_FILES = {
    "portakit.py": "f5e794adf9c6dc287ed5141904fedce905e07c45ac9bc82cf49597e7c0cdc0a2",
    "catalog.json": "6fb10a26e12622771e2411397b191d3440216f661590a7618f28c536e851c3d8",
}


def check_portakit(kit):
    """Bind the original offline installer to the reviewed Engram mirror."""
    for name, expected in _PORTAKIT_FILES.items():
        if sha256((kit / name).read_bytes()).hexdigest() != expected:
            raise ValueError("PortaKit installer or catalog changed")
    tools = json.loads((kit / "catalog.json").read_bytes())["tools"]
    old = next(t for t in tools if t["id"] == "aegis")
    current = apps_catalog.read(SYSTEM / "defaults/apps.json")["records"]
    mirror = next(t for t in current if t["id"] == "aegis")
    archive = kit / Path(old["url"]).name
    if (mirror["pin"] != old["version"] or mirror["integrity"] != "sha256:" + old["sha256"]
            or not mirror["origin"].startswith("https://raw.githubusercontent.com/greatgc-flow/Engram/")
            or Path(mirror["origin"]).name != archive.name
            or sha256(archive.read_bytes()).hexdigest() != old["sha256"]):
        raise ValueError("PortaKit and Engram must agree on the exact Aegis archive")
    return archive


def stage_portakit(kit):
    kit.mkdir()
    with ZipFile(ROOT / "packs/recovery/portakit.zip") as snapshot:
        for name in _PORTAKIT_FILES:
            (kit / name).write_bytes(snapshot.read(name))
    shutil.copyfile(ROOT / "packs/aegis/Aegis-4.1.0-ps2.zip", kit / "Aegis-4.1.0-ps2.zip")
    check_portakit(kit)


def rehearse_portakit(folder, kit):
    """Use a clean root, no original download, and no interactive desktop actions."""
    archive = check_portakit(kit)
    target = folder / "new portable"
    local = folder / archive.name
    cmd = [sys.executable, "-I", "-B", kit / "portakit.py", "--archive", local,
           "install", "aegis", "--root", target]
    local.write_bytes(archive.read_bytes()[:-1])
    failed = subprocess.run(cmd, cwd=folder, capture_output=True, timeout=60)
    assert failed.returncode == 3 and b"SHA256 mismatch" in failed.stderr, failed
    state = target / ".portakit-state.json"
    assert not state.exists() and not (target / "aegis").exists()
    shutil.copyfile(archive, local)
    subprocess.run(cmd, cwd=folder, check=True, timeout=60)
    local.rename(folder / "detached.zip")
    receipt = json.loads(state.read_bytes())["aegis"]
    assert receipt["sha256"] == sha256(archive.read_bytes()).hexdigest()
    installed = target / "aegis"
    with ZipFile(archive) as package:
        for name in package.namelist():
            assert (installed / Path(name).name).read_bytes() == package.read(name)
    probe = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                            "-Command", ". .\\Aegis.ps1 -Action Library; Get-AegisVersion"],
                           cwd=installed, capture_output=True, check=True, timeout=60)
    assert probe.stdout.strip().decode("ascii") == receipt["version"]
    print(json.dumps({"portakit_offline_rescue": "PASS", "aegis": receipt["version"],
                      "damaged_archive_blocked": True, "library_loaded": True}))


def check_partial_rescue(registry, marker, original, *, installed):
    """Check the existing pack and the expected activation boundary in the disposable client."""
    entries = json.loads(registry.read_bytes())["entries"]
    rows = {row["package_id"]: row for row in entries}
    retained = original["package_id"]
    expected = {"contentflow", "ai"} if installed else {retained}
    if (rows.keys() != expected or rows[retained] != original
            or any(row["state"] != "INSTALLED" for row in entries)
            or marker.read_bytes() != b"retained settings"):
        raise ValueError("Unexpected pack state after partial rescue")


def rescue_state(registry, cache):
    return (registry.read_bytes() if registry.exists() else None,
            sorted((p.name, sha256(p.read_bytes()).digest()) for p in cache.glob("*.zip")))


def check_blocked_download(result, registry, cache, before=None):
    """Require a real network failure and no pack activation or partial payload."""
    if (result.returncode != 1 or b"Pack download failed" not in result.stdout + result.stderr
            or rescue_state(registry, cache) != (before or (None, [])) or any(cache.glob("*.partial"))):
        raise ValueError("Released client did not stop cleanly on the blocked download")


def rehearse_legacy_rescue(folder, cache, inputs, *, disconnected=False):
    """Exercise a failed legacy download only inside the isolated Windows guest."""
    verified = read_legacy_media(inputs)
    for retained in ("contentflow", "ai"):
        case = folder / retained
        case.mkdir()
        _rescue_missing_pack(case, cache, inputs, verified, retained, disconnected)


def _rescue_missing_pack(folder, cache, inputs, verified, retained, disconnected):
    target = folder / "client"
    extract_released_client(inputs / "client.zip", target)
    root = prepare_root(target, cache, released=True)
    print(json.dumps({"portable_asset": "3.13.2", "asset_digest": "PASS"}))
    # Supply the launcher's prerequisite separately from the registered pack runtime.
    runtime = pack_install._managed_python(root, "contentflow")
    shutil.copytree(runtime.parent, root / "env/python")
    env = os.environ.copy()
    for key in ("ENGRAM_SYS_DIR", "PYTHONPATH", "PYTHONHOME"):
        env.pop(key, None)

    def command(*args):
        subprocess.run(["cmd.exe", "/d", "/c", *args], cwd=target, env=env,
                       check=True, timeout=90, stdin=subprocess.DEVNULL)

    registry = root / "data/state/package-registry.json"
    assert not registry.exists() and not (root / pack_installed.ARTIFACT_CACHE).exists()

    def blocked_download(package, before=None):
        blocked = subprocess.run(["cmd.exe", "/d", "/c", r".\engram.cmd", "pack", "install", package, "--yes"],
                                 cwd=target, env=env, capture_output=True, stdin=subprocess.DEVNULL, timeout=90)
        check_blocked_download(blocked, registry, root / pack_installed.ARTIFACT_CACHE, before)

    if disconnected:
        blocked_download(retained)
        print(json.dumps({"blocked_legacy_download": retained, "empty_cache": True}))
    media = folder / "Engram Rescue"
    extract_rescue_media(media, verified)
    protected = {p: p.read_bytes() for p in (root / "defaults/packages").glob("update-*")}
    assert len(protected) >= 3
    command(r".\engram.cmd", "pack", "list")
    commands = {}
    for package, version in (("contentflow", "0.2.1"), ("ai", "0.1.0")):
        source = media / "releases" / f"{package}-v{version}" / f"{package}-{version}.zip"
        args = (r".\engram.cmd", "pack", "install", package, "--from", str(source))
        command(*args, "--verify-only")
        commands[package] = args
    assert not registry.exists() and not any((root / pack_installed.ARTIFACT_CACHE).glob("*.zip"))
    first = commands.pop(retained)
    (missing, second), = commands.items()
    command(*first, "--yes")
    marker = root / ("AI" if retained == "ai" else "ContentFlow") / "data/fixture.txt"
    marker.parent.mkdir(exist_ok=True)
    marker.write_bytes(b"retained settings")
    original, = json.loads(registry.read_bytes())["entries"]
    Path(first[-1]).rename(folder / "detached-first.zip")

    if disconnected:
        blocked_download(missing, rescue_state(registry, root / pack_installed.ARTIFACT_CACHE))
        check_partial_rescue(registry, marker, original, installed=False)
        if retained == "ai":
            command(r"bin\engram-ai.cmd", "--version")
        else:
            command(r"bin\contentflow.cmd", "brief", "preview", "--json")
        print(json.dumps({"blocked_second_download": missing, "retained_launch": "PASS"}))

    # Simulate an incomplete second transfer without changing the verified kit.
    damaged = folder / Path(second[-1]).name
    damaged.write_bytes(Path(second[-1]).read_bytes()[:-1])
    try:
        command(*second[:-1], str(damaged), "--verify-only")
    except subprocess.CalledProcessError as exc:
        if exc.returncode != 1:
            raise
    else:
        raise ValueError(f"Released client accepted a truncated {missing} archive")
    check_partial_rescue(registry, marker, original, installed=False)
    command(*second, "--verify-only")
    check_partial_rescue(registry, marker, original, installed=False)
    command(*second, "--yes")
    media.rename(folder / "detached")
    command(r".\engram.cmd", "pack", "list")
    command(r"bin\contentflow.cmd", "brief", "preview", "--json")
    command(r"bin\engram-ai.cmd", "--version")
    assert all(p.read_bytes() == raw for p, raw in protected.items())
    check_partial_rescue(registry, marker, original, installed=True)
    print(json.dumps({"partial_rescue": "PASS", f"truncated_{missing}_rejected": True, f"retained_{retained}": True}))
    print(json.dumps({"rescue_digest": "PASS", "released_policy_unchanged": True}))
    print(json.dumps({"legacy_cli": "3.13.2", "rescue_from_engram": "PASS", "media_detached": True}))


def stage_apps(media):
    """Online preparation only. The offline rehearsal validates both files before use."""
    engine = apps_catalog.read(SYSTEM / "defaults/runtimes.json")["runtimes"]["python"]
    converter = apps_catalog.load(SYSTEM)["items"]["pandoc"]["variants"][0]
    for url, path in [(engine["url"], media / "python" / engine["url"].split("/")[-1]),
                      (converter["origin"], media / "pandoc.zip")]:
        subprocess.run(["curl.exe", "-fsSL", "--retry", "2", url, "-o", path],
                       check=True, timeout=120)


def prepare_drill_launcher(root, media):
    """Stage the separate launcher prerequisite only in the disposable test root."""
    engine = apps_catalog.read(root / "defaults/runtimes.json")["runtimes"]["python"]
    archive = media / "python" / f"python-{engine['version']}-embed-amd64.zip"
    payload = archive.read_bytes()
    if sha256(payload).hexdigest() != engine["sha256"]:
        raise ValueError("Changed embedded engine")
    target = root / "env/python"
    target.mkdir(parents=True)
    with ZipFile(BytesIO(payload)) as bundle:
        bundle.extractall(target)
    result = env_manifest.commit_install({"sys_dir": root, "base_dir": root.parent,
                                          "paths": {"state": root / "data/state"}})
    assert not result.get("skipped")


def build_fresh_candidate(parent):
    """Use the portable builder on committed files only. Never package a populated checkout."""
    sys.path.insert(0, str(ROOT))
    from tools.winget.build_package import ROOT_FILES_ALLOW, create_portable_archive

    with TemporaryDirectory(dir=parent) as tmp:
        work = Path(tmp)
        source = work / "source"
        snapshot = work / "source.zip"
        subprocess.run(["git", "archive", "--format=zip", "-o", snapshot, "HEAD",
                        *sorted(ROOT_FILES_ALLOW), "_sys", ":(exclude)_sys/tools"], cwd=ROOT, check=True, timeout=90)
        with ZipFile(snapshot) as archive:
            archive.extractall(source)
        version = json.loads((source / "_sys/core/version.json").read_bytes())["version"]
        bundle, digest, *_ = create_portable_archive(source, work / "dist", version)
        return bundle.read_bytes(), digest.lower()


def verify_candidate(candidate):
    payload, digest = candidate
    if sha256(payload).hexdigest() != digest:
        raise ValueError("Portable candidate digest mismatch")
    return payload, digest


def verify_portable(candidate):
    """Check the complete builder inventory against the independently pinned ZIP."""
    payload, digest = verify_candidate(candidate)
    name = "_sys/core/release-manifest.json"
    try:
        with ZipFile(BytesIO(payload)) as archive:
            manifest = json.loads(archive.read(name))
            version = json.loads(archive.read("_sys/core/version.json"))["version"]
            files = manifest["files"]
            if (manifest["version"] != version or "engram.cmd" not in files
                    or sorted(archive.namelist()) != sorted([name, *files])):
                raise ValueError("Portable manifest inventory or version mismatch")
            for path, expected in files.items():
                if sha256(archive.read(path)).hexdigest().upper() != expected:
                    raise ValueError("Portable manifest file digest mismatch")
    except (BadZipFile, KeyError, TypeError, AttributeError, json.JSONDecodeError) as exc:
        raise ValueError("Invalid portable release manifest or ZIP") from exc
    print(json.dumps({"portable_manifest": "PASS", "files": len(files), "candidate_sha256": digest}))
    return payload, digest


def check_offline_candidate(reference, candidate, *, pilot):
    """Compare the pinned ZIP with the kit before either verification or installation."""
    candidate = verify_portable(candidate)
    sys.path.insert(0, str(ROOT))
    from tools.release.pack_catalog import compare_delivery

    current = verify_shipped_catalog(reference, now=datetime.now(timezone.utc))
    with TemporaryDirectory(prefix="compare-") as temp:
        fresh = Path(temp).resolve() / "fresh"
        extract_fresh_candidate(fresh, candidate)
        compare_delivery(reference, fresh / "_sys", current, pilot=pilot)
    print(json.dumps({"offline_candidate": "pilot" if pilot else "independent",
                      "catalog_sequence": current.sequence, "candidate_sha256": candidate[1]}))
    return candidate


def clean_install(folder, updated, candidate, *, stage_media=None):
    """Run the trusted channel checker before executing anything from the ZIP."""
    candidate = verify_portable(candidate)
    fresh = folder / "channel"
    media = stage_media.resolve() if stage_media is not None else folder / "media"
    extract_fresh_candidate(fresh, candidate)
    # Only the existing staging command needs network access. Keep the install offline.
    subprocess.run([sys.executable, "-I", "-B", ROOT / "tools/release/pack_catalog.py",
                    "check-channels", "--root", ROOT, "--fresh", fresh, "--updated", updated,
                    "--stage-media", media], check=True, timeout=900)
    rehearse_media(folder, media, candidate=candidate)
    print(json.dumps({"clean_install": "PASS", "candidate_sha256": candidate[1],
                      "media_retained": stage_media is not None}))


def extract_fresh_candidate(target, candidate=None):
    if target.exists():
        raise FileExistsError(target)
    if candidate is None:
        candidate = build_fresh_candidate(target.parent)
    payload, digest = verify_candidate(candidate)
    with ZipFile(BytesIO(payload)) as archive:
        target.mkdir()
        archive.extractall(target)
    print(json.dumps({"fresh_portable_extraction": "PASS", "candidate_sha256": digest}))


def install_converter(root, media, *, packaged=False, candidate=None):
    if packaged or candidate is not None:
        extract_fresh_candidate(root.parent, candidate)
    else:
        for name in ("core", "defaults"):
            shutil.copytree(SYSTEM / name, root / name, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copyfile(SYSTEM / "dispatch.json", root / "dispatch.json")
        shutil.copyfile(ROOT / "engram.cmd", root.parent / "engram.cmd")
    env = os.environ.copy()
    for key in ("ENGRAM_SYS_DIR", "PYTHONPATH", "PYTHONHOME"):
        env.pop(key, None)

    def command(*args, answer="", code=0):
        result = subprocess.run(["cmd.exe", "/d", "/c", *args],
                                cwd=root.parent, env=env, input=answer, capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=90)
        assert result.returncode == code, (args, result.stdout, result.stderr)
        return result.stdout if code == 0 else result.stdout + result.stderr

    def apps(*args, **kwargs):
        return command("engram.cmd", "apps", *args, **kwargs)

    engine = apps_catalog.read(root / "defaults/runtimes.json")["runtimes"]["python"]
    name = f"python-{engine['version']}-embed-amd64.zip"
    setup = root / "data/setup-files"
    cached = setup / name
    target = root / "env/apps-python"
    assert not cached.exists() and not target.exists()
    for damaged in (False, True):
        if damaged:
            setup.mkdir(parents=True, exist_ok=True)
            cached.write_bytes(b"interrupted copy")
        failure = apps("init", "--offline", answer="y\n", code=1)
        reason = "Python archive checksum mismatch" if damaged else "Offline cache miss"
        assert reason in failure and name in failure and "engram apps init --offline" in failure, failure
        assert not target.exists() and not (root / "env/python").exists()
        if damaged:
            assert cached.read_bytes() == b"interrupted copy"
            cached.rename(setup / "suspect.zip")
        else:
            assert not cached.exists()
    shutil.copyfile(media / "python" / name, cached)
    apps("init", "--offline", answer="y\n")
    assert (target / "python.exe").is_file()
    print(json.dumps({"offline_engine_retry": "PASS", "damaged_cache_preserved": True}))
    apps("cache", "pandoc", "--from", media / "pandoc.zip")
    plan = json.loads(apps("plan", "--add", "pandoc", "--offline",
                           "--write-plan", "convert.json", "--json"))
    assert [item["id"] for item in plan["body"]["actions"]] == ["pandoc"]
    apps("apply", "--plan", "convert.json", "--approve", plan["digest"])
    return command


def copy_drill_media(source_media, target_dir, files):
    target_dir.mkdir()
    for source in files:
        target = target_dir / source.relative_to(source_media)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)


def build_drill(source_media, output, *, with_bootstrap=False):
    """Export committed code and five checked payloads for a disposable offline host."""
    sys.path.insert(0, str(ROOT))
    from tools.release.pack_catalog import check_media

    if output.suffix.lower() != ".zip" or output.exists():
        raise ValueError("Supply a new drill ZIP path")
    paths = ["engram.cmd", "_sys/core", "_sys/defaults", "_sys/dispatch.json",
             "tools/__init__.py", "tools/release/pack_catalog.py",
             "tools/feasibility/windows_pack_recovery.py", "tools/feasibility/offline_drill.ps1"]
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    with TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp)
        bundle = stage / "drill.zip"
        subprocess.run(["git", "archive", "--format=zip", "-o", bundle, revision, *paths],
                       cwd=ROOT, check=True, timeout=90)
        with ZipFile(bundle) as archive:
            archive.extractall(stage)
        selected = check_media(stage / "_sys", source_media, clean=True)
        copy_drill_media(source_media, stage / "media", selected)
        verified = list(check_media(stage / "_sys", stage / "media", clean=True))
        if with_bootstrap:
            inputs = stage / "bootstrap"
            stage_bootstrap(inputs, stage / "_sys/defaults/windows-bootstrap-cp315.lock.txt")
            verified.append(inputs / "get-pip.py")
            verified.extend(sorted((inputs / "wheelhouse").glob("*.whl")))
        with ZipFile(bundle, "a") as archive:
            # Use the committed launcher's timestamp instead of the local copy time.
            timestamp = archive.getinfo("engram.cmd").date_time
            for path in verified:
                entry = ZipInfo(path.relative_to(stage).as_posix(), timestamp)
                entry.create_system = 0
                entry.external_attr = 0x20
                with path.open("rb") as src, archive.open(entry, "w") as dest:
                    shutil.copyfileobj(src, dest)
        from core.apps_artifact import hashed
        digest = hashed(bundle)
        with bundle.open("rb") as src, output.open("xb") as dest:
            shutil.copyfileobj(src, dest)
    print(json.dumps({"revision": revision, "drill_sha256": digest, "inputs": len(verified)}))
    return digest


def prepare_hosted_docker():
    """Prepare only the disposable Windows runner, never a developer host."""
    if os.getenv("RUNNER_ENVIRONMENT") != "github-hosted" or os.getenv("RUNNER_OS") != "Windows":
        return
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                    "$ErrorActionPreference='Stop'; $service=Get-Service docker; "
                    "if ($service.Status -ne 'Running') { Start-Service docker }; "
                    "$service.WaitForStatus('Running', [TimeSpan]::FromSeconds(45))"],
                   check=True, timeout=60)
    subprocess.run(["docker", "info", "--format", "{{.ServerVersion}}"], check=True, timeout=30)


def run_disconnected(extracted, digest, *, rescue):
    """A failed isolation request must never retry in the connected host."""
    command = ["docker", "run", "--rm", "--network", "none",
               "--env", "ENGRAM_DRILL_RESCUE=" + ("1" if rescue else "0"),
               "--workdir", r"C:\t", "--env", r"TEMP=C:\t", "--env", r"TMP=C:\t",
               "--mount", rf"type=bind,source={extracted},target=C:\kit,readonly",
               "mcr.microsoft.com/windows/servercore:ltsc2022",
               "powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
               "-File", r"C:\kit\tools\feasibility\offline_drill.ps1", "-CandidateSha256", digest, "-RequireDisconnected"]
    # Use a fresh guest for installation so verification cannot prime a cache.
    subprocess.run([*command, "-VerifyOnly"], check=True, timeout=600)
    print(json.dumps({"disconnected_verify_only": "PASS"}), flush=True)
    subprocess.run(command, check=True, timeout=600)
    print(json.dumps({"disconnected_drill": "PASS", "network": "none", "kit": "read-only"}))


def stage_bootstrap(inputs, lock):
    inputs.mkdir()
    seed = inputs / "get-pip.py"
    subprocess.run(["curl.exe", "-fsSL", "--retry", "2", "https://bootstrap.pypa.io/get-pip.py",
                    "-o", seed], check=True, timeout=90)
    if sha256(seed.read_bytes()).hexdigest() != bootstrap_pip.GET_PIP_SHA256:
        raise ValueError("Review the changed PyPA bootstrap")
    wheels = inputs / "wheelhouse"
    subprocess.run([sys.executable, "-I", "-m", "pip", "download", "--only-binary=:all:",
                    "--python-version", "3.15", "--platform", "win_amd64", "--implementation", "cp",
                    "--abi", "cp315", "--no-deps", "--require-hashes", "-r", lock, "-d", wheels],
                   check=True, timeout=240)
    bootstrap_pip.verify_wheels(wheels, lock)


def verify_snapshot_replay(before, after):
    """Compare package versions without emitting package records."""
    def inventory(snapshot):
        rows = snapshot["packages"]
        if not any(row["name"].lower() == "distlib" and row["requested"] for row in rows):
            raise ValueError("Missing requested package in snapshot")
        return sorted((row["name"].lower(), row["version"], bool(row.get("editable")),
                       row.get("editable_url", "")) for row in rows)

    if inventory(before) != inventory(after):
        raise ValueError("Restored versions differ from snapshot")


def rehearse_snapshot(root, python, wheels, env):
    """Exercise the actual rebuild steps in a disposable root without replacing Python."""
    from core import env_ops, python_manager, venv_manager

    def runner(argv, timeout):
        result = subprocess.run(argv, env=env, capture_output=True, text=True, errors="replace", timeout=timeout)
        return result.returncode, result.stdout + result.stderr

    pin = apps_catalog.read(root / "defaults/runtimes.json")["runtimes"]["python"]
    plan = python_manager.plan_python_update(
        root, pin["version"], installed=pin["version"], url=pin["url"], sha256=pin["sha256"],
        offline=True, force=True, venv_policy="rebuild", runner=runner)
    steps = {step.name: step for step in plan}
    ctx = env_ops.OpContext(root, env_ops.new_op_id("update"), "update", {}, {})
    steps["snapshot-packages"].do(ctx)
    snapshot = ctx.data["snapshot"]

    def preflight():
        python_manager.preflight_restore(python, snapshot, runner=runner, offline=True, wheelhouse=wheels)

    for package, reason in (("distlib", "required artifacts unavailable offline"),
                            ("setuptools", "offline build dependencies unavailable")):
        wheel, = wheels.glob(f"{package}-*.whl")
        withheld = wheel.rename(root.parent / wheel.name)
        try:
            preflight()
        except RuntimeError as exc:
            if not str(exc).startswith(reason):
                raise
        else:
            raise ValueError(f"Missing {package} did not block snapshot restore")
        finally:
            withheld.rename(wheel)
        verify_snapshot_replay(snapshot, venv_manager.build_snapshot(root, now=env_ops.utc_now()))
    preflight()
    for name in ("quarantine-venv", "create-venv", "restore-packages"):
        steps[name].do(ctx)
    restored = venv_manager.build_snapshot(root, now=env_ops.utc_now())
    verify_snapshot_replay(snapshot, restored)
    print(json.dumps({"offline_snapshot_replay": "PASS", "missing_wheel_blocked": True,
                      "missing_build_wheel_blocked": True, "matching_versions": len(restored["packages"])}))


def rehearse_bootstrap(folder, media, inputs):
    """Install the full runtime baseline separately from the apps-only engine."""
    from core import python_manager
    from core.baseline_packages import runtime_pins

    root = folder / "_sys"
    shutil.copytree(SYSTEM / "defaults", root / "defaults")
    prepare_drill_launcher(root, media)
    engine = root / "env/python"
    pth, = engine.glob("python3*._pth")
    pth.write_text(pth.read_text().replace("#import site", "import site"))
    wheels = root / "data/cache/wheelhouse"
    shutil.copytree(inputs / "wheelhouse", wheels)
    bootstrap_pip.verify_wheels(wheels, bootstrap_pip.WHEEL_LOCK)
    env = dict(os.environ, PIP_CONFIG_FILE=os.devnull, PIP_NO_CACHE_DIR="1", PIP_NO_INDEX="1")
    source = python_manager._pip_sources(True, wheels)

    def run(exe, *args):
        subprocess.run([exe, *args], env=env, cwd=folder, check=True, timeout=120)

    python = engine / "python.exe"
    run(python, SYSTEM / "core/bootstrap_pip.py", "--offline", inputs)
    pins = runtime_pins()
    run(python, "-m", "pip", "install", *source, pins.pop("virtualenv"))
    target = root / "env/venv"
    run(python, "-m", "virtualenv", "--no-download", "--no-periodic-update", target)
    venv = target / "Scripts/python.exe"
    run(venv, "-m", "pip", "install", *source, *pins.values(), "distlib")
    project = folder / "editable project"
    project.mkdir()
    (project / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["setuptools==84.2.1"]\nbuild-backend = "setuptools.build_meta"\n'
        '[project]\nname = "local-probe"\nversion = "1.0"\n'
        '[tool.setuptools]\npy-modules = ["local_probe"]\n', encoding="utf-8")
    module = project / "local_probe.py"
    module.write_text("value = 1\n", encoding="utf-8")
    run(venv, "-m", "pip", "install", *source, "-e", project)
    probe = ("import local_probe, pathlib, sys; "
             "assert pathlib.Path(local_probe.__file__).samefile(sys.argv[1]); "
             "assert local_probe.value == int(sys.argv[2])")
    run(venv, "-I", "-c", probe, module, "1")
    rehearse_snapshot(root, python, wheels, env)
    wheels.rename(folder / "detached")
    module.write_text("value = 2026\n", encoding="utf-8")
    run(venv, "-I", "-c", probe, module, "2026")
    print(json.dumps({"offline_editable_replay": "PASS", "source_edit_visible": True}))
    run(venv, "-m", "pip", "check")
    run(venv, "-c", "import distlib, filelock, winpty, psutil, pydantic, sys; assert sys.prefix != sys.base_prefix")
    print(json.dumps({"offline_wheel_bootstrap": "PASS", "wheelhouse_detached": True}))


def standalone_drill(folder, media, *, disconnected=False, candidate=None, rescue_kit=None):
    rescue = disconnected and candidate is None
    output = folder / "offline drill.zip"
    expected = build_drill(media, output, with_bootstrap=rescue)
    extracted = folder / "standalone"
    payload = output.read_bytes()
    if sha256(payload).hexdigest() != expected:
        raise ValueError("Transferred drill ZIP differs from the verified build")
    with ZipFile(BytesIO(payload)) as archive:
        archive.extractall(extracted)
    del payload
    assert not (extracted / ".git").exists() and not (extracted / "packs").exists()
    if disconnected:
        if rescue:
            candidate = build_fresh_candidate(folder)
            stage_legacy_rescue(extracted / "legacy", rescue_kit=rescue_kit, mirror=rescue_kit is None)
            stage_portakit(extracted / "portakit")
        payload, digest = verify_candidate(candidate)
        with (extracted / "candidate.zip").open("xb") as stream:
            stream.write(payload)
        print(json.dumps({"candidate_sha256": digest, "source": "pilot" if rescue else "supplied"}), flush=True)
        return run_disconnected(extracted, digest, rescue=rescue)
    env = os.environ.copy()
    system = Path(os.environ["SYSTEMROOT"]) / "System32"
    shell = system / "WindowsPowerShell/v1.0"
    env["PATH"] = os.pathsep.join(map(str, (system, system.parent, shell)))
    for key in ("PYTHONPATH", "PYTHONHOME", "ENGRAM_SYS_DIR", "VIRTUAL_ENV", "PSMODULEPATH"):
        env.pop(key, None)
    command = [shell / "powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
               "Bypass", "-File", extracted / "tools/feasibility/offline_drill.ps1"]
    # Withhold one input only in the disposable extraction, never in the source kit.
    converter = extracted / "media/pandoc.zip"
    withheld = converter.rename(folder / "withheld-pandoc.zip")
    try:
        failed = subprocess.run(command + ["-VerifyOnly"], cwd=extracted, env=env,
                                capture_output=True, timeout=90)
        assert failed.returncode and b"missing media: pandoc.zip" in failed.stderr, failed
    finally:
        withheld.rename(converter)
    checked = subprocess.run(command + ["-VerifyOnly"], cwd=extracted, env=env,
                             capture_output=True, check=True, timeout=90)
    assert b"No installation." in checked.stdout and b"preinstall_media_check" not in checked.stdout, checked
    print(json.dumps({"verify_only": "PASS", "missing_converter_blocked": True}))
    subprocess.run(command, cwd=extracted, env=env, check=True, timeout=240)
    print(json.dumps({"standalone_drill": "PASS", "engine": "embedded"}))


def prepare_media(folder, cache=None):
    media = folder / "offline media"
    subprocess.run([sys.executable, "-I", "-B", ROOT / "tools/release/pack_catalog.py",
                    "prepare-transition", "--root", SYSTEM, "--out", media], check=True, timeout=120)
    pin = next(a for a in python_install.offline_artifacts() if a.version.startswith("3.12."))
    name = python_provider.asset_name(pin)
    (media / "python").mkdir()
    target = media / "python" / name
    if cache is None:
        subprocess.run(["curl.exe", "-fsSL", "--retry", "2", python_provider.download_url(pin),
                        "-o", target], check=True, timeout=120)
    else:
        shutil.copyfile(cache / name, target)
    stage_apps(media)
    return media


def rehearse_fresh(folder, cache):
    media = prepare_media(folder, cache)
    rehearse_media(folder, media, bridge=True)
    standalone_drill(folder, media)


def rehearse_media(folder, source_media, *, bridge=False, candidate=None):
    """Copy only pinned inputs. Never rename or edit the operator's kit."""
    sys.path.insert(0, str(ROOT))
    from tools.release.pack_catalog import check_media

    files = check_media(SYSTEM, source_media, clean=True)
    media = folder / "local kit"
    copy_drill_media(source_media, media, files)
    check = [sys.executable, "-I", "-B", ROOT / "tools/release/pack_catalog.py",
             "check-media", "--clean", "--root", SYSTEM, "--media", media]
    missing_pack = next((media / "releases").glob("ai-v*/ai-*.zip"))
    detached = folder / missing_pack.name
    runtime = next((media / "python").glob("cpython-*.tar.gz"))
    runtime.rename(folder / runtime.name)
    missing_pack.rename(detached)
    converter = media / "pandoc.zip"
    intact = converter.rename(folder / "intact-pandoc.zip")
    converter.write_bytes(b"interrupted copy")
    failed = subprocess.run(check, capture_output=True, text=True, timeout=90)
    assert failed.returncode == 1 and missing_pack.name in failed.stderr and runtime.name in failed.stderr, failed
    assert converter.name in failed.stderr and "contentflow-" not in failed.stderr, failed
    assert not (folder / "new installation").exists()
    intact.replace(converter)
    (folder / runtime.name).rename(runtime)
    detached.rename(missing_pack)
    subprocess.run(check, check=True, timeout=90)
    print(json.dumps({"preinstall_media_check": "PASS", "missing_runtime_and_pack": "PASS",
                      "damaged_converter_reported": "PASS"}))
    root = folder / "new installation" / "_sys"
    command = install_converter(root, media, packaged=bridge, candidate=candidate)
    assert not (root / "env/python").exists()
    command("engram.cmd", "apps", "enable-packs", "--offline")
    manifest = env_manifest.manifest_path(root)
    identity = manifest.read_bytes()
    command("engram.cmd", "apps", "enable-packs", "--offline")
    assert manifest.read_bytes() == identity and (root / "env/python/.packs-only").is_file()
    assert "separate folder" in command("engram.cmd", code=1)
    assert "separate folder" in command("engram.cmd", "open", code=1)
    assert not (root / "env/venv").exists() and not (root / "data/state/install.state.json").exists()
    print(json.dumps({"offline_pack_launcher": "PASS", "full_setup_blocked": True}))
    from core import python_registry

    install = ("engram.cmd", "python", "install", "3.12", "--offline", "--cache-dir", media / "python", "--yes")
    # Use the actual public CLI with the managed archive withheld from the copied kit.
    withheld = runtime.rename(folder / runtime.name)
    try:
        failure = command(*install, code=1)
        assert "MISSING_CACHE" in failure and runtime.name in failure and "--cache-dir" in failure, failure
        assert not python_registry.registry_path(root).exists() and manifest.read_bytes() == identity
    finally:
        withheld.rename(runtime)
    command(*install, "--json")
    print(json.dumps({"offline_managed_retry": "PASS", "missing_archive": runtime.name}))
    # Only the original signed inputs are trusted. The draft stays outside the client.
    current = verify_shipped_catalog(root, now=datetime.now(timezone.utc))
    registry = root / "data/state/package-registry.json"
    assert not registry.exists() and not (root / pack_installed.ARTIFACT_CACHE).exists()
    for (package, _), ref in current.candidates.items():
        version = pack_installed._release(root, ref).version
        args = ["install", package, "--offline", "--yes"]
        before = registry.read_bytes() if registry.exists() else None
        missing = command("engram.cmd", "pack", *args, code=1)
        assert "--from" in missing, missing
        assert (registry.read_bytes() if registry.exists() else None) == before
        source = media / "releases" / f"{package}-v{version}" / f"{package}-{version}.zip"
        command("engram.cmd", "pack", *args, "--from", source)
    media.rename(folder / "disconnected")
    findings, unresolved, _ = pack_installed.inspect_installed(root, current, allow_download=False)
    assert not unresolved and {r.package: r.state for r in findings} == {
        "contentflow": "CURRENT", "ai": "CURRENT"}, findings
    command("engram.cmd", "pack", "list")
    command(r"bin\contentflow.cmd", "brief", "preview", "--json")
    command(r"bin\engram-ai.cmd", "--version")
    sample = root.parent / "offline sample.md"
    sample.write_text("# Offline conversion", encoding="ascii")
    html = command("engram.cmd", "apps", "run", "pandoc", "--", sample, "-t", "html")
    assert ">Offline conversion</h1>" in html
    print(json.dumps({"public_pack_commands": "PASS", "offline_conversion": "PASS", "apps_only_bootstrap": "PASS",
                      "sample_html_sha256": sha256(html.encode("utf-8")).hexdigest()}))
    if bridge:
        rehearse_bridge(folder, root, json.loads((source_media / "draft.json").read_bytes()))
    print(json.dumps({"fresh_offline_pair": "PASS", "missing_media": "PASS",
                      "catalog_sequence": current.sequence, "media_detached": True}))


def rehearse(folder, cache, version, revision):
    root = prepare_root(folder, cache)
    defaults = root / "defaults/packages"

    def catalog(commit=None):
        for name in ("update-catalog.json", "update-trust.json", "update-catalog.sig"):
            if commit:
                blob = f"{commit}:_sys/defaults/packages/{name}"
                (defaults / name).write_bytes(subprocess.check_output(["git", "show", blob], cwd=ROOT))
            else:
                shutil.copyfile(SYSTEM / "defaults/packages" / name, defaults / name)
        return verify_shipped_catalog(root, now=datetime.now(timezone.utc))

    def pack(action, *args, code=0):
        result = pack_cli.run({"sys_dir": root, "args": [action, "contentflow", *args]})
        assert result["exit_code"] == code, result
        return result["detail"]

    catalog(revision)
    pack("install", "--offline", "--from", archive(folder, version), "--yes")
    if version == "0.2.0":
        result = pack_cli.run({"sys_dir": root, "args": [
            "install", "ai", "--offline", "--from", archive(folder, "0.1.0", "ai"), "--yes"]})
        assert result["exit_code"] == 0, result
    marker = root / "ContentFlow/data/fixture.txt"
    marker.parent.mkdir(exist_ok=True)
    marker.write_bytes(b"retained settings")
    registry = root / "data/state/package-registry.json"
    before = registry.read_bytes()
    current = catalog()
    target = archive(folder, "0.2.1")
    if version == "0.2.0":
        assert "--from" in pack("patch", "--yes", code=1)
        pack("patch", "--from", target, "--dry-run")
        assert registry.read_bytes() == before
        pack("patch", "--from", target, "--yes")
    else:
        assert "MIGRATION_REQUIRED" in pack("patch", "--from", target, "--yes", code=1)
        pack("install", "--verify-only", "--from", target)
        assert registry.read_bytes() == before
        pack("remove", "--yes")
        pack("install", "--offline", "--from", target, "--yes")
    findings, unresolved, _ = pack_installed.inspect_installed(root, current, allow_download=False)
    row = next(item for item in findings if item.package == "contentflow")
    assert row.state == "CURRENT" and row.installed == "0.2.1", (row, unresolved)
    assert pack_launch.main("contentflow", ["--help"], root=root) == 0
    if version == "0.2.0":
        def ai_entry(raw):
            return next(row for row in json.loads(raw)["entries"] if row["package_id"] == "ai")

        assert ai_entry(before) == ai_entry(registry.read_bytes())
        assert pack_launch.main("ai", ["--help"], root=root) == 0
    assert marker.read_bytes() == b"retained settings"
    print(json.dumps({"from": version, "to": row.installed, "offline_recovery": "PASS",
                      "retained_data": True, "catalog_sequence": current.sequence}))


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Rehearsal requires assertions")
    sys.addaudithook(deny_network)
    if sys.argv[1:2] == ["--clean-install"]:
        parser = argparse.ArgumentParser(description="Compare a delivered ZIP and update, stage and install.")
        parser.add_argument("--candidate", required=True, type=Path)
        parser.add_argument("--sha256", required=True)
        parser.add_argument("--updated", required=True, type=Path)
        parser.add_argument("--stage-media", type=Path, help="keep the five verified inputs for disconnected setup")
        args = parser.parse_args(sys.argv[2:])
        with TemporaryDirectory(prefix="clean-") as temp:
            clean_install(Path(temp).resolve(), args.updated, (args.candidate.read_bytes(), args.sha256.lower()),
                          stage_media=args.stage_media)
        sys.exit(0)
    if sys.argv[1:2] == ["--disconnected"]:
        candidate = None
        parser = argparse.ArgumentParser(description="Test a portable ZIP or a received rescue kit in an offline guest.")
        parser.add_argument("--candidate", type=Path)
        parser.add_argument("--sha256")
        parser.add_argument("--media", type=Path)
        parser.add_argument("--rescue-kit", type=Path)
        args = parser.parse_args(sys.argv[2:])
        if any(value is not None for value in (args.candidate, args.sha256, args.media)):
            if not (args.candidate and args.sha256 and args.media) or args.rescue_kit is not None:
                parser.error("Use --candidate, --sha256 and --media together, separately from --rescue-kit")
            candidate = verify_portable((args.candidate.read_bytes(), args.sha256.lower()))
        elif args.rescue_kit is not None:
            read_rescue_kit(args.rescue_kit)
        prepare_hosted_docker()
        with TemporaryDirectory(prefix="isolated-") as temp:
            folder = Path(temp).resolve()
            media = prepare_media(folder) if candidate is None else args.media.resolve(strict=True)
            standalone_drill(folder, media, disconnected=True, candidate=candidate, rescue_kit=args.rescue_kit)
        sys.exit(0)
    if sys.argv[1:2] == ["--build-drill"]:
        if len(sys.argv) < 4 or sys.argv[4:] not in ([], ["--with-bootstrap"]):
            raise SystemExit("Supply reviewed media and a new ZIP path, optionally followed by --with-bootstrap")
        build_drill(Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve(), with_bootstrap=len(sys.argv) == 5)
        sys.exit(0)
    if sys.argv[1:2] == ["--offline-media"]:
        parser = argparse.ArgumentParser(description="Rehearse installation from verified local media.")
        parser.add_argument("media", type=Path)
        parser.add_argument("--candidate-sha256")
        parser.add_argument("--verify-only", action="store_true")
        parser.add_argument("--disconnected-rescue", action="store_true")
        args = parser.parse_args(sys.argv[2:])
        inputs = ROOT / "bootstrap"
        rescue = args.disconnected_rescue
        if rescue and (os.environ.get("ENGRAM_DRILL_RESCUE") != "1" or not args.candidate_sha256):
            parser.error("Legacy rescue requires the isolated guest and portable candidate")
        candidate = None
        if args.candidate_sha256:
            candidate = check_offline_candidate(
                SYSTEM, ((ROOT / "candidate.zip").read_bytes(), args.candidate_sha256.lower()), pilot=rescue)
        if rescue:
            check_portakit(ROOT / "portakit")
        extended = rescue or inputs.exists()
        if extended:
            bootstrap_pip.verify_offline(inputs)
            print("Verified offline pip bootstrap and locked wheels. No installation.")
        media = args.media.resolve()
        if args.verify_only:
            sys.path.insert(0, str(ROOT))
            from tools.release.pack_catalog import check_media

            check_media(SYSTEM, media, clean=True)
            sys.exit(0)
        with TemporaryDirectory(prefix="kit-") as temp:
            rehearse_media(Path(temp).resolve(), media, candidate=candidate)
        if extended:
            with TemporaryDirectory(prefix="wh-") as temp:
                rehearse_bootstrap(Path(temp).resolve(), media, inputs)
        if rescue:
            with TemporaryDirectory(prefix="pk-") as temp:
                rehearse_portakit(Path(temp).resolve(), ROOT / "portakit")
            with TemporaryDirectory(prefix="rescue-") as temp:
                rehearse_legacy_rescue(Path(temp).resolve(), media / "python", ROOT / "legacy", disconnected=True)
        sys.exit(0)
    with TemporaryDirectory(prefix="fresh-") as temp:
        rehearse_fresh(Path(temp).resolve(), Path(sys.argv[1]).resolve())
    with TemporaryDirectory(prefix="rescue-") as temp:
        folder = Path(temp).resolve()
        rehearse_legacy_rescue(folder, Path(sys.argv[1]).resolve(), stage_legacy_rescue(folder / "legacy"))
    for version, revision in BASELINES.items():
        with TemporaryDirectory(prefix="pack-proof-") as temp:
            rehearse(Path(temp).resolve(), Path(sys.argv[1]).resolve(), version, revision)
