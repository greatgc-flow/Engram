from dataclasses import replace
from datetime import timedelta
from hashlib import sha256

import pytest

from test_pack_signed_release import NOW, policy_and_descriptor, signing, wire


def test_catalog_admission_refuses_freshness_scope_and_signature_errors(signing):
    from optional_pack_update_catalog import admit_update_catalog

    policy, descriptor = policy_and_descriptor(signing)
    row = {"package_id": descriptor.package_id, "profile": descriptor.default_profile,
           "publisher_key_id": policy.key_id, "manifest_sha256": "a" * 64}
    index = {"fixture_only": True, "schema_version": "1.0", "sequence": 8,
             "expires_at": "2026-11-28T09:00:00Z", "signing_key_id": policy.key_id, "releases": [row]}

    def admit(doc, *, trust=policy, floor=8, signed=True, now=NOW, canonical=True):
        raw = wire(doc) + (b"" if canonical else b" ")
        sig = signing[2](b"EPP-FIXTURE-CATALOG-1\0" + raw) if signed else signing[2](raw)
        return admit_update_catalog([descriptor], trust, raw, sig,
                                    expected_sha256=sha256(raw).hexdigest(), sequence_floor=floor, now=now)

    assert admit(index).sequence == 8
    with pytest.raises(ValueError, match="sequence"):
        admit(index, floor=9)
    with pytest.raises(ValueError, match="expired"):
        admit(index, now=NOW + timedelta(hours=10))
    with pytest.raises(ValueError, match="revoked"):
        admit(index, trust=replace(policy, revoked=True))
    with pytest.raises(ValueError, match="signature"):
        admit(index, signed=False)
    with pytest.raises(ValueError, match="canonical"):
        admit(index, canonical=False)
    with pytest.raises(ValueError, match="duplicate"):
        admit(index | {"releases": [row, row]})
    for field, replacement in (("package_id", "other"), ("profile", "other"), ("publisher_key_id", "other")):
        with pytest.raises(ValueError, match="reviewed descriptor"):
            admit(index | {"releases": [row | {field: replacement}]})
