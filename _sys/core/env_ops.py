import json
import re
import zlib
import datetime
import uuid
import os
import sys
from pathlib import Path
from dataclasses import dataclass, field
from typing import Callable, Optional

JOURNAL_FILENAME = "env-op.journal.jsonl"
ENVIRONMENT_KIND = "apps-environment"
FILE_EXCHANGE_KIND = "file-exchange"
PHASES = ("PLANNED", "STEPS_RUNNING", "ROLLING_BACK", "ROLLBACK_FAILED", "COMMITTED", "ROLLED_BACK")
INVALID_RECORDS_STEP = "Restore the verified journal for this operation from backup, then retry."
# A step with one of these records was part of the journaled plan: resume/rollback must find it again.
_RECORDED_STATES = ("started", "done", "failed")

class SimulatedCrash(BaseException):
    pass

@dataclass
class OpContext:
    sys_dir: Path
    op_id: str
    kind: str
    paths: dict[str, Path]
    data: dict
    intent: dict = field(default_factory=dict)
    checkpoint: Callable[[dict], None] | None = None

@dataclass
class Step:
    name: str
    do: Callable[[OpContext], None]
    undo: Optional[Callable[[OpContext], None]] = None
    done: Optional[Callable[[OpContext], bool]] = None
    group: str = "A"

class JournalError(RuntimeError):
    pass

class JournalUnreadable(JournalError):
    pass

class JournalDamaged(JournalUnreadable):
    pass

class JournalInvalidRecords(JournalUnreadable):
    pass


class _TerminalMarkerError(OSError):
    """The terminal write could not start."""


def utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def new_op_id(kind: str, now: Optional[str] = None) -> str:
    ts = now or utc_now()
    return f"{ts.replace(':', '').replace('-', '')}-{kind}-{uuid.uuid4().hex[:8]}"

def journal_path(sys_dir: Path | str) -> Path:
    return Path(sys_dir) / "data" / "state" / JOURNAL_FILENAME

def _compute_crc(record: dict) -> str:
    rec = record.copy()
    rec.pop("crc", None)
    text = json.dumps(rec, sort_keys=True, separators=(',', ':'))
    return f"{zlib.crc32(text.encode('utf-8')):08x}"

def _decode_record(line: bytes) -> Optional[dict]:
    try:
        record = json.loads(line.decode("utf-8"))
    except ValueError:  # JSONDecodeError and UnicodeDecodeError
        return None
    if not isinstance(record, dict) or "crc" not in record:
        return None
    if _compute_crc(record) != record["crc"]:
        return None
    return record

def _scan_journal(data: bytes) -> tuple[list[dict], int]:
    """Return the valid records (up to the first torn / CRC-bad one) and the byte offset just past the last of them."""
    records = []
    valid_end = 0
    pos = 0
    while pos < len(data):
        nl = data.find(b"\n", pos)
        line_end = len(data) if nl < 0 else nl + 1
        line = data[pos:line_end].strip()
        pos = line_end
        if not line:
            continue
        record = _decode_record(line)
        if record is None:
            break
        if nl < 0 and record.get("exchange_confirmation") is True:
            break  # Recover a torn confirmation from its preceding terminal claim.
        records.append(record)
        valid_end = line_end
    return records, valid_end

def _read_journal_bytes(path: Path) -> Optional[bytes]:
    try:
        with open(path, "rb") as f:
            return f.read()
    except FileNotFoundError:
        return None
    except OSError as e:
        raise JournalUnreadable(f"Failed to read journal {path}: {e}. The environment state is unknown. "
                                "If another program holds the journal, close it and try again.") from e

def read_journal(sys_dir: Path | str) -> list[dict]:
    data = _read_journal_bytes(journal_path(sys_dir))
    return _scan_journal(data)[0] if data else []

def _truncate_torn_tail(jpath: Path) -> None:
    """Cut a torn / CRC-bad tail before appending, so later records are not hidden behind it.

    The file ends right after the last valid record (empty when even the first record is torn) and the next
    record is guaranteed to start on a fresh line.
    """
    data = _read_journal_bytes(jpath)
    if not data:
        return
    _, end = _scan_journal(data)
    needs_newline = end > 0 and not data[:end].endswith(b"\n")
    if end == len(data) and not needs_newline:
        return
    try:
        if end < len(data):
            os.truncate(jpath, end)
        with open(jpath, "ab") as f:
            if needs_newline:
                f.write(b"\n")
            f.flush()
            os.fsync(f.fileno())
    except OSError as e:
        raise JournalError(f"Failed to cut the torn journal tail at byte {end}: {e}") from e

def current_phase(sys_dir: Path | str) -> Optional[str]:
    journal = latest_journal(sys_dir)
    return journal["phase"] if journal is not None else None

def _parse_journal(records: list[dict]) -> Optional[dict]:
    if not records:
        return None
    phase = None
    op_id = None
    kind = None
    steps = {}
    paths = {}
    planned_posts = []
    data = {}
    intent = {}
    unconfirmed_terminal = False

    for r in records:
        if isinstance(r.get("data"), dict):
            data.update(r["data"])
        evt = r.get("event")
        terminal_claim = evt == "DATA" and r.get("exchange_terminal") is True
        if (evt == "PHASE" or terminal_claim) and r.get("name") in PHASES:
            phase = r.get("name")
            unconfirmed_terminal = terminal_claim
            if "op_id" in r:
                op_id = r["op_id"]
            if "kind" in r:
                kind = r["kind"]
        elif evt == "DATA" and "intent" in r:
            intent = r["intent"]
        elif evt == "PATHS":
            paths = r.get("paths", {})
            if "op_id" in r:
                op_id = r["op_id"]
            if "kind" in r:
                kind = r["kind"]
        elif evt == "POSTS":
            planned_posts = r.get("names", [])
        elif evt in ("STEP", "POST"):
            steps[r["name"]] = r["state"]

    if phase is None:
        return None

    pending_post = [p for p in planned_posts if steps.get(p) != "done"]

    journal = {"op_id": op_id, "kind": kind, "phase": phase, "steps": steps, "paths": paths, "pending_post": pending_post, "planned_posts": planned_posts, "data": data, "intent": intent}
    if unconfirmed_terminal:
        journal["unconfirmed_terminal"] = True
    return journal

def _read_operation(sys_dir: Path | str, *, read=_read_journal_bytes, strict=False) -> tuple[list[dict], Optional[dict]]:
    path = journal_path(sys_dir)
    data = read(path)
    if data is None:
        return [], None
    records, end = _scan_journal(data)
    if strict and data[end:].strip():
        raise JournalUnreadable("Journal has a damaged record")
    try:
        journal = _parse_journal(records)
    except (KeyError, TypeError) as exc:
        require_valid_phase(path, records)
        raise JournalInvalidRecords(f"Journal {path} has invalid records. {INVALID_RECORDS_STEP}") from exc
    if journal is None:
        require_valid_phase(path, records)
    return records, journal


def require_valid_phase(path: Path, records: list[dict]) -> None:
    if not any(r.get("event") == "PHASE" and r.get("name") in PHASES for r in records):
        raise JournalDamaged(f"Journal {path} has no valid phase. The environment state is unknown.\n"
                             f"Run {install_command(path.parents[2], 'repair --archive-journal')} "
                             "to inspect recovery options.")


def install_command(sys_dir: Path | str, verb: str) -> str:
    return f'"{Path(sys_dir).absolute() / "core" / "dispatch.bat"}" {verb}'


def recovery_verb(journal: dict) -> str:
    return ("repair --resume" if journal.get("phase") == "COMMITTED"
            and journal.get("kind") != FILE_EXCHANGE_KIND else "repair --rollback")


def recovery_command(journal: dict, sys_dir: Path | str) -> str:
    return install_command(sys_dir, recovery_verb(journal))


def latest_journal(sys_dir: Path | str) -> Optional[dict]:
    return _read_operation(sys_dir)[1]


def journal_state(sys_dir: Path | str, *, written: Optional[dict] = None,
                  read=None) -> tuple[str, dict | JournalUnreadable | None]:
    try:
        journal = written
        if journal is None:
            journal = latest_journal(sys_dir) if read is None else _read_operation(sys_dir, read=read, strict=True)[1]
    except JournalUnreadable as error:
        return "pending", error
    if journal is None:
        return "none", None
    if journal.get("unconfirmed_terminal"):
        return "pending", journal
    if journal["phase"] == "ROLLED_BACK" or journal["phase"] == "COMMITTED" and not journal["pending_post"]:
        return "ended", journal
    return "pending", journal


def active_journal(sys_dir: Path | str) -> Optional[dict]:
    state, journal = journal_state(sys_dir)
    if isinstance(journal, JournalUnreadable):
        raise journal
    return journal if state == "pending" else None


def journal_blocks(sys_dir: Path | str) -> Optional[dict]:
    return active_journal(sys_dir)


def require_launch_ready(sys_dir: Path | str) -> None:
    journal = active_journal(sys_dir)
    if journal is not None:
        raise JournalError(f"An environment operation requires recovery before launch. Run {recovery_command(journal, sys_dir)}.")


def _safe_name(op_id) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", str(op_id)) or "unknown"


def exchange_terminal_marker(sys_dir: Path | str, op_id: str) -> Path:
    return journal_path(sys_dir).parent / FILE_EXCHANGE_KIND / _safe_name(op_id) / "terminal-pending"


def exchange_terminal_pending(sys_dir: Path | str, op_id: str) -> bool:
    marker = exchange_terminal_marker(sys_dir, op_id)
    try:
        marker.lstat()
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise JournalUnreadable(f"Cannot check {marker}: {exc}. "
                                f"Restore access and run {install_command(sys_dir, 'repair --rollback')}.") from exc
    return True


def _rotate_journal(jpath: Path, old_op_id: str):
    done_path = jpath.with_name(f"{JOURNAL_FILENAME}.{_safe_name(old_op_id)}.done")
    if jpath.exists():
        try:
            os.replace(jpath, done_path)
        except OSError as e:
            # Appending a new operation to the finished journal would corrupt it: refuse to start instead.
            raise JournalError(f"cannot rotate the finished journal of {old_op_id} to {done_path.name}: {e}") from e

    done_files = []
    for f in jpath.parent.glob(f"{JOURNAL_FILENAME}.*.done"):
        try:
            done_files.append((f.stat().st_mtime, f))
        except OSError:
            pass
    done_files.sort(key=lambda x: x[0], reverse=True)
    for _, f in done_files[5:]:
        try:
            f.unlink()
        except OSError:
            pass

def _encode_record(seq, ts, event, **fields):
    record = {"seq": seq, "ts": ts, "event": event, **fields}
    record["crc"] = _compute_crc(record)
    return (json.dumps(record, separators=(',', ':')) + "\n").encode("utf-8")


def _append_record_fn(jpath: Path, seq_box: list[int], now_fn: Callable[[], str],
                      terminal_marker: Path | None = None):
    def append_record(event: str, **kwargs):
        marker = terminal_marker if event == "PHASE" and kwargs.get("name") in ("COMMITTED", "ROLLED_BACK") else None
        if marker is not None:
            from core.file_exchange import _sync_dir

            # Publish the fence before terminal bytes can become visible to a later reader.
            try:
                with marker.open("ab") as stream:
                    os.fsync(stream.fileno())
                _sync_dir(marker.parent)
            except OSError as exc:
                raise _TerminalMarkerError(f"Cannot persist {marker}: {exc}") from exc
        seq_box[0] += 1
        fields = {**kwargs, "exchange_terminal": True} if marker is not None else kwargs
        # Independent readers recognize DATA as nonterminal and keep using the existing PHASE format.
        line = _encode_record(seq_box[0], now_fn(), "DATA" if marker is not None else event, **fields)
        terminal_durable = False
        try:
            with open(jpath, "ab") as f:
                f.write(line)
                f.flush()
                os.fsync(f.fileno())
                if marker is not None:
                    terminal_durable = True
                    # Publish the actual phase only after the terminal claim is durable.
                    seq_box[0] += 1
                    f.write(_encode_record(seq_box[0], now_fn(), event, **kwargs, exchange_confirmation=True))
                    f.flush()
                    os.fsync(f.fileno())
            if marker is not None:
                marker.unlink()
        except OSError as exc:
            if not terminal_durable:
                raise
            raise JournalError(f"Cannot finish exchange journal {jpath}: {exc}. Restore write access and run "
                               f"{install_command(jpath.parents[2], 'repair --rollback')}.") from exc
    return append_record


def _flush_journal(jpath: Path, *, truncate: int | None = None) -> None:
    with jpath.open("r+b") as stream:
        if truncate is not None:
            stream.truncate(truncate)
        stream.flush()
        os.fsync(stream.fileno())


def _rollback_exchange(ctx: OpContext, started: list[Step], append: Callable,
                       cause: Exception | None = None) -> dict:
    """Undo from saved intent even when progress logging is unavailable."""
    jpath = journal_path(ctx.sys_dir)
    dirty = True

    def log(event, **fields):
        nonlocal dirty
        try:
            if dirty:
                _truncate_torn_tail(jpath)
            append(event, **fields)
        except (OSError, JournalError) as exc:
            dirty = True
            return exc
        dirty = False
        return None

    failed_step = started[-1].name if started else None
    if cause is not None:
        log("STEP", name=failed_step, state="failed", error=str(cause))
    log("PHASE", name="ROLLING_BACK")
    try:
        for step in reversed(started):
            if step.undo is not None:
                step.undo(ctx)
            log("STEP", name=step.name, state="undone")
    except Exception as exc:
        log("STEP", name=step.name, state="failed(undo)", error=str(exc))
        log("PHASE", name="ROLLBACK_FAILED")
        error = exc
    else:
        error = log("PHASE", name="ROLLED_BACK")
    if error is not None:
        command = install_command(ctx.sys_dir, "repair --rollback")
        return {"status": "failed", "operation": ctx.kind, "op_id": ctx.op_id,
                "phase": "ROLLBACK_FAILED", "failed_step": failed_step, "exit_code": 13,
                "detail": f"{error}. Clear the reported obstruction and run {command}."}
    return {"status": "failed", "operation": ctx.kind, "op_id": ctx.op_id,
            "phase": "ROLLED_BACK", "failed_step": failed_step, "exit_code": 12,
            "detail": str(cause) if cause is not None else "clean rollback"}


def _verify_plan_identity(records: list[dict], steps: list[Step], op_id: Optional[str]) -> None:
    """Refuse a rebuilt plan that lacks a recorded step (it would never be undone or resumed, yet report success)."""
    rebuilt = {"STEP": {s.name for s in steps if s.group == "A"}, "POST": {s.name for s in steps if s.group == "B"}}
    missing = []
    for r in records:
        names = rebuilt.get(r.get("event"))
        if names is None or r.get("state") not in _RECORDED_STATES:
            continue
        name = r.get("name")
        if name not in names and name not in missing:
            missing.append(name)
    if missing:
        raise JournalError(
            f"the rebuilt plan does not match journal {op_id}: recorded step(s) missing from it: "
            f"{', '.join(str(n) for n in missing)}; nothing was touched")

def _record_checkpoint(ctx: OpContext, append_record: Callable) -> None:
    def checkpoint(data: dict) -> None:
        append_record("ATTEMPT", data=data)
        ctx.data.update(data)

    if ctx.kind == ENVIRONMENT_KIND:
        ctx.checkpoint = checkpoint


def _check_environment_opening(records, active, path, now) -> dict | None:
    if active["kind"] != ENVIRONMENT_KIND:
        return None
    intent = active["intent"]
    if (
        isinstance(intent, dict)
        and type(intent.get("version")) is int
        and intent["version"] == 2
        and isinstance(intent.get("before"), str)
        and isinstance(intent.get("plan"), dict)
        and {"scope", "operation", "adapter"} <= intent["plan"].keys()
        and {"previous", "replaced"} <= intent.keys()
        and isinstance(intent.get("root_id"), str)
    ):
        return None
    if any(record.get("event") in ("STEP", "POST", "ATTEMPT") for record in records):
        raise JournalError("The environment journal has effects but no valid intent. Keep the journal for repair.")
    _truncate_torn_tail(path)
    append = _append_record_fn(path, [max(record["seq"] for record in records)], now)
    append("PHASE", name="ROLLED_BACK")
    return {
        "status": "success", "operation": ENVIRONMENT_KIND, "op_id": active["op_id"],
        "phase": "ROLLED_BACK", "detail": "Closed the journal before any environment changes.",
        "exit_code": 0, "failed_step": None,
    }


def _do_rollback(ctx: OpContext, started_a: list[Step], append_record: Callable, steps_state: dict) -> dict:
    append_record("PHASE", name="ROLLING_BACK")
    failed_step = None
    for s, state in steps_state.items():
        if state == "failed":
            failed_step = s
    if not failed_step and started_a:
        failed_step = started_a[-1].name

    try:
        for step in reversed(started_a):
            state = steps_state.get(step.name)
            if state == "undone":
                continue
            if step.undo is not None:
                if ctx.kind == ENVIRONMENT_KIND:
                    append_record("STEP", name=step.name, state="undo-started")
                step.undo(ctx)
            append_record("STEP", name=step.name, state="undone")
            steps_state[step.name] = "undone"
        append_record("PHASE", name="ROLLED_BACK")
        return {"status": "failed", "operation": ctx.kind, "op_id": ctx.op_id, "phase": "ROLLED_BACK", "detail": "clean rollback", "failed_step": failed_step, "exit_code": 12}
    except Exception as e:
        if "step" in locals():
            fail_name = step.name
        else:
            fail_name = started_a[-1].name if started_a else "unknown"
        append_record("STEP", name=fail_name, state="failed(undo)", error=str(e))
        append_record("PHASE", name="ROLLBACK_FAILED")
        detail = (str(e) if ctx.kind in (ENVIRONMENT_KIND, FILE_EXCHANGE_KIND)
                  else f"rollback failed on {fail_name}")
        return {"status": "failed", "operation": ctx.kind, "op_id": ctx.op_id, "phase": "ROLLBACK_FAILED", "detail": detail, "failed_step": fail_name, "exit_code": 13}

def _peek_op_id(sys_dir: Path) -> str:
    records = read_journal(sys_dir)
    for r in records:
        if "op_id" in r:
            return r["op_id"]
    return "unknown"


def _post_failure(ctx: OpContext, post_failed: list[str], posts: list[Step]) -> dict:
    subject = "Python update" if any(s.name == "write-pin" for s in posts) else "Environment operation"
    warning = (f"[Warning] {subject} committed, but state writes failed: "
               f"{', '.join(post_failed)}. Exit 1; pin/manifest may be stale.")
    recovery = ("Recovery: fix write access or available disk space, then run "
                f"{install_command(ctx.sys_dir, 'repair --resume')} (operation {ctx.op_id}).")
    print(warning)
    print(recovery)
    return {"status": "failed", "operation": ctx.kind, "op_id": ctx.op_id,
            "phase": "COMMITTED", "detail": warning, "failure": warning,
            "failed_step": post_failed[0], "post_failed": post_failed,
            "exit_code": 1, "recovery": recovery, "quiet": True}


def _operation_lock(sys_dir, op_id, lock_probe, environment_lock):
    from core import env_lock

    if environment_lock is None:
        return env_lock.acquire(sys_dir, op_id, process_probe=lock_probe or env_lock.default_process_probe)
    if not environment_lock.owns(sys_dir):
        raise JournalError("The operation does not own the environment writer lock.")
    return environment_lock


def execute(
    sys_dir: Path | str, kind: str, steps: list[Step], *, paths: Optional[dict[str, Path]] = None,
    op_id: Optional[str] = None, now: Callable[[], str] = utc_now, crash_after: Optional[str] = None,
    lock_probe=None, initial_data: Optional[dict] = None,
    prepare: Optional[Callable[[], dict]] = None,
    prepare_once: Optional[Callable[[], dict]] = None,
    journal_limit: Optional[int] = None,
    environment_lock=None,
) -> dict:
    sys_dir = Path(sys_dir)
    jpath = journal_path(sys_dir)

    op_id = op_id or new_op_id(kind, now())
    paths = paths or {}

    from core import env_lock
    try:
        lock_handle = _operation_lock(sys_dir, op_id, lock_probe, environment_lock)
    except env_lock.EnvLockBusy as exc:
        return {"status": "failed", "operation": kind, "op_id": op_id, "phase": None, "detail": str(exc), "failed_step": None, "exit_code": 11}

    result = None
    try:
        jpath.parent.mkdir(parents=True, exist_ok=True)
        active = active_journal(sys_dir)
        if active is not None:
            raise JournalError(f"active journal exists for {active['op_id']}. Run {recovery_command(active, sys_dir)}.")

        # A CAS operation must compare state while holding the lifecycle lock.
        # Journal its recovery images before the first effect.
        data = initial_data or {}
        if prepare is not None:
            data = {**data, **prepare()}
        # Immutable recovery images only belong in the initial DATA record.
        intent = prepare_once() if prepare_once is not None else {}
        group_a = [s for s in steps if s.group == "A"]
        group_b = [s for s in steps if s.group == "B"]
        opening = [("PHASE", {"name": "PLANNED", "op_id": op_id, "kind": kind}),
                   ("PATHS", {"paths": {k: str(v) for k, v in paths.items()}})]
        if data or intent:
            opening.append(("DATA", {"data": data, **({"intent": intent} if intent else {})}))
        opening += [("POSTS", {"names": [s.name for s in group_b]}), ("PHASE", {"name": "STEPS_RUNNING"})]

        if journal_limit is not None:
            def planned_steps(event, group):
                for step in group:
                    yield event, {"name": step.name, "state": "started"}
                    yield event, {"name": step.name, "state": "done", "data": data}

            records = [*opening, *planned_steps("STEP", group_a), ("PHASE", {"name": "COMMITTED"}),
                       *planned_steps("POST", group_b)]
            timestamp = now()
            size = sum(len(_encode_record(seq, timestamp, event, **fields))
                       for seq, (event, fields) in enumerate(records, 1))
            if size > journal_limit:
                raise ValueError(f"Operation journal needs {size} bytes and exceeds the {journal_limit}-byte limit.")

        if jpath.exists():
            _rotate_journal(jpath, _peek_op_id(sys_dir))
        _truncate_torn_tail(jpath)

        ctx = OpContext(sys_dir, op_id, kind, paths, data, intent)
        seq = [0]
        exchange = kind == FILE_EXCHANGE_KIND
        marker = exchange_terminal_marker(sys_dir, op_id) if exchange else None
        append_record = _append_record_fn(jpath, seq, now, marker) if exchange else _append_record_fn(jpath, seq, now)
        _record_checkpoint(ctx, append_record)

        for event, fields in opening:
            append_record(event, **fields)

        started_a = []
        steps_state = {}

        for step in group_a:
            started_a.append(step)
            append_record("STEP", name=step.name, state="started")
            steps_state[step.name] = "started"
            if step.done and step.done(ctx):
                append_record("STEP", name=step.name, state="done", data=ctx.data)
                steps_state[step.name] = "done"
            else:
                try:
                    step.do(ctx)
                except SimulatedCrash:
                    raise
                except Exception as e:
                    if exchange:
                        result = _rollback_exchange(ctx, started_a, append_record, e)
                        return result
                    append_record("STEP", name=step.name, state="failed", error=str(e))
                    steps_state[step.name] = "failed"
                    result = _do_rollback(ctx, started_a, append_record, steps_state)
                    if kind in (ENVIRONMENT_KIND, FILE_EXCHANGE_KIND) and result["phase"] == "ROLLED_BACK":
                        result["detail"] = str(e)
                    return result
                if kind != FILE_EXCHANGE_KIND:
                    append_record("STEP", name=step.name, state="done",
                                  data={} if kind == ENVIRONMENT_KIND else ctx.data)
                steps_state[step.name] = "done"

            if crash_after == step.name:
                raise SimulatedCrash(f"Crash after {step.name}")

        if kind == FILE_EXCHANGE_KIND:
            offset = None
            try:
                offset = jpath.stat().st_size
                append_record("PHASE", name="COMMITTED")
                result = {"kind": kind, "op_id": op_id, "phase": "COMMITTED", "pending_post": []}
            except OSError as exc:
                # Withdraw a commit whose write/flush failed before touching the before-image.
                # If that also fails, leave both images for the journal's recovery decision.
                try:
                    if offset is not None and not isinstance(exc, _TerminalMarkerError):
                        _flush_journal(jpath, truncate=offset)
                except OSError as blocked:
                    raise JournalError(f"Cannot resolve commit at {jpath}: {blocked}. "
                                       "Restore journal access and run "
                                       f"{install_command(sys_dir, 'repair --rollback')}.") from blocked
                result = _rollback_exchange(ctx, started_a, append_record, exc)
                return result
        else:
            append_record("PHASE", name="COMMITTED")

        post_failed = []
        for step in group_b:
            append_record("POST", name=step.name, state="started")
            if step.done and step.done(ctx):
                append_record("POST", name=step.name, state="done", data=ctx.data)
            else:
                try:
                    step.do(ctx)
                    append_record("POST", name=step.name, state="done", data=ctx.data)
                except SimulatedCrash:
                    raise
                except Exception as e:
                    append_record("POST", name=step.name, state="failed", error=str(e))
                    post_failed.append(step.name)
            if crash_after == step.name:
                raise SimulatedCrash(f"Crash after {step.name}")

        if post_failed:
            return _post_failure(ctx, post_failed, group_b)
        return {"status": "success", "operation": kind, "op_id": op_id, "phase": "COMMITTED", "detail": "success", "failed_step": None, "exit_code": 0}

    finally:
        try:
            if kind == FILE_EXCHANGE_KIND:
                from core import file_exchange

                file_exchange.settle(sys_dir, terminal=result, admit=False)
        finally:
            if environment_lock is None:
                lock_handle.release()


def resume(
    sys_dir: Path | str, steps_for: Callable[[dict], list[Step]], *,
    now: Callable[[], str] = utc_now, lock_probe=None, crash_after: Optional[str] = None, environment_lock=None,
) -> dict:
    sys_dir = Path(sys_dir)
    op_id = _peek_op_id(sys_dir)

    from core import env_lock
    try:
        lock_handle = _operation_lock(sys_dir, op_id, lock_probe, environment_lock)
    except env_lock.EnvLockBusy as exc:
        return {"status": "failed", "operation": "unknown", "op_id": op_id, "phase": "unknown", "detail": str(exc), "failed_step": None, "exit_code": 11}

    try:
        records, active = _read_operation(sys_dir)
        if not active or active["phase"] == "ROLLED_BACK":
            raise JournalError("No active journal to resume")
        if active["phase"] == "COMMITTED" and not active["pending_post"]:
            raise JournalError("No active journal to resume")

        op_id = active["op_id"]
        kind = active["kind"]
        if kind == FILE_EXCHANGE_KIND:
            raise JournalError(f"Run {install_command(sys_dir, 'repair --rollback')} for an interrupted file exchange.")
        phase = active["phase"]
        paths_dict = active["paths"]

        jpath = journal_path(sys_dir)
        opening = _check_environment_opening(records, active, jpath, now)
        if opening is not None:
            return opening
        steps = steps_for(active)
        _verify_plan_identity(records, steps, op_id)

        ctx = OpContext(sys_dir, op_id, kind, {k: Path(v) for k, v in paths_dict.items()}, {}, active["intent"])
        seq = [0]
        for r in records:
            seq[0] = max(seq[0], r.get("seq", 0))
            if "data" in r and isinstance(r["data"], dict):
                ctx.data.update(r["data"])

        jpath = journal_path(sys_dir)
        _truncate_torn_tail(jpath)
        append_record = _append_record_fn(jpath, seq, now)
        _record_checkpoint(ctx, append_record)

        group_a = [s for s in steps if s.group == "A"]
        group_b = [s for s in steps if s.group == "B"]
        steps_state = active["steps"].copy()

        if phase in ("PLANNED", "STEPS_RUNNING"):
            started_a = []
            for step in group_a:
                state = steps_state.get(step.name)
                started_a.append(step)
                if state == "done" and kind != ENVIRONMENT_KIND:
                    continue

                append_record("STEP", name=step.name, state="started")
                steps_state[step.name] = "started"
                if step.done and step.done(ctx):
                    append_record("STEP", name=step.name, state="done", data=ctx.data)
                    steps_state[step.name] = "done"
                else:
                    try:
                        step.do(ctx)
                    except SimulatedCrash:
                        raise
                    except Exception as e:
                        append_record("STEP", name=step.name, state="failed", error=str(e))
                        steps_state[step.name] = "failed"
                        result = _do_rollback(ctx, started_a, append_record, steps_state)
                        if kind == ENVIRONMENT_KIND and result["phase"] == "ROLLED_BACK":
                            result["detail"] = str(e)
                        return result
                    append_record("STEP", name=step.name, state="done",
                                  data={} if kind == ENVIRONMENT_KIND else ctx.data)
                    steps_state[step.name] = "done"

                if crash_after == step.name:
                    raise SimulatedCrash(f"Crash after {step.name}")

            append_record("PHASE", name="COMMITTED")
            phase = "COMMITTED"

        if phase == "COMMITTED":
            post_failed = []
            for step in group_b:
                state = steps_state.get(step.name)
                if state == "done":
                    continue
                append_record("POST", name=step.name, state="started")
                if step.done and step.done(ctx):
                    append_record("POST", name=step.name, state="done", data=ctx.data)
                else:
                    try:
                        step.do(ctx)
                        append_record("POST", name=step.name, state="done", data=ctx.data)
                    except SimulatedCrash:
                        raise
                    except Exception as e:
                        append_record("POST", name=step.name, state="failed", error=str(e))
                        post_failed.append(step.name)
                if crash_after == step.name:
                    raise SimulatedCrash(f"Crash after {step.name}")
            if post_failed:
                return _post_failure(ctx, post_failed, group_b)
            return {"status": "success", "operation": kind, "op_id": op_id, "phase": "COMMITTED", "detail": "success", "failed_step": None, "exit_code": 0}

        if phase in ("ROLLING_BACK", "ROLLBACK_FAILED"):
            started_a = [s for s in group_a if s.name in steps_state]
            return _do_rollback(ctx, started_a, append_record, steps_state)

        return {"status": "failed", "operation": kind, "op_id": op_id, "phase": phase, "detail": f"unhandled phase: {phase}", "failed_step": None, "exit_code": 1}

    finally:
        if environment_lock is None:
            lock_handle.release()


def rollback(
    sys_dir: Path | str, steps_for: Callable[[dict], list[Step]], *,
    now: Callable[[], str] = utc_now, lock_probe=None, crash_after: Optional[str] = None, environment_lock=None,
) -> dict:
    sys_dir = Path(sys_dir)
    op_id = _peek_op_id(sys_dir)

    from core import env_lock
    try:
        lock_handle = _operation_lock(sys_dir, op_id, lock_probe, environment_lock)
    except env_lock.EnvLockBusy as exc:
        return {"status": "failed", "operation": "unknown", "op_id": op_id, "phase": "unknown", "detail": str(exc), "failed_step": None, "exit_code": 11}

    kind = result = None
    try:
        records, active = _read_operation(sys_dir)
        if not active or active["phase"] == "ROLLED_BACK":
            raise JournalError("No active journal to rollback")
        if active["phase"] == "COMMITTED":
            command = recovery_command(active, sys_dir) if active["pending_post"] else install_command(sys_dir, "doctor")
            raise JournalError(f"Cannot rollback a COMMITTED operation. Run {command}.")

        op_id = active["op_id"]
        kind = active["kind"]
        paths_dict = active["paths"]

        jpath = journal_path(sys_dir)
        opening = _check_environment_opening(records, active, jpath, now)
        if opening is not None:
            return opening
        steps = steps_for(active)
        _verify_plan_identity(records, steps, op_id)

        ctx = OpContext(sys_dir, op_id, kind, {k: Path(v) for k, v in paths_dict.items()}, {}, active["intent"])
        seq = [0]
        for r in records:
            seq[0] = max(seq[0], r.get("seq", 0))
            if "data" in r and isinstance(r["data"], dict):
                ctx.data.update(r["data"])

        jpath = journal_path(sys_dir)
        _truncate_torn_tail(jpath)
        append_record = _append_record_fn(jpath, seq, now)
        _record_checkpoint(ctx, append_record)

        group_a = [s for s in steps if s.group == "A"]
        steps_state = active["steps"].copy()
        started_a = [s for s in group_a if s.name in steps_state]
        result = _do_rollback(ctx, started_a, append_record, steps_state)
        return result
    finally:
        try:
            if kind == FILE_EXCHANGE_KIND:
                from core import file_exchange

                file_exchange.settle(sys_dir, terminal=result)
        finally:
            if environment_lock is None:
                lock_handle.release()


if __name__ == "__main__":
    # Reserved exit codes also prove that the interpreter started and read this script.
    state, journal = journal_state(sys.argv[1])
    if isinstance(journal, JournalDamaged):
        sys.exit(83)
    if isinstance(journal, JournalInvalidRecords):
        sys.exit(84)
    if isinstance(journal, JournalUnreadable):
        sys.exit(82)
    if state != "pending" or not isinstance(journal, dict):
        sys.exit(80)
    if recovery_verb(journal) == "repair --resume":
        sys.exit(85)
    sys.exit(86 if journal["kind"] == FILE_EXCHANGE_KIND else 81)
