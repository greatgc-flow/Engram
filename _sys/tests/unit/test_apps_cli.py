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


def test_T028_task_and_profile(capsys):
    from core import apps_catalog, apps_cli

    answers = iter(["?", ":pk.nw", ":ocr-ko", ":@editor", ""])
    selected = apps_cli.select(apps_catalog.load(ROOT), lambda prompt: next(answers))
    assert selected == ["@editor", "ocr-ko", "pk.nw"]
    text = capsys.readouterr().out
    assert "pk.all-curated" in text and "pack-pair" in text and "editor" in text


def test_T039_fresh_root_disclosure():
    cmd = (ROOT.parent / "engram.cmd").read_text(encoding="utf-8")
    setup = cmd.split("\n:check_setup\n")[1].split("\n:managed_python_missing\n")[0]
    assert 'if /i "%SUBCMD%"=="apps"' in setup
    assert "full setup" in setup and "engram apps --help" in setup


def test_T082_manual_guides():
    assert "pip" in cli("plan", "--add", "faster-whisper").stdout
    assert "npm" in cli("plan", "--add", "mermaid-cli").stdout


def test_T088_portable_profile(tmp_path):
    file = tmp_path / "demo.json"
    out = cli(
        "plan",
        "--add",
        "@editor",
        "--choose",
        "editor=notepad++",
        "--offline",
        "--save-profile",
        str(file),
        "--json",
    )
    assert out.returncode == 6, out
    data = json.loads(file.read_bytes())
    assert set(data) == {"requested", "features", "choices", "portable_only", "offline"}
    assert data["choices"] == [{"group": "editor", "selected": "notepad++"}]
    reloaded = cli("plan", "--profile", str(file), "--json")
    assert json.loads(out.stdout) == json.loads(reloaded.stdout)
    data.update(token="redacted", path="C:/outside")
    file.write_text(json.dumps(data))
    assert cli("plan", "--profile", str(file)).returncode != 0
    assert cli("apply", "--profile", str(file)).returncode != 0
