"""Legacy backup producers write into the backup registry (design section 8.2): move, never delete."""
import json
from pathlib import Path

import pytest

from core import backups, provisioner as pv
from _sys.core import layout_migration as lm


def _registered(sys_dir, kind):
    return [r for r in backups.scan(sys_dir).valid if r.kind == kind]


# ---- backups.create_file ------------------------------------------------------------------------

def test_create_file_moves_the_file_into_a_committed_registry_entry(tmp_path):
    sys_dir = tmp_path / "_sys"
    src = tmp_path / "Engram.exe.old"
    src.write_bytes(b"EXE")
    ref = backups.create_file(sys_dir, "core-update", src, reason="r", op_id="o", label="x")
    assert not src.exists()
    assert (ref.path / backups.PAYLOAD / "Engram.exe.old").read_bytes() == b"EXE"
    assert backups.scan(sys_dir).valid[0].meta["state"] == "committed"


def test_create_file_copy_keeps_the_original(tmp_path):
    sys_dir = tmp_path / "_sys"
    src = tmp_path / "a.json"
    src.write_text("{}")
    ref = backups.create_file(sys_dir, "state", src, reason="r", op_id="o", label="a", copy=True)
    assert src.read_text() == "{}"
    assert (ref.path / backups.PAYLOAD / "a.json").read_text() == "{}"


def test_create_file_rejects_missing_source_and_bad_kind(tmp_path):
    with pytest.raises(FileNotFoundError):
        backups.create_file(tmp_path, "state", tmp_path / "nope", reason="r", op_id="o", label="a")
    f = tmp_path / "f"
    f.write_text("x")
    with pytest.raises(ValueError):
        backups.create_file(tmp_path, "bogus", f, reason="r", op_id="o", label="a")
    assert f.exists()


# ---- provisioner._install_atomic ----------------------------------------------------------------------

@pytest.fixture
def install_env(tmp_path, monkeypatch):
    sys_dir = tmp_path / "_sys"
    target_root = sys_dir / "tools"
    target_root.mkdir(parents=True)
    active = target_root / "tool"
    active.mkdir()
    (active / "bin.exe").write_text("old_content")
    monkeypatch.setattr(pv, "_secure_download", lambda url, dest: dest.write_text("new"))
    monkeypatch.setattr(pv, "_hash_file", lambda path, algo: "h")
    monkeypatch.setattr(pv, "_run_canary", lambda tmp_dir, canary: (True, "v"))
    cfg = {"url": "https://example.com/tool.zip", "version": "2.0.0",
           "install_mechanism": "exe_tool", "bin": "bin.exe"}
    return sys_dir, target_root, active, cfg


def test_install_atomic_registers_the_replaced_dir(install_env):
    sys_dir, target_root, active, cfg = install_env
    res = pv._install_atomic("tool", cfg, active / ".m.json", target_root, sys_dir)
    assert res["status"] == "success"
    assert not (target_root / "tool_old").exists()
    refs = _registered(sys_dir, "legacy-old")
    assert len(refs) == 1 and refs[0].meta["state"] == "committed"
    assert (refs[0].path / backups.PAYLOAD / "bin.exe").read_text() == "old_content"
    assert (active / "bin.exe").exists()


def test_install_atomic_leaves_a_preexisting_legacy_old_dir_alone(install_env):
    sys_dir, target_root, active, cfg = install_env
    legacy = target_root / "tool_old"
    legacy.mkdir()
    (legacy / "keep.txt").write_text("k")
    pv._install_atomic("tool", cfg, active / ".m.json", target_root, sys_dir)
    assert (legacy / "keep.txt").read_text() == "k"


def test_install_atomic_registration_failure_leaves_original_intact(install_env, monkeypatch):
    sys_dir, target_root, active, cfg = install_env

    def boom(*a, **k):
        raise OSError(5, "locked")

    monkeypatch.setattr(backups, "create", boom)
    res = pv._install_atomic("tool", cfg, active / ".m.json", target_root, sys_dir)
    assert res["status"] == "in_use_retry_at_session_boundary"
    assert (active / "bin.exe").read_text() == "old_content"


def test_install_atomic_swap_failure_restores_from_the_registry(install_env, monkeypatch):
    sys_dir, target_root, active, cfg = install_env
    real = pv._safe_rename

    def flaky(src, dst, *a, **k):
        if src.name.endswith("_tmp"):
            raise OSError(5, "swap locked")
        return real(src, dst, *a, **k)

    monkeypatch.setattr(pv, "_safe_rename", flaky)
    res = pv._install_atomic("tool", cfg, active / ".m.json", target_root, sys_dir)
    assert res["status"] == "in_use_retry_at_session_boundary"
    assert (active / "bin.exe").read_text() == "old_content"
    refs = _registered(sys_dir, "legacy-old")
    assert [r.meta["state"] for r in refs] == ["restored"]


@pytest.mark.parametrize("retained_in", ["stage", "backup"])
def test_install_atomic_retry_reports_retained_settings(install_env, retained_in):
    sys_dir, target_root, active, cfg = install_env
    cfg["preserve_paths"] = ["data"]
    settings = active / "data/settings.txt"
    settings.parent.mkdir()
    settings.write_text("user settings")
    stage = target_root / "tool_v2.0.0_tmp"
    manifest = active / ".m.json"
    ref = backups.create(sys_dir, "legacy-old", active, reason="interrupted",
                         op_id="provision-tool", label="tool-old")
    payload = ref.path / backups.PAYLOAD
    if retained_in == "backup":
        remaining = payload / "data/settings.txt"
    else:
        # Reproduce a legacy stage left behind when the settings move back failed.
        stage.mkdir()
        (payload / "data").rename(stage / "data")
        remaining = stage / "data/settings.txt"
    assert remaining.read_text() == "user settings"

    retry = pv._install_atomic("tool", cfg, manifest, target_root, sys_dir)
    assert retry["status"] != "success"
    assert str(remaining.parent if retained_in == "stage" else ref.path / backups.PAYLOAD) in retry["detail"]
    if retained_in == "backup":
        assert f"engram snapshots restore {ref.path.name} --apply" in retry["detail"]
    else:
        assert f"create {active} if missing" in retry["detail"]
        assert f"to {active / 'data'}" in retry["detail"]
    assert remaining.read_text() == "user settings"
    assert not manifest.exists()


@pytest.mark.parametrize("has_settings", [False, True])
@pytest.mark.parametrize("commit_error", [False, True])
def test_install_atomic_retry_after_interrupted_commit(install_env, monkeypatch, has_settings, commit_error):
    sys_dir, target_root, active, cfg = install_env
    settings = active / "data" / "settings.txt"
    if has_settings:
        cfg["preserve_paths"] = ["data"]
        settings.parent.mkdir()
        settings.write_text("user settings")

    def install():
        return pv._install_atomic("tool", cfg, active / ".m.json", target_root, sys_dir, force=True)

    def interrupt_commit(ref):
        if commit_error:
            raise OSError("commit locked")
        raise SystemExit("stopped before commit")

    with monkeypatch.context() as faults:
        faults.setattr(backups, "commit", interrupt_commit)
        if commit_error:
            assert install()["detail"] == "commit locked"
        else:
            with pytest.raises(SystemExit, match="stopped before commit"):
                install()
    ref, = _registered(sys_dir, "legacy-old")
    assert ref.meta["state"] == "pending"
    assert (active / "bin.exe").read_text() == "new"
    assert install()["status"] == "success"
    if has_settings:
        assert settings.read_text() == "user settings"


@pytest.mark.parametrize("active_exists", [False, True])
def test_install_atomic_names_orphaned_settings_recovery(install_env, active_exists):
    sys_dir, target_root, active, cfg = install_env
    cfg["preserve_paths"] = ["data"]
    (active / "data").mkdir()
    (active / "data" / "settings.txt").write_text("user settings")
    ref = backups.create(sys_dir, "legacy-old", active, reason="interrupted", op_id="provision-tool", label="tool-old")
    backups.mark_orphaned(ref)
    if active_exists:
        active.mkdir()

    retry = pv._install_atomic("tool", cfg, active / ".m.json", target_root, sys_dir, force=True)
    assert retry["status"] == "error"
    assert str(ref.path / backups.PAYLOAD / "data") in retry["detail"]
    if active_exists:
        assert f"to {active / 'data'}" in retry["detail"]
    else:
        assert f"engram snapshots restore {ref.path.name} --apply" in retry["detail"]


def test_install_atomic_without_settings_can_retry_after_backup_move(install_env, monkeypatch):
    sys_dir, target_root, active, cfg = install_env
    stage = target_root / "tool_v2.0.0_tmp"
    rename = pv._safe_rename

    def interrupt_swap(src, dst):
        if src == stage:
            raise SystemExit("stopped before swap")
        return rename(src, dst)

    with monkeypatch.context() as faults:
        faults.setattr(pv, "_safe_rename", interrupt_swap)
        with pytest.raises(SystemExit, match="stopped before swap"):
            pv._install_atomic("tool", cfg, active / ".m.json", target_root, sys_dir)

    assert not active.exists()
    ref, = _registered(sys_dir, "legacy-old")
    assert ref.meta["state"] == "pending"
    retry = pv._install_atomic("tool", cfg, active / ".m.json", target_root, sys_dir)
    assert retry["status"] == "success"
    assert (active / "bin.exe").read_text() == "new"


# ---- layout_migration -----------------------------------------------------------------------------------

def test_pre_merge_copy_failure_aborts_before_the_live_file_is_rewritten(tmp_path, monkeypatch):
    sys_dir = tmp_path / "_sys"
    live, defaults, base = sys_dir, sys_dir / "defaults", sys_dir / "data" / "state" / "defaults-base"
    for d in (defaults, base):
        d.mkdir(parents=True)
    for d, v in ((live, "1"), (defaults, "2"), (base, "1")):
        (d / "runtimes.json").write_text(json.dumps({"runtimes": {"x": {"version": v}}}))

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(lm.backups, "create_file", boom)
    with pytest.raises(SystemExit):
        lm.merge_declarations_impl(defaults, live, base, sys_dir / "m", ["runtimes.json"])
    assert json.loads((live / "runtimes.json").read_text())["runtimes"]["x"]["version"] == "1"


def _migrate(tmp_path):
    base_dir = tmp_path / "base"
    sys_dir = base_dir / "_sys"
    sys_dir.mkdir(parents=True)
    return base_dir, sys_dir


def test_engram_exe_old_is_registered_not_deleted(tmp_path):
    base_dir, sys_dir = _migrate(tmp_path)
    (base_dir / "Engram.exe.old").write_bytes(b"OLD")
    lm.migrate_layout(base_dir, sys_dir)
    assert not (base_dir / "Engram.exe.old").exists()
    refs = _registered(sys_dir, "core-update")
    assert len(refs) == 1 and refs[0].meta["state"] == "committed"
    assert (refs[0].path / backups.PAYLOAD / "Engram.exe.old").read_bytes() == b"OLD"


def test_engram_exe_old_registration_failure_leaves_it_in_place(tmp_path, monkeypatch):
    base_dir, sys_dir = _migrate(tmp_path)
    (base_dir / "Engram.exe.old").write_bytes(b"OLD")

    def boom(*a, **k):
        raise OSError("locked")

    monkeypatch.setattr(lm.backups, "create_file", boom)
    lm.migrate_layout(base_dir, sys_dir)
    assert (base_dir / "Engram.exe.old").read_bytes() == b"OLD"


def test_core_update_backup_dir_is_registered_before_temp_cleanup(tmp_path):
    base_dir, sys_dir = _migrate(tmp_path)
    bdir = sys_dir / "data" / "temp" / "core-update" / "1.2.3" / "backup" / "_sys" / "core"
    bdir.mkdir(parents=True)
    (bdir / "x.py").write_text("old code")
    lm.migrate_layout(base_dir, sys_dir)
    refs = _registered(sys_dir, "core-update")
    assert len(refs) == 1 and refs[0].meta["state"] == "committed"
    assert (refs[0].path / backups.PAYLOAD / "_sys" / "core" / "x.py").read_text() == "old code"
    assert not (sys_dir / "data" / "temp" / "core-update").exists()


def test_core_update_temp_is_kept_when_the_backup_cannot_be_registered(tmp_path, monkeypatch):
    base_dir, sys_dir = _migrate(tmp_path)
    bfile = sys_dir / "data" / "temp" / "core-update" / "1.2.3" / "backup" / "f.txt"
    bfile.parent.mkdir(parents=True)
    bfile.write_text("keep me")

    def boom(*a, **k):
        raise OSError("locked")

    monkeypatch.setattr(lm.backups, "create", boom)
    lm.migrate_layout(base_dir, sys_dir)
    assert bfile.read_text() == "keep me"


@pytest.mark.parametrize("active_status", ["PREPARING", "REPLACING", "FAILED_ROLLBACK_FAILED", None])
def test_core_update_cleanup_registers_whole_ended_attempt_only(tmp_path, active_status):
    base_dir, sys_dir = _migrate(tmp_path)
    version = sys_dir / "data/temp/core-update/1.2.3"
    ended = version / ("attempt-" + "a" * 16)
    active = version / ("attempt-" + "b" * 16)
    for attempt in (ended, active):
        (attempt / "backup").mkdir(parents=True)
        (attempt / "backup/original.txt").write_text("original")
        staged = version / attempt.name.replace("attempt-", "stage-", 1)
        staged.mkdir()
        (staged / "candidate.txt").write_text("candidate")
    (ended / "edit.txt").write_text("user edit")
    (ended / "journal.json").write_text(json.dumps({"status": "COMPLETED"}))
    if active_status:
        (active / "journal.json").write_text(json.dumps({"status": active_status}))
    (version / "journal.json").write_text(json.dumps({"attempt": active.name, "status": active_status}))

    assert lm.migrate_layout(base_dir, sys_dir) == 0
    assert (active / "backup/original.txt").read_text() == "original"
    assert not (version / ended.name.replace("attempt-", "stage-", 1)).exists()
    assert (version / active.name.replace("attempt-", "stage-", 1) / "candidate.txt").is_file()
    refs = _registered(sys_dir, "core-update")
    assert len(refs) == 1 and refs[0].meta["state"] == "committed"
    payload = refs[0].path / backups.PAYLOAD
    assert (payload / "backup/original.txt").read_text() == "original"
    assert (payload / "edit.txt").read_text() == "user edit"
    assert json.loads((payload / "journal.json").read_text())["status"] == "COMPLETED"


def test_legacy_adopt_still_works_for_preexisting_old_dirs(tmp_path):
    sys_dir = tmp_path / "_sys"
    old = sys_dir / "env" / "git_old" / "cmd"
    old.mkdir(parents=True)
    (old / "git.exe").write_text("x")
    adopted = backups.adopt_legacy(sys_dir)
    assert len(adopted) == 1 and not (sys_dir / "env" / "git_old").exists()
