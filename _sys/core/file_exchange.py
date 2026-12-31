"""Recoverable publication of prepared files and their revision record."""

from __future__ import annotations

import ctypes
import errno
import hashlib
import ntpath
import os
import shutil
import stat
import sys
import tempfile
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from core import env_lock, env_ops
from core.apps_inventory_scan import linked, native, plain_absolute


@dataclass(frozen=True)
class Change:
    path: Path
    before: str | None
    prepared: Path | None
    after: str | None


def _info(path):
    try:
        info = native(path).lstat()
    except FileNotFoundError:
        return None
    if linked(info):
        raise ValueError(f"Linked exchange path: {path}")
    return info


def digest(path):
    info = _info(path)
    if info is None:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Expected a plain file: {path}")
    with native(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _hash(data):
    return hashlib.sha256(data).hexdigest() if data is not None else None


def _sync_file(path):
    with native(path).open("r+b") as stream:
        os.fsync(stream.fileno())


def _sync_dir(path):
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _copy(source, destination, expected):
    shutil.copyfile(native(source), native(destination))
    _sync_file(destination)
    if digest(destination) != expected:
        raise ValueError(f"Prepared or retained bytes differ: {source}")
    if os.name != "nt":
        shutil.copymode(source, destination)


class _Rename:
    """Hold the handle that authorizes a Windows rename through the whole exchange."""

    def __init__(self, path):
        self.path = path

    def __enter__(self):
        if os.name == "nt":
            import msvcrt
            from ctypes import wintypes as w

            self.kernel = kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            create = kernel.CreateFileW
            create.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE)
            create.restype = w.HANDLE
            kernel.CloseHandle.argtypes = (w.HANDLE,)
            # GENERIC_READ | DELETE, FILE_SHARE_READ, OPEN_EXISTING, OPEN_REPARSE_POINT.
            handle = create(str(native(self.path)), 0x80010000, 1, None, 3, 0x00200000, None)
            if handle == ctypes.c_void_p(-1).value:
                exc = ctypes.WinError(ctypes.get_last_error())
                raise OSError(f"Cannot open {self.path} for rename: {exc}. Close programs using it "
                              "and retry from a separate shell.") from exc
            try:
                fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
            except BaseException:
                kernel.CloseHandle(handle)
                raise
            self.handle = handle
            self.stream = os.fdopen(fd, "rb")
        else:
            self.stream = self.path.open("rb")
        return self

    def __exit__(self, *exc):
        self.stream.close()

    def check(self, expected):
        info = os.fstat(self.stream.fileno())
        if linked(info) or not stat.S_ISREG(info.st_mode) or (
            hashlib.file_digest(self.stream, "sha256").hexdigest() != expected
        ):
            raise ValueError(f"Exchange bytes differ: {self.path}")

    def rename(self, destination):
        if os.name == "nt":
            from ctypes import wintypes as w

            class FileRenameInfo(ctypes.Structure):
                _fields_ = [("flags", w.DWORD), ("root", w.HANDLE), ("length", w.DWORD),
                            ("name", w.WCHAR * 1)]

            name = str(native(destination)).encode("utf-16-le")
            size = FileRenameInfo.name.offset + len(name)
            buffer = ctypes.create_string_buffer(size + 2)
            info = FileRenameInfo.from_buffer(buffer)
            info.length = len(name)
            ctypes.memmove(ctypes.addressof(buffer) + FileRenameInfo.name.offset, name, len(name))
            rename = self.kernel.SetFileInformationByHandle
            rename.argtypes = (w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD)
            rename.restype = w.BOOL
            if not rename(self.handle, 3, buffer, size + 2):
                exc = ctypes.WinError(ctypes.get_last_error())
                raise OSError(f"Cannot rename {self.path} to {destination}: {exc}") from exc
        else:
            # link refuses an existing destination. Either side of unlink is recoverable.
            os.link(self.path, destination, follow_symlinks=False)
            self.path.unlink()
            _sync_dir(self.path.parent)
            _sync_dir(destination.parent)


def _key(path):
    return tuple(part.casefold() for part in path.parts)


def _validate(root, path):
    if not path.is_absolute() or root not in path.parents:
        raise ValueError(f"Exchange path escapes {root}: {path}")
    for part in path.relative_to(root).parts:
        if part in (".", "..") or ntpath.isreserved(part):
            raise ValueError(f"Unsafe exchange path: {path}")


def _parents(root, paths, device):
    known = set()
    spellings = {}
    missing = {}

    def check_spelling(path):
        if path.parent not in spellings:
            listing = {}
            if path.parent not in missing:
                for child in native(path.parent).iterdir():
                    listing.setdefault(child.name.casefold(), []).append(child.name)
            spellings[path.parent] = listing
        matches = spellings[path.parent].get(path.name.casefold(), [])
        if matches and matches != [path.name]:
            alternate = next(name for name in matches if name != path.name)
            raise ValueError(f"Windows path collision: {path} and {path.parent / alternate}")

    for path in paths:
        for entry in reversed(path.parents):
            if entry == root or root not in entry.parents or entry in known:
                continue
            check_spelling(entry)
            info = _info(entry)
            if info is None:
                missing[entry] = None
            elif not stat.S_ISDIR(info.st_mode):
                raise ValueError(f"File and directory conflict: {entry} and {path}")
            elif info.st_dev != device:
                raise ValueError(f"Exchange path is on another volume: {entry}")
            known.add(entry)
        check_spelling(path)
    return list(missing)


def _layout(root, paths, work):
    by_key = {}
    prefixes = {}
    for path in paths:
        _validate(root, path)
        key = _key(path)
        if key in by_key:
            raise ValueError(f"Windows path collision: {path} and {by_key[key]}")
        by_key[key] = path
        for parent in path.parents:
            if root not in parent.parents:
                break
            known = prefixes.setdefault(_key(parent), parent)
            if str(known) != str(parent):
                raise ValueError(f"Windows path collision: {parent} and {known}")
    for path in paths:
        for parent in path.parents:
            if _key(parent) in by_key:
                raise ValueError(f"File and directory conflict: {parent} and {path}")
    return _parents(root, paths, work.stat().st_dev)


def validate_paths(root, paths):
    """Check a proposed file layout against the existing live tree."""
    _layout(root, paths, root)
    for path in paths:
        info = _info(path)
        if info is not None and not stat.S_ISREG(info.st_mode):
            raise ValueError(f"Expected a file path, found a different entry at {path}")


def _emptied_parents(root, changes, record):
    removed = {item.path for item in changes if item.before is not None and item.after is None}
    retained = {parent for path in [record, *(item.path for item in changes if item.after is not None)]
                for parent in path.parents}
    candidates = {parent for path in removed for parent in path.parents
                  if root in parent.parents and parent not in retained}
    directories = []
    for parent in sorted(candidates, key=lambda path: (-len(path.parts), path)):
        if all(parent / child.name in removed for child in native(parent).iterdir()):
            directories.append(parent)
            removed.add(parent)
    return directories


def _remove_empty(path):
    plain_absolute(path)
    try:
        native(path).rmdir()
    except FileNotFoundError:
        return
    except OSError as exc:
        if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
            raise
        return
    _sync_dir(path.parent)


def _swap(root, work, rows, parents):
    with ExitStack() as handles:
        opened = []
        for path, before, prepared, after in rows:
            pair = []
            for source, expected in ((path, before), (prepared, after)):
                handle = None
                if expected is not None:
                    handle = handles.enter_context(_Rename(source))
                    handle.check(expected)
                pair.append(handle)
            opened.append(pair)
        missing = _layout(root, [row[0] for row in rows], work)
        if any(path not in parents for path in missing):
            raise ValueError(f"A parent disappeared during exchange: {missing[0]}")
        for path in missing:
            native(path).mkdir()
            _sync_dir(path.parent)
        for index, ((path, _, _, _), (old, incoming)) in enumerate(zip(rows, opened)):
            plain_absolute(path.parent)
            if old is not None:
                old.rename(work / f"away-{index}")
            if incoming is not None:
                incoming.rename(path)


def _publication(path, prepared, expected):
    plain_absolute(path)
    if digest(path) != expected:
        raise ValueError(f"Record changed before publication: {path}")
    try:
        if prepared is None:
            native(path).unlink()
        else:
            os.replace(native(prepared), native(path))
            _sync_file(path)
        _sync_dir(path.parent)
    except OSError as exc:
        raise OSError(f"Cannot publish record {path}: {exc}") from exc


def _restore(ctx):
    root, intent = ctx.sys_dir.absolute(), ctx.intent
    work = ctx.paths["work"]
    if work != env_ops.journal_path(root).parent / ctx.op_id:
        raise ValueError(f"Exchange journal refers to another installation: {work}")
    plain_absolute(work)
    paths = [root / row["path"] for row in intent["files"]]
    record = root / intent["record"]["path"]
    _layout(root, [*paths, record], work)
    retry = Path(tempfile.mkdtemp(prefix="restore-", dir=work))
    rows, problems = [], []
    try:
        for index, (path, row) in enumerate(zip(paths, intent["files"])):
            before, after = row["before"], row["after"]
            actual = digest(path)
            if actual == before:
                continue
            if actual not in (after, None):
                problems.append(str(path))
                continue
            prepared = None
            if before is not None:
                prepared = retry / f"in-{index}"
                _copy(work / f"before-{index}", prepared, before)
            rows.append((path, actual, prepared, before))
        parents = [root / item for item in intent["parents"]]
        for item in reversed(intent.get("removed_parents", [])):
            parent = root / item
            _validate(root, parent)
            if _info(parent) is None:
                plain_absolute(parent)
                native(parent).mkdir()
                _sync_dir(parent.parent)
        _swap(root, retry, rows, parents)
        for parent in reversed(parents):
            _remove_empty(parent)
        before, after = (intent["record"][key] for key in ("before", "after"))
        actual = digest(record)
        if actual != before:
            if actual != after:
                problems.append(str(record))
            else:
                prepared = None
                if before is not None:
                    prepared = retry / "record"
                    _copy(work / "record-before", prepared, before)
                _publication(record, prepared, actual)
        if problems:
            raise ValueError("Unexpected bytes preserved at " + ", ".join(problems))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{exc}. Run engram repair --rollback after clearing the obstruction.") from exc
    finally:
        shutil.rmtree(retry)


def recovery_steps(active):
    if active["kind"] != env_ops.FILE_EXCHANGE_KIND:
        raise env_ops.JournalError("The pending operation is not a file exchange.")
    return [env_ops.Step("exchange", lambda ctx: None, _restore)]


def _committed_work(root, journal):
    if not journal or journal["kind"] != env_ops.FILE_EXCHANGE_KIND or journal["phase"] != "COMMITTED":
        return None
    home = env_ops.journal_path(root).parent.absolute()
    op_id = journal["op_id"]
    if not isinstance(op_id, str):
        return None
    work = home / op_id
    if (work.parent == home and work.name == op_id and journal["paths"].get("work") == str(work)
            and os.path.lexists(native(work))):
        return work
    return None


def clean_committed(root, journal, *, required=False):
    """Reclaim a committed exchange's private files while holding the writer lock."""
    work = _committed_work(root, journal)
    if work is None:
        return None
    try:
        shutil.rmtree(plain_absolute(work))
        _sync_dir(work.parent)
    except (OSError, ValueError) as exc:
        detail = (f"The change is in force. Exchange cleanup failed for {work}: {exc}\n"
                  "After clearing the obstruction, run:\nengram repair --rollback")
        if required:
            raise ValueError(detail) from exc
        print(detail, file=sys.stderr)
        return "The committed revision is intact."
    return "The committed revision is intact. Removed the file exchange's private files."


def recover(root, active=None):
    root = Path(root).absolute()
    active = active or env_ops.active_journal(root)
    if active and active["kind"] != env_ops.FILE_EXCHANGE_KIND:
        return None
    if not active:
        journal = env_ops.latest_journal(root)
        if _committed_work(root, journal) is None:
            return None
        with env_lock.guard(root, env_ops.new_op_id("exchange-recovery")):
            locked = env_ops.latest_journal(root)
            if not locked or locked["op_id"] != journal["op_id"] or locked["phase"] != "COMMITTED":
                raise env_ops.JournalError("The file exchange changed before recovery.")
            detail = clean_committed(root, locked) or "The committed revision is intact."
        return {"status": "success", "op_id": locked["op_id"], "phase": "COMMITTED", "detail": detail}
    def steps_for(locked):
        if locked["op_id"] != active["op_id"]:
            raise env_ops.JournalError("The file exchange changed before recovery.")
        return recovery_steps(locked)

    result = env_ops.rollback(root, steps_for)
    if result["phase"] == "ROLLED_BACK":
        work = env_ops.journal_path(root).parent / active["op_id"]
        if active["paths"].get("work") == str(work) and work.is_dir():
            plain_absolute(work)
            shutil.rmtree(work)
    return result


def execute(root, changes, record, before, after, *, verify, recheck=lambda: None, crash_after=None):
    """The caller supplies approved before/after images and verifies package-specific invariants.

    Undo is another approved exchange, with the retained revision's bytes as prepared inputs.
    """
    root = Path(os.path.abspath(root))
    changes = list(changes)
    op_id = env_ops.new_op_id(env_ops.FILE_EXCHANGE_KIND)
    work = env_ops.journal_path(root).parent / op_id
    plain_absolute(work.parent)
    created = False

    def prepare():
        nonlocal created
        recheck()
        plain_absolute(work)
        work.mkdir()
        created = True
        paths = [item.path for item in changes]
        parents = _layout(root, [*paths, record], work)
        if record.parent in parents:
            raise ValueError(f"Record needs an existing parent: {record.parent}")
        files = []
        for index, item in enumerate(changes):
            if digest(item.path) != item.before:
                raise ValueError(f"Owned file differs from approved before-image: {item.path}")
            if item.before is not None:
                _copy(item.path, work / f"before-{index}", item.before)
            if item.after is not None:
                if item.prepared is None:
                    raise ValueError(f"Missing prepared file for {item.path}")
                plain_absolute(item.prepared)
                _copy(item.prepared, work / f"in-{index}", item.after)
            files.append({"path": item.path.relative_to(root).as_posix(), "before": item.before, "after": item.after})
        if digest(record) != _hash(before):
            raise ValueError(f"Record differs from approved before-image: {record}")
        for name, data in (("record-before", before), ("record-after", after)):
            if data is not None:
                path = work / name
                path.write_bytes(data)
                _sync_file(path)
        _sync_dir(work)
        _sync_dir(work.parent)
        return {"files": files, "parents": [path.relative_to(root).as_posix() for path in parents],
                "removed_parents": [path.relative_to(root).as_posix()
                                    for path in _emptied_parents(root, changes, record)],
                "record": {"path": record.relative_to(root).as_posix(), "before": _hash(before), "after": _hash(after)}}

    def apply(ctx):
        rows = [(item.path, item.before, work / f"in-{index}", item.after)
                for index, item in enumerate(changes)]
        _swap(root, work, rows, [root / path for path in ctx.intent["parents"]])
        for path in ctx.intent["removed_parents"]:
            _remove_empty(root / path)
        for item in changes:
            if digest(item.path) != item.after:
                raise ValueError(f"Exchange verification failed: {item.path}")
        verify()
        if before != after:
            _publication(record, work / "record-after" if after is not None else None, _hash(before))

    def finalize():
        if not created:
            return
        journal = env_ops.latest_journal(root)
        if journal and journal["op_id"] == op_id and journal["phase"] == "COMMITTED":
            clean_committed(root, journal)
        elif not env_ops._blocking_journal(journal) or journal["op_id"] != op_id:
            shutil.rmtree(plain_absolute(work))
            _sync_dir(work.parent)

    return env_ops.execute(root, env_ops.FILE_EXCHANGE_KIND, [env_ops.Step("exchange", apply, _restore)],
                           paths={"work": work}, op_id=op_id, prepare_once=prepare, finalize=finalize,
                           crash_after=crash_after)
