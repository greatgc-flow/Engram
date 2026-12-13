"""Build an offline Windows Lite release archive and its catalog inputs."""

import argparse
from email.parser import BytesParser
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import tomllib
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile, ZipInfo

if __package__:
    from . import probe_portable_install as portable
else:
    import probe_portable_install as portable


# The portable probe uses its historical receipt key for AI.
PROBE_SPECS = {"contentflow": portable.PACKAGES["contentflow"],
               "ai": portable.PACKAGES["engram-ai-pack"]}
# Distribution names stay stable; the AI wheel keeps its published-receipt name.
DISTRIBUTIONS = {"contentflow": "contentflow", "ai": "engram-ai-pack"}
RUNTIME_LOCK = b""
SETUPTOOLS_SHA256 = "ca140b45d5325a9478f880e351484f62fef15f336462e449ca0c03c873d589c2"
VERSION = re.compile(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}")
PUBLISHER_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


def canonical_json(document):
    return json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")


def manifest_identity(package, version, publisher_label):
    return {
        "fixture_only": False, "schema_version": "1.0", "manager_protocol": "1.0",
        "host": "windows-x64", "package_id": package, "profile": "lite",
        "signing_key_id": publisher_label, "version": version,
        "runtime_lock_sha256": sha256(RUNTIME_LOCK).hexdigest(),
        "license_evidence_ref": f"{package}-mit-1", "workspace_schema": 1,
    }


def wheel_name(package, version):
    return f"{DISTRIBUTIONS[package].replace('-', '_')}-{version}-py3-none-any.whl"


def check_wheel(wheel, package, version):
    expected = wheel_name(package, version)
    if wheel.name != expected:
        raise ValueError(f"wheel name or version mismatch: expected {expected}, got {wheel.name}")
    dist_info = expected.removesuffix("-py3-none-any.whl") + ".dist-info"
    with ZipFile(wheel) as archive:
        metadata = BytesParser().parsebytes(archive.read(f"{dist_info}/METADATA"))
        if metadata.get("Version") != version or metadata.get("Name") != DISTRIBUTIONS[package]:
            raise ValueError("wheel metadata name or version mismatch")
        if (metadata.get_all("Requires-Dist") or metadata.get("License-Expression") != "MIT"
                or not archive.read(f"{dist_info}/licenses/LICENSE")):
            raise ValueError("wheel must be dependency-free and include the MIT license")


def checksum_list(directory, names):
    return "".join(f"{portable.digest(directory / name)}  {name}\n" for name in sorted(names)).encode("ascii")


def _source_date_epoch(explicit):
    if explicit is not None:
        if explicit < 0:
            raise ValueError("--source-date-epoch must be nonnegative")
        return explicit
    result = portable._run(["git", "log", "-1", "--format=%ct", "HEAD"], cwd=portable.ROOT)
    if result.returncode or not result.stdout.strip().isdigit():
        raise ValueError("cannot read the checkout commit time; pass --source-date-epoch")
    return int(result.stdout)


def _build_wheel(package, version, scratch, setuptools_wheel, epoch):
    if setuptools_wheel is None:
        downloaded = scratch / "setuptools"
        portable.bootstrap(sys.executable, downloaded)
        setuptools_wheel = downloaded / f"setuptools-{portable.SETUPTOOLS}-py3-none-any.whl"
    if portable.digest(setuptools_wheel) != SETUPTOOLS_SHA256:
        raise ValueError(f"setuptools {portable.SETUPTOOLS} wheel digest mismatch")
    venv = scratch / "build-env"
    receipt = portable._install(sys.executable, venv, Path(setuptools_wheel).resolve())
    if receipt["status"] != "INSTALLED":
        raise ValueError(f"setuptools installation failed: {receipt}")
    wheels = scratch / "wheels"
    wheels.mkdir()
    wheel, receipt = portable._build(portable._bin(venv, "python"), package, PROBE_SPECS[package],
                                     scratch, wheels, source_date_epoch=epoch)
    if wheel is None:
        raise ValueError(f"wheel build failed: {receipt}")
    check_wheel(wheel, package, version)
    return wheel


def _write_release(directory, wheel, identity, license_text):
    package, version = identity["package_id"], identity["version"]
    stem = f"{package}-{version}"
    (directory / "runtime.lock").write_bytes(RUNTIME_LOCK)
    artifact = directory / f"{stem}.zip"
    members = []
    with ZipFile(artifact, "w") as archive:
        for path in sorted((wheel, directory / "runtime.lock"), key=lambda path: path.name):
            data = path.read_bytes()
            entry = ZipInfo(path.name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.create_system = 0
            archive.writestr(entry, data, compress_type=ZIP_DEFLATED, compresslevel=9)
            entry.external_attr = 0  # Clear zipfile's default mode before it writes the directory.
            members.append({"path_rel": path.name, "bytes": len(data), "sha256": sha256(data).hexdigest(),
                            "asset_class": "PROGRAM"})
    (directory / "runtime.lock").unlink()
    manifest = identity | {"artifact_sha256": portable.digest(artifact), "artifact_bytes": artifact.stat().st_size,
                           "members": members}
    (directory / f"{stem}.manifest.json").write_bytes(canonical_json(manifest))
    distribution = PROBE_SPECS[package]["script"]
    sbom = {"bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1, "metadata": {"component": {
        "type": "application", "name": distribution, "version": version, "purl": f"pkg:pypi/{distribution}@{version}",
        "licenses": [{"license": {"id": "MIT"}}], "hashes": [{"alg": "SHA-256", "content": portable.digest(wheel)}],
    }}}
    (directory / f"{stem}.sbom.json").write_bytes(canonical_json(sbom))
    evidence = f"License evidence {identity['license_evidence_ref']}\n{distribution} {version}\n\n{license_text}"
    (directory / f"{stem}.licenses.txt").write_bytes(evidence.encode("utf-8"))
    names = [path.name for path in directory.iterdir()]
    (directory / "SHA256SUMS").write_bytes(checksum_list(directory, names))
    return manifest


def build_release(package, out, publisher_label, *, setuptools_wheel=None, source_date_epoch=None):
    source = PROBE_SPECS[package]["source"]
    project = tomllib.loads((source / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    version = project["version"]
    if not VERSION.fullmatch(version) or not PUBLISHER_LABEL.fullmatch(publisher_label):
        raise ValueError("release requires an X.Y.Z version and a valid publisher label")
    ref = os.environ.get("GITHUB_REF_NAME", "")
    ref_type = os.environ.get("GITHUB_REF_TYPE")
    expected_tag = f"{package}-v{version}"
    is_tag = ref_type == "tag" or (not ref_type and ref.startswith(("contentflow-v", "ai-v")))
    if is_tag and ref != expected_tag:
        raise ValueError(f"tag mismatch: expected {expected_tag}, got {ref}")
    if project["dependencies"] or project["license"] != "MIT":
        raise ValueError("release requires dependency-free MIT project metadata")
    license_text = (source / "LICENSE").read_text(encoding="utf-8")
    out = portable.require_new_directory(out)
    epoch = _source_date_epoch(source_date_epoch)
    with TemporaryDirectory(prefix="pack-build-", dir=out.parent) as scratch:
        scratch = Path(scratch)
        wheel = _build_wheel(package, version, scratch, setuptools_wheel, epoch)
        staged = scratch / "release"
        staged.mkdir()
        manifest = _write_release(staged, wheel, manifest_identity(package, version, publisher_label), license_text)
        # Publish the complete directory. rmdir refuses any output written while we built.
        out.rmdir()
        staged.rename(out)
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", required=True, choices=PROBE_SPECS)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--publisher-label", required=True)
    backend = parser.add_mutually_exclusive_group(required=True)
    backend.add_argument("--setuptools-wheel", type=Path, help=f"local setuptools {portable.SETUPTOOLS} wheel")
    backend.add_argument("--bootstrap", action="store_true", help="download the pinned setuptools wheel from PyPI")
    parser.add_argument("--source-date-epoch", type=int, help="override the checkout commit timestamp")
    args = parser.parse_args(argv)
    try:
        manifest = build_release(args.package, args.out, args.publisher_label, setuptools_wheel=args.setuptools_wheel,
                                 source_date_epoch=args.source_date_epoch)
    except (OSError, ValueError, KeyError, BadZipFile, subprocess.TimeoutExpired) as exc:
        parser.exit(1, f"pack build failed: {exc}\n")
    print(canonical_json({"tag": f"{args.package}-v{manifest['version']}",
                          "artifact_sha256": manifest["artifact_sha256"]}).decode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
