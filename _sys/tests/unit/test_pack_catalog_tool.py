"""Exercise the offline catalog tool against the production wire contract."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from core.pack_update_catalog import canonical_catalog_bytes, verify_shipped_catalog
from tools.release import pack_catalog


def _timestamp(days):
    return (datetime.now(timezone.utc) + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_json(path, doc):
    path.write_bytes(json.dumps(doc, indent=2).encode("utf-8"))


@pytest.mark.skipif(os.name != "nt", reason="the shipped pack verifier is a Windows executable")
def test_verify_repository_shipped_catalog():
    root = Path(__file__).resolve().parents[2]
    verified = verify_shipped_catalog(root, now=datetime(2026, 12, 2, tzinfo=timezone.utc))

    assert verified.sequence == 3
    assert set(verified.candidates) == {("contentflow", "lite"), ("ai", "lite")}
    assert verified.candidates["contentflow", "lite"]["source_url"] == (
        "https://github.com/greatgc-flow/ContentFlow/releases/download/contentflow-v0.2.1/contentflow-0.2.1.zip"
    )
    assert "5df102791022cf84bcc3d6b5092c7ee59883775a8da7fd89e38f582f9bfdd5f8" in str(verified.historical)
    assert "886e7c1f9d2c53273646afd587e2961ccaa403b18b106bfc8c44402c5b329b60" in str(verified.historical)
    trust = json.loads((root / "defaults/packages/update-trust.json").read_text(encoding="utf-8"))
    assert trust["minimum_sequence"] == 3
    assert verified.candidates["ai", "lite"]["source_url"] == (
        "https://github.com/greatgc-flow/ContentFlow/releases/download/ai-v0.1.0/ai-0.1.0.zip"
    )


@pytest.fixture
def release_inputs(tmp_path):
    root = tmp_path / "engram"
    defaults = root / "_sys/defaults/packages"
    defaults.mkdir(parents=True)
    manifests = tmp_path / "reviewed"
    manifests.mkdir()
    publisher = {"package_id": "contentflow", "profile": "lite", "publisher_key_id": "contentflow-owner"}
    manifest = {"fixture_only": False, "schema_version": "1.0", "manager_protocol": "1.0", "host": "windows-x64",
                "package_id": "contentflow", "profile": "lite", "signing_key_id": "contentflow-owner",
                "version": "1.0.1", "runtime_lock_sha256": "a" * 64, "license_evidence_ref": "reviewed-license",
                "workspace_schema": 1, "artifact_sha256": "b" * 64, "artifact_bytes": 1024,
                "members": [{"path_rel": "bin/app.py", "bytes": 12, "sha256": "c" * 64, "asset_class": "PROGRAM"}]}
    source = manifests / "contentflow-lite.json"
    draft = tmp_path / "draft.json"
    trust = defaults / "update-trust.json"
    policy = {"schema_version": "1.0", "key_id": "primary", "public_key_pem": "", "valid_until": _timestamp(2),
              "minimum_sequence": 7, "verifier_sha256": "d" * 64, "verifier_dependencies": {},
              "approved_publishers": [publisher]}
    _write_json(trust, policy)

    def write_draft(*, sequence=8, expires_at=None, changes=None, release_fields=None):
        raw = json.dumps(manifest | (changes or {}), indent=2).replace("\n", "\r\n").encode("utf-8")
        source.write_bytes(raw)
        digest = sha256(raw).hexdigest()
        _write_json(draft, {"sequence": sequence, "expires_at": expires_at or _timestamp(1),
                            "releases": [publisher | {"manifest_sha256": digest} | (release_fields or {})]})
        return raw, digest

    def build():
        return pack_catalog.main(["build", "--root", str(root), "--draft", str(draft), "--manifests", str(manifests)])

    return root, defaults, build, write_draft


@pytest.mark.parametrize("encrypted", [False, True], ids=["default", "passin-env"])
def test_build_sign_and_verify(release_inputs, tmp_path, monkeypatch, capfd, encrypted):
    root, defaults, build, write_draft = release_inputs
    executable = shutil.which("openssl")
    if executable is None and os.name == "nt" and (git := shutil.which("git")):
        candidate = Path(git).parents[1] / "usr/bin/openssl.exe"
        if candidate.is_file():
            executable = candidate
    if executable is None:
        pytest.skip("OpenSSL CLI is unavailable")
    openssl = Path(executable).resolve()
    private = tmp_path / "disposable.key.pem"
    encryption, read_passphrase, sign_passphrase = [], [], []
    if encrypted:
        name, passphrase = "ENGRAM_PACK_TEST_PASSPHRASE", "disposable signing test passphrase"
        monkeypatch.setenv(name, passphrase)
        encryption = ["-aes-256-cbc", "-pass", f"env:{name}"]
        read_passphrase = ["-passin", f"env:{name}"]
        sign_passphrase = ["--passin-env", name]
    subprocess.run([openssl, "genpkey", "-algorithm", "ed25519", *encryption, "-out", private], check=True, timeout=15)
    if encrypted:
        assert private.read_bytes().startswith(b"-----BEGIN ENCRYPTED PRIVATE KEY-----")
    public = subprocess.check_output([openssl, "pkey", "-in", private, *read_passphrase, "-pubout"],
                                     timeout=15).decode("ascii")

    verifier = root / "_sys/core/pack-verifier/openssl.exe"
    verifier.parent.mkdir(parents=True)
    shutil.copy2(openssl, verifier)
    dependencies = {}
    if os.name == "nt":
        for dll in openssl.parent.glob("*.dll"):
            shutil.copy2(dll, verifier.parent)
            dependencies[dll.name] = sha256(dll.read_bytes()).hexdigest()
    trust = defaults / "update-trust.json"
    policy = json.loads(trust.read_bytes()) | {"public_key_pem": public, "verifier_dependencies": dependencies,
                                              "verifier_sha256": sha256(verifier.read_bytes()).hexdigest()}
    _write_json(trust, policy)

    url = "https://github.com/greatgc-flow/ContentFlow/releases/download/v1.0.1/contentflow-1.0.1.zip"
    manifest, digest = write_draft(release_fields={"source_url": url})
    _write_json(trust, policy | {"installed_manifests": [policy["approved_publishers"][0] | {"manifest_sha256": digest}]})
    assert build() == 0
    raw = (defaults / "update-catalog.json").read_bytes()
    assert raw == canonical_catalog_bytes(json.loads(raw))
    assert json.loads(trust.read_bytes())["catalog_sha256"] == sha256(raw).hexdigest()
    assert (defaults / "manifests" / f"{digest}.json").read_bytes() == manifest
    assert pack_catalog.main(["sign", "--root", str(root), "--key", str(private), "--openssl", str(openssl),
                              *sign_passphrase]) == 0
    if encrypted:
        output = capfd.readouterr()
        assert passphrase not in output.out and passphrase not in output.err
    assert (defaults / "update-catalog.sig").stat().st_size == 64
    verified = verify_shipped_catalog(root / "_sys", now=datetime.now(timezone.utc))
    assert verified.sequence == 8
    assert verified.candidates["contentflow", "lite"]["manifest_sha256"] == digest
    assert verified.candidates["contentflow", "lite"]["source_url"] == url


@pytest.mark.parametrize("value", [None, ""], ids=["missing", "empty"])
def test_sign_rejects_missing_or_empty_passphrase_env(release_inputs, monkeypatch, capsys, value):
    root, defaults, build, write_draft = release_inputs
    write_draft()
    assert build() == 0
    name = "ENGRAM_PACK_TEST_PASSPHRASE"
    monkeypatch.delenv(name, raising=False)
    if value is not None:
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(pack_catalog.subprocess, "run", lambda *args, **kwargs: pytest.fail("opened OpenSSL"))

    with pytest.raises(SystemExit) as error:
        pack_catalog.main(["sign", "--root", str(root), "--key", "unused.pem", "--passin-env", name])

    assert error.value.code == 1
    assert f"passphrase environment variable {name!r} is missing or empty" in capsys.readouterr().err
    assert not (defaults / "update-catalog.sig").exists()


def test_sign_rejects_tmpdir_as_passphrase_env(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(pack_catalog, "TemporaryDirectory", lambda **kwargs: pytest.fail("opened a temp directory"))
    monkeypatch.setattr(pack_catalog.subprocess, "run", lambda *args, **kwargs: pytest.fail("opened OpenSSL"))

    with pytest.raises(SystemExit) as error:
        pack_catalog.main(["sign", "--root", str(tmp_path), "--key", "unused.pem", "--passin-env", "TMPDIR"])

    assert error.value.code == 1
    assert "--passin-env NAME must match ^ENGRAM_PACK_[A-Z0-9_]+$" in capsys.readouterr().err


def test_build_refuses_invalid_source_url(release_inputs, capsys):
    _, defaults, build, write_draft = release_inputs
    write_draft(release_fields={"source_url": "http://github.com/greatgc-flow/ContentFlow/releases/download/v1/a.zip"})
    with pytest.raises(SystemExit) as exc:
        build()
    assert exc.value.code == 1 and "invalid pack source_url" in capsys.readouterr().err
    assert not (defaults / "update-catalog.json").exists()


@pytest.mark.parametrize("sequence", [7, 8])
def test_refuse_stale_sequence_across_key_rotation(release_inputs, capsys, sequence):
    _, defaults, build, write_draft = release_inputs
    write_draft()
    assert build() == 0
    previous = (defaults / "update-catalog.json").read_bytes()
    trust = defaults / "update-trust.json"
    _write_json(trust, json.loads(trust.read_bytes()) | {"key_id": "standby"})
    write_draft(sequence=sequence)

    with pytest.raises(SystemExit) as error:
        build()

    assert error.value.code == 1
    assert "sequence must exceed" in capsys.readouterr().err
    assert (defaults / "update-catalog.json").read_bytes() == previous


def test_refuse_expiry_beyond_trust(release_inputs, capsys):
    _, defaults, build, write_draft = release_inputs
    write_draft(expires_at=_timestamp(3))

    with pytest.raises(SystemExit) as error:
        build()

    assert error.value.code == 1
    assert "outlasts core trust" in capsys.readouterr().err
    assert not (defaults / "update-catalog.json").exists()


def test_refuse_unknown_manifest_field(release_inputs, capsys):
    _, defaults, build, write_draft = release_inputs
    write_draft(changes={"unexpected": "value"})

    with pytest.raises(SystemExit) as error:
        build()

    assert error.value.code == 1
    assert "release manifest identity mismatch" in capsys.readouterr().err
    assert not (defaults / "manifests").exists()


@pytest.mark.parametrize("suffix", ["key.pem", "pub.pem"])
def test_keygen_refuses_existing_file(tmp_path, monkeypatch, suffix):
    existing = tmp_path / f"primary.{suffix}"
    existing.write_bytes(b"existing file")
    monkeypatch.setattr(pack_catalog.subprocess, "run", lambda *args, **kwargs: pytest.fail("opened OpenSSL"))

    with pytest.raises(SystemExit) as error:
        pack_catalog.main(["keygen", "--out", str(tmp_path), "--key-id", "primary"])

    assert error.value.code == 1
    assert existing.read_bytes() == b"existing file"
    assert list(tmp_path.iterdir()) == [existing]


@pytest.fixture
def transition_root(tmp_path):
    """Verify the real catalog in isolation, using a native test verifier on Linux."""
    root = tmp_path / "copy" / "_sys"
    source = Path(__file__).resolve().parents[2]
    defaults = root / "defaults/packages"
    shutil.copytree(source / "defaults/packages", defaults)
    shutil.copyfile(source.parent / "engram.cmd", root.parent / "engram.cmd")
    for name in ("dispatch.json", "core/dispatch.bat", "core/dispatcher.py", "core/pack_launch.py",
                 "core/pack_install.py", "core/pack_cli.py", "core/python_cli.py", "core/apps_cli.py",
                 "core/apps_store.py", "core/env_manifest.py",
                 "defaults/tool-catalog.v1.json",
                 "defaults/runtimes.json", "defaults/apps.json", "defaults/python-offline-artifacts.json",
                 "core/bootstrap.bat", "core/bootstrap_pip.py", "core/python_install.py", "core/python_provider.py",
                 "core/version.json", "core/core_update_helper.ps1", "core/pack_installed.py",
                 "core/python_artifact.py", "core/apps_artifact.py", "core/python_manager.py",
                 "defaults/requirements-runtime.txt", "defaults/windows-bootstrap-cp315.lock.txt",
                 "core/pack_artifact.py", "core/pack_update_catalog.py"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / name, root / name)
    verifier = root / "core/pack-verifier"
    if os.name == "nt":
        shutil.copytree(source / "core/pack-verifier", verifier)
    else:
        openssl = shutil.which("openssl")
        if not openssl:
            pytest.skip("OpenSSL CLI is unavailable")
        verifier.mkdir(parents=True)
        shutil.copy2(openssl, verifier / "openssl.exe")
        trust = defaults / "update-trust.json"
        _write_json(trust, json.loads(trust.read_bytes()) | {
            "verifier_sha256": sha256(Path(openssl).read_bytes()).hexdigest(),
            "verifier_dependencies": {},
        })
    return root


def test_T097_prepare_transition_offline(transition_root, tmp_path):
    root = transition_root
    out = tmp_path / "pack media"
    defaults = root / "defaults/packages"
    before = {p: p.read_bytes() for p in defaults.rglob("*") if p.is_file()}
    args = ["prepare-transition", "--root", str(root), "--out", str(out)]
    assert pack_catalog.main(args) == 0
    assert before == {p: p.read_bytes() for p in defaults.rglob("*") if p.is_file()}
    assert sum(p.is_file() for p in (out / "releases").rglob("*")) == 20
    draft = out / "draft.json"
    proposal = json.loads(draft.read_bytes())
    original = json.loads((defaults / "update-catalog.json").read_bytes())
    assert proposal["sequence"] == original["sequence"] + 1
    assert proposal["expires_at"] == original["expires_at"]
    assert len(proposal["releases"]) == 2
    for old, new in zip(original["releases"], proposal["releases"], strict=True):
        assert new == old | {"source_url": old["source_url"].replace("/ContentFlow/", "/Engram/")}
        payload = out / "releases" / new["source_url"].split("/download/")[1]
        assert payload.is_file()
    with pytest.raises(SystemExit):
        pack_catalog.main(args)
    pack_catalog.build(root, draft, out / "manifests")
    assert json.loads((defaults / "update-catalog.json").read_bytes())["releases"] == proposal["releases"]
    with pytest.raises(ValueError):
        verify_shipped_catalog(root, now=datetime.now(timezone.utc))


@pytest.mark.parametrize("damage", ["signature", "manifest"])
def test_T097_reject_changed_transition_input(transition_root, tmp_path, damage):
    defaults = transition_root / "defaults/packages"
    damaged = defaults / "update-catalog.sig"
    if damage == "manifest":
        ref = json.loads((defaults / "update-catalog.json").read_bytes())["releases"][0]
        damaged = defaults / "manifests" / (ref["manifest_sha256"] + ".json")
    damaged.write_bytes(b"changed")
    out = tmp_path / "media"
    with pytest.raises(ValueError):
        pack_catalog.prepare_transition(transition_root, out)
    assert not out.exists()


def test_T099_check_media_before_install(transition_root, tmp_path, capsys):
    from core import python_provider
    from core.python_artifact import Artifact

    media = tmp_path / "offline kit"
    pack_catalog.prepare_transition(transition_root, media)
    (media / "draft.json").unlink()
    args = ["check-media", "--root", str(transition_root), "--media", str(media)]
    runtime = b"pinned runtime fixture"
    pin = Artifact("20261215", "3.12.16", 1, sha256(runtime).hexdigest(), len(runtime))
    _write_json(transition_root / "defaults/python-offline-artifacts.json", {
        "release": pin.tag, "artifacts": [{"version": pin.version, "asset_id": pin.asset_id,
        "sha256": pin.sha256, "size": pin.size, "support_through": "2099-12-31"}]})
    archive = media / "python" / python_provider.asset_name(pin)
    ai = media / "releases/ai-v0.1.0/ai-0.1.0.zip"
    original = ai.read_bytes()
    ai.unlink()

    def refused(*names):
        with pytest.raises(SystemExit) as exc:
            pack_catalog.main(args)
        assert exc.value.code == 1
        error = capsys.readouterr().err
        assert all(name in error for name in names)

    refused(archive.name, ai.name)
    archive.parent.mkdir()
    archive.write_bytes(runtime[::-1])
    refused(archive.name, ai.name)
    ai.write_bytes(original)
    refused(archive.name)
    archive.write_bytes(runtime)
    ai.write_bytes(original[::-1])
    refused(ai.name)
    ai.write_bytes(original)
    assert pack_catalog.main(args) == 0
    assert not (transition_root / "data").exists()

    # Valid bytes still depend on the old cache if the directory is linked.
    cache = tmp_path / "original cache"
    archive.parent.rename(cache)
    if os.name == "nt":
        subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", archive.parent, cache], check=True)
    else:
        archive.parent.symlink_to(cache, target_is_directory=True)
    assert archive.read_bytes() == runtime
    refused("linked media", "python")
    assert (cache / archive.name).read_bytes() == runtime


def test_T097_bridge_reader_requires_both_new_origins(transition_root, tmp_path):
    from tools.feasibility.windows_pack_recovery import check_reader

    media = tmp_path / "media"
    pack_catalog.prepare_transition(transition_root, media)
    draft = json.loads((media / "draft.json").read_bytes())
    reader = Path(__file__).resolve().parents[2] / "core/pack_update_catalog.py"
    check_reader(transition_root, reader, draft, legacy=False)
    # One old source would leave the paired reinstall dependent on the retiring repository.
    ref = draft["releases"][1]
    ref["source_url"] = ref["source_url"].replace("/Engram/", "/ContentFlow/")
    with pytest.raises(ValueError, match="origin"):
        check_reader(transition_root, reader, draft, legacy=False)


def test_T099_clean_media_checks_launcher_and_converter(transition_root, tmp_path):
    from core import python_provider
    from core.python_artifact import Artifact

    media = tmp_path / "kit"
    pack_catalog.prepare_transition(transition_root, media)
    payload = b"managed"
    pin = Artifact("20261215", "3.12.16", 1, sha256(payload).hexdigest(), len(payload))
    _write_json(transition_root / "defaults/python-offline-artifacts.json", {
        "release": pin.tag, "artifacts": [{"version": pin.version, "asset_id": pin.asset_id,
        "sha256": pin.sha256, "size": pin.size, "support_through": "2099-12-31"}]})
    (media / "python").mkdir()
    (media / "python" / python_provider.asset_name(pin)).write_bytes(payload)
    defaults = transition_root / "defaults"
    runtimes = json.loads((defaults / "runtimes.json").read_bytes())
    runtimes["runtimes"]["python"]["sha256"] = sha256(b"engine").hexdigest()
    _write_json(defaults / "runtimes.json", runtimes)
    apps = json.loads((defaults / "apps.json").read_bytes())
    variant = next(r for r in apps["records"] if r["id"] == "pandoc")
    variant["integrity"] = "sha256:" + sha256(b"converter").hexdigest()
    _write_json(defaults / "apps.json", apps)
    engine = media / "python" / runtimes["runtimes"]["python"]["url"].split("/")[-1]
    converter = media / "pandoc.zip"
    with pytest.raises(ValueError, match="embed-amd64.zip.*pandoc.zip"):
        pack_catalog.check_media(transition_root, media, clean=True)
    engine.write_bytes(b"broken")
    converter.write_bytes(b"broken")
    runtime = media / "python" / python_provider.asset_name(pin)
    ai = media / "releases/ai-v0.1.0/ai-0.1.0.zip"
    original = ai.read_bytes()
    ai.write_bytes(original[::-1])
    runtime.unlink()
    with pytest.raises(ValueError) as error:
        pack_catalog.check_media(transition_root, media, clean=True)
    report = str(error.value)
    for path in (engine, converter, runtime, ai):
        assert report.count(path.relative_to(media).as_posix()) == 1
    assert "contentflow" not in report and str(media) not in report
    assert not runtime.exists() and ai.read_bytes() == original[::-1]
    assert not (transition_root / "data").exists()
    runtime.write_bytes(payload)
    ai.write_bytes(original)
    engine.write_bytes(b"engine")
    with pytest.raises(ValueError, match="pandoc.zip"):
        pack_catalog.check_media(transition_root, media, clean=True)
    converter.write_bytes(b"converter")
    (media / "operator.txt").write_bytes(b"out of scope")
    selected = pack_catalog.check_media(transition_root, media, clean=True)
    assert len(selected) == 5 and engine in selected and converter in selected
    assert all(p.name not in {"operator.txt", "draft.json"} for p in selected)
    assert pack_catalog.main(["check-media", "--clean", "--root", str(transition_root),
                              "--media", str(media)]) == 0
    assert not (transition_root / "data").exists()


def test_T099_drill_exports_only_selected_files(tmp_path):
    from tools.feasibility.windows_pack_recovery import copy_drill_media

    source = tmp_path / "operator"
    source.mkdir()
    (source / "draft.json").write_bytes(b"unsigned")
    (source / "settings.json").write_bytes(b"local only")
    selected = source / "python" / "launcher.zip"
    selected.parent.mkdir()
    selected.write_bytes(b"selected")
    target = tmp_path / "drill"
    copy_drill_media(source, target, [selected])
    assert [p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()] == ["python/launcher.zip"]
    assert (target / "python/launcher.zip").read_bytes() == selected.read_bytes()
    with pytest.raises(FileExistsError):
        copy_drill_media(source, target, [selected])
    with pytest.raises(ValueError):
        copy_drill_media(source, tmp_path / "bad", [target / "python/launcher.zip"])


def test_T097_signed_channels_reject_old_origins_and_divergent_readers(transition_root, tmp_path):
    root = transition_root
    reader = "core/pack_update_catalog.py"
    shutil.copyfile(Path(__file__).resolve().parents[2] / reader, root / reader)
    fresh, updated = tmp_path / "fresh", tmp_path / "updated"
    for channel in (fresh, updated):
        shutil.copytree(root.parent, channel)
    with pytest.raises(ValueError, match="distinct"):
        pack_catalog.check_channels(root, fresh, fresh / "_sys")
    with pytest.raises(ValueError, match="ContentFlow"):
        pack_catalog.check_channels(root, fresh, updated)
    (updated / "_sys" / reader).write_bytes(b"outdated reader")
    with pytest.raises(ValueError, match="updated.*reader"):
        pack_catalog.check_channels(root, fresh, updated)
    (fresh / "_sys/defaults/packages/update-catalog.sig").write_bytes(bytes(64))
    with pytest.raises(ValueError, match="fresh.*update-catalog.sig"):
        pack_catalog.check_channels(root, fresh, updated)


def test_T097_exact_independent_pack_origins():
    urls = {name: f"https://github.com/greatgc-flow/Engram/releases/download/{name}-v1.0.0/{name}-1.0.0.zip"
            for name in ("contentflow", "ai")}
    for name, url in urls.items():
        pack_catalog.check_origin(name, "1.0.0", url)
        for bad in (url.replace("Engram", "ContentFlow"), url.replace("v1.0.0", "v1.0.1"),
                    urls["ai" if name == "contentflow" else "contentflow"]):
            with pytest.raises(ValueError):
                pack_catalog.check_origin(name, "1.0.0", bad)


def test_T099_standalone_uses_windows_system_path_only(tmp_path, monkeypatch):
    from tools.feasibility import windows_pack_recovery as drill
    from zipfile import ZipFile

    def fixture(media, output, *, with_bootstrap):
        assert not with_bootstrap
        with ZipFile(output, "w") as bundle:
            bundle.writestr("tools/feasibility/offline_drill.ps1", "# fixture")
            bundle.writestr("media/pandoc.zip", b"fixture")
        return sha256(output.read_bytes()).hexdigest()

    system = tmp_path / "Windows"
    monkeypatch.setenv("SYSTEMROOT", str(system))
    monkeypatch.setenv("PATH", "host-toolchain")
    monkeypatch.setenv("PSMODULEPATH", "host-modules")
    monkeypatch.setenv("PYTHONHOME", "host-python")
    monkeypatch.setattr(drill, "build_drill", fixture)
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs))
        converter = kwargs["cwd"] / "media/pandoc.zip"
        if not converter.exists():
            return subprocess.CompletedProcess(args, 1, b"", b"missing media: pandoc.zip")
        assert converter.read_bytes() == b"fixture"
        return subprocess.CompletedProcess(args, 0, b"No installation.", b"")

    monkeypatch.setattr(drill.subprocess, "run", run)
    drill.standalone_drill(tmp_path, tmp_path / "media")
    assert [args[-1] for args, _ in calls[:2]] == ["-VerifyOnly", "-VerifyOnly"]
    assert len(calls) == 3
    args, options = calls[-1]
    assert args[0] == system / "System32/WindowsPowerShell/v1.0/powershell.exe"
    assert "host-toolchain" not in options["env"]["PATH"]
    assert "PYTHONHOME" not in options["env"]
    assert "PSMODULEPATH" not in options["env"]
    assert args[-1].is_file() and options["check"]


def test_T099_isolated_drill_mounts_only_read_only_kit(tmp_path, monkeypatch):
    from tools.feasibility import windows_pack_recovery as drill

    kit = tmp_path / "verified kit"
    kit.mkdir()
    calls = []
    monkeypatch.setattr(drill.subprocess, "run", lambda args, **kwargs: calls.append((args, kwargs)))
    drill.run_disconnected(kit, "a" * 64, rescue=True)
    (preview, preview_options), (args, options) = calls
    assert preview == [*args, "-VerifyOnly"]
    assert preview_options["check"] and preview_options["timeout"] > 0
    assert args[:3] == ["docker", "run", "--rm"]
    assert args[args.index("--network") + 1] == "none"
    assert "ENGRAM_DRILL_RESCUE=1" in args
    assert args[args.index("-CandidateSha256") + 1] == "a" * 64
    assert args[args.index("--workdir") + 1] == r"C:\t"
    assert r"TEMP=C:\t" in args and r"TMP=C:\t" in args
    assert args.count("--mount") == 1
    assert args[args.index("--mount") + 1] == f"type=bind,source={kit},target=C:\\kit,readonly"
    assert args[-1] == "-RequireDisconnected"
    assert options["check"] and options["timeout"] > 0


def test_T099_isolated_drill_never_falls_back(tmp_path, monkeypatch):
    from tools.feasibility import windows_pack_recovery as drill

    calls = []

    def unavailable(args, **kwargs):
        calls.append(args)
        raise subprocess.CalledProcessError(125, args)

    monkeypatch.setattr(drill.subprocess, "run", unavailable)
    with pytest.raises(subprocess.CalledProcessError):
        drill.run_disconnected(tmp_path, "a" * 64, rescue=False)
    assert len(calls) == 1


def test_T099_changed_outer_kit_never_reaches_container(tmp_path, monkeypatch):
    from tools.feasibility import windows_pack_recovery as drill
    from zipfile import ZipFile

    def replaced(media, output, *, with_bootstrap):
        assert with_bootstrap
        with ZipFile(output, "w") as kit:
            kit.writestr("unreviewed.txt", "unexpected")
        return "0" * 64

    monkeypatch.setattr(drill, "build_drill", replaced)
    monkeypatch.setattr(drill, "run_disconnected", lambda path: pytest.fail("started changed kit"))
    with pytest.raises(ValueError, match="drill ZIP"):
        drill.standalone_drill(tmp_path, tmp_path / "media", disconnected=True)
    assert not (tmp_path / "standalone").exists()


def test_T099_start_docker_only_on_hosted_windows(monkeypatch):
    from tools.feasibility import windows_pack_recovery as drill

    calls = []
    monkeypatch.setattr(drill.subprocess, "run", lambda argv, **kw: calls.append((argv, kw)))
    monkeypatch.setenv("RUNNER_OS", "Windows")
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "self-hosted")
    drill.prepare_hosted_docker()
    assert not calls
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    drill.prepare_hosted_docker()
    assert "Start-Service" in calls[0][0][-1]
    assert calls[-1][0][:2] == ["docker", "info"]
    assert all(opts["check"] and opts["timeout"] > 0 for _, opts in calls)


@pytest.mark.parametrize("channel,name", [
    ("updated", "core/version.json"), ("updated", "core/core_update_helper.ps1"),
    ("fresh", "core/apps_artifact.py"), ("updated", "core/python_artifact.py"),
    ("fresh", "core/pack_installed.py"), ("updated", "core/python_manager.py"),
    ("fresh", "defaults/requirements-runtime.txt"),
    ("fresh", "core/apps_store.py"), ("updated", "core/env_manifest.py"),
    ("fresh", "core/pack_launch.py"), ("updated", "dispatch.json"),
    ("updated", "core/dispatcher.py"), ("fresh", "defaults/tool-catalog.v1.json"),
    ("fresh", "core/bootstrap_pip.py"), ("updated", "defaults/windows-bootstrap-cp315.lock.txt"),
    ("fresh", "core/bootstrap.bat"), ("updated", "defaults/python-offline-artifacts.json"),
    ("updated", "core/pack_artifact.py"), ("fresh", "defaults/apps.json"),
])
def test_T097_channel_bootstrap_drift(transition_root, tmp_path, channel, name):
    for label in ("fresh", "updated"):
        shutil.copytree(transition_root.parent, tmp_path / label)
    (tmp_path / channel / "_sys" / name).write_bytes(b"drift")
    with pytest.raises(ValueError, match=channel + ".*" + name):
        pack_catalog.check_channels(transition_root, tmp_path / "fresh", tmp_path / "updated")


@pytest.mark.parametrize("name", ["apps", "runtimes", "get-pip"])
def test_T097_reject_old_bootstrap_origin_in_all_copies(transition_root, tmp_path, name):
    path = transition_root / "defaults" / ("runtimes.json" if name == "get-pip" else name + ".json")
    data = json.loads(path.read_bytes())
    if name == "get-pip":
        data["runtimes"]["python"]["get_pip_url"] = "https://github.com/greatgc-flow/ContentFlow/get-pip.py"
    elif name == "runtimes":
        data["runtimes"]["python"]["url"] = "https://github.com/greatgc-flow/portakit/archive.zip"
    else:
        next(r for r in data["records"] if r["id"] == "pandoc")["origin"] = "https://github.com/greatgc-flow/ContentFlow/pandoc.zip"
    _write_json(path, data)
    for label in ("fresh", "updated"):
        shutil.copytree(transition_root.parent, tmp_path / label)
    with pytest.raises(ValueError, match="bootstrap origin"):
        pack_catalog.check_channels(transition_root, tmp_path / "fresh", tmp_path / "updated")


@pytest.mark.parametrize("name", ["runtimes.json", "tool-catalog.v1.json"])
def test_T097_fresh_bootstrap_cannot_shadow_shipped_defaults(transition_root, tmp_path, name):
    fresh, updated = tmp_path / "fresh", tmp_path / "updated"
    for channel in (fresh, updated):
        shutil.copytree(transition_root.parent, channel)
    override = fresh / "_sys" / name
    override.write_bytes(b"unexpected build machine settings")
    with pytest.raises(ValueError, match="fresh.*" + name):
        pack_catalog.check_channels(transition_root, fresh, updated)
    assert override.read_bytes() == b"unexpected build machine settings"


def _deliver_test_candidate(root, fresh, updated):
    """Build only inside the disposable fixture. Never change real release manifests."""
    from zipfile import ZipFile
    from tools.winget.build_package import create_portable_archive

    work = fresh.parent
    _write_json(root / "core/version.json", {"version": "0.0.2"})
    _write_json(updated / "_sys/core/version.json", {"version": "0.0.1"})
    archive, digest, *_ = create_portable_archive(root.parent, work / "dist", "0.0.2")
    assert sha256(archive.read_bytes()).hexdigest().upper() == digest
    assert not fresh.exists()
    with ZipFile(archive) as bundle:
        bundle.extractall(fresh)
        if os.name != "nt":
            # Portable packaging coverage only. The real updater is Windows-specific.
            bundle.extractall(updated)
            return

    helper = Path(__file__).resolve().parents[2] / "core/core_update_helper.ps1"
    journal = work / "journal.json"
    plan = work / "plan.json"
    _write_json(plan, {"target_dir": str(updated), "staged_dir": str(fresh),
                       "backup_dir": str(work / "backup"), "journal_path": str(journal),
                       "skip_process_wait": True, "current_version": "0.0.1", "target_version": "0.0.2"})
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                    "-File", helper, "-PlanPath", plan], check=True, timeout=45)
    assert json.loads(journal.read_text(encoding="utf-8-sig"))["status"] == "COMPLETED"


def test_T098_stage_independent_media(transition_root, tmp_path, monkeypatch):
    """A disposable signed candidate and simulated transfers exercise the public command."""
    from core import apps_artifact, pack_artifact, python_install

    root = transition_root
    original = tmp_path / "original"
    pack_catalog.prepare_transition(root, original)
    fresh, updated, output = (tmp_path / n for n in ("fresh", "updated", "media"))
    args = ["check-channels", "--root", str(root), "--fresh", str(fresh),
            "--updated", str(updated), "--stage-media", str(output)]
    for target in (fresh, updated):
        shutil.copytree(root.parent, target)
    with pytest.raises(SystemExit) as exc:
        pack_catalog.main(args)
    assert exc.value.code == 1 and not output.exists()

    openssl = root / "core/pack-verifier/openssl.exe"
    key = tmp_path / "fixture.pem"
    subprocess.run([openssl, "genpkey", "-algorithm", "ed25519", "-out", key], check=True)
    public = subprocess.check_output([openssl, "pkey", "-in", key, "-pubout"]).decode("ascii")
    trust = root / pack_catalog._TRUST
    _write_json(trust, json.loads(trust.read_bytes()) | {"public_key_pem": public})
    pack_catalog.build(root, original / "draft.json", original / "manifests")
    pack_catalog.sign(root, key, openssl)
    defaults = root / "defaults"
    runtimes = json.loads((defaults / "runtimes.json").read_bytes())
    runtimes["runtimes"]["python"]["sha256"] = sha256(b"engine").hexdigest()
    _write_json(defaults / "runtimes.json", runtimes)
    apps = json.loads((defaults / "apps.json").read_bytes())
    converter = next(r for r in apps["records"] if r["id"] == "pandoc")
    converter["integrity"] = "sha256:" + sha256(b"converter").hexdigest()
    _write_json(defaults / "apps.json", apps)
    _write_json(root / pack_catalog._PINS, {"release": "20261215", "artifacts": [
        {"version": "3.12.16", "asset_id": 1, "sha256": sha256(b"managed").hexdigest(),
         "size": 7, "support_through": "2099-12-31"}]})
    # The package must exclude live configuration, including on upgrade.
    (root / "tool-catalog.v1.json").write_bytes(b"build machine only")
    (root / "runtimes.json").write_bytes(b"local runtime defaults")
    retained = updated / "_sys/runtimes.json"
    retained.write_bytes(b"keep runtime settings")
    override = updated / "_sys/tool-catalog.v1.json"
    override.write_bytes(b"keep user settings")
    fresh.rename(tmp_path / "old fresh")
    _deliver_test_candidate(root, fresh, updated)
    from tools.feasibility import windows_pack_recovery as drill

    payload = next((tmp_path / "dist").glob("*.zip")).read_bytes()
    candidate = payload, sha256(payload).hexdigest()
    assert drill.check_offline_candidate(root, candidate, pilot=False) == candidate
    assert not (fresh / "_sys/tool-catalog.v1.json").exists()
    assert not (fresh / "_sys/runtimes.json").exists()
    assert retained.read_bytes() == b"keep runtime settings"
    assert override.read_bytes() == b"keep user settings"

    downloads = []

    def download(url, stream, size, **kwargs):
        assert url.startswith("https://github.com/greatgc-flow/Engram/releases/download/")
        downloads.append(url)
        stream.write((original / "releases" / url.split("/download/")[1]).read_bytes())

    def pandoc(cache, variant):
        assert variant["origin"] == converter["origin"]
        path = cache / "converter"
        path.write_bytes(b"converter")
        return path

    monkeypatch.setattr(pack_artifact, "download_exact", download)
    monkeypatch.setattr(apps_artifact, "acquire", pandoc)
    monkeypatch.setattr(python_install, "_download", lambda path, pin: path.write_bytes(b"managed"))
    monkeypatch.setattr(pack_catalog, "_fetch_engine", lambda url, path: path.write_bytes(b"bad"))
    with pytest.raises(SystemExit):
        pack_catalog.main(args)
    assert not output.exists()
    downloads.clear()
    monkeypatch.setattr(pack_catalog, "_fetch_engine", lambda url, path: path.write_bytes(b"engine"))
    assert pack_catalog.main(args) == 0
    assert len(set(downloads)) == 2
    assert set(pack_catalog.check_media(root, output, clean=True)) == {p for p in output.rglob("*") if p.is_file()}
    assert not any((tree / "data").exists() for tree in (root, fresh / "_sys", updated / "_sys"))
    with pytest.raises(SystemExit):
        pack_catalog.main(args)
    assert len(downloads) == 2


def test_T099_disposable_launcher_rejects_changed_engine(tmp_path):
    from tools.feasibility import windows_pack_recovery as drill

    root = tmp_path / "_sys"
    (root / "defaults").mkdir(parents=True)
    _write_json(root / "defaults/runtimes.json", {"runtimes": {"python": {
        "version": "3.15.3", "sha256": sha256(b"reviewed").hexdigest()}}})
    media = tmp_path / "media"
    (media / "python").mkdir(parents=True)
    (media / "python/python-3.15.3-embed-amd64.zip").write_bytes(b"changed")
    with pytest.raises(ValueError, match="engine"):
        drill.prepare_drill_launcher(root, media)
    assert not (root / "env").exists()
    assert not (root / "data").exists()

@pytest.mark.parametrize("damage", ["launcher", "verifier", "history"])
def test_T097_reject_incomplete_channel_before_download(transition_root, tmp_path, damage):
    fresh, updated = tmp_path / "fresh", tmp_path / "updated"
    for channel in (fresh, updated):
        shutil.copytree(transition_root.parent, channel)
    if damage == "launcher":
        (fresh / "engram.cmd").write_bytes(b"changed")
    elif damage == "verifier":
        (fresh / "_sys/core/pack-verifier/openssl.exe").write_bytes(b"changed")
    else:
        trust = json.loads((transition_root / pack_catalog._TRUST).read_bytes())
        digest = trust["installed_manifests"][0]["manifest_sha256"]
        (updated / "_sys/defaults/packages/manifests" / (digest + ".json")).unlink()
    label = "updated" if damage == "history" else "fresh"
    with pytest.raises(ValueError, match=f"{label}.*{damage}"):
        pack_catalog.check_channels(transition_root, fresh, updated, stage_media=tmp_path / "out")
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("damage", ["missing", "changed", "extra", "wrong-name", "wrong-version"])
def test_T099_offline_wheels_checked_before_install(tmp_path, damage):
    from core import bootstrap_pip

    lock = tmp_path / "requirements.txt"
    lock.write_text("example==1 --hash=sha256:" + sha256(b"good").hexdigest() + "\n")
    wheels = tmp_path / "wheelhouse"
    wheels.mkdir()
    wheel = wheels / "example-1-py3-none-any.whl"
    wheel.write_bytes(b"good")
    bootstrap_pip.verify_wheels(wheels, lock)
    if damage == "changed":
        wheel.write_bytes(b"bad")
    elif damage == "wrong-name":
        wheel.rename(wheels / "other-1-py3-none-any.whl")
    elif damage == "wrong-version":
        wheel.rename(wheels / "example-2-py3-none-any.whl")
    elif damage == "missing":
        wheel.unlink()
    else:
        (wheels / "extra-1-py3-none-any.whl").write_bytes(b"extra")
    with pytest.raises(ValueError, match="wheel"):
        bootstrap_pip.verify_wheels(wheels, lock)


@pytest.mark.parametrize("damage", ["missing", "version", "unrequested", "empty"])
def test_T099_snapshot_replay_requires_the_requested_extra_and_dependencies(damage):
    from tools.feasibility import windows_pack_recovery as drill

    rows = [{"name": "distlib", "version": "0.4.5", "requested": True},
            {"name": "pydantic_core", "version": "2.50.5", "requested": False}]
    before = {"packages": rows}
    after = {"packages": [dict(row) for row in reversed(rows)]}
    drill.verify_snapshot_replay(before, after)
    if damage == "missing":
        after["packages"].pop(0)
    elif damage == "version":
        after["packages"][0]["version"] = "0"
    elif damage == "unrequested":
        after["packages"][1]["requested"] = False
    else:
        before = after = {"packages": []}
    with pytest.raises(ValueError, match="snapshot"):
        drill.verify_snapshot_replay(before, after)


@pytest.mark.parametrize("damage", ["regular", "redirected"])
def test_T099_same_version_cannot_mask_lost_editable_binding(damage):
    from tools.feasibility import windows_pack_recovery as drill

    source = "file:///C:/private%20fixture"
    package = dict(name="local-probe", version="1.0", editable=True, editable_url=source, requested=True)
    extra = dict(name="distlib", version="0.4.5", requested=True)
    before = {"packages": [extra, package]}
    changed = dict(package, editable=False) if damage == "regular" else dict(package, editable_url=source + "-other")
    with pytest.raises(ValueError, match="snapshot") as exc:
        drill.verify_snapshot_replay(before, {"packages": [extra, changed]})
    assert source not in str(exc.value)


def test_T099_drill_digest_is_independent_of_copy_time(tmp_path, monkeypatch):
    from tools.feasibility import windows_pack_recovery as drill
    from zipfile import ZipFile

    media = tmp_path / "inputs"
    media.mkdir()
    (media / "pandoc.zip").write_bytes(b"converter")
    monkeypatch.setattr(pack_catalog, "check_media", lambda root, folder, clean: [folder / "pandoc.zip"])
    copy = drill.copy_drill_media

    def build(name, timestamp):
        def copy_at(source, target, files):
            copy(source, target, files)
            os.utime(target / "pandoc.zip", (timestamp, timestamp))

        monkeypatch.setattr(drill, "copy_drill_media", copy_at)
        output = tmp_path / name
        digest = drill.build_drill(media, output)
        with ZipFile(output) as archive:
            assert archive.read("media/pandoc.zip") == b"converter"
        return digest

    assert build("first.zip", 1700000000) == build("second.zip", 1800000000)


def test_T097_identical_channels_cannot_drop_a_released_manifest(transition_root, tmp_path):
    trust = transition_root / pack_catalog._TRUST
    policy = json.loads(trust.read_bytes())
    policy["installed_manifests"].pop()
    _write_json(trust, policy)
    fresh, updated = tmp_path / "fresh", tmp_path / "updated"
    for channel in (fresh, updated):
        shutil.copytree(transition_root.parent, channel)
    with pytest.raises(ValueError, match="released manifest"):
        pack_catalog.check_channels(transition_root, fresh, updated, stage_media=tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_T099_extended_drill_seals_runtime_inputs(tmp_path, monkeypatch):
    from tools.feasibility import windows_pack_recovery as drill
    from zipfile import ZipFile

    media = tmp_path / "media"
    media.mkdir()
    (media / "pandoc.zip").write_bytes(b"converter")
    monkeypatch.setattr(pack_catalog, "check_media", lambda root, folder, clean: [folder / "pandoc.zip"])

    def stage(folder, lock):
        assert lock.read_bytes() == drill.bootstrap_pip.WHEEL_LOCK.read_bytes()
        wheels = folder / "wheelhouse"
        wheels.mkdir(parents=True)
        (wheels / "pip.whl").write_bytes(b"wheel")
        (folder / "get-pip.py").write_bytes(b"seed")
        (folder / "operator.txt").write_bytes(b"do not include")

    monkeypatch.setattr(drill, "stage_bootstrap", stage)
    out = tmp_path / "extended.zip"
    digest = drill.build_drill(media, out, with_bootstrap=True)
    assert sha256(out.read_bytes()).hexdigest() == digest
    with ZipFile(out) as kit:
        assert kit.read("bootstrap/get-pip.py") == b"seed"
        assert kit.read("bootstrap/wheelhouse/pip.whl") == b"wheel"
        assert "bootstrap/operator.txt" not in kit.namelist()
        assert kit.read("_sys/defaults/windows-bootstrap-cp315.lock.txt") == drill.bootstrap_pip.WHEEL_LOCK.read_bytes()


def test_T098_fresh_root_comes_from_a_portable_archive(tmp_path):
    from tools.feasibility import windows_pack_recovery as drill

    target = tmp_path / "new installation"
    drill.extract_fresh_candidate(target)
    root = target / "_sys"
    manifest = json.loads((root / "core/release-manifest.json").read_bytes())
    for name in ("engram.cmd", "_sys/core/bootstrap.bat", "_sys/defaults/windows-bootstrap-cp315.lock.txt"):
        assert sha256((target / name).read_bytes()).hexdigest().upper() == manifest["files"][name]
    assert not any((root / name).exists() for name in ("runtimes.json", "tool-catalog.v1.json", "data", "env/python"))
    marker = target / "keep"
    marker.write_bytes(b"original")
    with pytest.raises(FileExistsError):
        drill.extract_fresh_candidate(target)
    assert marker.read_bytes() == b"original"


def test_T097_same_version_rebuild_cannot_shadow_installed_bytes(transition_root, tmp_path):
    root = transition_root
    active = json.loads((root / pack_catalog._CATALOG).read_bytes())["releases"][0]
    manifests = root / "defaults/packages/manifests"
    doc = json.loads((manifests / (active["manifest_sha256"] + ".json")).read_bytes())
    doc["artifact_sha256"] = "a" * 64
    changed = json.dumps(doc).encode()
    digest = sha256(changed).hexdigest()
    (manifests / (digest + ".json")).write_bytes(changed)
    trust = root / pack_catalog._TRUST
    policy = json.loads(trust.read_bytes())
    ref = {k: v for k, v in active.items() if k != "source_url"}
    policy["installed_manifests"].append(ref | {"manifest_sha256": digest})
    _write_json(trust, policy)
    fresh, updated = tmp_path / "fresh", tmp_path / "updated"
    for target in (fresh, updated):
        shutil.copytree(root.parent, target)
    with pytest.raises(ValueError, match="new version"):
        pack_catalog.check_channels(root, fresh, updated, stage_media=tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_T099_guest_uses_verified_portable_bytes_before_any_setup(tmp_path):
    from tools.feasibility import windows_pack_recovery as drill
    from zipfile import ZipFile

    archive = tmp_path / "candidate.zip"
    target = tmp_path / "empty root"
    with ZipFile(archive, "w") as bundle:
        bundle.writestr("engram.cmd", b"delivered launcher")
        bundle.writestr("_sys/core/release-manifest.json", b"{}")
    payload = archive.read_bytes()
    digest = sha256(payload).hexdigest()
    with pytest.raises(ValueError, match="digest"):
        drill.extract_fresh_candidate(target, (payload[:-1], digest))
    assert not target.exists()
    drill.extract_fresh_candidate(target, (payload, digest))
    assert (target / "engram.cmd").read_bytes() == b"delivered launcher"
    assert not (target / "_sys/env").exists()


def test_T099_supplied_candidate_skips_host_downloads_and_legacy_rescue(tmp_path, monkeypatch):
    from tools.feasibility import windows_pack_recovery as drill
    from zipfile import ZipFile

    def build(media, output, *, with_bootstrap):
        assert media == tmp_path / "media" and not with_bootstrap
        with ZipFile(output, "w") as kit:
            kit.writestr("media/pandoc.zip", b"converter")
        return sha256(output.read_bytes()).hexdigest()

    calls = []
    def docker(args, **kwargs):
        assert args[0] == "docker" and "ENGRAM_DRILL_RESCUE=1" not in args
        assert args[args.index("-CandidateSha256") + 1] == digest
        calls.append(args)

    monkeypatch.setattr(drill, "build_drill", build)
    monkeypatch.setattr(drill.subprocess, "run", docker)
    payload = b"reviewed candidate"
    digest = sha256(payload).hexdigest()
    drill.standalone_drill(tmp_path, tmp_path / "media", disconnected=True, candidate=(payload, digest))
    assert len(calls) == 2
    assert (tmp_path / "standalone/candidate.zip").read_bytes() == payload
    assert not (tmp_path / "standalone/legacy").exists()


def test_T099_wrong_candidate_digest_stops_before_docker_or_media(tmp_path):
    import sys
    from tools.feasibility import windows_pack_recovery as drill

    supplied = tmp_path / "portable.zip"
    supplied.write_bytes(b"damaged transfer")
    result = subprocess.run([sys.executable, "-I", "-B", drill.__file__, "--disconnected",
                             "--candidate", supplied, "--sha256", "0" * 64, "--media", tmp_path / "absent"],
                            cwd=tmp_path, capture_output=True, timeout=30)
    assert result.returncode and b"Portable candidate digest mismatch" in result.stderr
    assert list(tmp_path.iterdir()) == [supplied]


@pytest.mark.parametrize("damage", ["changed", "unlisted", "missing", "version"])
def test_T097_candidate_manifest_before_staging(tmp_path, damage):
    from tools.feasibility import windows_pack_recovery as drill
    from zipfile import ZipFile

    path = tmp_path / "portable.zip"
    version = b'{"version":"1.2.3"}'
    files = {"engram.cmd": b"reviewed", "_sys/core/version.json": version}
    manifest = {"version": "0.0.1" if damage == "version" else "1.2.3",
                "files": {name: sha256(raw).hexdigest().upper() for name, raw in files.items()}}
    if damage == "changed":
        files["engram.cmd"] = b"other"
    if damage == "unlisted":
        files["_sys/data/setup-files/pandoc.zip"] = b"cached"
    if damage == "missing":
        del files["engram.cmd"]
    with ZipFile(path, "w") as bundle:
        for name, data in files.items():
            bundle.writestr(name, data)
        bundle.writestr("_sys/core/release-manifest.json", json.dumps(manifest))
    payload = path.read_bytes()
    with pytest.raises(ValueError, match="manifest"):
        drill.verify_portable((payload, sha256(payload).hexdigest()))


@pytest.mark.parametrize("retain", [False, True])
def test_T098_clean_install_uses_the_compared_zip(tmp_path, monkeypatch, retain):
    from tools.feasibility import windows_pack_recovery as drill

    candidate = drill.build_fresh_candidate(tmp_path)
    updated = tmp_path / "updated"
    seen = []

    def compare(args, **kwargs):
        assert args[3] == drill.ROOT / "tools/release/pack_catalog.py"
        assert args[4] == "check-channels" and args[args.index("--updated") + 1] == updated
        assert kwargs["check"]
        fresh = args[args.index("--fresh") + 1]
        seen.append((fresh / "engram.cmd").read_bytes())
        args[args.index("--stage-media") + 1].mkdir()

    def install(folder, media, *, candidate):
        assert media.is_dir() and not (folder / "new installation").exists()
        drill.extract_fresh_candidate(folder / "new installation", candidate)
        seen.append((folder / "new installation/engram.cmd").read_bytes())

    monkeypatch.setattr(drill.subprocess, "run", compare)
    monkeypatch.setattr(drill, "rehearse_media", install)
    destination = tmp_path / "transfer kit" if retain else None
    drill.clean_install(tmp_path, updated, candidate, stage_media=destination)
    assert (destination or tmp_path / "media").is_dir()
    assert len(seen) == 2 and seen[0] == seen[1] and seen[0]


def test_T098_channel_rejection_stops_before_install(tmp_path, monkeypatch):
    from tools.feasibility import windows_pack_recovery as drill

    candidate = drill.build_fresh_candidate(tmp_path)
    monkeypatch.setattr(drill, "rehearse_media", lambda *a, **kw: pytest.fail("started installation"))
    with pytest.raises(subprocess.CalledProcessError):
        drill.clean_install(tmp_path, tmp_path / "missing update", candidate)
    assert not (tmp_path / "new installation").exists()


@pytest.mark.parametrize("change", [None, "core/apps_cli.py", "defaults/packages/update-catalog.sig"])
def test_T099_verify_only_compares_candidate_with_kit(transition_root, tmp_path, change, capsys):
    from tools.feasibility import windows_pack_recovery as drill
    from tools.winget.build_package import create_portable_archive

    source = tmp_path / "candidate"
    shutil.copytree(transition_root.parent, source)
    if change:
        (source / "_sys" / change).write_bytes(b"different build")
    version = json.loads((source / "_sys/core/version.json").read_bytes())["version"]
    archive, digest, *_ = create_portable_archive(source, tmp_path / "dist", version)
    candidate = (archive.read_bytes(), digest.lower())
    if change:
        with pytest.raises(ValueError, match="fresh.*" + change):
            drill.check_offline_candidate(transition_root, candidate, pilot=True)
    else:
        assert drill.check_offline_candidate(transition_root, candidate, pilot=True) == candidate
        assert '"offline_candidate": "pilot"' in capsys.readouterr().out
        with pytest.raises(ValueError, match="ContentFlow"):
            drill.check_offline_candidate(transition_root, candidate, pilot=False)
    assert not (transition_root / "env").exists()


def test_T099_verify_only_rejects_invalid_manifest_before_checking_media(tmp_path):
    import sys
    from tools.feasibility import windows_pack_recovery as drill

    kit = tmp_path / "kit"
    entry = kit / "tools/feasibility/windows_pack_recovery.py"
    entry.parent.mkdir(parents=True)
    shutil.copyfile(drill.__file__, entry)
    shutil.copytree(drill.SYSTEM / "core", kit / "_sys/core", ignore=shutil.ignore_patterns("__pycache__"))
    payload = b"not a portable ZIP"
    (kit / "candidate.zip").write_bytes(payload)
    result = subprocess.run([sys.executable, "-I", "-B", entry, "--offline-media", kit / "media",
                             "--candidate-sha256", sha256(payload).hexdigest(), "--verify-only"],
                            capture_output=True, timeout=30)
    assert result.returncode and b"Invalid portable release manifest" in result.stderr, result.stderr
    assert not (kit / "_sys/env").exists()
