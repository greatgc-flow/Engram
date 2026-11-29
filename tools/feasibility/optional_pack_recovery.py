"""Export and verify closed data from an explicitly retired TEST_ONLY package."""
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZIP_STORED, ZipFile

from optional_pack_catalog import decode_document
from optional_pack_group import _activation, _current, _guard_idle, _paths
from optional_pack_release import (
    _MAX_EXPANDED, _MAX_MEMBERS, _admitted, _need, _path, _staged_members, _system_path,
    _verified_paths,
)

_SEAL = "recovery.json"
_SCOPES = ("data", "workspaces", "checkpoints", "recovery")
_MAX_BUNDLE = _MAX_EXPANDED + 1024 * 1024


def _outside(root, archive):
    archive = Path(os.path.abspath(archive))
    _system_path(Path(archive.anchor), archive.relative_to(archive.anchor).as_posix())
    _need(not archive.resolve().is_relative_to(root.resolve()), "place recovery archive outside the fixture")
    return archive


def _check_paths(names):
    files, prefixes = set(names), {}
    _need(0 < len(files) <= _MAX_MEMBERS and len(files) == len(names), "invalid recovery member count")
    for name in files:
        parts = _path(name)
        _need(len(parts) > 1 and parts[0] in _SCOPES, "recovery member is outside the durable data scopes")
        _need(not name.lower().endswith(("-wal", "-shm", "-journal")), "close SQLite journals before export")
        for count in range(1, len(parts) + 1):
            prefix = "/".join(parts[:count])
            _need(prefix == prefixes.setdefault(prefix.casefold(), prefix), "recovery member path collision")
            _need(count == len(parts) or prefix not in files, "recovery file overlaps a directory")


def _capture(slot):
    members = {}
    available = _MAX_EXPANDED
    for scope in _SCOPES:
        directory = _system_path(slot, scope)
        if not directory.exists():
            continue
        for path in _staged_members(directory):
            with path.open("rb") as stream:
                content = stream.read(available + 1)
            available -= len(content)
            _need(available >= 0 and len(members) < _MAX_MEMBERS, "recovery fixture exceeds its bounds")
            members[path.relative_to(slot).as_posix()] = content
    _check_paths(members)
    return members


def _manifest(descriptor, release, revision, members):
    return {"format": "fixture-package-data-v1", "package": descriptor.package_id,
            "release_sha256": release.manifest_sha256, "runtime_lock_sha256": release.policy.runtime_lock_sha256,
            "retired_revision": revision,
            "files": {name: sha256(content).hexdigest() for name, content in members.items()}}


def export_retired_data(root, descriptor, release, archive, *, policy, now):
    """Capture closed fixture data under the signed package lifecycle gate."""
    archive = _outside(root, archive)
    if archive.exists():
        raise FileExistsError(archive)
    with _activation(root, descriptor) as active:
        _guard_idle(root, descriptor.package_id)
        _, images = _current(root, descriptor.package_id)
        _need(active is None and images is not None, "package must be retired before data export")
        marker = json.loads(images[0])
        _need(marker["retired_sha256"] == sha256(release.manifest_sha256.encode("ascii")).hexdigest(),
              "release does not match retired package")
        _verified_paths(release, _admitted(root, descriptor, release, policy, now))
        slot = _system_path(root, descriptor.slot_rel)
        members = _capture(slot)
        manifest = _manifest(descriptor, release, marker["revision"], members)
        with TemporaryDirectory(prefix=".pack-export-", dir=archive.parent) as staging:
            stage = Path(staging) / "archive.zip"
            with ZipFile(stage, "x", compression=ZIP_STORED) as bundle:
                bundle.writestr(_SEAL, json.dumps(manifest, sort_keys=True, separators=(",", ":")))
                for name, content in sorted(members.items()):
                    bundle.writestr(name, content)
            _need(_capture(slot) == members, "retired fixture data changed during export")
            digest = sha256(stage.read_bytes()).hexdigest()
            if os.name == "nt":
                # Same-volume Windows rename refuses an occupied destination without requiring hard links.
                stage.rename(archive)
            else:
                os.link(stage, archive)
    return {"sha256": digest, "files": len(members), "release_sha256": release.manifest_sha256}


def _read(archive, descriptor, release, expected_sha256):
    _need(stat.S_ISREG(archive.lstat().st_mode), "recovery archive must be an ordinary file")
    with archive.open("rb") as stream:
        raw = stream.read(_MAX_BUNDLE + 1)
    _need(len(raw) <= _MAX_BUNDLE and sha256(raw).hexdigest() == expected_sha256,
          "recovery archive digest mismatch")
    try:
        with ZipFile(BytesIO(raw)) as bundle:
            infos = bundle.infolist()
            names = [info.filename for info in infos]
            _need(names.count(_SEAL) == 1
                  and all(info.compress_type == ZIP_STORED for info in infos)
                  and sum(info.file_size for info in infos) <= _MAX_BUNDLE,
                  "invalid recovery archive inventory")
            names.remove(_SEAL)
            _check_paths(names)
            manifest = decode_document(bundle.read(_SEAL))
            members = {name: bundle.read(name) for name in names}
    except (BadZipFile, RuntimeError) as exc:
        raise ValueError("invalid recovery archive") from exc
    revision = manifest.get("retired_revision") if type(manifest) is dict else None
    _need(type(revision) is int and 1 <= revision <= 2**53 - 1
          and manifest == _manifest(descriptor, release, revision, members), "recovery manifest mismatch")
    return members


def restore_retired_data(root, descriptor, release, archive, expected_sha256, *, policy, now):
    """Restore a verified bundle into a vacant fixture slot without activating it."""
    archive = _outside(root, archive)
    with _activation(root, descriptor) as active:
        _, images = _current(root, descriptor.package_id)
        _need(active is None and images is None, "restore requires a fresh package fixture")
        _admitted(root, descriptor, release, policy, now)
        slot = _system_path(root, descriptor.slot_rel)
        if slot.exists():
            raise FileExistsError(slot)
        members = _read(archive, descriptor, release, expected_sha256)
        with TemporaryDirectory(prefix=".pack-restore-", dir=root) as staging:
            payload = Path(staging) / "payload"
            for name, content in members.items():
                path = payload.joinpath(*_path(name))
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
            _need(_capture(payload) == members, "restored fixture data does not match the archive")
            slot.parent.mkdir(parents=True, exist_ok=True)
            # Fence whole uninstall before publishing restored data, even without activation pointers.
            runtime_pointer, _ = _paths(root, descriptor.package_id)
            runtime_pointer.parent.mkdir(parents=True, exist_ok=True)
            payload.rename(slot)
    return {"files": len(members), "release_sha256": release.manifest_sha256}
