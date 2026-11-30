"""The current packaged runtime can open a local media portal without the source tools tree."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
from zipfile import ZipFile

from core import cli_help
from tools.winget.build_package import collect_package_files, create_portable_archive


REPO = Path(__file__).resolve().parents[3]


def test_portal_is_a_documented_public_command():
    assert "media" in cli_help.verbs()
    assert "engram media" in cli_help.help_text("media")


def test_portable_archive_bootstrap_free_dispatch_can_export_media_portal(tmp_path):
    staged = tmp_path / "stage"
    for original, relative in collect_package_files(REPO):
        target = staged / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(original, target)
    archive, *_ = create_portable_archive(staged, tmp_path / "dist", "0.0.0")
    expanded = tmp_path / "portable 한글"
    with ZipFile(archive) as packaged:
        assert any(name.endswith("/media/assets/portal.html") for name in packaged.namelist())
        assert all("tools/feasibility" not in name and "media-portal/inventory.json" not in name
                   for name in packaged.namelist())
        packaged.extractall(expanded)
    inventory = tmp_path / "inventory.json"
    inventory.write_text(json.dumps({"schema_version": 1,
                                    "budget": dict(ram_mib=1024, scratch_mib=2048, cpu_threads=2, seconds=60),
                                    "accelerators": [], "receipts": []}), encoding="utf-8")
    output = tmp_path / "media portal.html"
    dispatcher, = expanded.rglob("dispatcher.py")
    result = subprocess.run([sys.executable, "-I", "-B", str(dispatcher), "media", str(inventory),
                             "--output", str(output)], capture_output=True, cwd=tmp_path, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Exception queue" in output.read_text(encoding="utf-8")
