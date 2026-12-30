"""Ensure absorbed build roots remain aligned with the signed host and public catalog."""

import json
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize("package", ["ai", "contentflow"])
def test_T070_independent_lite_project(package):
    project = tomllib.loads(
        (ROOT / "packs" / package / "pyproject.toml").read_text(encoding="utf-8")
    )["project"]
    packs = ROOT / "_sys/defaults/packages"
    row = next(
        x
        for x in json.loads((packs / "update-catalog.json").read_bytes())["releases"]
        if x["package_id"] == package
    )
    release = json.loads(
        (packs / "manifests" / (row["manifest_sha256"] + ".json")).read_bytes()
    )
    assert project["version"] == release["version"]
    assert project["dependencies"] == []
    assert project["license"] == "MIT"


def test_T069_no_drift_between_standalone_and_host():
    projected = {
        v["id"]: v
        for v in json.loads((ROOT / "_sys/defaults/apps.json").read_bytes())["records"]
        if v["source"] == "ContentFlow"
    }
    tools = json.loads((ROOT / "packs/contentflow/contentflow/tools.json").read_bytes())
    assert projected.keys() == {item["id"] for item in tools}
    for tool in tools:
        row = projected[tool["id"]]
        assert row["pin"] == tool["version"]
        if tool["kind"] != "link":
            assert row["origin"] == tool["url"]
            assert row["integrity"] == "sha256:" + tool["sha256"]


def test_T071_pair_probe(tmp_path):
    import subprocess
    import sys

    result = subprocess.run(
        [sys.executable, "-I", "-B", str(ROOT / "packs/probe_pair.py")],
        cwd=tmp_path,
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "PASS offline pair contracts"
    assert not list(tmp_path.iterdir())


def test_T092_aegis_local_mirror():
    from hashlib import sha256
    from zipfile import ZipFile

    rows = json.loads((ROOT / "_sys/defaults/apps.json").read_bytes())["records"]
    v = next(x for x in rows if x["id"] == "aegis")
    f = ROOT / "packs/aegis" / v["origin"].split("/")[-1]
    assert "sha256:" + sha256(f.read_bytes()).hexdigest() == v["integrity"]
    with ZipFile(f) as z:
        prefix = f.stem + "/"
        digest_file = prefix + "SHA256SUMS.txt"
        entries = {
            prefix + line[66:]: line[:64]
            for line in z.read(digest_file).decode().splitlines()
        }
        assert len(z.infolist()) == 7
        assert set(z.namelist()) == set(entries) | {digest_file}
        for n, d in entries.items():
            assert sha256(z.read(n)).hexdigest() == d


def test_T095_incomplete_archive(tmp_path):
    import subprocess
    import sys

    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            str(ROOT / "packs/verify_archive.py"),
            str(tmp_path),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 1
    assert result.stdout.count("MISSING") == 20
    assert "HOLD" in result.stdout


def test_T092_independent_origin():
    rows = json.loads((ROOT / "_sys/defaults/apps.json").read_bytes())["records"]
    v = next(x for x in rows if x["id"] == "aegis")
    assert v["origin"].startswith(
        "https://raw.githubusercontent.com/greatgc-flow/Engram/"
    )


def test_T084_windows_provider_lock_offline(tmp_path):
    from packs.ai.validation.probe_windows import REQUIREMENTS, verify_lock

    verify_lock(REQUIREMENTS)
    changed = tmp_path / REQUIREMENTS.name
    changed.write_bytes(REQUIREMENTS.read_bytes() + b"\n")
    with pytest.raises(RuntimeError, match="Unexpected Hindsight lock bytes"):
        verify_lock(changed)
