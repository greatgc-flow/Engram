"""Admit a signed TEST_ONLY update catalog before planning any pack mutations."""
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import re

from optional_pack_catalog import Descriptor, decode_document
from optional_pack_release import TrustPolicy, _dig, _fresh, _need, _verify

_DOMAIN = b"EPP-FIXTURE-CATALOG-1\0"
_EXPIRY = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
_FIELDS = {"fixture_only", "schema_version", "sequence", "expires_at", "signing_key_id", "releases"}
_RELEASE_FIELDS = {"package_id", "profile", "publisher_key_id", "manifest_sha256"}


@dataclass(frozen=True)
class CatalogRelease:
    descriptor: Descriptor
    profile: str
    publisher_key_id: str
    manifest_sha256: str


@dataclass(frozen=True)
class UpdateCatalog:
    sequence: int
    expires_at: datetime
    trust: TrustPolicy
    releases: tuple[CatalogRelease, ...]


def admit_update_catalog(descriptors, trust, raw, signature, *, expected_sha256, sequence_floor, now):
    """Bind approved catalog bytes to reviewed descriptors and a separate signing policy."""
    doc = decode_document(raw)
    _need(type(doc) is dict and doc.keys() == _FIELDS
          and doc["fixture_only"] is True and doc["schema_version"] == "1.0", "unexpected fixture catalog contract")
    canonical = json.dumps(doc, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=True, allow_nan=False).encode("ascii")
    _need(raw == canonical and sha256(raw).hexdigest() == expected_sha256,
          "catalog must match the approved canonical bytes")
    _need(type(sequence_floor) is int and type(doc["sequence"]) is int
          and 0 < sequence_floor <= doc["sequence"] <= 2**53 - 1, "catalog sequence is stale or invalid")
    _need(doc["signing_key_id"] == trust.key_id, "catalog signer differs from reviewed trust")
    _need(type(doc["expires_at"]) is str and _EXPIRY.fullmatch(doc["expires_at"]), "invalid catalog expiry")
    expires_at = datetime.strptime(doc["expires_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    _verify(trust, _DOMAIN + raw, signature, now)
    _need(now < expires_at <= trust.valid_until, "catalog is expired or outlasts signer trust")

    descriptors = tuple(descriptors)
    reviewed = {descriptor.package_id: descriptor for descriptor in descriptors}
    _need(len(reviewed) == len(descriptors), "duplicate reviewed descriptor")
    rows = doc["releases"]
    _need(type(rows) is list and len(rows) <= 128, "invalid update release list")
    seen = set()
    releases = []
    for row in rows:
        _need(type(row) is dict and row.keys() == _RELEASE_FIELDS
              and all(type(value) is str for value in row.values())
              and _dig(row["manifest_sha256"]), "invalid catalog release")
        descriptor = reviewed.get(row["package_id"])
        profile = row["profile"]
        publisher = row["publisher_key_id"]
        _need(descriptor is not None and profile in {item.id for item in descriptor.profiles}
              and publisher in descriptor.trust_key_ids, "catalog release differs from reviewed descriptor")
        key = descriptor.package_id, profile
        _need(key not in seen, "duplicate catalog release for package profile")
        seen.add(key)
        releases.append(CatalogRelease(descriptor, profile, publisher, row["manifest_sha256"]))
    return UpdateCatalog(doc["sequence"], expires_at, trust, tuple(releases))


def bind_update_sources(catalog, sources, *, now):
    """Restrict the existing offline planner to already admitted catalog candidates."""
    _fresh(catalog.trust, now)
    _need(now < catalog.expires_at, "catalog is expired")
    entries = {(item.descriptor.package_id, item.profile): item for item in catalog.releases}
    sources = tuple(sources)
    for source in sources:
        descriptor = source.descriptor
        candidate = source.candidate
        if candidate is None:
            installed = source.installed
            if installed is not None:
                _need((descriptor.package_id, installed.profile) not in entries,
                      "catalog release is missing its admitted candidate")
            continue
        row = entries.get((descriptor.package_id, candidate.profile))
        _need(row is not None and row.descriptor == descriptor
              and candidate.package == descriptor.package_id
              and row.publisher_key_id == candidate.policy.key_id
              and row.manifest_sha256 == candidate.manifest_sha256,
              "candidate differs from the approved catalog release")
    return sources
