"""Prove that the public primary snapshots can be restored without legacy remotes."""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


def restore(dest):
    return subprocess.run(
        [sys.executable, "-I", "-B", str(ROOT / "packs/restore_sources.py"), str(dest)],
        check=False,
        capture_output=True,
        text=True,
        timeout=90,
    )


def test_T093_offline_sources_and_legacy_payloads(tmp_path):
    out = tmp_path / "export"
    result = restore(out)
    assert result.returncode == 0, result.stderr
    for repo, count in (("ContentFlow", 213), ("portakit", 206), ("releases", 20)):
        assert sum(p.is_file() for p in (out / repo).rglob("*")) == count
    assert (out / "portakit/assets/aegis/Aegis-4.1.0-ps2.zip").read_bytes() == (
        ROOT / "packs/aegis/Aegis-4.1.0-ps2.zip"
    ).read_bytes()
    assert (out / "ContentFlow/contentflow/tools.json").read_bytes() == (
        ROOT / "packs/contentflow/contentflow/tools.json"
    ).read_bytes()
    assert restore(out).returncode != 0


def test_T095_reject_damaged_snapshot(tmp_path):
    import shutil

    root = tmp_path / "packs"
    root.mkdir()
    shutil.copyfile(ROOT / "packs/restore_sources.py", root / "restore_sources.py")
    shutil.copytree(ROOT / "packs/recovery", root / "recovery")
    next((root / "recovery").glob("*.zip")).write_bytes(b"broken")
    out = tmp_path / "restored"
    result = subprocess.run(
        [sys.executable, "-I", "-B", str(root / "restore_sources.py"), str(out)],
        capture_output=True,
        check=False,
    )
    assert result.returncode != 0 and not out.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="PortaKit requires Windows msvcrt")
@pytest.mark.timeout(940)
def test_restored_portakit_offline_regressions(tmp_path):
    out = tmp_path / "replay"
    result = restore(out)
    assert result.returncode == 0, result.stderr
    replay = subprocess.run(
        [sys.executable, "-I", "-B", "-m", "unittest", "discover", "-s", "tests"],
        cwd=out / "portakit",
        capture_output=True,
        check=False,
        timeout=900,
    )
    summary = replay.stderr.decode("utf-8", errors="replace")
    assert replay.returncode == 0, summary[-6000:]
    assert "Ran " in summary and "Ran 0 tests" not in summary and "OK" in summary
