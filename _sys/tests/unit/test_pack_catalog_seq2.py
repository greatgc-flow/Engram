"""Qualify the sequence-2 catalog layout with disposable signing keys."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json

import pytest

from core.pack_installed import _release
from core.pack_update_catalog import verify_shipped_catalog
from test_default_pack_update import catalog_inputs, update_root
from test_pack_first_install import _release as make_release
from test_pack_signed_release import signing, wire
from tools.release import pack_catalog

DOMAIN = b"ENGRAM-PACK-UPDATE-CATALOG-1\0"


@pytest.fixture
def seq2(update_root, catalog_inputs, signing, tmp_path):
    defaults, skeleton, write_catalog = catalog_inputs
    _, _, sign = signing
    reviewed = tmp_path / "reviewed"
    reviewed.mkdir()
    inputs = reviewed / "manifests"
    draft = tmp_path / "draft.json"
    trust = defaults / "update-trust.json"
    now = datetime.now(timezone.utc).replace(microsecond=0)
    expiry = now + timedelta(days=1)

    def timestamp(value):
        return value.strftime("%Y-%m-%dT%H:%M:%SZ")

    def candidate(package, version):
        archive = f"{package}-{version}.zip"
        reference, _ = make_release(reviewed, tmp_path / archive, package, version)
        url = "https://github.com/greatgc-flow/ContentFlow/releases/download"
        return reference | {"source_url": f"{url}/{package}-v{version}/{archive}"}

    old = candidate("contentflow", "0.1.0")
    ai = candidate("ai", "0.1.0")
    publishers = [{field: row[field] for field in ("package_id", "profile", "publisher_key_id")}
                  for row in (old, ai)]
    historical = publishers[0] | {"manifest_sha256": old["manifest_sha256"]}
    seq1 = {"sequence": 1, "expires_at": timestamp(expiry), "releases": [old, ai]}
    write_catalog(skeleton | seq1, policy={
        "minimum_sequence": 1,
        "valid_until": timestamp(expiry + timedelta(days=1)),
        "approved_publishers": publishers,
    })
    old_name = old["manifest_sha256"] + ".json"
    shipped = defaults / "manifests"
    shipped.mkdir()
    (inputs / old_name).replace(shipped / old_name)
    (shipped / (ai["manifest_sha256"] + ".json")).write_bytes(
        (inputs / (ai["manifest_sha256"] + ".json")).read_bytes())
    before = verify_shipped_catalog(update_root, now=now)
    assert before.sequence == 1
    assert before.candidates == {("contentflow", "lite"): old, ("ai", "lite"): ai}

    new = candidate("contentflow", "0.2.0")
    trust.write_bytes(wire(json.loads(trust.read_bytes()) | {
        "minimum_sequence": 2, "installed_manifests": [historical],
    }))
    draft.write_bytes(wire(seq1 | {"sequence": 2, "releases": [new, ai]}))
    pack_catalog.build(update_root, draft, inputs)
    raw = (defaults / "update-catalog.json").read_bytes()
    (defaults / "update-catalog.sig").write_bytes(sign(DOMAIN + raw))
    return now, expiry, new, ai, historical


@pytest.mark.parametrize(("fault", "message"), [
    ("signature", "detached signature verification failed"),
    ("expiry", "catalog has expired"),
    ("sequence", "catalog sequence is stale or invalid"),
])
def test_seq2_rejects_bad_signature_expiry_or_sequence(update_root, catalog_inputs, seq2, fault, message, monkeypatch):
    defaults, _, write_catalog = catalog_inputs
    now, expiry, _, _, _ = seq2
    assert verify_shipped_catalog(update_root, now=now).sequence == 2
    if fault == "signature":
        signature = defaults / "update-catalog.sig"
        raw = signature.read_bytes()
        signature.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
    elif fault == "expiry":
        now = expiry
    else:
        doc = json.loads((defaults / "update-catalog.json").read_bytes())
        policy = json.loads((defaults / "update-trust.json").read_bytes())
        policy.pop("catalog_sha256")
        write_catalog(doc | {"sequence": 1}, policy=policy)
    with pytest.raises(ValueError, match=message):
        verify_shipped_catalog(update_root, now=now)

    # T065. The public offline route must stop before provisioning or publishing.
    from core import pack_cli, pack_install

    class Clock:
        @staticmethod
        def now(tz):
            return now

    monkeypatch.setattr(pack_install, "datetime", Clock)
    for flag in ("--dry-run", "--yes"):
        result = pack_cli.run({"sys_dir": update_root, "args": ["install", "contentflow", "--offline", flag]})
        assert result["exit_code"] == 1 and message in result["detail"]
        assert not (update_root / "data/state/package-registry.json").exists()
        assert not (update_root / "ContentFlow").exists()


def check_packaged_catalog_manifest_inventory(defaults, references):
    digests = {row["manifest_sha256"] for row in references}
    manifests = {path.stem: path for path in (defaults / "manifests").glob("*.json")}
    assert manifests.keys() == digests
    for digest, path in manifests.items():
        assert sha256(path.read_bytes()).hexdigest() == digest


def test_packaged_catalog_manifest_inventory(update_root, catalog_inputs, seq2):
    defaults, _, _ = catalog_inputs
    now, _, new, ai, historical = seq2
    verified = verify_shipped_catalog(update_root, now=now)
    old_key = ("contentflow", "lite", historical["manifest_sha256"])
    assert verified.sequence == 2
    assert json.loads((defaults / "update-trust.json").read_bytes())["minimum_sequence"] == 2
    assert verified.candidates == {("contentflow", "lite"): new, ("ai", "lite"): ai}
    assert verified.historical == {old_key: historical}
    check_packaged_catalog_manifest_inventory(defaults, (*verified.candidates.values(), *verified.historical.values()))
    assert _release(update_root, verified.candidates["contentflow", "lite"]).version == "0.2.0"
    assert _release(update_root, verified.candidates["ai", "lite"]).version == "0.1.0"
    assert _release(update_root, verified.historical[old_key]).version == "0.1.0"
