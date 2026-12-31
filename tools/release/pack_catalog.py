"""Build and sign the shipped pack catalog on the owner's signing machine."""

import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "_sys"))
from core import pack_installed, pack_update_catalog as catalog  # noqa: E402
from core.python_registry import _plain  # noqa: E402

_BASE = "defaults/packages/"
_TRUST = _BASE + "update-trust.json"
_CATALOG = _BASE + "update-catalog.json"
_SIGNATURE = _BASE + "update-catalog.sig"
_LIMIT = 65536


def keygen(out, key_id):
    catalog._require(catalog._matches(catalog._KEY_ID, key_id)
                     and not catalog._WINDOWS_DEVICE.fullmatch(key_id.split(".", 1)[0]), "invalid key ID")
    out.mkdir(parents=True, exist_ok=True)
    private = out / f"{key_id}.key.pem"
    public = out / f"{key_id}.pub.pem"
    with ExitStack() as cleanup:
        private.touch(mode=0o600, exist_ok=False)
        cleanup.callback(private.unlink)
        public.touch(exist_ok=False)
        cleanup.callback(public.unlink)
        subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-aes-256-cbc", "-out", private], check=True)
        subprocess.run(["openssl", "pkey", "-in", private, "-pubout", "-out", public], check=True)
        cleanup.pop_all()
    print(f"Copy {private} to an offline backup.")


def _write(path, data):
    with TemporaryDirectory(prefix=".pack-catalog-", dir=path.parent) as directory:
        temp = Path(directory) / path.name
        temp.write_bytes(data)
        temp.replace(path)


def _manifest_inputs(root, manifests, candidates, historical):
    current = {row["manifest_sha256"]: row for row in candidates.values()}
    retained = {row["manifest_sha256"]: row for row in historical.values()}
    references = retained | current
    catalog._require(all(all(references[row["manifest_sha256"]][key] == row[key]
                             for key in catalog._RELEASE_FIELDS)
                         for row in (*candidates.values(), *historical.values())),
                     "manifest digest has conflicting release references")
    catalog._require(manifests.is_dir(), "manifest input directory is missing")
    inputs = {}
    for path in sorted(manifests.glob("*.json")):
        try:
            raw = catalog.read_metadata(manifests, path.name, pack_installed._MAX_METADATA)
            digest = sha256(raw).hexdigest()
            catalog._require(digest in references, "manifest digest is absent from the draft and historical trust")
            pack_installed.parse_release_manifest(raw, references[digest])
        except (OSError, ValueError) as exc:
            raise ValueError(f"{path}: {exc}") from exc
        inputs[digest] = raw
    catalog._require(current.keys() <= inputs.keys(), "draft references a missing input manifest")
    for digest in retained.keys() - inputs.keys():
        pack_installed._release(root, retained[digest])
    return inputs


def prepare_transition(root, out):
    """Stage reviewed release media and an unsigned draft without altering the source."""
    out = out.resolve()
    catalog._require(not out.exists() and not out.is_relative_to(root.resolve()),
                     "choose a new output directory outside the system root")
    current = catalog.verify_shipped_catalog(root, now=datetime.now(timezone.utc))
    catalog._require(set(current.candidates) == {("contentflow", "lite"), ("ai", "lite")},
                     "review the changed pack selection")
    doc = catalog.decode_metadata(catalog.read_metadata(root, _CATALOG, _LIMIT))
    catalog._require(doc["sequence"] == current.sequence and
                     doc["releases"] == list(current.candidates.values()), "catalog changed")
    draft = {"sequence": current.sequence + 1, "expires_at": doc["expires_at"], "releases": []}
    restore = Path(__file__).resolve().parents[2] / "packs/restore_sources.py"
    with TemporaryDirectory(dir=out.parent) as temp:
        stage = Path(temp) / "media"
        subprocess.run([sys.executable, "-I", "-B", str(restore), str(stage), "--releases-only"],
                       check=True, timeout=90)
        manifests = stage / "manifests"
        manifests.mkdir()
        for (package, _), ref in current.candidates.items():
            release = pack_installed._release(root, ref)
            tag = f"{package}-v{release.version}"
            stem = f"{package}-{release.version}"
            folder = stage / "releases" / tag
            suffix = f"{tag}/{stem}.zip"
            catalog._require(ref.get("source_url") ==
                             "https://github.com/greatgc-flow/ContentFlow/releases/download/" + suffix,
                             "unexpected original pack source")
            raw = (folder / f"{stem}.manifest.json").read_bytes()
            pack_installed.parse_release_manifest(raw, ref)
            pack_installed._archive_members((folder / f"{stem}.zip").read_bytes(), release)
            (manifests / f"{stem}.json").write_bytes(raw)
            url = "https://github.com/greatgc-flow/Engram/releases/download/" + suffix
            catalog.validate_source_url(url)
            draft["releases"].append(ref | {"source_url": url})
        (stage / "draft.json").write_bytes(catalog.canonical_catalog_bytes(draft))
        stage.rename(out)
    print(f"Unsigned draft sequence {draft['sequence']}. No signing or publishing. HOLD retirement.")


def check_origin(package, version, url):
    catalog.validate_source_url(url)
    expected = (f"https://github.com/greatgc-flow/Engram/releases/download/"
                f"{package}-v{version}/{package}-{version}.zip")
    catalog._require(url == expected, f"{package} requires its exact Engram release URL")


_PINS = "defaults/python-offline-artifacts.json"
_BOOTSTRAP = ("core/version.json", "core/core_update_helper.ps1", "core/pack_installed.py",
              "core/python_artifact.py", "core/apps_artifact.py", "core/python_manager.py",
              "defaults/requirements-runtime.txt", "defaults/windows-bootstrap-cp315.lock.txt",
              "dispatch.json", "core/dispatch.bat", "core/dispatcher.py",
              "core/journal_runtime.bat", "core/journal_recovery.py",
              "core/apps_store.py", "core/env_manifest.py",
              "core/pack_launch.py", "core/pack_install.py", "core/pack_cli.py",
              "core/python_cli.py", "core/apps_cli.py", "defaults/tool-catalog.v1.json",
              "core/bootstrap.bat", "core/bootstrap_pip.py", "core/pack_artifact.py", "core/python_install.py",
              "core/python_provider.py", "defaults/runtimes.json", "defaults/apps.json", _PINS)


def _managed_pin(raw):
    from core import python_install
    try:
        pins = [pin for pin in python_install.parse_offline_artifacts(raw)
                if pin.version.startswith("3.12.")]
    except (ValueError, TypeError, KeyError) as exc:
        raise ValueError("invalid delivered Python offline pins") from exc
    catalog._require(len(pins) == 1, "expected one supported offline Python 3.12 pin")
    return pins[0]


def _check_bootstrap(expected):
    """Check origins before relying on a candidate that matches both channels."""
    try:
        engine = json.loads(expected["defaults/runtimes.json"])["runtimes"]["python"]
        version = engine["version"]
        catalog._require(re.fullmatch(r"3[.][0-9]+[.][0-9]+", version)
                         and re.fullmatch("[0-9a-f]{64}", engine["sha256"])
                         and engine["url"] == f"https://www.python.org/ftp/python/{version}/python-{version}-embed-amd64.zip",
                         "unexpected embedded Python bootstrap origin or pin")
        catalog._require(engine.get("get_pip_url") == "https://bootstrap.pypa.io/get-pip.py",
                         "unexpected pip bootstrap origin")
        records = json.loads(expected["defaults/apps.json"])["records"]
        converters = [row for row in records if row["id"] == "pandoc"]
        catalog._require(len(converters) == 1, "review the Pandoc bootstrap selection")
        app = converters[0]
        pin = app["pin"]
        catalog._require(re.fullmatch(r"[0-9]+(?:[.][0-9]+)+", pin)
                         and re.fullmatch("sha256:[0-9a-f]{64}", app["integrity"])
                         and app["origin"] == f"https://github.com/jgm/pandoc/releases/download/{pin}/pandoc-{pin}-windows-x86_64.zip",
                         "unexpected Pandoc bootstrap origin or pin")
    except (KeyError, TypeError) as exc:
        raise ValueError("invalid bootstrap metadata") from exc
    return engine, app, _managed_pin(expected[_PINS])


def _fetch_engine(url, path):
    # The pinned python.org URL is direct. Do not follow redirects.
    subprocess.run(["curl.exe", "-q", "-fsS", "--max-filesize", "67108864",
                    "--output", path, url], check=True, timeout=120)


def _stage_media(root, current, bootstrap, output):
    """Use empty caches and publish only the five verified payloads."""
    from core import apps_artifact, pack_artifact, python_install, python_provider

    engine, converter, pin = bootstrap
    with TemporaryDirectory(dir=output.parent) as temp:
        cache = Path(temp) / "cache"
        cache.mkdir()
        stage = Path(temp) / "media"
        runtimes = stage / "python"
        runtimes.mkdir(parents=True)
        for (package, _), ref in current.candidates.items():
            release = pack_installed._release(root, ref)
            archive = pack_artifact.ensure_artifact(cache, release)
            folder = stage / "releases" / f"{package}-v{release.version}"
            folder.mkdir(parents=True)
            archive.rename(folder / f"{package}-{release.version}.zip")
        python_install._download(runtimes / python_provider.asset_name(pin), pin)
        _fetch_engine(engine["url"], runtimes / engine["url"].rsplit("/", 1)[1])
        apps_artifact.acquire(cache, converter).rename(stage / "pandoc.zip")
        check_media(root, stage, clean=True)
        stage.rename(output)


def check_channels(root, fresh, updated, *, stage_media=None):
    """Compare two delivered trees without executing either channel's code."""
    def system(folder):
        return (folder / "_sys" if (folder / "_sys").is_dir() else folder).resolve(strict=True)

    folders = [folder.resolve(strict=True) for folder in (root, fresh, updated)]
    roots = [system(folder) for folder in folders]
    catalog._require(len(set(roots)) == 3, "supply distinct reference, fresh and updated roots")
    reference, fresh, updated = roots
    current = catalog.verify_shipped_catalog(reference, now=datetime.now(timezone.utc))
    catalog._require(set(current.candidates) == {("contentflow", "lite"), ("ai", "lite")},
                     "review the changed pack selection")
    # A policy shared by all three trees can still omit an installed release.
    inventory = Path(__file__).resolve().parents[2] / "packs/releases.json"
    released = {group["tag"]: asset["digest"] for group in json.loads(inventory.read_bytes())
                for asset in group["assets"] if asset["name"].endswith(".manifest.json")}
    recognized = {}
    for ref in (*current.historical.values(), *current.candidates.values()):
        release = pack_installed._release(reference, ref)
        tag = f"{ref['package_id']}-v{release.version}"
        digest = "sha256:" + ref["manifest_sha256"]
        catalog._require(released.get(tag, digest) == digest and recognized.get(tag, digest) == digest,
                         f"{tag} already identifies different bytes. Use a new version for a rebuild.")
        recognized[tag] = digest
    catalog._require(len(released) == 4 and released.keys() <= recognized.keys(),
                     "review released manifest coverage for existing installations")
    bootstrap = compare_delivery(reference, fresh, current, updated=updated)
    if stage_media is not None:
        output = stage_media.resolve()
        catalog._require(not output.exists() and not any(output.is_relative_to(r) for r in folders + roots),
                         "choose a new media directory outside the reviewed system trees")
        _stage_media(reference, current, bootstrap, output)
        print(f"Verified five downloads for signed sequence {current.sequence}. No installation.")
    else:
        print(f"Both channels match signed sequence {current.sequence} and Engram origins. Downloads untested.")


def compare_delivery(reference, fresh, current, *, updated=None, pilot=False):
    """Compare delivered files as data against a verified reference, even in an offline kit."""
    channels = [("fresh", fresh)]
    if updated is not None:
        channels.append(("updated", updated))
    for name in ("runtimes.json", "tool-catalog.v1.json"):
        catalog._require(not os.path.lexists(fresh / name),
                         f"fresh channel contains {name}. Check a new extraction before first launch.")
    reader = "core/pack_update_catalog.py"
    expected = {name: catalog.read_metadata(reference, name, _LIMIT)
                for name in (_CATALOG, _SIGNATURE, _TRUST, reader, *_BOOTSTRAP)}
    launcher = catalog.read_metadata(reference.parent, "engram.cmd", _LIMIT)
    trust = catalog.decode_metadata(expected[_TRUST])
    for label, target in channels:
        try:
            for ref in current.historical.values():
                pack_installed._release(target, ref)
        except (ValueError, OSError) as exc:
            raise ValueError(f"{label} channel has incomplete pack history") from exc
        try:
            delivered = catalog.read_metadata(target.parent, "engram.cmd", _LIMIT)
        except (ValueError, OSError) as exc:
            raise ValueError(f"{label} channel launcher is unavailable") from exc
        catalog._require(delivered == launcher, f"{label} channel launcher differs from reference")
        for name, raw in expected.items():
            part = "reader" if name == reader else name
            catalog._require(catalog.read_metadata(target, name, _LIMIT) == raw,
                             f"{label} channel differs from reference: {part}")
        # Verify the delivered executable as data. Only the trusted reference runs.
        try:
            verifier = catalog._verifier_folder(target, trust["verifier_dependencies"])
            catalog._require(catalog._ordinary(verifier), "expected an ordinary verifier")
            with verifier.open("rb") as stream:
                digest = file_digest(stream, "sha256").hexdigest()
            catalog._require(digest == trust["verifier_sha256"], "unexpected executable digest")
        except (ValueError, OSError) as exc:
            raise ValueError(f"{label} channel verifier differs from reference") from exc
        for ref in current.candidates.values():
            pack_installed._release(target, ref)

    bootstrap = _check_bootstrap(expected)
    if pilot:
        return bootstrap
    for (package, _), ref in current.candidates.items():
        release = pack_installed._release(reference, ref)
        catalog._require("/greatgc-flow/ContentFlow/" not in ref["source_url"],
                         "signed pack downloads still depend on ContentFlow")
        check_origin(package, release.version, ref["source_url"])
    catalog._require(current.sequence > 3, "advance beyond the 3.13.2 catalog sequence")
    return bootstrap


def check_media(root, media, *, clean=False):
    """Check the two Lite packs and managed runtime before modifying a fresh root."""
    from core import python_provider

    current = catalog.verify_shipped_catalog(root, now=datetime.now(timezone.utc))
    catalog._require(set(current.candidates) == {("contentflow", "lite"), ("ai", "lite")},
                     "review the changed pack selection")
    pins = catalog.read_metadata(root, _PINS, _LIMIT)
    if clean:
        from core import apps_artifact

        engine, variant, pin = _check_bootstrap({
            _PINS: pins,
            "defaults/runtimes.json": catalog.read_metadata(root, "defaults/runtimes.json", _LIMIT),
            "defaults/apps.json": catalog.read_metadata(root, "defaults/apps.json", _LIMIT),
        })
    else:
        pin = _managed_pin(pins)
    runtime = media / "python" / python_provider.asset_name(pin)
    packs = {}
    for (package, _), ref in current.candidates.items():
        release = pack_installed._release(root, ref)
        folder = media / "releases" / f"{package}-v{release.version}"
        packs[folder / f"{package}-{release.version}.zip"] = release

    required = [runtime, *packs]
    if clean:
        version = engine["version"]
        launcher = media / "python" / f"python-{version}-embed-amd64.zip"
        converter = media / "pandoc.zip"
        required.extend([launcher, converter])
    problems = []
    for path in required:
        relative = path.relative_to(media).as_posix()
        try:
            _plain(media, relative)
        except ValueError:
            problems.append(f"linked media input: {relative}")
            continue
        except OSError:
            problems.append(f"unreadable media: {relative}")
            continue
        try:
            if not path.is_file():
                problems.append(f"missing media: {relative}")
            elif path == runtime:
                with path.open("rb") as stream:
                    catalog._require(path.stat().st_size == pin.size and
                                     file_digest(stream, "sha256").hexdigest() == pin.sha256,
                                     "runtime size or digest differs")
            elif path in packs:
                release = packs[path]
                catalog._require(path.stat().st_size == release.artifact[1], "invalid archive size")
                pack_installed._archive_members(path.read_bytes(), release)
            elif path == launcher:
                catalog._require(apps_artifact.hashed(path) == engine["sha256"], "launcher digest differs")
            else:
                apps_artifact.verify(path, variant)
        except ValueError as exc:
            problems.append(f"{relative}: {exc}")
        except OSError:
            problems.append(f"unreadable media: {relative}")
    catalog._require(not problems, " | ".join(problems))
    if clean:
        print(f"Verified embedded Python {version} and Pandoc {variant['pin']}.")
    print(f"Verified Python {pin.version} and both Lite archives for catalog {current.sequence}. No installation.")
    return tuple(required)


def build(root, draft, manifests):
    policy = catalog._document(catalog.read_metadata(root, _TRUST, _LIMIT),
                               catalog._TRUST_FIELDS - {"catalog_sha256"}, "invalid core catalog trust policy",
                               optional=("catalog_sha256", "installed_manifests"))
    source = catalog.decode_metadata(catalog.read_metadata(draft.parent, draft.name, _LIMIT))
    catalog._require(type(source) is dict and source.keys() == {"sequence", "expires_at", "releases"},
                     "draft must contain sequence, expires_at and releases")
    sequence, floor = source["sequence"], policy["minimum_sequence"]
    catalog._require(type(sequence) is int and type(floor) is int and 0 < floor <= sequence <= 2**53 - 1,
                     "catalog sequence is stale or invalid")
    try:
        previous = catalog.read_metadata(root, _CATALOG, _LIMIT)
    except FileNotFoundError:
        pass
    else:
        # Read the old sequence independently of the key being enrolled and its expiry.
        old = catalog._document(previous, catalog._CATALOG_FIELDS, "invalid existing catalog")
        catalog._require(old["fixture_only"] is False and type(old["sequence"]) is int
                         and 0 < old["sequence"] <= 2**53 - 1, "invalid existing catalog sequence")
        catalog._require(sequence > old["sequence"], "catalog sequence must exceed the existing catalog sequence")
    catalog._require(datetime.now(timezone.utc) < catalog._expiry(source["expires_at"])
                     <= catalog._expiry(policy["valid_until"]), "catalog has expired or outlasts core trust")
    key_id = policy["key_id"]
    catalog._require(catalog._matches(catalog._KEY_ID, key_id), "invalid core catalog key ID")
    approved = catalog._publishers(policy["approved_publishers"], releases=False)
    candidates = catalog._publishers(source["releases"], releases=True)
    historical = catalog._publishers(policy.get("installed_manifests", []), releases=True, historical=True)
    for scope, row in (*candidates.items(), *historical.items()):
        catalog._require(approved.get(scope[:2], {}).get("publisher_key_id") == row["publisher_key_id"],
                         "release publisher is not approved")

    inputs = _manifest_inputs(root, manifests, candidates, historical)
    raw = catalog.canonical_catalog_bytes(source | {"fixture_only": False, "schema_version": "1.0",
                                                    "signing_key_id": key_id})
    policy["catalog_sha256"] = sha256(raw).hexdigest()
    trust_bytes = (json.dumps(policy, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("ascii")
    catalog._require(len(raw) <= _LIMIT and len(trust_bytes) <= _LIMIT, "pack metadata exceeds its size limit")
    if inputs:
        _plain(root, _BASE + "manifests").mkdir(exist_ok=True)
    for digest, manifest in inputs.items():
        _write(_plain(root, f"{_BASE}manifests/{digest}.json"), manifest)
    _write(_plain(root, _TRUST), trust_bytes)
    _write(_plain(root, _CATALOG), raw)
    print(f"Built catalog sequence {sequence} for {key_id}.")


def sign(root, key, openssl, *, passin_env=None):
    passin = []
    if passin_env is not None:
        catalog._require(re.fullmatch(r"ENGRAM_PACK_[A-Z0-9_]+", passin_env),
                         "--passin-env NAME must match ^ENGRAM_PACK_[A-Z0-9_]+$")
        catalog._require(os.environ.get(passin_env), f"passphrase environment variable {passin_env!r} is missing or empty")
        passin = ["-passin", f"env:{passin_env}"]
    raw = catalog.read_metadata(root, _CATALOG, _LIMIT)
    with TemporaryDirectory(prefix="engram-pack-sign-") as directory:
        message = Path(directory) / "message.bin"
        signature = Path(directory) / "signature.bin"
        message.write_bytes(catalog._DOMAIN + raw)
        subprocess.run([openssl, "pkeyutl", "-sign", "-rawin", "-inkey", key, *passin,
                        "-in", message, "-out", signature], check=True)
        signed = signature.read_bytes()
    catalog._require(len(signed) == 64, "invalid Ed25519 signature size from signing key")

    target = _plain(root, _SIGNATURE)
    try:
        previous = catalog.read_metadata(root, _SIGNATURE, 64)
    except FileNotFoundError:
        previous = None
    _write(target, signed)
    try:
        verified = catalog.verify_shipped_catalog(root, now=datetime.now(timezone.utc))
    except BaseException:
        if previous is None:
            target.unlink()
        else:
            _write(target, previous)
        raise
    print(f"Signed and verified catalog sequence {verified.sequence}.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    keys = commands.add_parser("keygen", help="generate an encrypted Ed25519 key and its public PEM")
    keys.add_argument("--out", type=Path, required=True)
    keys.add_argument("--key-id", required=True)
    builder = commands.add_parser("build", help="build a production catalog and pin its digest")
    builder.add_argument("--draft", type=Path, required=True)
    builder.add_argument("--manifests", type=Path, required=True)
    signer = commands.add_parser("sign", help="sign and verify with the shipped trust policy")
    signer.add_argument("--key", type=Path, required=True)
    signer.add_argument("--openssl", default="openssl", help="signing OpenSSL executable (default: openssl on PATH)")
    signer.add_argument("--passin-env", metavar="NAME", help="read the signing passphrase from environment variable NAME")
    transition = commands.add_parser("prepare-transition", help="stage local pack media and an unsigned Engram draft")
    transition.add_argument("--out", type=Path, required=True)
    check = commands.add_parser("check-media", help="verify both Lite archives and offline Python 3.12")
    check.add_argument("--clean", action="store_true", help="also require embedded Python and Pandoc")
    check.add_argument("--media", type=Path, required=True)
    channels = commands.add_parser("check-channels", help="compare delivered pack metadata with a trusted build")
    channels.add_argument("--fresh", type=Path, required=True, help="portable extraction before first launch")
    channels.add_argument("--updated", type=Path, required=True)
    channels.add_argument("--stage-media", type=Path, help="download and verify five inputs into a new folder")
    for command in (builder, signer, transition, check, channels):
        command.add_argument("--root", type=Path, required=True, help="Engram checkout or system directory")
    args = parser.parse_args(argv)
    try:
        if args.command == "keygen":
            keygen(args.out, args.key_id)
        else:
            root = args.root.absolute()
            if (root / "_sys").is_dir():
                root /= "_sys"
            if args.command == "prepare-transition":
                prepare_transition(root, args.out)
            elif args.command == "check-media":
                check_media(root, args.media, clean=args.clean)
            elif args.command == "check-channels":
                check_channels(root, args.fresh, args.updated, stage_media=args.stage_media)
            elif args.command == "build":
                build(root, args.draft, args.manifests)
            else:
                sign(root, args.key, args.openssl, passin_env=args.passin_env)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Pack catalog {args.command} failed: {exc}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
