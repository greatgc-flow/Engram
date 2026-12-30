"""Link-aware inventories shared by the release gate and its updater workers."""

import hashlib
import json
import os
import stat
from pathlib import Path
from typing import NotRequired, TypedDict


# Windows Container Isolation file/directory storage tags (Windows SDK winnt.h).
_LAYER_STORAGE_TAGS = {0x80000018, 0x90001018}


class ReparseEntry(TypedDict):
    kind: str
    tag: str
    target: str | None
    directory: bool
    interpreter: NotRequired[dict[str, int | str]]


InventoryValue = str | None | ReparseEntry


class ReparseError(ValueError):
    def __init__(self, reason: str, path: str, entry: ReparseEntry) -> None:
        super().__init__(f"{reason}: {path} ({entry['tag']})")
        self.reason = reason
        self.path = path
        self.entry = entry


def _target_path(link: Path, target: str) -> Path:
    # readlink returns the NT substitute name for absolute Windows links.
    if os.name == "nt":
        if target[:8].upper() == "\\\\?\\UNC\\":
            target = "\\\\" + target[8:]
        elif target.startswith("\\\\?\\") and target[5:7] == ":\\":
            target = target[4:]
    return Path(os.path.abspath(link.parent / target))


def _reparse_entry(path: Path, metadata: os.stat_result) -> ReparseEntry | None:
    attrs = getattr(metadata, "st_file_attributes", 0)
    tag = getattr(metadata, "st_reparse_tag", 0)
    if tag == stat.IO_REPARSE_TAG_MOUNT_POINT:
        kind = "junction"
    elif tag == stat.IO_REPARSE_TAG_SYMLINK or (os.name != "nt" and stat.S_ISLNK(metadata.st_mode)):
        kind = "symlink"
    elif tag in _LAYER_STORAGE_TAGS:
        kind = "layer storage"
    elif attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        kind = "unknown"
    else:
        return None
    tag_name = f"0x{tag:08x}" if tag else "unreported"
    if not tag and os.name != "nt" and kind == "symlink":
        tag_name = "POSIX symlink"
    return {
        "kind": kind, "tag": tag_name,
        "target": os.readlink(path) if kind in ("junction", "symlink") else None,
        "directory": bool(attrs & stat.FILE_ATTRIBUTE_DIRECTORY) or stat.S_ISDIR(metadata.st_mode),
    }


def interpreter_identity(path: Path) -> dict[str, int | str]:
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("recorded external interpreter is not a regular file")
    with path.open("rb") as stream:
        info = os.fstat(stream.fileno())
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    after = path.lstat()
    if not os.path.samestat(before, info) or not os.path.samestat(info, after) or (
        before.st_size, before.st_mtime_ns
    ) != (after.st_size, after.st_mtime_ns):
        raise ValueError("recorded external interpreter changed while reading")
    return {"device": info.st_dev, "file": info.st_ino, "sha256": digest}


def tree_inventory(root: Path, exclude: Path | None = None, *,
                   interpreter: Path | None = None,
                   observed: dict[str, ReparseEntry] | None = None) -> dict[str, InventoryValue]:
    root = root.absolute()
    exclude = exclude.absolute() if exclude is not None else None
    tree: dict[str, InventoryValue] = {}
    external_identity: dict[str, int | str] | None = None

    def visit(path: Path, metadata: os.stat_result) -> None:
        nonlocal external_identity
        name = path.relative_to(root).as_posix()
        entry = _reparse_entry(path, metadata)
        if entry is not None:
            target = entry["target"]
            destination = _target_path(path, target) if target is not None else None
            receipt_entry = entry.copy()
            if target is not None and Path(target).anchor and destination is not None:
                receipt_entry["target"] = (
                    f"<installation>/{destination.relative_to(root).as_posix()}"
                    if destination.is_relative_to(root) else f"<external>/{destination.name}"
                )
            if observed is not None:
                observed[name] = receipt_entry
            if entry["kind"] == "unknown" or (path == root and target is not None):
                raise ReparseError("unexpected reparse point", name, receipt_entry)
            if destination is not None:
                if not destination.is_relative_to(root):
                    if entry["kind"] != "symlink" or entry["directory"] or destination != interpreter:
                        raise ReparseError("link leaves installation", name, receipt_entry)
                    if external_identity is None:
                        external_identity = interpreter_identity(destination)
                    entry["interpreter"] = external_identity
                tree[name] = entry
                return
        if stat.S_ISDIR(metadata.st_mode):
            if path != root:
                tree[name] = None
            with os.scandir(path) as children:
                for child in children:
                    child_path = Path(child.path)
                    if child_path != exclude:
                        visit(child_path, child.stat(follow_symlinks=False))
        elif stat.S_ISREG(metadata.st_mode) and path != root:
            with path.open("rb") as stream:
                tree[name] = hashlib.file_digest(stream, "sha256").hexdigest()
        else:
            raise ValueError(f"unexpected inventory entry: {name}")

    visit(root, root.lstat())
    return tree


def write_handoff(path: Path, root: Path, scratch: Path, interpreter: Path | None = None) -> None:
    observed: dict[str, ReparseEntry] = {}
    snapshot: dict[str, object]
    try:
        snapshot = {"tree": tree_inventory(root, scratch, interpreter=interpreter, observed=observed)}
    except ReparseError as exc:
        snapshot = {"error": exc.reason, "path": exc.path, "entry": exc.entry}
    path.write_text(json.dumps(snapshot | {"reparse_points": observed}), encoding="utf-8")
