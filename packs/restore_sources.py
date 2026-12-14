"""Reconstruct the public migration baselines into a fresh offline directory."""

import argparse
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

ARCHIVE = Path(__file__).resolve().with_name("recovery")
TREES = {
    "ContentFlow": "df03a0fd857222b32fa21589d355320c93fcaf1d",
    "portakit": "629f3d7875ef34c652242fc0261bc9828376fced",
}


def _oid(kind, raw):
    # Match the source Git object identity. SHA-256 is checked separately.
    return hashlib.sha1(
        kind + b" " + str(len(raw)).encode() + b"\0" + raw, usedforsecurity=False
    ).digest()


def _tree(entries):
    children = {}
    for path, value in entries.items():
        first, sep, rest = path.partition("/")
        if sep:
            children.setdefault(first + "/", {})[rest] = value
        else:
            children[first] = value
    raw = bytearray()
    for key, value in sorted(children.items()):
        sub = key.endswith("/")
        raw.extend(
            (b"40000 " if sub else b"100644 ") + key.rstrip("/").encode() + b"\0"
        )
        raw.extend(_tree(value) if sub else value)
    return _oid(b"tree", bytes(raw))


def _restore(name, dest):
    manifest = json.loads((ARCHIVE / (name + ".json")).read_bytes())
    expected = manifest["files"]
    if name == "releases":
        inventory = json.loads((ARCHIVE.parent / "releases.json").read_bytes())
        approved = {
            group["tag"] + "/" + asset["name"]: {
                "bytes": asset["size"],
                "sha256": asset["digest"].removeprefix("sha256:"),
            }
            for group in inventory
            for asset in group["assets"]
        }
        if len(approved) != 20 or approved != expected:
            raise ValueError("Unapproved release inventory")
    objects = {}
    with (ARCHIVE / (name + ".zip")).open("rb") as source:
        if (
            hashlib.file_digest(source, "sha256").hexdigest()
            != manifest["archive_sha256"]
        ):
            raise ValueError("Archive changed: " + name)
        source.seek(0)
        with ZipFile(source) as z:
            if sorted(z.namelist()) != sorted(expected):
                raise ValueError("Member inventory changed")
            for item in z.infolist():
                path = item.filename
                record = expected[path]
                if (
                    item.file_size != record["bytes"]
                    or item.file_size > 16 * 1024 * 1024
                ):
                    raise ValueError("Member size changed")
                if any(
                    part in ("", ".", "..", ".git") or "\\" in part or ":" in part
                    for part in path.split("/")
                ):
                    raise ValueError("Invalid archive path")
                raw = z.read(item)
                if hashlib.sha256(raw).hexdigest() != record["sha256"]:
                    raise ValueError("Member digest changed")
                target = dest / name / path
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as f:
                    f.write(raw)
                if name in TREES:
                    objects[path] = _oid(b"blob", raw)
    if name in TREES and _tree(objects).hex() != TREES[name]:
        raise ValueError("Original Git tree mismatch")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument(
        "--releases-only",
        action="store_true",
        help="restore only the 20 reviewed public release files",
    )
    args = parser.parse_args()
    dest = args.destination.absolute()
    if dest.exists() or dest.is_symlink():
        parser.error("Choose a new destination")
    with TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp) / "snapshot"
        names = ("releases",) if args.releases_only else (*TREES, "releases")
        for name in names:
            _restore(name, stage)
        if dest.exists() or dest.is_symlink():
            raise FileExistsError(dest)
        stage.rename(dest)
    scope = (
        "release export only"
        if args.releases_only
        else "public source trees and release export"
    )
    print(f"MATCH {scope}. HOLD repository retirement.")


if __name__ == "__main__":
    main()
