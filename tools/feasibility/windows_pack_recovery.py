"""Rehearse offline ContentFlow recovery in disposable Windows installations."""
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
SYSTEM = ROOT / "_sys"
sys.path.insert(0, str(SYSTEM))

from core import env_manifest, pack_cli, pack_installed, pack_launch, python_cli
from core.pack_update_catalog import verify_shipped_catalog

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


def rehearse(folder, cache, version, revision):
    root = folder / "_sys"
    env_manifest.write_manifest(root, {"schema_version": env_manifest.SCHEMA_VERSION,
                                      "install_id": env_manifest.new_install_id(),
                                      "root": {"physical": str(folder), "logical": str(folder)}})
    result = python_cli.run({"sys_dir": root, "args": [
        "install", "3.12", "--offline", "--cache-dir", str(cache), "--yes", "--json"]})
    assert result["exit_code"] == 0, result
    shutil.copytree(SYSTEM / "core/pack-verifier", root / "core/pack-verifier")
    defaults = root / "defaults/packages"
    shutil.copytree(SYSTEM / "defaults/packages/manifests", defaults / "manifests")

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
    sys.addaudithook(deny_network)
    for version, revision in BASELINES.items():
        with TemporaryDirectory(prefix="pack-proof-") as temp:
            rehearse(Path(temp).resolve(), Path(sys.argv[1]).resolve(), version, revision)
