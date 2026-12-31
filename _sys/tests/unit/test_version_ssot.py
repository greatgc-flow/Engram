import sys
from pathlib import Path

import pytest

# Add repo root to sys.path
from _sys.core.root import find_root

repo_root = find_root(__file__).parent
if str(repo_root) not in sys.path:
    sys.path.insert(0, str(repo_root))

from _sys.core.version import is_newer_release, load_version_info

def test_version_json_exists():
    version_file = repo_root / "_sys" / "core" / "version.json"
    assert version_file.exists(), "version.json does not exist"

def test_version_json_valid():
    info = load_version_info()
    assert "version" in info
    assert "winget_schema_version" in info
    
    # Simple semver check for version
    version_parts = info["version"].split(".")
    assert len(version_parts) == 3
    for p in version_parts:
        assert p.isdigit()


@pytest.mark.parametrize(
    ("candidate", "current", "expected"),
    [
        ("3.4.3", "3.4.2", True),
        ("v3.4.3", "3.4.2", True),
        ("3.4.3", "3.4.3", False),
        ("3.4.2", "3.4.3", False),
        ("3.4.3", "unknown", True),
        ("latest", "3.4.2", False),
    ],
)
def test_release_version_ordering(candidate, current, expected):
    assert is_newer_release(candidate, current) is expected

def test_build_package_default_version():
    # tools/ is a maintainer-only release-packaging directory, deliberately
    # excluded from the portable zip build -- skip on a real release-zip
    # install rather than failing (see test_winget_manifests.py's own note).
    pytest.importorskip(
        "tools.winget.build_package",
        reason="tools/ is excluded from the portable release zip by design",
    )
    # Import build_package and check DEFAULT_VERSION
    from tools.winget.build_package import DEFAULT_VERSION, SCHEMA_VERSION
    info = load_version_info()
    assert DEFAULT_VERSION == info["version"]
    assert SCHEMA_VERSION == info["winget_schema_version"]


def test_engram_cmd_version_matches_version_json():
    """engram.cmd version output must dynamically match version.json."""
    import subprocess

    info = load_version_info()
    expected_version = info["version"]
    engram_cmd = repo_root / "engram.cmd"

    for cmd_arg in ["version", "--version", "-v"]:
        proc = subprocess.run(
            ["cmd.exe", "/c", ".\\engram.cmd", cmd_arg],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(repo_root),
        )
        assert proc.returncode == 0, f"engram.cmd {cmd_arg} failed: {proc.stderr}"
        assert expected_version in proc.stdout, f"Expected {expected_version} in output for '{cmd_arg}': {proc.stdout}"


def test_engram_cmd_help_matches_version_json_and_has_no_p_drive_mounting():
    """engram.cmd help output must use version.json and contain no stale P: drive mounting lines."""
    import subprocess

    info = load_version_info()
    expected_version = info["version"]

    for cmd_arg in ["help", "--help", "-h"]:
        proc = subprocess.run(
            ["cmd.exe", "/c", ".\\engram.cmd", cmd_arg],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(repo_root),
        )
        assert proc.returncode == 0, f"engram.cmd {cmd_arg} failed: {proc.stderr}"
        assert expected_version in proc.stdout, f"Expected {expected_version} in help header: {proc.stdout}"
        assert "(P:)" not in proc.stdout, f"Stale '(P:)' drive reference found in help text: {proc.stdout}"
        assert "virtual dev drive" not in proc.stdout.lower(), f"Stale 'virtual dev drive' found in help text: {proc.stdout}"


def test_no_semver_literal_in_engram_cmd_or_version_py():
    """No hardcoded \\d+\\.\\d+\\.\\d+ semver literal may remain in active code lines of engram.cmd or version.py."""
    import re

    semver_re = re.compile(r"\b\d+\.\d+\.\d+\b")

    # 1. engram.cmd
    engram_cmd = repo_root / "engram.cmd"
    for i, line in enumerate(engram_cmd.read_text(encoding="utf-8").splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith("::") or stripped.lower().startswith("rem "):
            continue
        m = semver_re.search(line)
        assert not m, f"Hardcoded version literal '{m.group(0)}' found in engram.cmd:{i}: {line}"

    # 2. _sys/core/version.py
    version_py = repo_root / "_sys" / "core" / "version.py"
    for i, line in enumerate(version_py.read_text(encoding="utf-8").splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith("#") or stripped.startswith('"""') or stripped.startswith("'''"):
            continue
        m = semver_re.search(line)
        assert not m, f"Hardcoded version literal '{m.group(0)}' found in version.py:{i}: {line}"


def test_version_py_fallback_on_read_failure(tmp_path):
    """version.py must yield 'unknown' without hardcoded version fallbacks when version.json cannot be read."""
    from _sys.core.version import load_version_info

    # Non-existent file
    missing_file = tmp_path / "missing_version.json"
    res_missing = load_version_info(missing_file)
    assert res_missing.get("version") == "unknown" or res_missing.get("version") is None
    assert res_missing.get("version", "unknown") == "unknown"

    # Invalid JSON
    corrupted_file = tmp_path / "corrupt_version.json"
    corrupted_file.write_text("invalid json content", encoding="utf-8")
    res_corrupt = load_version_info(corrupted_file)
    assert res_corrupt.get("version", "unknown") == "unknown"


def test_build_package_refuses_unknown_version():
    """build_package.py must refuse to package a build whose resolved version is 'unknown'."""
    pytest.importorskip(
        "tools.winget.build_package",
        reason="tools/ is excluded from the portable release zip by design",
    )
    from tools.winget.build_package import main as build_package_main

    rc = build_package_main(["--version", "unknown", "--skip-zip", "--no-validate"])
    assert rc != 0, "build_package.py must refuse to package when version is 'unknown'"



def test_check_engram_release_identity_and_notes():
    from tools.winget.build_package import DEFAULT_VERSION, get_release_notes_en

    version = load_version_info()["version"]
    assert version == DEFAULT_VERSION
    notes = get_release_notes_en(version)
    assert notes


def test_package_cli_defaults_to_declared_version_and_notes(tmp_path):
    from tools.winget import build_package

    version = load_version_info()["version"]
    source = tmp_path / "source"
    metadata = source / "_sys/core/version.json"
    metadata.parent.mkdir(parents=True)
    metadata.write_bytes((repo_root / "_sys/core/version.json").read_bytes())
    dist = tmp_path / "dist"
    package, *_ = build_package.create_portable_archive(source, dist, version)
    manifests = tmp_path / "manifests"

    assert package.name == build_package.release_zip_name(version)
    assert build_package.main([
        "--dist-dir", str(dist), "--manifest-dir", str(manifests), "--skip-zip", "--no-validate",
    ]) == 0
    notes = build_package.get_release_notes_en(version)
    locale = next(manifests.glob("*.locale.en-US.yaml")).read_text(encoding="utf-8")
    assert f"PackageVersion: {version}" in locale
    body = locale.split("ReleaseNotes: |-\n", 1)[1].split("ReleaseNotesUrl:", 1)[0]
    assert "\n".join(line[2:] for line in body.splitlines()) == notes


def test_released_3_13_2_notes_cover_registered_python_series():
    from tools.winget.build_package import get_release_notes_en

    notes = get_release_notes_en("3.13.2")
    for entry in (
        "registered extra Python series",
        "--only python-versions",
        "Not checked",
        "--without-python-versions",
    ):
        assert entry in notes


def test_portable_archive_and_launcher_use_declared_version(tmp_path, monkeypatch):
    import shutil
    import subprocess
    from zipfile import ZipFile

    from tools.winget.build_package import create_portable_archive

    version = load_version_info()["version"]
    source = tmp_path / "source"
    for name in ("engram.cmd", "_sys/core/dispatch.bat", "_sys/core/version.json"):
        target = source / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(repo_root / name, target)
    archive, _, _, _ = create_portable_archive(source, tmp_path, version)
    installed = tmp_path / "installed"
    with ZipFile(archive) as package:
        package.extractall(installed)

    monkeypatch.delenv("ENGRAM_SYS_DIR", raising=False)
    result = subprocess.run(
        ["cmd.exe", "/d", "/c", ".\\engram.cmd", "--version"],
        capture_output=True,
        text=True,
        cwd=installed,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"Engram {version} (Portable Dev Runtime)"

