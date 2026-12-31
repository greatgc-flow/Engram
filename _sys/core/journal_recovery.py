"""Explicit recovery of a journal with no readable phase."""

import datetime
import json
import os
from pathlib import Path
import sys

from core import backups, doctor, env_lock, env_ops, file_exchange
from core.apps_inventory_scan import plain_absolute


def _command(sys_dir: Path, verb: str, executable: Path | None = None) -> str:
    executable = executable or Path(sys.executable).resolve()
    if executable == sys_dir / "env/python/python.exe":
        return env_ops.install_command(sys_dir, verb)
    return f'"{executable}" -B -X utf8 "{sys_dir / "core" / "dispatcher.py"}" {verb}'


def _move_steps(moves: list[tuple[Path, Path]]) -> list[str]:
    """Print exact renames, stopping on the first failure and retaining an occupied destination."""
    def literal(path: Path | str) -> str:
        return "'" + str(path).replace("'", "''") + "'"

    commands = []
    for source, target in moves:
        plain_absolute(source)
        plain_absolute(target)
        entry = "Directory" if source.is_dir() else "File"
        parent = f"[IO.Directory]::CreateDirectory({literal(target.parent)}).FullName"
        destination = f"[IO.Path]::Combine({parent}, {literal(target.name)})"
        commands.append(f"[IO.{entry}]::Move({literal(source)}, {destination})")
    return [*(f"  {source} -> {target}" for source, target in moves),
            "& { $ErrorActionPreference = 'Stop'; " + "; ".join(commands) + " }"]


def _unfinished(sys_dir: Path, kept: Path) -> tuple[list[str], Path | None]:
    """Collect independent on-disk recovery evidence, regardless of journal records."""
    findings: list[str] = []
    reserved: set[Path] = set()
    executable = Path(sys.executable).resolve()

    def show(moves: list[tuple[Path, Path]]) -> None:
        nonlocal executable
        for source, target in moves:
            if executable.is_relative_to(source):
                executable = target / executable.relative_to(source)
        findings.extend(_move_steps(moves))

    def holding(path: Path) -> Path:
        destination = kept / path.name
        while os.path.lexists(destination) or destination in reserved:
            destination = destination.with_name(destination.name + ".kept")
        reserved.add(destination)
        return destination

    def entries(home: Path) -> list[Path]:
        plain_absolute(home)
        return sorted(home.iterdir()) if home.is_dir() else [home] if os.path.lexists(home) else []

    exchange = file_exchange._work_home(sys_dir)
    blocked = exchange.with_name(f"{exchange.name}-unmapped")

    def unmapped(work: Path) -> list[str]:
        return [f"Exchange work at {work} has no surviving destination map. "
                "The state of the live files cannot be determined. "
                "Restore this installation from its full copy or set it up in a new folder."]

    if os.path.lexists(blocked):
        return unmapped(exchange), None

    scan = backups.scan(sys_dir)
    for ref in scan.valid:
        if ref.meta["state"] != "pending":
            continue
        payload = ref.path / backups.PAYLOAD
        source_file = ref.meta.get("source_file")
        source = ref.meta.get("source_path") or source_file
        moves: list[tuple[Path, Path]] = []
        if source:
            live = Path(source)
            if not live.is_absolute() or not live.is_relative_to(sys_dir.parent) or ".." in live.parts:
                findings.append(f"Verify the original location of {ref.path}; its marker names {live}.")
                continue
            plain_absolute(live)
            if source_file:
                payload /= live.name
            if os.path.lexists(payload):
                if ref.meta.get("source_identity") not in (None, backups._identity(payload)):
                    findings.append(f"Verify the original for {live}; the payload identity differs at {payload}.")
                    continue
                if os.path.lexists(live):
                    moves.append((live, holding(live)))
                moves.append((payload, live))
            elif not (live.is_file() if source_file else backups.original_in_place(ref)):
                findings.append(f"Locate the original for {live}; its pending payload is missing at {payload}.")
                continue
        moves.append((ref.path, holding(ref.path)))
        show(moves)

    for path in scan.invalid:
        findings.append(f"Verify the ownership and original location recorded by {path / backups.MARKER}.")

    for work in entries(exchange):
        moves = []
        intent_path = work / file_exchange.RECOVERY_INTENT
        if intent_path.is_file():
            intent = json.loads(plain_absolute(intent_path).read_text(encoding="utf-8"))
            rows = [*intent["files"], intent["record"]]
            paths = [sys_dir / row["path"] for row in rows]
            file_exchange.validate_paths(sys_dir, paths)
            for i, (live, row) in enumerate(zip(paths, rows)):
                current = file_exchange.digest(live)
                if current == row["before"]:
                    continue
                original = work / (f"before-{i}" if i < len(rows) - 1 else "record-before")
                if (current not in (None, row["after"])
                        or file_exchange.digest(original) != row["before"]):
                    findings.append(f"Verify the original for {live} against the retained files at {work}.")
                    break
                if current is not None:
                    moves.append((live, holding(live)))
                if row["before"] is not None:
                    moves.append((original, live))
            else:
                show([*moves, (work, holding(work))])
        else:
            # Keep the refusal even if someone moves the exchange work by hand.
            plain_absolute(blocked).mkdir(exist_ok=True)
            return unmapped(work), None

    env = sys_dir / "env"
    for original in backups.find_legacy_candidates(sys_dir):
        live = original.with_name(original.name.removesuffix("_old"))
        if not os.path.lexists(live):
            show([(original, live)])
    for stage in (env / "python.new", *sorted(env.glob("*_v*_tmp"))):
        if os.path.lexists(stage):
            show([(stage, holding(stage))])
    for home in (sys_dir / "data/state/env-op", sys_dir / "data/temp/env-op"):
        for work in entries(home):
            show([(work, holding(work))])
    return findings, executable


def _inspect_and_archive(sys_dir: Path, *, confirmed: bool) -> tuple[int, str]:
    journal = env_ops.journal_path(sys_dir)
    contents = env_ops._read_journal_bytes(journal)
    inspect = _command(sys_dir, "repair --archive-journal")
    doctor_command = _command(sys_dir, "doctor")
    if contents is None:
        return 14, f"No damaged journal at {journal}. Run {doctor_command}."
    info = journal.stat()
    records, _ = env_ops._scan_journal(contents)
    if any(r.get("event") == "PHASE" and r.get("name") in env_ops.PHASES for r in records):
        state, operation = env_ops.journal_state(sys_dir)
        if isinstance(operation, env_ops.JournalUnreadable):
            return 14, str(operation)
        step = (_command(sys_dir, env_ops.recovery_verb(operation))
                if state == "pending" and isinstance(operation, dict) else doctor_command)
        return 14, f"Journal {journal} has a valid phase. Run {step}."

    written = datetime.datetime.fromtimestamp(info.st_mtime, datetime.timezone.utc)
    archive = journal.parent / f"journal-recovery-{written:%Y%m%d}-{info.st_ino:x}"
    checks = [doctor.check_python(sys_dir), doctor.check_env_manifest(sys_dir), *doctor.check_venv(sys_dir)]
    summary = "\n".join([
        f"Journal: {journal}",
        f"Last modified (UTC): {written.isoformat()}",
        "Last readable records: " + (", ".join(
            f"{r.get('ts', '?')} {r.get('event', '?')} {r.get('name', '')}".rstrip() for r in records[-3:]
        ) or "none"),
        "Consistency checks:",
        *(f"  {check['name']}: {check['level']} — {check['detail']}" for check in checks),
    ])
    findings, executable = _unfinished(sys_dir, archive / "kept")
    if executable is None:
        return 14, "\n".join([summary, *findings])
    if findings:
        return (14 if confirmed else 0), "\n".join([
            summary, "Unfinished recovery work keeps the journal in place.",
            "Use the move commands below in PowerShell, in order. They fail if the destination is occupied.",
            *findings, "After recovery, run this command in Command Prompt.",
            _command(sys_dir, "repair --archive-journal --yes", executable),
        ])
    if not confirmed:
        return 0, f"{summary}\nTo move the journal unchanged into {archive}, run:\n{inspect} --yes"

    latest = journal.stat()
    if (env_ops._read_journal_bytes(journal) != contents
            or (latest.st_ino, latest.st_mtime_ns) != (info.st_ino, info.st_mtime_ns)):
        return 14, f"The journal changed during inspection. Run:\n{inspect}"
    plain_absolute(archive).mkdir(exist_ok=True)
    saved = archive / journal.name
    if saved.exists():
        return 14, f"Recovery journal already exists at {saved}. Keep both copies and retry after moving that file."
    journal.rename(saved)
    kept = archive / "kept"
    return 0, f"{summary}\nKept originals: {saved}" + (f", {kept}" if kept.exists() else "") + f"\nRun {doctor_command}."


def archive_journal(sys_dir: Path, *, confirmed: bool) -> dict:
    try:
        with env_lock.guard(sys_dir, env_ops.new_op_id("archive-journal"), settle_exchange=False):
            code, detail = _inspect_and_archive(sys_dir, confirmed=confirmed)
    except env_ops.JournalUnreadable as exc:
        code, detail = 14, str(exc)
    except (KeyError, OSError, TypeError, ValueError, env_lock.EnvLockBusy) as exc:
        code, detail = 14, (f"{exc}\nClear the reported obstruction, then run:\n"
                            f"{_command(sys_dir, 'repair --archive-journal')}")
    print(detail)
    return {"status": "success" if code == 0 else "failed", "operation": "repair", "detail": detail,
            "exit_code": code, "quiet": True}
