"""Verify a pack release and smoke-test its wheel in a fresh offline venv."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile
import zlib

if __package__:
    from . import build_pack_release as release
else:
    import build_pack_release as release

portable = release.portable
MAX_PROGRAM_BYTES = 64 * 1024 * 1024


def _manifest(directory):
    paths = list(directory.glob("*.manifest.json"))
    if len(paths) != 1:
        raise ValueError("expected exactly one release manifest")
    raw = paths[0].read_bytes()
    doc = json.loads(raw)
    if not isinstance(doc, dict):
        raise ValueError("invalid release manifest object")
    package, version, publisher = (doc.get(key) for key in ("package_id", "version", "signing_key_id"))
    if (not isinstance(package, str) or package not in release.PROBE_SPECS
            or not isinstance(version, str) or not release.VERSION.fullmatch(version)
            or not isinstance(publisher, str) or not release.PUBLISHER_LABEL.fullmatch(publisher)):
        raise ValueError("invalid manifest package, version or publisher")
    stem = f"{package}-{version}"
    identity = release.manifest_identity(package, version, publisher)
    if (paths[0].name != f"{stem}.manifest.json" or raw != release.canonical_json(doc)
            or doc.keys() != identity.keys() | {"artifact_sha256", "artifact_bytes", "members"}
            or any(type(doc[key]) is not type(value) or doc[key] != value for key, value in identity.items())):
        raise ValueError("invalid release manifest identity or encoding")
    return doc, stem


def _extract_members(artifact, manifest, scratch, wheel_name):
    names = {wheel_name, "runtime.lock"}
    members = manifest["members"]
    if (not isinstance(members, list) or len(members) != len(names)
            or {member["path_rel"] for member in members} != names):
        raise ValueError("invalid manifest member inventory")
    with ZipFile(artifact) as archive:
        entries = archive.infolist()
        if len(entries) != len(names) or {entry.filename for entry in entries} != names:
            raise ValueError("ZIP members differ from the manifest")
        if sum(entry.file_size for entry in entries) > MAX_PROGRAM_BYTES:
            raise ValueError("ZIP exceeds the Engram program byte limit")
        for member in members:
            name = member["path_rel"]
            entry = archive.getinfo(name)
            if (entry.orig_filename != name or entry.flag_bits & 1
                    or stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG)
                    or type(member["bytes"]) is not int or entry.file_size != member["bytes"]):
                raise ValueError(f"invalid ZIP member: {name}")
            with archive.open(entry) as stream:
                data = stream.read(entry.file_size + 1)
            if member != {"path_rel": name, "bytes": len(data), "sha256": sha256(data).hexdigest(),
                          "asset_class": "PROGRAM"}:
                raise ValueError(f"member digest or inventory mismatch: {name}")
            if name == "runtime.lock" and data != release.RUNTIME_LOCK:
                raise ValueError("runtime.lock differs from the declared empty lock")
            (scratch / name).write_bytes(data)


def verify_release(directory):
    directory = Path(directory).resolve()
    manifest, stem = _manifest(directory)
    artifact = directory / f"{stem}.zip"
    if (type(manifest["artifact_bytes"]) is not int
            or not 0 < manifest["artifact_bytes"] <= MAX_PROGRAM_BYTES + 1024 * 1024
            or artifact.stat().st_size != manifest["artifact_bytes"]
            or portable.digest(artifact) != manifest["artifact_sha256"]):
        raise ValueError("archive size or digest mismatch")
    names = [artifact.name, f"{stem}.manifest.json", f"{stem}.sbom.json", f"{stem}.licenses.txt"]
    if (directory / "SHA256SUMS").read_bytes() != release.checksum_list(directory, names):
        raise ValueError("SHA256SUMS differs from the release files")
    package, version = manifest["package_id"], manifest["version"]
    wheel_name = release.wheel_name(package, version)
    with TemporaryDirectory(prefix="pack-verify-") as scratch:
        scratch = Path(scratch)
        _extract_members(artifact, manifest, scratch, wheel_name)
        wheel = scratch / wheel_name
        release.check_wheel(wheel, package, version)
        venv = scratch / "venv"
        receipt = portable._install(sys.executable, venv, wheel)
        if receipt["status"] != "INSTALLED":
            raise ValueError(f"offline wheel installation failed: {receipt}")
        cwd, temp = scratch / "unrelated-cwd", scratch / "temp"
        cwd.mkdir()
        temp.mkdir()
        spec = release.PROBE_SPECS[package]
        result = portable._run([portable._bin(venv, "python"), "-I", "-B", "-m", spec["module"], "--help"],
                               cwd=cwd, env=portable.minimal_env(temp))
        if result.returncode or not result.stdout.startswith(f"usage: {spec['script']} "):
            raise ValueError(f"installed module smoke failed: {portable._tail(result)}")
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args(argv)
    try:
        manifest = verify_release(args.directory)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, BadZipFile, zlib.error,
            subprocess.TimeoutExpired) as exc:
        parser.exit(1, f"pack verification failed: {exc}\n")
    print(f"PASS {manifest['package_id']} {manifest['version']} {manifest['artifact_sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
