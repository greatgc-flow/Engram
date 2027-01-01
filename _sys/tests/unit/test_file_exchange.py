import errno
import os
from contextlib import contextmanager
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest

from core import env_ops, file_exchange


@pytest.fixture
def exchange(tmp_path):
    root = tmp_path / "_sys"
    tree = root / "env" / "files"
    tree.mkdir(parents=True)
    record = root / "data" / "state" / "files.json"
    record.parent.mkdir(parents=True)
    record.write_bytes(b"old revision")
    changes = []
    for name in ("a", "b", "c"):
        live = tree / name
        live.write_bytes(name.encode())
        prepared = tmp_path / name
        prepared.write_bytes(name.upper().encode())
        changes.append(file_exchange.Change(live, file_exchange.digest(live), prepared,
                                            file_exchange.digest(prepared)))
    return root, tree, record, changes


def apply(exchange, *, verify=lambda: None):
    root, _, record, changes = exchange
    return file_exchange.execute(root, changes, record, b"old revision", b"new revision", verify=verify)


def assert_original(exchange):
    root, tree, record, _ = exchange
    assert [p.read_bytes() for p in sorted(tree.iterdir())] == [b"a", b"b", b"c"]
    assert record.read_bytes() == b"old revision"
    assert env_ops.active_journal(root) is None


@pytest.mark.skipif(os.name != "nt", reason="Windows file sharing")
def test_locked_file_prevents_first_write(exchange):
    _, tree, _, _ = exchange
    with (tree / "c").open("rb"):
        result = apply(exchange)
    assert result["status"] == "failed"
    assert str(tree / "c") in result["detail"]
    assert_original(exchange)


@pytest.mark.parametrize("name", ["a", "b", "c"])
def test_failed_incoming_rename_restores_before_image(exchange, name, monkeypatch):
    _, tree, _, _ = exchange
    rename = file_exchange._Rename.rename
    failed = False

    def fail_once(handle, destination):
        nonlocal failed
        if destination == tree / name and not failed:
            failed = True
            raise PermissionError(destination)
        rename(handle, destination)

    monkeypatch.setattr(file_exchange._Rename, "rename", fail_once)
    assert apply(exchange)["phase"] == "ROLLED_BACK"
    assert failed
    assert_original(exchange)


def test_failed_verification_restores_before_image(exchange):
    _, tree, record, _ = exchange

    def reject_new_files():
        assert [path.read_bytes() for path in sorted(tree.iterdir())] == [b"A", b"B", b"C"]
        assert record.read_bytes() == b"old revision"
        raise ValueError("simulated inventory verification failure")

    result = apply(exchange, verify=reject_new_files)
    assert result["phase"] == "ROLLED_BACK"
    assert "inventory verification failure" in result["detail"]
    assert_original(exchange)


@pytest.mark.skipif(os.name != "nt", reason="Windows journal byte locking")
@pytest.mark.parametrize("mode", ["--rollback", "--apply"])
def test_unreadable_pending_exchange_rejects_repair(exchange, mode):
    import msvcrt
    from core import repair

    root, tree, record, changes = exchange
    with pytest.raises(env_ops.SimulatedCrash):
        file_exchange.execute(root, changes, record, b"old revision", b"new revision",
                              verify=lambda: None, crash_after="exchange")
    path = env_ops.journal_path(root)
    with path.open("r+b") as stream:
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        result = repair.repair_main({"sys_dir": root, "base_dir": root.parent,
                                     "args": [mode, "--json"]})
        assert result["exit_code"] != 0
        assert str(path) in result["detail"]
        assert "another program" in result["detail"].lower()
        assert env_ops.install_command(root, f"repair {mode} --json") in result["detail"].splitlines()
        assert (tree / "a").read_bytes() == b"A"
    assert file_exchange.recover(root)["phase"] == "ROLLED_BACK"
    assert_original(exchange)


@pytest.mark.parametrize("contents", [b"", b"torn opening record\n"])
def test_invalid_pending_exchange_rejects_rollback(exchange, contents):
    from core import repair

    root, tree, record, changes = exchange
    with pytest.raises(env_ops.SimulatedCrash):
        file_exchange.execute(root, changes, record, b"old revision", b"new revision",
                              verify=lambda: None, crash_after="exchange")
    path = env_ops.journal_path(root)
    path.write_bytes(contents)
    home = file_exchange._work_home(root)
    private = {p: p.read_bytes() for p in home.rglob("*") if p.is_file()}
    assert private
    result = repair.repair_main({"sys_dir": root, "base_dir": root.parent,
                                 "args": ["--rollback", "--json"]})
    assert result["exit_code"] != 0
    assert str(path) in result["detail"]
    assert {p: p.read_bytes() for p in home.rglob("*") if p.is_file()} == private
    assert (tree / "a").read_bytes() == b"A"


@pytest.mark.skipif(os.name != "nt", reason="Windows journal byte locking")
@pytest.mark.parametrize("phase", ["COMMITTED", "ROLLED_BACK"])
def test_locked_journal_after_terminal_phase_is_warning(exchange, phase, monkeypatch, capsys):
    import msvcrt
    from core import repair

    root, _, record, changes = exchange
    if phase == "ROLLED_BACK":
        with pytest.raises(env_ops.SimulatedCrash):
            file_exchange.execute(root, changes, record, b"old revision", b"new revision",
                                  verify=lambda: None, crash_after="exchange")
    append_fn = env_ops._append_record_fn
    locked = None

    def wrap(*args):
        append = append_fn(*args)

        def append_and_lock(event, **fields):
            nonlocal locked
            append(event, **fields)
            if event == "PHASE" and fields["name"] == phase:
                locked = env_ops.journal_path(root).open("r+b")
                msvcrt.locking(locked.fileno(), msvcrt.LK_NBLCK, 1)

        return append_and_lock

    monkeypatch.setattr(env_ops, "_append_record_fn", wrap)
    try:
        result = (apply(exchange) if phase == "COMMITTED" else
                  repair.repair_main({"sys_dir": root, "base_dir": root.parent,
                                      "args": ["--rollback", "--json"]}))
        assert result["exit_code"] == 0, result
        assert env_ops.install_command(root, "repair --rollback") in capsys.readouterr().err.splitlines()
    finally:
        if locked is not None:
            locked.close()
    if phase == "ROLLED_BACK":
        assert_original(exchange)
    else:
        assert record.read_bytes() == b"new revision"


@pytest.mark.parametrize("boundary", ["before-journal", "after-rollback", "after-commit"])
def test_ordinary_writer_settles_interrupted_exchange(exchange, boundary):
    from core import apps_environment_ops

    root, tree, record, _ = exchange
    code = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from core import env_ops, file_exchange as fx
root, tree, record = map(Path, sys.argv[2:5])
boundary = sys.argv[5]
copy = fx._copy
append_fn = env_ops._append_record_fn

def copy_or_exit(*args):
    copy(*args)
    if boundary == 'before-journal':
        os._exit(32)

def wrap(*args):
    append = append_fn(*args)
    def append_or_exit(event, **fields):
        append(event, **fields)
        terminal = 'ROLLED_BACK' if boundary == 'after-rollback' else 'COMMITTED'
        if event == 'PHASE' and fields['name'] == terminal:
            os._exit(32)
    return append_or_exit

def verify():
    if boundary == 'after-rollback':
        raise ValueError('planned validation refusal')

fx._copy = copy_or_exit
env_ops._append_record_fn = wrap
path, prepared = tree / 'a', root.parent / 'a'
fx.execute(root, [fx.Change(path, fx.digest(path), prepared, fx.digest(prepared))],
           record, b'old revision', b'new revision', verify=verify)
"""
    child = subprocess.run([sys.executable, "-B", "-c", code, str(Path(__file__).resolve().parents[2]),
                            str(root), str(tree), str(record), boundary], capture_output=True, timeout=25)
    assert child.returncode == 32, child.stderr.decode(errors="replace")[-1200:]
    home = env_ops.journal_path(root).parent
    work = [path for path in home.iterdir() if path.is_dir()]
    assert len(work) == 1 and any(work[0].iterdir())
    apps_environment_ops.clean_leftovers(root, "demo")
    assert not work[0].exists() or not any(work[0].iterdir())
    if boundary == "after-commit":
        assert record.read_bytes() == b"new revision"
        assert (tree / "a").read_bytes() == b"A"
    else:
        assert_original(exchange)


@pytest.mark.parametrize("boundary", ["rename", "publication", "commit", "next-writer"])
def test_process_exit_and_idempotent_recovery(exchange, boundary, capsys):
    from core import repair

    root, tree, record, _ = exchange
    folder = tree / "nested" / "child"
    folder.mkdir(parents=True)
    (folder / "owned").write_bytes(b"retained")
    code = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from core import env_ops, file_exchange as fx
root, tree, record = map(Path, sys.argv[2:5])
boundary = sys.argv[5]
rename = fx._Rename.rename
publication = fx._publication
append_fn = env_ops._append_record_fn
def rename_or_exit(handle, destination):
    if boundary == 'rename' and destination == tree / 'b':
        os._exit(37)
    rename(handle, destination)
def publish_or_exit(*args):
    publication(*args)
    if boundary == 'publication':
        os._exit(37)
def wrap_append(*args):
    append = append_fn(*args)
    def append_or_exit(event, **fields):
        append(event, **fields)
        if boundary in ('commit', 'next-writer') and event == 'PHASE' and fields['name'] == 'COMMITTED':
            os._exit(37)
    return append_or_exit
fx._Rename.rename = rename_or_exit
fx._publication = publish_or_exit
env_ops._append_record_fn = wrap_append
changes = [fx.Change(path, fx.digest(path), None, None)
           for path in (tree / 'a', tree / 'nested' / 'child' / 'owned')]
for name in ('added/file', 'b', 'c'):
    prepared = root.parent / ('a' if '/' in name else name)
    changes.append(fx.Change(tree / name, fx.digest(tree / name), prepared, fx.digest(prepared)))
fx.execute(root, changes, record, b'old revision', b'new revision', verify=lambda: None)
"""
    core_root = Path(__file__).resolve().parents[2]
    child = subprocess.run([sys.executable, "-B", "-c", code, str(core_root), str(root), str(tree),
                            str(record), boundary], capture_output=True, timeout=20)
    assert child.returncode == 37, child.stderr.decode(errors="replace")
    assert not (tree / "a").exists()
    assert (tree / "added" / "file").read_bytes() == b"A"
    if boundary == "rename":
        assert not (tree / "b").exists()
    else:
        assert record.read_bytes() == b"new revision"
    if boundary in ("commit", "next-writer"):
        work = Path(env_ops.latest_journal(root)["paths"]["work"])
        assert (work / "record-before").is_file()
        neighbor = work.parent.with_name("unrelated")
        neighbor.mkdir()
        if boundary == "commit":
            result = repair.repair_main({"sys_dir": root, "base_dir": root.parent, "args": ["--rollback"]})
            assert result["exit_code"] == 0, result
            detail = capsys.readouterr().out
            assert result["detail"] in detail
        else:
            def check_cleanup(new_work):
                assert new_work.parent == work.parent
                assert not work.exists()

            result = file_exchange.execute(root, [], record, b"new revision", b"new revision",
                                           verify=lambda: None, recheck=check_cleanup)
            assert result["phase"] == "COMMITTED", result
            detail = capsys.readouterr().err
        assert "committed revision is intact" in detail.lower()
        assert not work.exists()
        assert neighbor.is_dir()
        assert not folder.parent.exists()
        assert (tree / "b").read_bytes() == b"B"
        assert (tree / "c").read_bytes() == b"C"
        assert record.read_bytes() == b"new revision"
    else:
        try:
            if boundary == "publication":
                assert not folder.parent.exists()
        finally:
            file_exchange.recover(root)
        assert (folder / "owned").read_bytes() == b"retained"
        (folder / "owned").unlink()
        folder.rmdir()
        folder.parent.rmdir()
        assert_original(exchange)
    journal = env_ops.journal_path(root)
    snapshots = [(path, path.stat().st_mtime_ns) for path in [journal, *tree.rglob("*"), record]]
    file_exchange.recover(root)
    assert [(path, path.stat().st_mtime_ns) for path, _ in snapshots] == snapshots


@pytest.mark.skipif(os.name != "nt", reason="Windows file sharing")
def test_locked_publication_rolls_back(exchange):
    _, tree, record, _ = exchange

    def verify():
        assert (tree / "c").read_bytes() == b"C"

    with record.open("rb"):
        result = apply(exchange, verify=verify)
    assert result["phase"] == "ROLLED_BACK"
    assert str(record) in result["detail"]
    assert_original(exchange)


def test_publication_flush_failure_restores_record_and_files(exchange, monkeypatch):
    _, _, record, _ = exchange
    sync_file = file_exchange._sync_file

    def fail_after_publication(path):
        if path == record and record.read_bytes() == b"new revision":
            raise OSError("publication flush failed")
        sync_file(path)

    monkeypatch.setattr(file_exchange, "_sync_file", fail_after_publication)
    result = apply(exchange)
    assert result["phase"] == "ROLLED_BACK"
    assert "publication flush failed" in result["detail"]
    assert_original(exchange)


def test_successful_reverse_exchange_restores_retained_bytes(exchange):
    root, tree, record, _ = exchange
    paths = list(sorted(tree.iterdir()))
    kept = [root.parent / f"kept-{path.name}" for path in paths]
    for path, copy in zip(paths, kept):
        copy.write_bytes(path.read_bytes())
    assert apply(exchange)["phase"] == "COMMITTED"
    changes = [file_exchange.Change(path, file_exchange.digest(path), copy, file_exchange.digest(copy))
               for path, copy in zip(paths, kept)]
    result = file_exchange.execute(root, changes, record, b"new revision", b"old revision", verify=lambda: None)
    assert result["phase"] == "COMMITTED"
    assert_original(exchange)


def test_repair_rolls_back_before_diagnosing_venv(exchange, monkeypatch):
    from core import repair

    root, _, _, _ = exchange

    def interrupt():
        raise env_ops.SimulatedCrash

    def detect(*args, **kwargs):
        pytest.fail("pending exchange must be handled before checking a venv")

    with pytest.raises(env_ops.SimulatedCrash):
        apply(exchange, verify=interrupt)
    monkeypatch.setattr(repair, "detect", detect)
    monkeypatch.setattr(repair.layout_migration, "supported_layout", lambda *args, **kwargs: True)
    result = repair.repair_main({"sys_dir": root, "base_dir": root.parent, "args": ["--rollback"]})
    assert result["exit_code"] == 0
    assert_original(exchange)


def _repair_exchange(root, mode="--rollback", *extra):
    from core import repair

    return repair.repair_main({"sys_dir": root, "base_dir": root.parent, "args": [mode, "--json", *extra]})


@pytest.mark.parametrize("mode", ["--rollback", "--resume"])
@pytest.mark.parametrize("before", [None, b"old revision"], ids=["create", "replace"])
def test_recovery_when_copying_live_record_would_fill_disk(exchange, monkeypatch, mode, before):
    root, tree, record, changes = exchange
    if before is None:
        record.unlink()
    before_tree = {path.name: path.read_bytes() for path in tree.iterdir()}
    after = b"new revision"
    retained = []
    swap = file_exchange._swap

    def check_before_swap(root, work, rows, parents):
        retained.append(file_exchange.digest(work / "record-after"))
        return swap(root, work, rows, parents)

    with monkeypatch.context() as patch:
        patch.setattr(file_exchange, "_swap", check_before_swap)
        with pytest.raises(env_ops.SimulatedCrash):
            file_exchange.execute(root, changes, record, before, after,
                                  verify=lambda: None, crash_after="exchange")
    assert {path.name: path.read_bytes() for path in tree.iterdir()} == {
        name: data.upper() for name, data in before_tree.items()
    }
    assert record.read_bytes() == after
    pending = env_ops.active_journal(root)
    assert pending is not None
    work = file_exchange._work_home(root) / pending["op_id"]
    retained_after_publication = file_exchange.digest(work / "record-after")
    copy = file_exchange._copy

    def disk_full(source, destination, expected):
        if source == record:
            raise OSError(errno.ENOSPC, "No space left on device", destination)
        return copy(source, destination, expected)

    monkeypatch.setattr(file_exchange, "_copy", disk_full)
    result = _repair_exchange(root, mode)
    assert {path.name: path.read_bytes() for path in tree.iterdir()} == before_tree
    assert (record.read_bytes() if record.exists() else None) == before, result
    assert result["exit_code"] == 0, result
    state, journal = env_ops.journal_state(root)
    assert state == "ended"
    assert journal["op_id"] == pending["op_id"]
    assert journal["phase"] == "ROLLED_BACK"
    assert env_ops.active_journal(root) is None
    assert retained == [file_exchange._hash(after)]
    assert retained_after_publication == file_exchange._hash(after)


def _break_journal(monkeypatch, root, point, fault):
    factory = env_ops._append_record_fn
    sync = os.fsync
    path = env_ops.journal_path(root)
    hits = []

    def wrap(*args):
        append = factory(*args)

        def inject(event, **fields):
            if fields.get("state", fields.get("name")) != point or hits:
                return append(event, **fields)
            hits.append(point)
            if fault == "append":
                raise OSError(f"cannot append {point}")
            if fault == "torn":
                with path.open("ab") as stream:
                    stream.write(b'{"seq":')
                raise OSError(f"partial append at {point}")

            def fail_flush(fd):
                opened, journal = os.fstat(fd), path.stat()
                if (opened.st_dev, opened.st_ino) != (journal.st_dev, journal.st_ino):
                    return sync(fd)
                assert path.read_bytes().endswith(b"\n")
                raise OSError(f"cannot flush {point}")

            with monkeypatch.context() as patch:
                patch.setattr(os, "fsync", fail_flush)
                append(event, **fields)

        return inject

    monkeypatch.setattr(env_ops, "_append_record_fn", wrap)
    return hits


@pytest.mark.parametrize("fault", ["append", "flush", "torn"])
@pytest.mark.parametrize(("mode", "point"), [
    ("apply", "failed"), ("apply", "COMMITTED"),
    ("apply", "ROLLING_BACK"), ("apply", "undone"), ("apply", "ROLLED_BACK"),
    ("--resume", "ROLLING_BACK"), ("--resume", "undone"), ("--resume", "ROLLED_BACK"),
])
def test_journal_fault_after_live_rename(exchange, monkeypatch, fault, mode, point):
    root, tree, record, changes = exchange

    def reject():
        assert (tree / "a").read_bytes() == b"A"
        raise ValueError("verification refused")

    if mode != "apply":
        with pytest.raises(env_ops.SimulatedCrash):
            file_exchange.execute(root, changes, record, b"old revision", b"new revision",
                                  verify=lambda: None, crash_after="exchange")

    with monkeypatch.context() as patch:
        hits = _break_journal(patch, root, point, fault)
        result = (apply(exchange, verify=(lambda: None) if point == "COMMITTED" else reject)
                  if mode == "apply" else _repair_exchange(root, mode))
        assert hits == [point]
        # The filesystem must be restored even if terminal logging still needs repair.
        assert [p.read_bytes() for p in sorted(tree.iterdir())] == [b"a", b"b", b"c"]
        assert record.read_bytes() == b"old revision"
        if point == "ROLLED_BACK":
            assert result["phase"] == "ROLLBACK_FAILED", result
            assert "repair --rollback" in result["detail"]
            assert env_ops.active_journal(root) is not None
            assert file_exchange._work_home(root).exists()
        else:
            assert result["phase"] == "ROLLED_BACK", result

    if point == "ROLLED_BACK":
        assert _repair_exchange(root)["exit_code"] == 0
        assert _repair_exchange(root)["exit_code"] == 0
    assert_original(exchange)


@pytest.mark.parametrize("fault", ["append", "flush", "torn"])
@pytest.mark.parametrize("point", ["failed(undo)", "ROLLBACK_FAILED"])
@pytest.mark.parametrize("mode", ["apply", "--resume"])
def test_blocked_undo_and_failure_logging_can_be_retried(exchange, monkeypatch, fault, point, mode):
    root, tree, record, changes = exchange
    path = tree / "a"

    def obstruct():
        path.write_bytes(b"unexpected")
        raise ValueError("verification refused")

    if mode != "apply":
        with pytest.raises(env_ops.SimulatedCrash):
            file_exchange.execute(root, changes, record, b"old revision", b"new revision",
                                  verify=lambda: None, crash_after="exchange")
        path.write_bytes(b"unexpected")
    with monkeypatch.context() as patch:
        hits = _break_journal(patch, root, point, fault)
        result = apply(exchange, verify=obstruct) if mode == "apply" else _repair_exchange(root, mode)
        assert hits == [point]
        assert result["phase"] == "ROLLBACK_FAILED", result
        assert str(path) in result["detail"]
        assert "repair --rollback" in result["detail"]
        assert env_ops.active_journal(root) is not None
        assert path.read_bytes() == b"unexpected"
        assert file_exchange._work_home(root).exists()
    path.write_bytes(b"A")
    assert _repair_exchange(root, "--resume")["exit_code"] == 0
    assert _repair_exchange(root)["exit_code"] == 0
    assert_original(exchange)


@pytest.mark.parametrize("after_matches", [True, False])
def test_visible_commit_with_failed_withdrawal_blocks_cleanup_and_writers(exchange, monkeypatch, after_matches):
    from core import apps_environment_ops
    from tools.in_place_update.preflight import _terminal_env_journal

    root, tree, record, _ = exchange
    journal = env_ops.journal_path(root)
    open_path = Path.open

    def refuse_withdrawal(path, mode="r", *args, **kwargs):
        if path == journal and mode == "r+b":
            raise PermissionError("cannot withdraw commit")
        return open_path(path, mode, *args, **kwargs)

    with monkeypatch.context() as patch:
        hits = _break_journal(patch, root, "COMMITTED", "flush")
        patch.setattr(Path, "open", refuse_withdrawal)
        with pytest.raises(env_ops.JournalError, match="repair --rollback"):
            apply(exchange)
        assert hits == ["COMMITTED"]
        assert env_ops.read_journal(root)[-1]["name"] == "COMMITTED"
        work = next(file_exchange._work_home(root).iterdir())
        assert (work / "record-before").read_bytes() == b"old revision"
        contents = journal.read_bytes()
        assert not _terminal_env_journal(contents)
        with pytest.raises(env_ops.JournalError, match="repair --rollback"):
            env_ops.require_launch_ready(root)
        with pytest.raises(env_ops.JournalError, match="repair --rollback"):
            env_ops.execute(root, "unrelated", [])
        with pytest.raises(env_ops.JournalError, match="repair --rollback"):
            apps_environment_ops.clean_leftovers(root, "demo")
        assert _repair_exchange(root, "--archive-journal", "--yes")["exit_code"] != 0
        assert work.is_dir() and journal.read_bytes() == contents
        retry = _repair_exchange(root, "--resume")
        assert retry["exit_code"] != 0 and "repair --rollback" in retry["detail"]
        assert work.is_dir() and journal.read_bytes() == contents

    if not after_matches:
        (tree / "a").unlink()
    first = _repair_exchange(root, "--resume")
    phase = "COMMITTED" if after_matches else "ROLLED_BACK"
    assert first["phase"] == phase and first["exit_code"] == 0, first
    second = _repair_exchange(root)
    assert second["phase"] == phase and second["exit_code"] == 0, second
    assert _terminal_env_journal(journal.read_bytes())
    assert not work.exists()
    if after_matches:
        assert [p.read_bytes() for p in sorted(tree.iterdir())] == [b"A", b"B", b"C"]
        assert record.read_bytes() == b"new revision"
    else:
        assert_original(exchange)
    assert env_ops.execute(root, "unrelated", [])["exit_code"] == 0


def test_failed_withdrawal_flush_requires_durable_noncommit_before_undo(exchange, monkeypatch):
    root, tree, record, _ = exchange
    journal = env_ops.journal_path(root)
    sync = os.fsync

    def fail_journal_sync(fd):
        if os.fstat(fd).st_ino == journal.stat().st_ino:
            raise OSError("cannot flush journal")
        sync(fd)

    flush = env_ops._append_record_fn

    def wrap(*args):
        append = flush(*args)

        def fail_after_publish(event, **fields):
            if fields.get("name") == "COMMITTED":
                patch.setattr(os, "fsync", fail_journal_sync)
            append(event, **fields)

        return fail_after_publish

    with monkeypatch.context() as patch:
        patch.setattr(env_ops, "_append_record_fn", wrap)
        with pytest.raises(env_ops.JournalError, match="repair --rollback"):
            apply(exchange)
        assert env_ops.current_phase(root) == "STEPS_RUNNING"
        assert _repair_exchange(root, "--resume")["exit_code"] != 0
        assert (tree / "a").read_bytes() == b"A"
        assert record.read_bytes() == b"new revision"

    assert _repair_exchange(root)["phase"] == "ROLLED_BACK"
    assert _repair_exchange(root)["exit_code"] == 0
    assert_original(exchange)


def test_terminal_receipt_failure_preserves_commit_for_retry_without_startup_probe(exchange, monkeypatch):
    root, tree, record, _ = exchange
    encode = env_ops._encode_record

    def fail_receipt(seq, timestamp, event, **fields):
        if event == "PHASE" and fields.get("name") == "COMMITTED":
            raise OSError("cannot write exchange receipt")
        return encode(seq, timestamp, event, **fields)

    with monkeypatch.context() as patch:
        patch.setattr(env_ops, "_encode_record", fail_receipt)
        with pytest.raises(env_ops.JournalError, match="repair --rollback"):
            apply(exchange)
        assert env_ops.active_journal(root)["phase"] == "COMMITTED"
        assert _repair_exchange(root, "--resume")["exit_code"] != 0
        assert file_exchange._work_home(root).exists()
        assert (tree / "a").read_bytes() == b"A"
        assert record.read_bytes() == b"new revision"

    assert _repair_exchange(root)["phase"] == "COMMITTED"

    def unexpected_probe(*args):
        pytest.fail("a confirmed exchange must not require a filesystem probe at launch")

    monkeypatch.setattr(env_ops, "exchange_terminal_pending", unexpected_probe)
    env_ops.require_launch_ready(root)


def test_visible_receipt_after_buffer_flush_error_still_proves_commit(exchange, monkeypatch):
    root, tree, record, _ = exchange
    journal = env_ops.journal_path(root)

    @contextmanager
    def fail_receipt_flush(path, mode):
        with open(path, mode) as stream:
            if path != journal or mode != "ab":
                yield stream
                return

            def flush():
                stream.flush()
                if b'"event":"PHASE","name":"COMMITTED"' in journal.read_bytes():
                    raise OSError("receipt flush reported failure")

            proxy = Mock(wraps=stream)
            proxy.flush.side_effect = flush
            yield proxy

    with monkeypatch.context() as patch:
        patch.setattr(env_ops, "open", fail_receipt_flush, raising=False)
        with pytest.raises(env_ops.JournalError, match="receipt flush reported failure"):
            apply(exchange)
    assert not file_exchange._work_home(root).exists()
    env_ops.require_launch_ready(root)
    assert _repair_exchange(root)["phase"] == "COMMITTED"
    assert (tree / "a").read_bytes() == b"A"
    assert record.read_bytes() == b"new revision"


def test_terminal_marker_failure_before_commit_still_restores_files(exchange, monkeypatch):
    root, tree, record, _ = exchange
    journal = env_ops.journal_path(root)
    open_path = Path.open

    def obstruct(path, mode="r", *args, **kwargs):
        if path.name == "terminal-pending" and mode == "ab":
            raise PermissionError("terminal marker creation denied")
        if path == journal and mode == "r+b":
            raise PermissionError("journal withdrawal denied")
        return open_path(path, mode, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", obstruct)
        result = apply(exchange)
        assert result["phase"] == "ROLLBACK_FAILED", result
        assert "repair --rollback" in result["detail"]
        assert record.read_bytes() == b"old revision"
        assert [path.read_bytes() for path in sorted(tree.iterdir())] == [b"a", b"b", b"c"]
        assert env_ops.active_journal(root) is not None
        assert file_exchange._work_home(root).exists()
    assert _repair_exchange(root)["exit_code"] == 0
    assert_original(exchange)


def test_completed_exchange_is_terminal_to_independent_preflight(exchange):
    from tools.in_place_update.preflight import _terminal_env_journal

    root, _, _, _ = exchange
    assert apply(exchange)["phase"] == "COMMITTED"
    journal = env_ops.journal_path(root)
    assert _terminal_env_journal(journal.read_bytes())
    journal.write_bytes(journal.read_bytes().removesuffix(b"\n"))
    assert not _terminal_env_journal(journal.read_bytes())
    assert env_ops.active_journal(root)["phase"] == "COMMITTED"
    assert _repair_exchange(root)["phase"] == "COMMITTED"
    assert _terminal_env_journal(journal.read_bytes())
