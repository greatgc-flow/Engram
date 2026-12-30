"""Refresh or verify the size and SHA-256 of pinned catalog ZIPs and files."""
import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from contentflow import tool_catalog

CATALOG = ROOT / "contentflow/tools.json"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify the recorded hashes and sizes without writing")
    args = parser.parse_args(argv)
    entries = json.loads(CATALOG.read_text(encoding="utf-8"))
    failed = False
    for entry in entries:
        if entry["kind"] not in {"zip", "file"}:
            continue
        try:
            digest, size = tool_catalog.download(entry["url"], entry["max_bytes"])
        except (OSError, ValueError) as exc:
            print(f"{entry['id']}: {exc}", file=sys.stderr)
            failed = True
            continue
        print(f"{entry['id']}: {digest} ({size} bytes)")
        if args.check and (entry["sha256"] != digest or entry.get("size") != size):
            print(f"{entry['id']}: catalog SHA-256 or size differs", file=sys.stderr)
            failed = True
        entry.update(sha256=digest, size=size)
    if failed:
        return 1
    if not args.check:
        with TemporaryDirectory(dir=CATALOG.parent) as scratch:
            pending = Path(scratch) / CATALOG.name
            pending.write_text(json.dumps(entries, indent=2, ensure_ascii=False) + "\n",
                               encoding="utf-8", newline="\n")
            pending.replace(CATALOG)
    return 0


if __name__ == "__main__":
    sys.exit(main())
