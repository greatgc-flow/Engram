"""Verify the local pack catalog shipped with the Engram core release."""
from base64 import b64decode
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import stat
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit

from core.python_registry import _plain

_DOMAIN = b"ENGRAM-PACK-UPDATE-CATALOG-1\0"
# RFC 8410 SubjectPublicKeyInfo for a 32-byte Ed25519 key, with no parameters.
_ED25519_SPKI = bytes.fromhex("302a300506032b6570032100")
_ID = re.compile(r"[a-z][a-z0-9-]{0,47}")
_KEY_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_SHA256 = re.compile(r"[a-f0-9]{64}")
_WINDOWS_DEVICE = re.compile(r"con|prn|aux|nul|com[0-9]|lpt[0-9]", re.IGNORECASE)
_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_TRUST_FIELDS = {"schema_version", "key_id", "public_key_pem", "valid_until", "minimum_sequence",
                 "catalog_sha256", "verifier_sha256", "verifier_dependencies", "approved_publishers"}
_VERIFIER_DIR = "core/pack-verifier"
_DLL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,63}\.dll", re.IGNORECASE)
_CATALOG_FIELDS = {"fixture_only", "schema_version", "sequence", "expires_at", "signing_key_id", "releases"}
_PUBLISHER_FIELDS = {"package_id", "profile", "publisher_key_id"}
_RELEASE_FIELDS = _PUBLISHER_FIELDS | {"manifest_sha256"}
_RELEASE_OPTIONAL_FIELDS = {"source_url"}
_SOURCE_PREFIXES = ("/greatgc-flow/ContentFlow/releases/download/", "/greatgc-flow/Engram/releases/download/")
_SOURCE_HOSTS = {"github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"}


@dataclass(frozen=True)
class UpdateCatalog:
    sequence: int
    publishers: dict
    candidates: dict
    historical: dict


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _matches(pattern, value):
    return type(value) is str and pattern.fullmatch(value) is not None


def validate_source_url(url, *, redirect=False):
    error = "invalid pack download redirect" if redirect else "invalid pack source_url"
    _require(type(url) is str and url.startswith("https://") and all("!" <= char <= "~" for char in url)
             and "\\" not in url and "#" not in url, error)
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise ValueError(error) from exc
    # Exact authorities also exclude credentials and explicit ports.
    host = parts.netloc.lower()
    if redirect:
        _require(host in _SOURCE_HOSTS, error)
    else:
        path = unquote(parts.path)
        _require(host == "github.com" and "?" not in url and parts.path.startswith(_SOURCE_PREFIXES)
                 and "%" not in path and path == parts.path
                 and "\\" not in path and not {".", ".."}.intersection(path.split("/")), error)


def _ordinary(path):
    info = path.lstat()
    return stat.S_ISREG(info.st_mode) and not (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def verify_ed25519(executable, executable_sha256, public_pem, message, signature):
    """Verify exact bytes using the independently pinned offline executable."""
    _require(type(signature) is bytes and len(signature) == 64, "invalid Ed25519 signature size")
    _require(type(public_pem) is bytes and 0 < len(public_pem) <= 4096, "invalid Ed25519 public key")
    lines = public_pem.splitlines()
    _require(lines[:1] == [b"-----BEGIN PUBLIC KEY-----"] and lines[-1:] == [b"-----END PUBLIC KEY-----"],
             "invalid Ed25519 public key")
    der = b64decode(b"".join(lines[1:-1]), validate=True)
    _require(len(der) == 44 and der.startswith(_ED25519_SPKI), "invalid Ed25519 public key")
    _require(executable.is_absolute() and _ordinary(executable), "expected exact ordinary executable path")
    with executable.open("rb") as stream:
        _require(file_digest(stream, "sha256").hexdigest() == executable_sha256, "executable pin mismatch")

    with TemporaryDirectory(prefix="engram-release-trust-") as temp:
        root = Path(temp)
        (root / "public.der").write_bytes(der)
        (root / "message.bin").write_bytes(message)
        (root / "signature.bin").write_bytes(signature)
        (root / "openssl.cnf").touch()
        environment = {key: value for key, value in os.environ.items()
                       if key.upper() in {"SYSTEMROOT", "WINDIR", "TEMP", "TMP"}}
        environment["OPENSSL_CONF"] = str(root / "openssl.cnf")
        result = subprocess.run(
            [executable, "pkeyutl", "-verify", "-pubin", "-keyform", "DER", "-inkey", "public.der",
             "-rawin", "-in", "message.bin", "-sigfile", "signature.bin"],
            cwd=root, env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=15)
        _require(result.returncode == 0, "detached signature verification failed")


def _verifier_folder(root, dependencies):
    """Pin every file the verifier can load from its own folder."""
    _require(type(dependencies) is dict and len(dependencies) <= 256
             and all(_matches(_DLL, name) and _matches(_SHA256, digest) for name, digest in dependencies.items())
             and len({name.casefold() for name in dependencies}) == len(dependencies),
             "invalid verifier dependency pins")
    folder = _plain(root, _VERIFIER_DIR)
    expected = {name.casefold(): digest for name, digest in dependencies.items()}
    expected["openssl.exe"] = None
    names = {child.name.casefold() for child in folder.iterdir()}
    _require(names == expected.keys(), "verifier folder differs from its pinned file list")
    for name, digest in dependencies.items():
        path = _plain(root, f"{_VERIFIER_DIR}/{name}")
        _require(_ordinary(path), "verifier dependency is not an ordinary file")
        with path.open("rb") as stream:
            _require(file_digest(stream, "sha256").hexdigest() == digest, "verifier dependency pin mismatch")
    return _plain(root, f"{_VERIFIER_DIR}/openssl.exe")


def read_metadata(root, relative, limit):
    path = _plain(root, relative)
    _require(_ordinary(path), "expected ordinary pack metadata")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    _require(len(raw) <= limit, "pack metadata exceeds its size limit")
    return raw


def _unique(pairs):
    record = {}
    for key, value in pairs:
        _require(key not in record, "duplicate pack metadata key")
        record[key] = value
    return record


def decode_metadata(raw):
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("invalid pack JSON metadata") from exc


def _document(raw, fields, error, *, optional=()):
    doc = decode_metadata(raw)
    _require(type(doc) is dict and fields <= doc.keys() <= fields.union(optional)
             and doc["schema_version"] == "1.0", error)
    return doc


def _expiry(value):
    _require(_matches(_TIMESTAMP, value), "invalid shipped catalog timestamp")
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _publishers(rows, *, releases, historical=False):
    _require(type(rows) is list and len(rows) <= 128, "invalid shipped publisher list")
    indexed = {}
    for row in rows:
        fields = _RELEASE_FIELDS if releases else _PUBLISHER_FIELDS
        optional = _RELEASE_OPTIONAL_FIELDS if releases and not historical else ()
        _require(type(row) is dict and fields <= row.keys() <= fields.union(optional)
                 and _matches(_ID, row["package_id"]) and _matches(_ID, row["profile"])
                 and not _WINDOWS_DEVICE.fullmatch(row["package_id"])
                 and _matches(_KEY_ID, row["publisher_key_id"])
                 and (not releases or _matches(_SHA256, row["manifest_sha256"])),
                 "invalid shipped publisher entry")
        if "source_url" in row:
            validate_source_url(row["source_url"])
        scope = (row["package_id"], row["profile"])
        key = (*scope, row["manifest_sha256"]) if historical else scope
        _require(key not in indexed, "duplicate shipped publisher scope")
        indexed[key] = row
    return indexed


def canonical_catalog_bytes(doc):
    """Encode the exact catalog bytes covered by the detached signature."""
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


def _read_shipped_catalog(root, *, now):
    base = "defaults/packages/"
    trust = _document(read_metadata(root, base + "update-trust.json", 65536),
                      _TRUST_FIELDS, "invalid core catalog trust policy", optional=("installed_manifests",))
    _require(_matches(_KEY_ID, trust["key_id"]) and type(trust["public_key_pem"]) is str
             and _matches(_SHA256, trust["verifier_sha256"]) and _matches(_SHA256, trust["catalog_sha256"]),
             "invalid core catalog trust policy")
    deadline = _expiry(trust["valid_until"])
    _require(now < deadline, "core catalog trust has expired")
    approved = _publishers(trust["approved_publishers"], releases=False)
    historical = _publishers(trust.get("installed_manifests", []), releases=True, historical=True)
    raw = read_metadata(root, base + "update-catalog.json", 65536)
    _require(sha256(raw).hexdigest() == trust["catalog_sha256"], "catalog digest does not match core policy")
    doc = _document(raw, _CATALOG_FIELDS, "invalid production catalog")
    _require(doc["fixture_only"] is False and doc["signing_key_id"] == trust["key_id"], "invalid production catalog")
    _require(raw == canonical_catalog_bytes(doc), "catalog bytes are not canonical")
    sequence, floor = doc["sequence"], trust["minimum_sequence"]
    _require(type(sequence) is int and type(floor) is int and 0 < floor <= sequence <= 2**53 - 1,
             "catalog sequence is stale or invalid")
    _require(now < _expiry(doc["expires_at"]) <= deadline, "catalog has expired or outlasts core trust")
    candidates = _publishers(doc["releases"], releases=True)
    for scope, release in (*historical.items(), *candidates.items()):
        publisher = approved.get(scope[:2], {}).get("publisher_key_id")
        _require(publisher == release["publisher_key_id"], "release publisher is not approved")
    return UpdateCatalog(sequence, approved, candidates, historical), trust, raw


def verify_shipped_catalog(root, *, now):
    """Read only the release references covered by shipped policy and signature."""
    catalog, trust, raw = _read_shipped_catalog(root, now=now)
    signature = read_metadata(root, "defaults/packages/update-catalog.sig", 64)
    executable = _verifier_folder(root, trust["verifier_dependencies"])
    verify_ed25519(executable, trust["verifier_sha256"], trust["public_key_pem"].encode("ascii"),
                   _DOMAIN + raw, signature)
    return catalog
