"""Check a local review packet. No network, repository mutations or publication."""

import argparse
from collections import Counter
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

GATES = (
    "branches", "tags", "issues", "pulls", "sidecars", "restore", "licenses",
    "privacy", "parity", "released_clients", "downstream", "support_window",
)


def git_environment():
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_ALLOW_PROTOCOL="", GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

    return env


def history(repo):
    """Compare local Git objects only. Ignore volatile synthetic merge refs."""
    env = git_environment()

    def git(*args, data=b""):
        return subprocess.run(
            ["git", "-C", str(repo), *args], env=env, input=data,
            capture_output=True, check=True,
        ).stdout.strip()

    if (git("rev-parse", "--is-bare-repository", "--is-shallow-repository").splitlines()
            != [b"true", b"false"] or (repo / "objects/info/alternates").exists()
            or (repo / "objects").is_symlink()):
        raise ValueError("Require a full standalone bare repository")
    head = git("symbolic-ref", "HEAD")
    refs = {}
    for row in git("for-each-ref", "--format=%(objectname)%09%(refname)",
                   "refs/heads", "refs/tags", "refs/pull").splitlines():
        oid, ref = row.split(b"\t")
        if ref.startswith((b"refs/heads/", b"refs/tags/")) or re.fullmatch(rb"refs/pull/[0-9]+/head", ref):
            refs[ref] = oid
    if head not in refs or not head.startswith(b"refs/heads/"):
        raise ValueError("Missing default branch")
    git("fsck", "--full", "--no-dangling")
    count = int(git("rev-list", "--count", "--stdin", data=b"\n".join(refs.values()) + b"\n"))
    return head, refs, count


def compare_history(source, restored, advertised_refs=None):
    if source.samefile(restored) or (source / "objects").samefile(restored / "objects"):
        raise ValueError("Require a separate restore")
    head, refs, count = history(source)
    if (head, refs, count) != history(restored):
        raise ValueError("History mismatch")
    return history_result(refs, count, advertised_refs)


def check_records(folder, refs):
    """Match public hosting snapshots to the restored Git refs without printing their contents."""
    def read(name):
        return json.loads((folder / (name + ".json")).read_bytes())

    pulls, issues = read("pulls"), read("issues")
    comments, reviews = read("issues_comments"), read("reviews")
    expected = {ref.split(b"/")[2].decode("ascii"): oid.decode("ascii")
                for ref, oid in refs.items() if ref.startswith(b"refs/pull/")}
    heads = {str(row["number"]): row["head"]["sha"] for row in pulls}
    listed = {str(row["number"]) for row in issues if "pull_request" in row}
    if heads != expected or len(heads) != len(pulls) or listed != heads.keys():
        raise ValueError("Pull inventory mismatch")
    if (not isinstance(reviews, dict) or reviews.keys() != heads.keys()
            or not all(isinstance(rows, list) for rows in reviews.values())):
        raise ValueError("Missing pull review inventory")
    totals = {str(row["number"]): row["comments"] for row in issues}
    observed = Counter(row["issue_url"].rsplit("/", 1)[-1] for row in comments)
    if (len(totals) != len(issues) or len({row["id"] for row in comments}) != len(comments)
            or observed != Counter(totals)):
        raise ValueError("Issue discussion mismatch")
    return {"issues": len(issues) - len(pulls), "pulls": len(pulls), "comments": len(comments),
            "reviews": sum(map(len, reviews.values()))}


def check_bundle(bundle, advertised_refs, records=None):
    """Reconstruct the selected Git history without the source remote or object store."""
    if bundle.is_symlink() or not bundle.is_file():
        raise ValueError("Expected a standalone bundle")
    with TemporaryDirectory() as temp:
        restored = Path(temp) / "restored.git"
        env = git_environment()
        env["GIT_ALLOW_PROTOCOL"] = "file"
        subprocess.run(["git", "clone", "--mirror", str(bundle.resolve()), str(restored)],
                       env=env, capture_output=True, check=True)
        _, refs, count = history(restored)
        result = history_result(refs, count, advertised_refs)
        if records is not None:
            result["records"] = check_records(records, refs)
        return result


def history_result(refs, count, advertised_refs):
    result = {
        "git_history": "PASS", "commits": count, "retirement": "HOLD",
        "branches": sum(r.startswith(b"refs/heads/") for r in refs),
        "tags": sum(r.startswith(b"refs/tags/") for r in refs),
        "pull_heads": sum(r.startswith(b"refs/pull/") for r in refs),
    }
    if advertised_refs is not None:
        rows = advertised_refs.read_bytes().splitlines()
        if sorted(rows) != sorted(oid + b"\t" + ref for ref, oid in refs.items()):
            raise ValueError("Advertised history mismatch")
        result["advertised_refs"] = "PASS"
    return result


def local_digest(path):
    if path is None or path.is_symlink() or not path.is_file() or not path.stat().st_size:
        return None
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inference_matches(path, receipt):
    """Check the local generation export without displaying model names or answers."""
    if path is None or path.is_symlink() or not path.is_file():
        return False
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != receipt.get("inference_sha256"):
        return False
    output = json.loads(raw)
    model = receipt.get("expected_model_sha256")
    return (isinstance(model, str) and re.fullmatch("[0-9a-f]{64}", model)
            and isinstance(output, dict) and output.get("model_digest") == model
            and output.get("status", "PASS") == "PASS" and "error" not in output
            and isinstance(output.get("response"), str) and bool(output["response"].strip()))


def private_restore(receipt, backup, retrieval, public_digests, inference):
    """Check the transferred bytes locally. Host labels are operator-assigned aliases."""
    source, target = (receipt.get(key) for key in ("source_host", "target_host"))
    digest = receipt.get("backup_sha256")
    expected = receipt.get("expected_retrieval_sha256")
    return (
        all(isinstance(label, str) and label.strip() for label in (source, target))
        and source.strip().casefold() != target.strip().casefold()
        and isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest)
        and receipt.get("verified_sha256") == digest
        and receipt.get("original_detached") is True
        and receipt.get("inference") == receipt.get("retrieval") == "PASS"
        and all(value not in public_digests for value in (digest, expected, receipt.get("inference_sha256")))
        and receipt.get("inference_sha256") not in (digest, expected)
        and inference_matches(inference, receipt)
        and expected != digest
        and expected is not None and local_digest(retrieval) == expected
        and local_digest(backup) == digest
    )


def valid_callers(callers):
    return (isinstance(callers, list)
            and all(isinstance(c, str) and c.strip() for c in callers)
            and len(set(callers)) == len(callers))


def downstream(receipt):
    """Reconcile the local caller inventory without printing any aliases."""
    callers = receipt.get("supported_callers")
    routes = receipt.get("verified_routes")
    return (
        valid_callers(callers) and isinstance(routes, dict)
        and set(callers) == routes.keys()
        and all(isinstance(row, dict) and row.get("result") == "PASS"
                and all(isinstance(row.get(k), str) and row[k].strip() for k in ("route", "reference"))
                for row in routes.values())
    )


def release_matches(receipt, digest):
    gate = receipt["gate"]
    if gate not in ("released_clients", "downstream", "support_window"):
        return True
    if not (isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest)
            and receipt.get("release_sha256") == digest):
        return False
    if gate == "released_clients":
        guide = receipt.get("guide_reference")
        return (isinstance(guide, str) and bool(guide.strip())
                and receipt.get("original_blocked") is True and receipt.get("empty_cache") is True)
    if gate == "support_window":
        return valid_callers(receipt.get("supported_callers"))
    return downstream(receipt)


def verified_receipt(path, expected, identity, backup, retrieval, public_digests, inference):
    declared, observed = public_digests
    release_digest = observed if declared == observed else None
    if not expected or path.is_symlink() or not path.is_file():
        return None
    try:
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected:
            return None
        receipt = json.loads(raw)
        if (
            isinstance(receipt, dict)
            and all(receipt.get(k) == v for k, v in identity.items())
            and receipt.get("result") == "PASS"
            and release_matches(receipt, release_digest)
            and (identity["gate"] != "restore"
                 or identity["source"].casefold() in ("contentflow", "portakit")
                 or private_restore(receipt, backup, retrieval, public_digests, inference))
            and isinstance(receipt.get("reference"), str)
            and bool(receipt["reference"].strip())
        ):
            return receipt
        return None
    except (OSError, ValueError):
        return None


def review(path, backup=None, retrieval=None, *, release=None, inference=None):
    doc = json.loads(path.read_bytes())
    identity = {k: doc[k] for k in ("source", "revision")}
    if not isinstance(identity["source"], str) or not identity["source"].strip() or not re.fullmatch("[a-f0-9]{40}", identity["revision"]):
        raise ValueError("Supply one source and its reviewed commit")
    evidence = doc.get("evidence", {})
    # Compare the actual replacement once, before accepting any release-specific receipt.
    declared = doc.get("release_sha256")
    try:
        observed = local_digest(release)
    except OSError:
        observed = None
    # Exclude both public digests from private evidence, even when the packet is stale.
    receipts = {
        key: verified_receipt(path.parent / key, evidence.get(key), identity | {"gate": key},
                              backup, retrieval, (declared, observed), inference)
        for key in GATES
    }
    # A caller omitted from both downstream fields still appears in the support review.
    support = receipts["support_window"]
    routes = receipts["downstream"]
    if support and routes and set(support["supported_callers"]) != routes["verified_routes"].keys():
        receipts["downstream"] = None
    missing = [key for key in GATES if receipts[key] is None]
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
    parser.add_argument("packet", type=Path, nargs="?")
    parser.add_argument("--release", type=Path, help="Local copy of the released replacement artifact")
    parser.add_argument("--backup", type=Path, help="Local transferred backup for a private packet")
    parser.add_argument("--inference", type=Path, help="Local JSON generation result for a private packet")
    parser.add_argument("--retrieval", type=Path, help="Local result exported from the restored data")
    parser.add_argument("--compare-history", type=Path, nargs=2, metavar=("SOURCE", "RESTORED"))
    parser.add_argument("--check-bundle", type=Path, help="Rehearse offline restore of a full Git bundle")
    parser.add_argument("--advertised-refs", type=Path, help="Filtered git ls-remote --refs output")
    parser.add_argument("--records", type=Path, help="Public issue, pull, comment and review export folder")
    args = parser.parse_args()
    if args.records and not args.check_bundle:
        parser.error("--records requires --check-bundle")
    if args.check_bundle:
        if not args.advertised_refs or any((args.packet, args.compare_history, args.release, args.backup, args.retrieval, args.inference)):
            parser.error("Use --check-bundle FILE with --advertised-refs FILE")
    elif args.advertised_refs and not args.compare_history:
        parser.error("--advertised-refs requires --compare-history")
    elif bool(args.packet) == bool(args.compare_history) or (any((args.release, args.backup, args.retrieval, args.inference)) and not args.packet):
        parser.error("Choose a packet or --compare-history SOURCE RESTORED")
    try:
        if args.check_bundle:
            print(json.dumps(check_bundle(args.check_bundle, args.advertised_refs, args.records)))
        elif args.compare_history:
            print(json.dumps(compare_history(*args.compare_history, advertised_refs=args.advertised_refs)))
        else:
            print(json.dumps(review(args.packet, args.backup, args.retrieval, release=args.release, inference=args.inference)))
    except subprocess.CalledProcessError:
        parser.exit(1, "Git history verification failed. HOLD.\n")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        parser.exit(1, "Invalid or unavailable local evidence. HOLD.\n")
