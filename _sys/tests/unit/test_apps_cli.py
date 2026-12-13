import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def cli(*args):
    return subprocess.run(
        [sys.executable, "-B", str(ROOT / "core/dispatcher.py"), "apps", *args],
        capture_output=True,
        check=False,
        text=True,
        input="",
        timeout=15,
    )


def test_T030_no_implicit_approval():
    assert cli().returncode == 2
    out = cli("list", "--json")
    assert len(json.loads(out.stdout)) == 52


def test_T031_cancel():
    from core.apps_catalog import load
    from core.apps_cli import select

    answers = iter(["1", "q"])
    assert select(load(ROOT), lambda prompt: next(answers)) is None


def test_T034_explicit_export(tmp_path):
    fn = tmp_path / "plan.json"
    out = cli("plan", "--add", "poppler", "--write-plan", str(fn), "--json")
    assert out.returncode == 0, out
    p = json.loads(out.stdout)
    assert json.loads(fn.read_text()) == p
    assert p["body"]["actions"][0]["id"] == "poppler"
    assert cli("plan", "--add", "fd", "--write-plan", str(fn)).returncode != 0
    assert json.loads(fn.read_text()) == p


def test_T018_alternatives():
    assert cli("plan", "--add", "@editor").returncode == 3
    assert (
        "notepad++"
        in cli("plan", "--add", "@editor", "--choose", "editor=notepad++").stdout
    )
    assert "tesseract" in cli("plan", "--feature", "ocr-ko").stdout
    assert "fd" in cli("why", "everything").stdout
