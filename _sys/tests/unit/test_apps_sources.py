"""Ensure absorbed build roots remain aligned with the signed host and public catalog."""

from pathlib import Path
import json
import tomllib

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
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "PASS offline pair contracts"
    assert not list(tmp_path.iterdir())
