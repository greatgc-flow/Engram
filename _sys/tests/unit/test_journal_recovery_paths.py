"""Follow recovery instructions through the Windows entry points."""

import re
import shutil
import subprocess
import sys

import pytest

from test_journal_gates_and_verbs import REPO_ROOT, _run, run_engram
from pycopy import copy_python
from _sys.core.env_ops import _encode_record, journal_blocks, journal_path
from core import backups, file_exchange
from core.env_ops import SimulatedCrash

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows entry points")


def break_python(executable):
    copy_python(executable)
    for path in executable.parent.glob("python*._pth"):
        path.write_text("missing-stdlib\n", encoding="ascii")
    executable.with_suffix("._pth").write_text("missing-stdlib\n", encoding="ascii")


@pytest.fixture
def installation(tmp_path, request, monkeypatch):
    monkeypatch.setenv("TEMP", str(tmp_path))
    root = tmp_path / getattr(request, "param", "test & install!")
    system = root / "_sys"
    source = REPO_ROOT / "_sys"
    for name in ("core", "defaults", "config", "checks"):
        shutil.copytree(source / name, system / name, ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("start.bat", "dispatch.json", "env.json"):
        if (source / name).exists():
            shutil.copy2(source / name, system / name)
    shutil.copy2(REPO_ROOT / "engram.cmd", root)
    # Let bootstrap reach declaration validation without starting any downloads.
    (system / "runtimes.json").write_text("{}", encoding="utf-8")
    journal_path(system).parent.mkdir(parents=True)
    return root, system


def records(*entries):
    return b"".join(_encode_record(i, "2026-01-01T00:00:00Z", event, **fields)
                    for i, (event, fields) in enumerate(entries, 1))


def phase(name, **fields):
    return "PHASE", {"name": name, **fields}


def follow(root, process, command):
    output = process.stdout + process.stderr
    match = re.search(r'("[^"\r\n]+\\dispatch\.bat" ' + re.escape(command) + r")(?=[.\s]|$)", output)
    assert match, output
    return run_printed(match[1], root)


@pytest.mark.parametrize("damage", [b"", records(("PATHS", {"paths": {}})) + b'{"seq":'])
def test_damaged_journal_preview_confirm_and_doctor(installation, damage):
    root, system = installation
    copy_python(system / "env/python/python.exe")
    journal = journal_path(system)
    journal.write_bytes(damage)
    refusal = run_engram(root, "tidy", "--dry-run")
    assert refusal.returncode == 14
    preview = follow(root, refusal, "repair --archive-journal")
    assert preview.returncode == 0 and "Last readable records" in preview.stdout
    assert journal.read_bytes() == damage
    confirmed = follow(root, preview, "repair --archive-journal --yes")
    assert confirmed.returncode == 0, confirmed.stdout + confirmed.stderr
    archived, = journal.parent.glob("journal-recovery-*/env-op.journal.jsonl")
    assert archived.read_bytes() == damage and not journal.exists()
    doctor = follow(root, confirmed, "doctor")
    assert "no interrupted environment operation" in doctor.stdout


def run_printed(command, cwd):
    return subprocess.run(f'cmd.exe /d /v:off /c "{command}"', cwd=cwd,
                          capture_output=True, text=True, timeout=30)


def recovery_moves(output, cwd):
    commands = [line for line in output.splitlines()
                if line.startswith("& { $ErrorActionPreference")]
    assert commands, output
    for command in commands:
        result = subprocess.run(["powershell.exe", "-NoProfile", "-Command", command], cwd=cwd,
                                capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("kind", ["venv", "python", "legacy-old"])
def test_pending_original_survives_tidy_and_must_be_restored(installation, kind):
    root, system = installation
    copy_python(system / "env/python/python.exe")
    if kind == "python":
        copy_python(system / "env/apps-python/python.exe")
    live = system / "env" / kind
    live.mkdir(exist_ok=True)
    (live / "original").write_bytes(b"original")
    ref = backups.create(system, kind, live, reason="test", op_id="lost", label="original",
                         now="2020-01-01T00:00:00Z")
    journal_path(system).write_bytes(b'{"torn":')
    archive = ("repair", "--archive-journal", "--yes")
    blocked = run_engram(root, *archive)
    assert blocked.returncode == 14 and str(live) in blocked.stdout
    tidy = ("tidy", "--apply", "--yes", "--only", "backups", "--max-size-gb", "0")
    for _ in range(2):
        assert run_engram(root, *tidy).returncode == 14
        assert (ref.path / "payload/original").read_bytes() == b"original"
    recovery_moves(blocked.stdout, root)
    assert run_engram(root, *archive).returncode == 0
    for _ in range(2):
        assert run_engram(root, *tidy).returncode == 0
        assert (live / "original").read_bytes() == b"original"


def test_pending_file_backup_restores_its_original_location(installation, monkeypatch):
    root, system = installation
    copy_python(system / "env/python/python.exe")
    original = root / "original.txt"
    original.write_bytes(b"original")

    def interrupt(*args, **kwargs):
        raise SimulatedCrash

    monkeypatch.setattr(backups, "commit", interrupt)
    with pytest.raises(SimulatedCrash):
        backups.create_file(system, "core-update", original, reason="test", op_id="lost", label="original")
    journal_path(system).write_bytes(b"")
    archive = ("repair", "--archive-journal", "--yes")
    refused = run_engram(root, *archive)
    assert refused.returncode == 14 and str(original) in refused.stdout
    recovery_moves(refused.stdout, root)
    assert original.read_bytes() == b"original"
    assert run_engram(root, *archive).returncode == 0


@pytest.mark.parametrize("relative", ["data/temp/env-op/example",
                                      "data/state/env-op", "env/python.new"])
def test_unfinished_work_must_be_moved_before_archiving(installation, relative):
    root, system = installation
    copy_python(system / "env/python/python.exe")
    journal = journal_path(system)
    journal.write_bytes(b"")
    original = system / relative / "original"
    original.parent.mkdir(parents=True)
    original.write_bytes(b"original")
    refusal = run_engram(root, "repair", "--archive-journal", "--yes")
    assert refusal.returncode == 14 and str(original.parent) in refusal.stdout
    assert journal.exists() and original.read_bytes() == b"original"
    assert run_engram(root, "tidy", "--dry-run").returncode == 14
    recovery_moves(refusal.stdout, root)
    confirmed = run_engram(root, "repair", "--archive-journal", "--yes")
    assert confirmed.returncode == 0 and not journal.exists(), confirmed.stdout
    saved, = journal.parent.glob("journal-recovery-*/kept/**/original")
    assert saved.read_bytes() == b"original"
    assert "no interrupted environment operation" in follow(root, confirmed, "doctor").stdout


def interrupt_exchange_before_record(system):
    live = system / "data/state/live.txt"
    record = live.with_name("record.txt")
    prepared = live.with_name("prepared.txt")
    live.write_bytes(b"original")
    prepared.write_bytes(b"replacement")
    record.write_bytes(b"old revision")

    def interrupt():
        raise SimulatedCrash

    with pytest.raises(SimulatedCrash):
        file_exchange.execute(
            system, [file_exchange.Change(live, file_exchange.digest(live), prepared,
                                          file_exchange.digest(prepared))],
            record, b"old revision", b"new revision", verify=interrupt,
        )
    assert live.read_bytes() == b"replacement" and record.read_bytes() == b"old revision"
    journal_path(system).write_bytes(b'{"torn":')
    work, = file_exchange._work_home(system).iterdir()
    return live, record, work


def test_unmapped_exchange_stays_blocked_after_work_is_moved(installation, tmp_path):
    root, system = installation
    copy_python(system / "env/python/python.exe")
    live, record, work = interrupt_exchange_before_record(system)
    (work / file_exchange.RECOVERY_INTENT).unlink()
    other = tmp_path / "other"
    shutil.copytree(root, other)
    start = system / "start.bat"
    refused = _run(start, ["no-such-target"], other)
    assert refused.returncode == 14
    preview = follow(other, refused, "repair --archive-journal")
    assert str(work) in preview.stdout
    assert "state of the live files cannot be determined" in preview.stdout
    assert "full copy" in preview.stdout and "new folder" in preview.stdout
    assert " -> " not in preview.stdout and "--archive-journal --yes" not in preview.stdout

    archive = ("repair", "--archive-journal", "--yes")
    moved = tmp_path / "retained-work"
    for payload in work.iterdir():
        moved.mkdir(exist_ok=True)
        payload.rename(moved / payload.name)
    assert run_engram(root, *archive).returncode == 14
    work.parent.rename(tmp_path / "retained-exchange")
    assert run_engram(root, *archive).returncode == 14
    assert journal_path(system).read_bytes() == b'{"torn":'
    assert _run(start, ["no-such-target"], other).returncode == 14
    assert live.read_bytes() == b"replacement" and record.read_bytes() == b"old revision"
    assert (moved / "before-0").read_bytes() == b"original"


def test_mapped_exchange_restores_live_paths_without_journal_records(installation):
    root, system = installation
    copy_python(system / "env/python/python.exe")
    live, record, _ = interrupt_exchange_before_record(system)
    archive = ("repair", "--archive-journal", "--yes")
    refused = run_engram(root, *archive)
    assert refused.returncode == 14 and str(live) in refused.stdout
    recovery_moves(refused.stdout, root)
    assert run_engram(root, *archive).returncode == 0
    assert live.read_bytes() == b"original" and record.read_bytes() == b"old revision"


@pytest.mark.parametrize("broken", [False, True])
def test_no_python_step_uses_the_new_installation(installation, tmp_path, broken):
    root, system = installation
    journal = journal_path(system)
    journal.write_bytes(b"")
    if broken:
        break_python(system / "env/python/python.exe")
    fresh_root = tmp_path / "fresh install"
    copy_python(fresh_root / "_sys/env/python/python.exe")
    for script, args in ((root / "engram.cmd", ["repair", "--archive-journal"]),
                         (system / "core/bootstrap.bat", ["--skip-update"]),
                         (system / "core/dispatch.bat", ["repair", "--archive-journal"]),
                         (system / "start.bat", ["no-such-target"])):
        refusal = _run(script, args, root)
        output = refusal.stdout + refusal.stderr
        assert refusal.returncode == 14 and "new folder" in output, output
        if script != system / "start.bat":
            assert "Fatal Python error" not in output
        match = re.search(r'(?m)^\s*("_sys\\env\\python\\python.exe".*repair --inspect-journal)\s*$', output)
        assert match and journal.exists(), output
        if script == root / "engram.cmd":
            # Use cmd so the printed relative executable and quoted target are interpreted as printed.
            preview = subprocess.run(f'cmd.exe /d /c "{match[1]}"', cwd=fresh_root,
                                     capture_output=True, text=True, timeout=30)
            assert preview.returncode == 0 and "Last readable records" in preview.stdout, preview.stderr
    confirmation = next(line for line in preview.stdout.splitlines() if line.endswith("repair --archive-journal --yes"))
    confirmed = subprocess.run(f'cmd.exe /d /c "{confirmation}"', cwd=fresh_root,
                               capture_output=True, text=True, timeout=30)
    assert confirmed.returncode == 0 and not journal.exists(), confirmed.stdout + confirmed.stderr
    doctor = next(line for line in confirmed.stdout.splitlines() if line.startswith("Run ") and line.endswith(" doctor."))
    checked = subprocess.run(f'cmd.exe /d /c "{doctor[4:-1]}"', cwd=fresh_root,
                             capture_output=True, text=True, timeout=30)
    assert "no interrupted environment operation" in checked.stdout, checked.stdout + checked.stderr


def test_no_python_printed_follow_up_uses_external_interpreter(installation, tmp_path):
    root, system = installation
    journal = journal_path(system)
    journal.write_bytes(records(phase("PLANNED", op_id="example", kind="repair")))
    fresh = tmp_path / "fresh"
    exe = fresh / "_sys/env/python/python.exe"
    copy_python(exe)
    refused = run_engram(root, "repair", "--inspect-journal")
    inspect = next(line for line in refused.stdout.splitlines() if line.endswith("repair --inspect-journal"))
    preview = run_printed(inspect, fresh)
    rollback = next(line.split("Run ", 1)[1][:-1] for line in preview.stdout.splitlines()
                    if line.endswith("repair --rollback."))
    assert str(exe) in rollback and str(system) in rollback
    assert run_printed(rollback, fresh).returncode == 0
    assert journal_blocks(system) is None


def test_follow_up_works_after_moving_the_only_usable_python(installation):
    root, system = installation
    copy_python(system / "env/python.new/python.exe")
    journal = journal_path(system)
    journal.write_bytes(b"")
    blocked = run_engram(root, "repair", "--archive-journal", "--yes")
    assert blocked.returncode == 14
    recovery_moves(blocked.stdout, root)
    command = next(line for line in blocked.stdout.splitlines() if line.endswith("repair --archive-journal --yes"))
    archived = run_printed(command, root)
    assert archived.returncode == 0 and not journal.exists(), archived.stdout + archived.stderr
    doctor = next(line[4:-1] for line in archived.stdout.splitlines() if line.startswith("Run "))
    assert "no interrupted environment operation" in run_printed(doctor, root).stdout


@pytest.mark.parametrize("broken_primary", [True, False])
def test_shared_selector_works_for_repair_and_ended_bootstrap(installation, broken_primary):
    root, system = installation
    copy_python(system / "env/python.new/python.exe")
    primary = system / "env/python/python.exe"
    if broken_primary:
        break_python(primary)
    journal = journal_path(system)
    journal.write_bytes(records(phase("PLANNED", op_id="example", kind="repair"), phase("STEPS_RUNNING")))
    refused = run_engram(root, "tidy", "--dry-run")
    assert refused.returncode == 14, refused.stdout
    recovered = follow(root, refused, "repair --rollback")
    assert recovered.returncode == 0, recovered.stdout + recovered.stderr
    assert journal_blocks(system) is None
    if broken_primary:
        return
    bootstrap = _run(system / "core/bootstrap.bat", ["--skip-update"], root)
    assert bootstrap.returncode == 1 and "Invalid or missing Python declaration" in bootstrap.stdout
    assert not primary.exists()


def test_start_prints_resume_for_committed_posts(installation):
    root, system = installation
    copy_python(system / "env/python/python.exe")
    journal_path(system).write_bytes(records(
        phase("PLANNED", op_id="example", kind="repair"),
        ("DATA", {"data": {"spec": [{"name": "adopt-manifest", "kind": "manifest", "group": "B"}]}}),
        ("POSTS", {"names": ["adopt-manifest"]}),
        phase("COMMITTED"),
    ))
    refusal = _run(system / "start.bat", ["no-such-target"], root)
    assert refusal.returncode == 14, refusal.stdout + refusal.stderr
    rollback = run_engram(root, "repair", "--rollback")
    assert rollback.returncode and 'dispatch.bat" repair --resume' in rollback.stdout
    resumed = follow(root, refusal, "repair --resume")
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    assert journal_blocks(system) is None
    assert _run(system / "start.bat", ["no-such-target"], root).returncode == 2


def test_locked_and_valid_journals_keep_their_normal_recovery_path(installation):
    import msvcrt

    root, system = installation
    copy_python(system / "env/python/python.exe")
    journal = journal_path(system)
    original = records(phase("PLANNED", op_id="example", kind="repair"), phase("STEPS_RUNNING"))
    journal.write_bytes(original)
    with journal.open("r+b") as stream:
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        locked = run_engram(root, "repair", "--archive-journal", "--yes")
        assert locked.returncode and "close" in locked.stdout.lower()
        assert "--archive-journal" not in locked.stdout
    refused = run_engram(root, "repair", "--archive-journal", "--yes")
    assert refused.returncode == 14 and journal.read_bytes() == original
    assert follow(root, refused, "repair --rollback").returncode == 0
    assert journal_blocks(system) is None


@pytest.mark.parametrize("installation", ["literal %ENGRAM_BATCH_TRAP%"], indirect=True)
def test_selector_preserves_literal_percent_in_installation_path(installation):
    import os

    root, system = installation
    copy_python(system / "env/python.new/python.exe")
    journal = journal_path(system)
    journal.write_bytes(records(phase("PLANNED", op_id="example", kind="repair"), phase("STEPS_RUNNING")))
    env = dict(os.environ, ENGRAM_BATCH_TRAP="expanded-to-the-wrong-directory")
    refused = subprocess.run(r'cmd.exe /d /c .\engram.cmd tidy --dry-run', cwd=root, env=env,
                             capture_output=True, text=True, timeout=30)
    assert refused.returncode == 14 and 'dispatch.bat" repair --rollback' in refused.stdout, refused.stderr
    recovered = subprocess.run(r'cmd.exe /d /c .\engram.cmd repair --rollback', cwd=root, env=env,
                               capture_output=True, text=True, timeout=30)
    assert recovered.returncode == 0, recovered.stdout + recovered.stderr
    assert journal_blocks(system) is None


@pytest.mark.parametrize("entry, args", [
    ("engram.cmd", ["tidy", "--dry-run"]),
    ("_sys/core/bootstrap.bat", ["--skip-update"]),
    ("_sys/core/dispatch.bat", ["repair", "--archive-journal"]),
])
def test_refuses_when_the_journal_verifier_is_missing(installation, entry, args):
    root, system = installation
    copy_python(system / "env/python/python.exe")
    journal = journal_path(system)
    journal.write_bytes(b"")
    helpers = [system / "core" / name for name in ("journal_runtime.bat", "journal_recovery.py")]
    for helper in helpers:
        helper.unlink()
    result = _run(root / entry, args, root)
    output = result.stdout + result.stderr
    assert result.returncode == 14 and "same Engram release" in output, output
    assert all(helper.name in output for helper in helpers) and "is not recognized" not in output, output
    assert journal.read_bytes() == b""

    for helper in helpers:
        shutil.copy2(REPO_ROOT / "_sys/core" / helper.name, helper)
    preview = run_engram(root, "repair", "--archive-journal")
    assert preview.returncode == 0 and "Last readable records" in preview.stdout, preview.stdout + preview.stderr


@pytest.mark.parametrize("ended", [False, True])
@pytest.mark.parametrize("extension", ["py", "cmd"])
@pytest.mark.parametrize("code", [0, 1, 75, 193])
def test_start_preserves_child_streams_and_exit(installation, ended, extension, code):
    root, system = installation
    copy_python(system / "env/python/python.exe")
    if ended:
        journal_path(system).write_bytes(records(phase("COMMITTED", kind="repair")))
    app = root / f"example.{extension}"
    source = (f"import sys\nprint('example output')\nprint('example diagnostic', file=sys.stderr)\nsys.exit({code})\n"
              if extension == "py" else
              f"@echo off\necho example output\n1>&2 echo example diagnostic\nexit /b {code}\n")
    app.write_text(source, encoding="utf-8")
    launched = _run(system / "start.bat", [str(app)], root)
    assert launched.returncode == code, launched.stdout + launched.stderr
    assert "example output" in launched.stdout and "example output" not in launched.stderr
    assert launched.stderr == "example diagnostic\n" and "example diagnostic" not in launched.stdout


def test_start_instructions_target_the_refusing_installation(installation, tmp_path):
    root, system = installation
    copy_python(system / "env/python/python.exe")
    journal_path(system).write_bytes(b"")
    other = tmp_path / "other"
    shutil.copytree(root, other)
    refused = _run(system / "start.bat", ["no-such-target"], other)
    assert refused.returncode == 14
    inspect = next((line.removeprefix("Run ").removesuffix(" to inspect recovery options.")
                    for line in (refused.stdout + refused.stderr).splitlines()
                    if line.startswith("Run ") and "--archive-journal" in line), "")
    assert str(system) in inspect
    preview = run_printed(inspect, other)
    confirm = next(line for line in preview.stdout.splitlines() if line.endswith("--archive-journal --yes"))
    archived = run_printed(confirm, other)
    assert archived.returncode == 0 and not journal_path(system).exists(), archived.stdout + archived.stderr
    assert journal_path(other / "_sys").read_bytes() == b""
    doctor = next(line[4:-1] for line in archived.stdout.splitlines() if line.startswith("Run "))
    assert str(system) in doctor
    assert "no interrupted environment operation" in run_printed(doctor, other).stdout


def test_doctor_uses_working_selected_python(installation):
    root, system = installation
    break_python(system / "env/python/python.exe")
    copy_python(system / "env/python.new/python.exe")
    journal_path(system).write_bytes(records(phase("PLANNED", op_id="example", kind="repair")))
    result = run_engram(root, "doctor")
    assert "environment operation" in result.stdout and "Fatal Python error" not in result.stderr


def test_open_with_ended_journal_starts_only_the_dispatcher(installation):
    root, system = installation
    copy_python(system / "env/python/python.exe")
    journal_path(system).write_bytes(records(phase("COMMITTED", kind="repair")))
    probe_marker = system / "core/separate-probe"
    verifier = system / "core/env_ops.py"
    source = verifier.read_text(encoding="utf-8")
    verifier.write_text(source.replace('if __name__ == "__main__":\n',
                                       'if __name__ == "__main__":\n'
                                       '    Path(__file__).with_name("separate-probe").touch()\n'),
                        encoding="utf-8")
    result = run_engram(root, "open", "no-such-target")
    assert result.returncode == 2 and "Path not found" in result.stdout
    assert not probe_marker.exists()
