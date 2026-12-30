"""Invented wheels and an offline pip environment for the lifecycle tests."""

import base64
import csv
import hashlib
import io
import os
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest


def wheel(index, name, version, dependencies=(), *, entry=False, startup=False):
    directory = name.replace("-", "_")
    dist = f"{directory}-{version}.dist-info"
    files = {
        f"{directory}.py": f'def main():\n    print("hello {version}")\n',
        f"{dist}/METADATA": (
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
            + "".join(f"Requires-Dist: {req}\n" for req in dependencies)
        ),
        f"{dist}/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    if entry:
        files[f"{dist}/entry_points.txt"] = f"[console_scripts]\nhello = {directory}:main\n"
    if startup:
        files["startup.pth"] = (
            "import os; p = os.environ.get('TEST_PACKAGE_STARTUP'); p and open(p, 'w').close()\n"
        )
    record = io.StringIO()
    writer = csv.writer(record, lineterminator="\n")
    archive = index / f"{directory}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(archive, "w") as output:
        for path, value in files.items():
            data = value.encode()
            checksum = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
            writer.writerow([path, f"sha256={checksum}", len(data)])
            output.writestr(path, data)
        writer.writerow([f"{dist}/RECORD", "", ""])
        output.writestr(f"{dist}/RECORD", record.getvalue())
    return archive


@pytest.fixture
def offline_pip(tmp_path):
    python = Path(os.environ.get("ENGRAM_TEST_PYTHON", sys._base_executable))
    probe = subprocess.run(
        [str(python), "-I", "-S", "-c",
         "import sys,venv,ensurepip; assert sys.flags.no_site and 'site' not in sys.modules"],
        capture_output=True,
    )
    if probe.returncode:
        pytest.skip("Set ENGRAM_TEST_PYTHON to a full CPython with bundled pip and isolated startup.")
    root = tmp_path / "_sys"
    root.mkdir()
    index = tmp_path / "wheel-index"
    index.mkdir()
    wheel(index, "greeting", "1.0", ("helper>=1",), entry=True, startup=True)
    wheel(index, "helper", "1.0")
    original = tmp_path / "original"
    subprocess.run([str(python), "-I", "-S", "-m", "venv", "--copies", str(original)], check=True)
    exe = original / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    subprocess.run(
        [str(exe), "-I", "-m", "pip", "--isolated", "install", "--no-index", "--no-compile",
         "--find-links", str(index), "greeting==1.0"],
        check=True, capture_output=True,
    )
    return root, original, index


def preview(project, **options):
    from core import apps_plan

    root, original, index = project
    action = options.pop("operation", "takeover")
    return apps_plan.resolve(None, {
        "kind": "apps-environment", "adapter": "pip", "scope": "sample", "operation": action,
        "original": str(original) if action == "takeover" else None,
        "runtime": str(Path(os.environ.get("ENGRAM_TEST_PYTHON", sys._base_executable)).parent)
        if action == "takeover" else None,
        "index": str(index) if action != "rollback" else None,
        **options,
    }, {"sys_dir": root})


def apply(project, **options):
    from core import apps_store

    envelope = preview(project, **options)
    assert envelope["body"]["status"] == "READY", envelope["body"]
    return apps_store.apply(project[0], envelope, envelope["digest"])
