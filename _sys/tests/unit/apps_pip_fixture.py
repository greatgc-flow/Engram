"""Invented wheels and an offline pip environment for the lifecycle tests."""

import base64
import csv
import hashlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

import pytest
from core import apps_environment_ops


def receipt(root):
    return {
        scope: {
            **record,
            "original": apps_environment_ops._row(root, record["original"]),
            "generations": {
                number: apps_environment_ops._row(root, row)
                for number, row in record["generations"].items()
            },
        }
        for scope, record in apps_environment_ops._index(root).items()
    }


def wheel(index, name, version, dependencies=(), *, entry=False, startup=False, extras=(), payload=None):
    directory = name.replace("-", "_")
    dist = f"{directory}-{version}.dist-info"
    files = {
        f"{directory}.py": f'def main():\n    print("hello {version}")\n',
        f"{dist}/METADATA": (
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
            + "".join(f"Requires-Dist: {req}\n" for req in dependencies)
            + "".join(f"Provides-Extra: {extra}\n" for extra in extras)
        ),
        f"{dist}/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    if entry:
        suffix = f" [{', '.join(extras)}]" if extras else ""
        files[f"{dist}/entry_points.txt"] = f"[console_scripts]\nhello = {directory}:main{suffix}\n"
    if startup:
        files["startup.pth"] = (
            "import os; p = os.environ.get('TEST_PACKAGE_STARTUP'); p and open(p, 'w').close()\n"
        )
    files.update(payload or {})
    record = io.StringIO()
    writer = csv.writer(record, lineterminator="\n")
    archive = index / f"{directory}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(archive, "w") as output:
        for path, value in files.items():
            data = value.encode() if isinstance(value, str) else value
            checksum = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
            writer.writerow([path, f"sha256={checksum}", len(data)])
            output.writestr(path, data)
        writer.writerow([f"{dist}/RECORD", "", ""])
        output.writestr(f"{dist}/RECORD", record.getvalue())
    return archive


def _compact_windows_runtime(python, destination):
    """Use CPython's stdlib ZIP layout and keep the venv and ensurepip assets on disk."""
    source = python.parent
    version = subprocess.check_output([str(python), "-I", "-S", "-B", "-c",
                                       "import sys; print(sys.winver.replace('.', ''))"], text=True).strip()
    destination.mkdir()
    for path in source.iterdir():
        if path.is_file():
            shutil.copy2(path, destination / path.name)
    dlls = source / "DLLs"
    if dlls.is_dir():
        shutil.copytree(dlls, destination / dlls.name)
    library = destination / "Lib"
    library.mkdir()
    stdlib = source / "Lib"
    shutil.copy2(stdlib / "os.py", library / "os.py")
    on_disk = {"venv", "ensurepip"}
    for name in on_disk:
        shutil.copytree(stdlib / name, library / name, ignore=shutil.ignore_patterns("__pycache__"))
    with zipfile.ZipFile(destination / f"python{version}.zip", "w") as archive:
        for module in stdlib.iterdir():
            if module.name in on_disk | {"site-packages"}:
                continue
            files = module.rglob("*.py") if module.is_dir() else (module,)
            for path in files:
                if path.suffix == ".py":
                    archive.write(path, path.relative_to(stdlib).as_posix())
    return destination / python.name


@pytest.fixture(scope="session")
def pip_source(tmp_path_factory):
    python = Path(os.environ.get("ENGRAM_TEST_PYTHON", sys._base_executable))
    probe = subprocess.run(
        [str(python), "-I", "-S", "-B", "-c",
         "import sys,venv,ensurepip; assert sys.flags.no_site and 'site' not in sys.modules"],
        capture_output=True,
    )
    if probe.returncode:
        pytest.skip("Set ENGRAM_TEST_PYTHON to a full CPython with bundled pip and isolated startup.")
    template = tmp_path_factory.mktemp("p")
    if os.name == "nt":
        python = _compact_windows_runtime(python, template / "runtime")
    index = template / "wheel-index"
    index.mkdir()
    wheel(index, "greeting", "1.0", ("helper>=1",), entry=True, startup=True)
    wheel(index, "helper", "1.0")
    original = template / "original"
    subprocess.run([str(python), "-I", "-S", "-m", "venv", "--copies", str(original)], check=True)
    exe = original / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    subprocess.run(
        [str(exe), "-I", "-B", "-m", "pip", "--isolated", "install", "--no-index", "--no-compile",
         "--find-links", str(index), "greeting==1.0"],
        check=True, capture_output=True,
    )
    return original, index


@pytest.fixture
def offline_pip(tmp_path, pip_source):
    root = tmp_path / "_sys"
    root.mkdir()
    source, wheel_index = pip_source
    index = shutil.copytree(wheel_index, tmp_path / "wheel-index")
    return root, source, index


@pytest.fixture
def mutable_original(offline_pip, tmp_path):
    root, source, index = offline_pip
    original = shutil.copytree(source, tmp_path / "original", ignore=shutil.ignore_patterns("__pycache__"))
    return root, original, index


def runtime_home(original):
    return next(line.removeprefix("home = ") for line in
                (original / "pyvenv.cfg").read_text("utf-8").splitlines() if line.startswith("home = "))


def preview(project, **options):
    from core import apps_plan

    root, original, index = project
    action = options.pop("operation", "takeover")
    return apps_plan.resolve(None, {
        "kind": "apps-environment", "adapter": "pip", "scope": "sample", "operation": action,
        "original": str(original) if action == "takeover" else None,
        "runtime": runtime_home(original) if action == "takeover" else None,
        "index": str(index) if action != "rollback" else None,
        **options,
    }, {"sys_dir": root})


def apply(project, **options):
    from core import apps_store

    envelope = preview(project, **options)
    assert envelope["body"]["status"] == "READY", envelope["body"]
    return apps_store.apply(project[0], envelope, envelope["digest"])
