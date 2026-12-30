"""Compare a local tag/asset export with the pinned ContentFlow release inventory."""

from argparse import ArgumentParser
from hashlib import file_digest
import json
from pathlib import Path


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    root = parser.parse_args().archive
    manifest = json.loads(Path(__file__).with_name("releases.json").read_bytes())
    count = 0
    errors = 0
    if len(manifest) != 4:
        raise ValueError("Review the four original releases")
    for group in manifest:
        folder = root / group["tag"]
        if len({row["name"] for row in group["assets"]}) != 5:
            raise ValueError("Expected five unique files per release")
        for row in group["assets"]:
            target = folder / row["name"]
            count += 1
            status = "MISSING"
            if target.is_file() and not (folder.is_symlink() or target.is_symlink()):
                with target.open("rb") as stream:
                    digest = file_digest(stream, "sha256").hexdigest()
                if (
                    target.stat().st_size == row["size"]
                    and "sha256:" + digest == row["digest"]
                ):
                    continue
                status = "MISMATCH"
            errors += 1
            print(status, target.relative_to(root))
    print(
        "HOLD" if errors else "MATCH", count - errors, "/", count, "release files only"
    )
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
