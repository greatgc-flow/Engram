"""Exercise signed pack archive acquisition with a local fake HTTP opener."""
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import os

import pytest

from core import env_lock, env_manifest, env_ops, network_download, pack_cli, pack_install, updater
from core.pack_artifact import ensure_artifact
from core.pack_installed import _release
from core.pack_update_catalog import verify_shipped_catalog
from test_default_pack_update import catalog_inputs, installed_pack, update_root
from test_pack_first_install import _release as make_wheel_release
from test_pack_signed_release import signing, wire

URL = "https://github.com/greatgc-flow/ContentFlow/releases/download/v1.2.4/contentflow-1.2.4.zip"
CDN_URL = "https://release-assets.githubusercontent.com/asset.zip?ticket=123"


@pytest.fixture
def online_release(update_root, catalog_inputs, tmp_path):
    defaults, catalog, write_catalog = catalog_inputs
    path = tmp_path / "contentflow.zip"
    reference, _ = make_wheel_release(defaults, path, "contentflow", "1.2.4")
    reference["source_url"] = URL
    write_catalog(catalog | {"releases": [reference]})
    env_manifest.write_manifest(update_root, {"schema_version": 1, "install_id": "download-test",
                                              "root": str(update_root.parent)})
    return _release(update_root, reference), path


def fake_opener(monkeypatch, root, body, *, redirect=CDN_URL, lifecycle_held=False):
    calls, reads = [], []

    class Response(BytesIO):
        def read(self, size):
            reads.append(size)
            return super().read(size)

    class Opener:
        def open(self, request, *, timeout):
            assert request.full_url == URL and timeout == 30
            assert (env_lock.inspect(root)["state"] == "held") == lifecycle_held
            assert env_ops.active_journal(root) is None
            assert len(list((root / "data/packages/artifacts").glob("*.zip.partial"))) == 1
            calls.append(request.full_url)
            if redirect:
                redirected = handler.redirect_request(request, None, 302, "Found", {}, redirect)
                assert redirected.full_url == redirect
            return Response(body)

    def build_opener(redirect_handler):
        nonlocal handler
        handler = redirect_handler
        return Opener()

    handler = None
    monkeypatch.setattr(network_download.urllib.request, "build_opener", build_opener)
    return calls, reads


def cache_path(root, release):
    return root / "data/packages/artifacts" / f"{release.artifact[0]}.zip"


@pytest.mark.parametrize("stale_partial", [False, True])
def test_install_downloads_and_reuses_verified_archive(update_root, online_release, monkeypatch, stale_partial):
    release, source = online_release
    raw = source.read_bytes()
    calls, reads = fake_opener(monkeypatch, update_root, raw)
    monkeypatch.setattr(pack_install, "_provision_python", lambda *args: None)
    monkeypatch.setattr(pack_install, "_managed_python", lambda root, package: root / "python.exe")
    monkeypatch.setattr(pack_install, "build_venv", lambda *args: None)
    archive = cache_path(update_root, release)

    result = pack_cli.run({"sys_dir": update_root, "args": ["install", "contentflow", "--dry-run", "--yes"]})
    assert result["exit_code"] == 0 and URL in result["detail"] and f"{len(raw)} bytes" in result["detail"]
    assert not calls and not archive.parent.exists()

    if stale_partial:
        archive.parent.mkdir(parents=True)
        archive.with_suffix(".zip.partial").write_bytes(b"interrupted transfer")

    result = pack_cli.run({"sys_dir": update_root, "args": ["install", "contentflow", "--yes"]})
    assert result["exit_code"] == 0, result
    assert reads == [len(raw), 1] and calls == [URL]
    assert archive.read_bytes() == raw and not archive.with_suffix(".zip.partial").exists()
    assert (update_root.parent / "bin/contentflow.cmd").is_file()
    assert ensure_artifact(update_root, release, source=source.with_name("missing.zip")) == archive
    assert calls == [URL]


@pytest.mark.skipif(os.name != "nt", reason="Windows sharing prevents deleting the live writer's file")
def test_live_partial_is_preserved(update_root, online_release):
    release, source = online_release
    partial = cache_path(update_root, release).with_suffix(".zip.partial")
    partial.parent.mkdir(parents=True)
    with partial.open("xb") as writer:
        writer.write(b"in progress")
        writer.flush()
        with pytest.raises(ValueError, match="another pack download is in progress"):
            ensure_artifact(update_root, release, source=source)
    assert partial.read_bytes() == b"in progress"


def test_explicit_archive_is_copied_offline(update_root, online_release, monkeypatch):
    release, source = online_release
    calls, _ = fake_opener(monkeypatch, update_root, b"")
    archive = ensure_artifact(update_root, release, source=source)
    assert archive == cache_path(update_root, release) and archive.read_bytes() == source.read_bytes()
    assert not calls and not archive.with_suffix(".zip.partial").exists()


@pytest.mark.parametrize("folder, suffix", [
    ("data/packages/artifacts", ".zip.partial"),
    ("data/packages/artifacts", ".zip"),
    ("defaults/packages/artifacts/nested", ".zip"),
])
def test_install_from_artifact_directory_refuses_and_keeps_source(update_root, online_release, folder, suffix):
    release, archive = online_release
    raw = archive.read_bytes()
    source = update_root / folder / (release.artifact[0] + suffix)
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(raw)
    result = pack_cli.run({"sys_dir": update_root,
                           "args": ["install", "contentflow", "--from", str(source), "--yes"]})
    assert result["exit_code"] == 1 and "outside Engram's pack artifact directories" in result["detail"]
    assert source.read_bytes() == raw


@pytest.mark.parametrize("failure, message", [("oversize", "exceeded the published size"),
                                              ("short", "ended early"),
                                              ("digest", "archive digest differs"),
                                              ("redirect", "invalid pack download redirect")])
def test_download_failure_cleans_partial(update_root, online_release, monkeypatch, failure, message):
    release, source = online_release
    raw = source.read_bytes()
    body = {"oversize": raw + b"x" * 4096, "short": raw[:-1], "digest": b"x" + raw[1:], "redirect": raw}[failure]
    redirect = "https://other.example/asset.zip" if failure == "redirect" else CDN_URL
    calls, reads = fake_opener(monkeypatch, update_root, body, redirect=redirect)
    with pytest.raises(ValueError, match=message):
        ensure_artifact(update_root, release)
    assert calls == [URL]
    assert not list(cache_path(update_root, release).parent.iterdir())
    if failure == "oversize":
        assert reads == [len(raw), 1]
    if failure == "redirect":
        assert reads == []


@pytest.mark.parametrize("invalid", [URL.replace("https", "http", 1), URL + "?token=123", URL + "?",
                                      URL.replace("github.com", "name@github.com"),
                                      URL.replace("github.com", "github.com.example"),
                                      URL.replace("greatgc-flow", "different-owner"),
                                      URL.replace("v1.2.4", "v1.2.4/%2e%2e")])
def test_catalog_verification_refuses_invalid_source_url(update_root, catalog_inputs, invalid):
    _, catalog, write_catalog = catalog_inputs
    write_catalog(catalog | {"releases": [catalog["releases"][0] | {"source_url": invalid}]})
    with pytest.raises(ValueError, match="invalid pack source_url"):
        verify_shipped_catalog(update_root, now=datetime.now(timezone.utc))


def test_update_downloads_only_after_confirmation(update_root, installed_pack, monkeypatch, capsys):
    pack = installed_pack
    patch, _ = pack.release("1.2.4")
    patch |= {"source_url": URL}
    pack.write_catalog(pack.base | {"releases": [patch]}, policy={"installed_manifests": [pack.current]})
    archive = cache_path(update_root, _release(update_root, patch))
    raw = archive.read_bytes()
    archive.unlink()
    calls, _ = fake_opener(monkeypatch, update_root, raw, lifecycle_held=True)

    with pytest.raises(SystemExit) as checked:
        updater.run({"args": ["--check"]})
    assert checked.value.code == 0
    assert "archive will be downloaded on confirm" in capsys.readouterr().out
    assert updater.run({"args": ["--dry-run", "--yes"]})["status"] == "success"
    assert "archive will be downloaded on confirm" in capsys.readouterr().out
    assert updater.run({"args": ["--offline", "--yes"]})["status"] == "incomplete"
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    with pytest.raises(SystemExit) as declined:
        updater.run({"args": []})
    assert declined.value.code == 3
    assert not calls and not archive.exists() and pack.index.read_bytes() == wire(pack.installed)

    def confirm(prompt):
        assert "Apply 1 change" in prompt and not calls and not archive.exists()
        return "y"

    monkeypatch.setattr("builtins.input", confirm)
    result = updater.run({"args": []})
    assert result["status"] == "success", result
    assert calls == [URL] and archive.read_bytes() == raw and not archive.with_suffix(".zip.partial").exists()
    assert json.loads(pack.index.read_bytes())["entries"][0]["release_manifest_sha256"] == patch["manifest_sha256"]


def test_T071_T093_offline_rescue(update_root, online_release, monkeypatch):
    release, source = online_release
    monkeypatch.setattr(pack_install, "_managed_python", lambda root, package: root / "python.exe")
    monkeypatch.setattr(pack_install, "build_venv", lambda *args: None)
    monkeypatch.setattr(network_download.urllib.request, "build_opener",
                        lambda *args: pytest.fail("offline install tried to fetch a pack"))

    def install(*args):
        return pack_cli.run({"sys_dir": update_root, "args": ["install", "contentflow", "--offline", *args]})

    for flag in ("--dry-run", "--yes"):
        result = install(flag)
        assert result["exit_code"] == 1 and "--from PATH" in result["detail"]
        assert not (update_root / "ContentFlow").exists()
    archive = cache_path(update_root, release)
    archive.parent.mkdir(parents=True, exist_ok=True)
    archive.write_bytes(b"damaged")
    assert install("--yes")["exit_code"] == 1
    assert install("--from", str(source), "--yes")["exit_code"] == 0
    assert archive.read_bytes() == source.read_bytes()
    source.unlink()
    assert pack_cli.run({"sys_dir": update_root, "args": ["remove", "contentflow", "--yes"]})["exit_code"] == 0
    assert install("--yes")["exit_code"] == 0


@pytest.mark.parametrize("installed_pack,expected", [("0.2.0", "PATCH_CANDIDATE"), ("0.1.0", "MIGRATION_REQUIRED")],
                         indirect=["installed_pack"])
def test_T067_T068_signed_app_review(update_root, installed_pack, expected):
    from pathlib import Path
    from core import apps_catalog, apps_plan, apps_store

    pack = installed_pack
    reference, _ = pack.release("0.2.1")
    pack.write_catalog(pack.base | {"releases": [reference]}, policy={"installed_manifests": [pack.current]})
    facts = apps_store.pack_findings(update_root, True)
    c = apps_catalog.load(Path(__file__).resolve().parents[2])
    body = apps_plan.resolve(c, apps_plan.intent(["contentflow"], offline=True, operation="update"), {"packs": facts})
    row = body["actions"][-1]
    assert expected in row["reason"] and "0.2.1" in row["reason"]
    if expected == "PATCH_CANDIDATE":
        assert "engram update --check --offline" in row["reason"]
    else:
        assert row["operation"] == "block"
        assert "--verify-only" in row["reason"] and "engram pack remove contentflow" in row["reason"]
        assert "back up" in row["reason"]
    assert pack.index.read_bytes() == wire(pack.installed)


def test_T066_offline_cache_needs_pinned_python(update_root, online_release):
    release, source = online_release
    archive = cache_path(update_root, release)
    archive.parent.mkdir(parents=True)
    archive.write_bytes(source.read_bytes())
    result = pack_cli.run({"sys_dir": update_root, "args": ["install", "contentflow", "--offline", "--dry-run"]})
    assert result["exit_code"] == 1 and "pinned" in result["detail"]
    assert "python-archives" in result["detail"] and "3.12" in result["detail"]
    assert not (update_root / "ContentFlow").exists()


@pytest.mark.parametrize("installed_pack", ["0.2.0", "0.1.0"], indirect=True)
def test_single_pack_patch_without_original_host(update_root, installed_pack, monkeypatch, tmp_path):
    pack = installed_pack
    patch, _ = pack.release("0.2.1")
    patch["source_url"] = URL
    pack.write_catalog(pack.base | {"releases": [patch]}, policy={"installed_manifests": [pack.current]})
    archive = cache_path(update_root, _release(update_root, patch))
    source = tmp_path / "contentflow-0.2.1.zip"
    archive.rename(source)
    monkeypatch.setattr(network_download.urllib.request, "build_opener", lambda *a: pytest.fail("network"))
    monkeypatch.setattr(updater, "run", lambda *a: pytest.fail("global update"))
    monkeypatch.setattr(pack_cli, "_confirm", lambda label: False)

    def run(*args):
        return pack_cli.run({"sys_dir": update_root, "args": ["patch", "contentflow", *args]})

    local = ["--from", str(source)]
    if b"0.1.0" in pack.program["bin/app.py"]:
        assert "MIGRATION_REQUIRED" in run(*local, "--yes")["detail"]
        assert not archive.exists() and pack.index.read_bytes() == wire(pack.installed)
        return
    from pathlib import Path
    from core import apps_catalog, apps_plan, apps_store

    catalog = apps_catalog.load(Path(__file__).resolve().parents[2])
    body = apps_plan.resolve(catalog, apps_plan.intent(["contentflow"], offline=True, operation="update"),
                             {"packs": apps_store.pack_findings(update_root, True)})
    assert "engram pack patch contentflow --from PATH --dry-run" in body["actions"][-1]["reason"]
    assert "--from" in run("--yes")["detail"]
    assert run(*local, "--dry-run")["exit_code"] == 0
    assert run(*local)["exit_code"] == 10
    assert not archive.exists() and pack.index.read_bytes() == wire(pack.installed)
    original = source.read_bytes()
    source.write_bytes(b"damaged")
    assert run(*local, "--yes")["exit_code"] == 1
    assert not archive.exists() and pack.index.read_bytes() == wire(pack.installed)
    source.write_bytes(original)
    assert run(*local, "--yes")["exit_code"] == 0
    assert archive.read_bytes() == original
    assert json.loads(pack.index.read_bytes())["entries"][0]["release_manifest_sha256"] == patch["manifest_sha256"]
    assert run("--yes")["exit_code"] == 0
