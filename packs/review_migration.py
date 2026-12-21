"""Check a local review packet. No network, repository mutations or publication."""

import argparse
import hashlib
import json
import re
from pathlib import Path

GATES = (
    "branches", "tags", "issues", "pulls", "sidecars", "restore", "licenses",
    "privacy", "parity", "released_clients", "downstream", "support_window",
)


def private_restore(receipt):
    """Check local evidence consistency only. Host labels are operator-assigned aliases."""
    source, target = (receipt.get(key) for key in ("source_host", "target_host"))
    digest = receipt.get("backup_sha256")
    return (
        all(isinstance(label, str) and label.strip() for label in (source, target))
        and source.strip().casefold() != target.strip().casefold()
        and isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest)
        and receipt.get("verified_sha256") == digest
        and receipt.get("original_detached") is True
        and receipt.get("inference") == receipt.get("retrieval") == "PASS"
    )


def matches(path, expected, identity):
    if not expected or path.is_symlink() or not path.is_file():
        return False
    try:
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected:
            return False
        receipt = json.loads(raw)
        return (
            isinstance(receipt, dict)
            and all(receipt.get(k) == v for k, v in identity.items())
            and receipt.get("result") == "PASS"
            and (identity["gate"] != "restore"
                 or identity["source"].casefold() in ("contentflow", "portakit")
                 or private_restore(receipt))
            and isinstance(receipt.get("reference"), str)
            and bool(receipt["reference"].strip())
        )
    except (OSError, ValueError):
        return False


def review(path):
    doc = json.loads(path.read_bytes())
    identity = {k: doc[k] for k in ("source", "revision")}
    if not isinstance(identity["source"], str) or not identity["source"].strip() or not re.fullmatch("[a-f0-9]{40}", identity["revision"]):
        raise ValueError("Supply one source and its reviewed commit")
    evidence = doc.get("evidence", {})
    missing = [
        key for key in GATES
        if not matches(path.parent / key, evidence.get(key), identity | {"gate": key})
    ]
    # Never echo local paths, private identities or the contents of observations.
    outside = doc.get("outside_writes")
    return {
        "portable": "CONDITIONAL" if outside else "UNVERIFIED",
        "outside_count": len(outside) if isinstance(outside, list) else None,
        "missing": missing,
        "retirement": "HOLD" if missing else "ARCHIVE_CANDIDATE",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packet", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(review(args.packet)))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        parser.exit(1, "Invalid or unavailable local packet. HOLD.\n")
