"""Read-only inspection of managed pack generations against the shipped catalog."""

from dataclasses import dataclass, field
from hashlib import sha256
from io import BytesIO
import os
import re
import stat
from zipfile import BadZipFile, ZipFile

from core import env_lock, env_ops, python_registry
from core.pack_update_catalog import _ID, _KEY_ID, _SHA256, _WINDOWS_DEVICE, _matches, _ordinary, _require
from core.pack_update_catalog import decode_metadata, read_metadata
from core.python_registry import _plain

_REGISTRY = "data/state/package-registry.json"
_HEADER = {"fixture_only", "schema_version", "installation_id", "revision", "entries"}
_ENTRY = {"package_id", "profile", "slot_rel", "state", "active_generation", "previous_generation",
          "release_manifest_sha256", "runtime_binding_ids", "ownership_receipt_sha256"}
_VERSION = re.compile(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}")
_MEMBER = re.compile(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*")
_MEMBER_FIELDS = {"path_rel", "bytes", "sha256", "asset_class"}
_MAX_METADATA = 1024 * 1024
_MAX_PROGRAM = 64 * 1024 * 1024
_COMPAT_SLOTS = {"ai": "AI", "contentflow": "ContentFlow"}
_SETTLED = {"CURRENT", "DATA_RETAINED", "ABSENT"}
# States that the confirmed public update can resolve through pack_apply.
ACTIONABLE = {"PATCH_CANDIDATE", "PROGRAM_CHANGED"}
_MANIFEST_FIELDS = {"fixture_only", "schema_version", "manager_protocol", "host", "package_id", "profile",
                    "signing_key_id", "version", "runtime_lock_sha256", "license_evidence_ref",
                    "workspace_schema", "artifact_sha256", "artifact_bytes", "members"}
# Release archives are addressed by digest; the signed catalog binds that digest.
ARTIFACT_CACHE = "data/packages/artifacts"
ARTIFACT_DIRS = ("defaults/packages/artifacts", ARTIFACT_CACHE)


@dataclass(frozen=True)
class Finding:
    package: str
    profile: str
    state: str
    installed: str = ""
    candidate: str = ""
    installed_manifest: str = field(default="", compare=False)
    candidate_manifest: str = field(default="", compare=False)
    archive_download: bool = field(default=False, compare=False)
    migration_guidance: str = field(default="", compare=False)

    def display(self):
        version = self.installed
        if self.candidate:
            version += " -> " + self.candidate
        suffix = f" ({version})" if version else ""
        download = " (archive will be downloaded on confirm)" if self.archive_download else ""
        return f"{self.package}/{self.profile}: {self.state}{suffix}{download}{self.migration_guidance}"


@dataclass(frozen=True)
class Release:
    version: str
    compatibility: tuple[str, str, str, int]
    members: dict
    directories: set[str]
    manifest_sha256: str
    artifact: tuple[str, int]
    source_url: str | None = None


def _generation(value):
    return type(value) is str and value.startswith("gen-") and _matches(_SHA256, value[4:])


def _registry_bytes(root):
    try:
        return read_metadata(root, _REGISTRY, _MAX_METADATA)
    except FileNotFoundError:
        return None


def _registry(root, catalog, raw):
    owner = python_registry._installation(root)
    return owner, _registry_entries(owner, raw, catalog)


def _registry_entries(owner, raw, catalog=None, *, reject=None):
    doc = decode_metadata(raw)
    _require(type(doc) is dict and doc.keys() == _HEADER and doc["fixture_only"] is False
             and doc["schema_version"] == "1.0" and type(doc["revision"]) is int
             and 1 <= doc["revision"] <= 2**53 - 1 and type(doc["entries"]) is list
             and len(doc["entries"]) <= 128, "invalid managed pack registry")
    _require(doc["installation_id"] == owner, "foreign installation identity")
    indexed = {}
    for row in doc["entries"]:
        try:
            package = _registry_entry(row, catalog)
            _require(package not in indexed, "duplicate registry package")
        except ValueError:
            if reject is None:
                raise
            reject()
            continue
        indexed[package] = row
    return indexed


def _registry_entry(row, catalog):
    _require(type(row) is dict and row.keys() == _ENTRY, "invalid registry entry")
    package, profile = row["package_id"], row["profile"]
    _require(_matches(_ID, package) and _matches(_ID, profile), "invalid registry package")
    _require(not _WINDOWS_DEVICE.fullmatch(package)
             and (catalog is None or (package, profile) in catalog.publishers),
             "unapproved installed package profile")
    slot = _COMPAT_SLOTS.get(package, f"packages/{package}")
    _require(row["slot_rel"] == slot and _matches(_SHA256, row["ownership_receipt_sha256"]),
             "invalid registry slot or owner digest")
    state = row["state"]
    active, previous, digest = (row[key] for key in
                                ("active_generation", "previous_generation", "release_manifest_sha256"))
    bindings = row["runtime_binding_ids"]
    _require(state in ("INSTALLED", "DATA_RETAINED", "PARTIAL")
             and (active is None or _generation(active)) and (previous is None or _generation(previous))
             and (active is None or active != previous)
             and (digest is None or _matches(_SHA256, digest))
             and type(bindings) is list and len(bindings) <= 64
             and all(_matches(_KEY_ID, item) for item in bindings)
             and len({item.casefold() for item in bindings}) == len(bindings),
             "invalid registry state or references")
    _require(state != "INSTALLED" or (digest is not None and active == "gen-" + digest),
             "installed release does not match its active generation")
    _require(state != "DATA_RETAINED" or (active is None and previous is None and digest is None and not bindings),
             "retained data has managed references")
    return package


def _inventory(members):
    _require(type(members) is list and 0 < len(members) <= 256, "invalid release member list")
    inventory = {}
    names = {}
    total = 0
    for member in members:
        _require(type(member) is dict and member.keys() == _MEMBER_FIELDS and member["asset_class"] == "PROGRAM"
                 and _matches(_SHA256, member["sha256"]) and type(member["bytes"]) is int
                 and 0 <= member["bytes"] <= _MAX_PROGRAM, "invalid program member")
        name = member["path_rel"]
        _require(type(name) is str and 0 < len(name) <= 240 and name not in inventory, "invalid member name")
        parts = name.split("/")
        _require(all(_matches(_MEMBER, part) and not part.endswith(".")
                     and not _WINDOWS_DEVICE.fullmatch(part.split(".", 1)[0]) for part in parts), "unsafe member path")
        for index in range(1, len(parts) + 1):
            prefix = "/".join(parts[:index])
            identity = (prefix, index == len(parts))
            _require(names.setdefault(prefix.casefold(), identity) == identity, "overlapping program members")
        inventory[name] = (member["bytes"], member["sha256"])
        total += member["bytes"]
    _require(total <= _MAX_PROGRAM, "program exceeds inspection byte limit")
    directories = {name for name, is_file in names.values() if not is_file}
    return inventory, directories


def _release(root, reference):
    digest = reference["manifest_sha256"]
    raw = read_metadata(root, f"defaults/packages/manifests/{digest}.json", _MAX_METADATA)
    return parse_release_manifest(raw, reference)


def parse_release_manifest(raw, reference):
    """Validate exact manifest bytes and their production catalog reference."""
    digest = reference["manifest_sha256"]
    _require(sha256(raw).hexdigest() == digest, "release manifest digest does not match")
    doc = decode_metadata(raw)
    _require(type(doc) is dict and doc.keys() == _MANIFEST_FIELDS and doc["fixture_only"] is False
             and doc["schema_version"] == "1.0"
             and doc["manager_protocol"] == "1.0" and doc["host"] == "windows-x64"
             and doc["package_id"] == reference["package_id"] and doc["profile"] == reference["profile"]
             and doc["signing_key_id"] == reference["publisher_key_id"]
             and _matches(_VERSION, doc["version"]) and _matches(_SHA256, doc["runtime_lock_sha256"])
             and _matches(_KEY_ID, doc["license_evidence_ref"])
             and type(doc["workspace_schema"]) is int and 0 <= doc["workspace_schema"] <= 2**31
             and _matches(_SHA256, doc["artifact_sha256"]) and type(doc["artifact_bytes"]) is int
             and 0 < doc["artifact_bytes"] <= _MAX_PROGRAM + _MAX_METADATA, "release manifest identity mismatch")
    compatibility = (doc["signing_key_id"], doc["runtime_lock_sha256"], doc["license_evidence_ref"],
                     doc["workspace_schema"])
    return Release(doc["version"], compatibility, *_inventory(doc["members"]), digest,
                   (doc["artifact_sha256"], doc["artifact_bytes"]), reference.get("source_url"))


def cached_artifact(root, release):
    """Return the path and verified members of the first matching local release archive."""
    digest, size = release.artifact
    failure = ValueError("release archive is not available offline")
    for folder in ARTIFACT_DIRS:
        try:
            relative = f"{folder}/{digest}.zip"
            return root / relative, _archive_members(read_metadata(root, relative, size), release)
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as exc:
            failure = exc  # A damaged copy must not hide a valid one in the next folder.
    raise failure


def load_artifact(root, release):
    return cached_artifact(root, release)[1]


def _archive_members(raw, release):
    digest, size = release.artifact
    _require(len(raw) == size and sha256(raw).hexdigest() == digest, "release archive digest differs")
    members = {}
    try:
        with ZipFile(BytesIO(raw)) as archive:
            entries = archive.infolist()
            _require(len(entries) == len(release.members)
                     and {entry.filename for entry in entries} == release.members.keys(),
                     "archive members differ from the signed inventory")
            for entry in entries:
                expected_size, expected_digest = release.members[entry.filename]
                _require(entry.orig_filename == entry.filename and not entry.flag_bits & 1
                         and stat.S_IFMT(entry.external_attr >> 16) in (0, stat.S_IFREG)
                         and entry.file_size == expected_size, "unsupported archive member")
                with archive.open(entry) as stream:
                    data = stream.read(expected_size + 1)
                _require(len(data) == expected_size and sha256(data).hexdigest() == expected_digest,
                         "archive member differs from the signed inventory")
                members[entry.filename] = data
    except (BadZipFile, RuntimeError, NotImplementedError, EOFError) as exc:
        raise ValueError("invalid release archive") from exc
    return members


def verify_program(root, relative, release):
    """Require exactly the approved program files at a generation path."""
    generation = _plain(root, relative)
    _require(generation.is_dir() and _ordinary_directory(generation), "program generation is missing")
    seen = set()
    pending = [(generation, "")]
    while pending:
        directory, rel = pending.pop()
        with os.scandir(directory) as contents:
            for child in contents:
                child_rel = rel + child.name
                path = _plain(root, relative + "/" + child_rel)
                if child_rel in release.directories:
                    _require(child.is_dir(follow_symlinks=False), "program directory is missing")
                    pending.append((path, child_rel + "/"))
                else:
                    _require(child_rel in release.members and _ordinary(path), "unexpected program member")
                    size, digest = release.members[child_rel]
                    info = path.lstat()
                    _require(info.st_size == size and info.st_nlink == 1, "program member changed or linked")
                    with path.open("rb") as stream:
                        remaining = size + 1
                        observed = sha256()
                        while remaining and (chunk := stream.read(min(remaining, 1024 * 1024))):
                            observed.update(chunk)
                            remaining -= len(chunk)
                        _require(remaining == 1 and observed.hexdigest() == digest, "program member digest differs")
                    seen.add(child_rel)
    _require(seen == release.members.keys(), "program member is missing")


def _ordinary_directory(path):
    info = path.lstat()
    return stat.S_ISDIR(info.st_mode) and not (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _verify_owner(root, owner, row, *, read=read_metadata):
    slot = row["slot_rel"]
    receipt = read(root, slot + "/state/ownership.json", 4096)
    _require(sha256(receipt).hexdigest() == row["ownership_receipt_sha256"]
             and decode_metadata(receipt) == {"installation_id": owner, "package_id": row["package_id"],
                                              "slot_rel": slot}, "ownership receipt differs")
    return receipt


def _installed_reference(row, catalog):
    scope = row["package_id"], row["profile"]
    digest = row["release_manifest_sha256"]
    candidate = catalog.candidates.get(scope)
    reference = candidate if candidate and candidate["manifest_sha256"] == digest else catalog.historical.get((*scope, digest))
    _require(reference is not None, "installed manifest was not approved")
    return reference


def _compatible_patch(installed, candidate):
    old, new = (tuple(map(int, release.version.split("."))) for release in (installed, candidate))
    return installed.compatibility == candidate.compatibility and new[:2] == old[:2] and new > old


def _migration_finding(package, profile, installed, candidate):
    digest, size = candidate.artifact
    acquire = (f"Download the ZIP from {candidate.source_url}" if candidate.source_url
               else "Obtain the approved ZIP")
    app = _COMPAT_SLOTS.get(package, "the app")
    guidance = (
        f"\n1. {acquire} ({size} bytes, SHA-256 {digest}) to a location you choose. "
        f"Run engram pack install {package} --verify-only --from PATH while the current pack is installed."
        f"\n2. After verification succeeds, close {app} and run engram pack remove {package}."
        f"\n3. Run engram pack install {package} --from PATH using the retained ZIP."
    )
    return Finding(package, profile, "MIGRATION_REQUIRED", installed.version, candidate.version,
                   migration_guidance=guidance)


def _finding(root, owner, row, catalog, *, allow_download=True):
    scope = (row["package_id"], row["profile"])
    slot = row["slot_rel"]
    try:
        _verify_owner(root, owner, row)
        if row["state"] == "DATA_RETAINED":
            return Finding(*scope, "DATA_RETAINED")
        _require(row["state"] == "INSTALLED", "registry reports partial installation")
        digest = row["release_manifest_sha256"]
        reference = _installed_reference(row, catalog)
        installed = _release(root, reference)
    except (OSError, ValueError):
        return Finding(*scope, "RECOVERY_REQUIRED")
    try:
        verify_program(root, slot + "/app/generations/" + row["active_generation"], installed)
    except (OSError, ValueError):
        # Registry, owner and release are trusted; only the program bytes need the signed archive.
        try:
            load_artifact(root, installed)
        except (OSError, ValueError):
            return Finding(*scope, "RECOVERY_REQUIRED", installed.version)
        return Finding(*scope, "PROGRAM_CHANGED", installed.version, installed_manifest=digest)
    candidate = catalog.candidates.get(scope)
    if candidate is None:
        return Finding(*scope, "UNAVAILABLE", installed.version)
    if candidate == reference:
        return Finding(*scope, "CURRENT", installed.version)
    try:
        update = _release(root, candidate)
    except (OSError, ValueError):
        return Finding(*scope, "CANDIDATE_UNVERIFIED", installed.version)
    if not _compatible_patch(installed, update):
        return _migration_finding(*scope, installed, update)
    download = False
    try:
        load_artifact(root, update)
    except (OSError, ValueError):
        if not (allow_download and update.source_url):
            return Finding(*scope, "ARTIFACT_UNVERIFIED", installed.version, update.version)
        download = True
    return Finding(*scope, "PATCH_CANDIDATE", installed.version, update.version,
                   installed_manifest=digest, candidate_manifest=update.manifest_sha256, archive_download=download)


def _idle(root, environment_lock=None):
    lock = _plain(root, "data/state/" + env_lock.LOCK_FILENAME)
    if environment_lock is not None:
        _require(environment_lock.owns(root), "environment lifecycle is busy")
    try:
        _require(_ordinary(lock) and lock.lstat().st_size <= 4096, "invalid lifecycle lock")
        if environment_lock is None:
            _require(env_lock.inspect(root)["state"] != "held", "environment lifecycle is busy")
    except FileNotFoundError:
        pass
    except (TypeError, OverflowError) as exc:
        raise ValueError("invalid lifecycle lock") from exc
    try:
        raw = read_metadata(root, "data/state/" + env_ops.JOURNAL_FILENAME, _MAX_METADATA)
    except FileNotFoundError:
        return None
    records, end = env_ops._scan_journal(raw)
    try:
        journal = env_ops._parse_journal(records)
    except (KeyError, TypeError) as exc:
        raise ValueError("invalid environment journal") from exc
    _require(end == len(raw) and journal is not None and env_ops.journal_state(root, written=journal)[0] == "ended",
             "environment journal requires recovery")
    return sha256(raw).digest()


def inspect_installed(root, catalog, *, allow_download=True, environment_lock=None):
    """Return rows, the unresolved portion of this read-only check and the inspected registry bytes."""
    journal = _idle(root, environment_lock)
    raw = read_metadata(root, _REGISTRY, _MAX_METADATA)
    owner, rows = _registry(root, catalog, raw)
    findings = [_finding(root, owner, rows[package], catalog, allow_download=allow_download) for package in sorted(rows)]
    for scope in sorted(catalog.candidates):
        package, _ = scope
        if package in rows:
            continue
        slot = _COMPAT_SLOTS.get(package, f"packages/{package}")
        try:
            _plain(root, slot).lstat()
        except FileNotFoundError:
            findings.append(Finding(*scope, "ABSENT"))
            continue
        except (OSError, ValueError):
            pass
        findings.append(Finding(*scope, "RECOVERY_REQUIRED"))
    _require(journal == _idle(root, environment_lock) and owner == python_registry._installation(root)
             and raw == read_metadata(root, _REGISTRY, _MAX_METADATA), "package state changed during inspection")
    unresolved = sum(finding.state not in _SETTLED | ACTIONABLE for finding in findings)
    return findings, f"{unresolved} pack entries require review" if unresolved else None, raw
