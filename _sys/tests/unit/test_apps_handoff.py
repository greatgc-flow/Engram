import hashlib
from pathlib import Path

import pytest
from core import apps_artifact, apps_catalog
from core import apps_handoff as handoff


def test_T053_host_candidates():
    c = apps_catalog.load(Path(__file__).resolve().parents[2])
    assert set(handoff.candidates(c)) == {"tesseract", "espeak-ng", "libreoffice"}
    for v in handoff.candidates(c).values():
        assert v["origin"].lower().endswith((".exe", ".msi"))
        assert len(apps_artifact.sha(v)) == 64


def test_T054_direct_only(tmp_path):
    src = tmp_path / "payload"
    src.write_bytes(b"fixture")
    v = {
        "pin": "1",
        "integrity": "sha256:" + hashlib.sha256(b"fixture").hexdigest(),
        "origin": "https://github.com/example/test.msi",
        "max_bytes": 12,
    }
    p = handoff.stage(tmp_path, "demo", v, source=src, offline=True)
    assert p.name == "test.msi" and p.read_bytes() == src.read_bytes()
    assert "system" in p.parts
    src.write_bytes(b"bad")
    p.write_bytes(b"drift")
    with pytest.raises(ValueError):
        handoff.stage(tmp_path, "demo", v, offline=True)


@pytest.mark.parametrize(
    "rc,expected",
    [
        (0, "RECHECK"),
        (1602, "CANCELLED"),
        (3010, "REBOOT_PENDING"),
        (1641, "REBOOT_PENDING"),
        (1234, "UNCONFIRMED"),
    ],
)
def test_T057_T059_no_implicit_completion(rc, expected):
    assert handoff.outcome("msi", rc) == expected
    assert handoff.outcome("exe", rc) == "UNCONFIRMED"


def test_T064_origin_restriction():
    for url in [
        "http://github.com/file",
        "https://invalid.test/file",
        "https://github.com@invalid.test/file",
    ]:
        with pytest.raises(ValueError):
            apps_artifact.check_url(url, True)


def test_T054_exact_size_for_each_installer():
    c = apps_catalog.load(Path(__file__).resolve().parents[2])
    assert {k: v["exact_bytes"] for k, v in handoff.candidates(c).items()} == {
        "espeak-ng": 12765862,
        "tesseract": 26573224,
        "libreoffice": 376311808,
    }


@pytest.mark.parametrize(
    "fields",
    [
        {"integrity": "TBD"},
        {"origin": "https://github.com/example/"},
        {"exact_bytes": None},
        {"winget_blob": "TBD"},
    ],
)
def test_T053_bad_handoff_is_guide_only(fields):
    from core import apps_plan

    c = apps_catalog.load(Path(__file__).resolve().parents[2])
    c["items"]["tesseract"]["variants"][0].update(fields)
    assert "tesseract" not in handoff.candidates(c)
    row = apps_plan.resolve(c, apps_plan.intent(["tesseract"]), {})["actions"][0]
    assert row["operation"] == "guide" and "stage-system" not in row["reason"]


def test_T054_staged_receipt_only(tmp_path, monkeypatch, capsys):
    import json
    import shutil
    import subprocess

    from core import apps_cli

    root = tmp_path / "_sys"
    shutil.copytree(Path(__file__).resolve().parents[2] / "defaults", root / "defaults")
    p = root / "defaults/apps.json"
    raw = apps_catalog.read(p)
    v = next(v for v in raw["records"] if v["id"] == "espeak-ng")
    src = tmp_path / "fixture.msi"
    src.write_bytes(b"fixture")
    v.update(
        integrity="sha256:" + hashlib.sha256(src.read_bytes()).hexdigest(),
        exact_bytes=7,
    )
    p.write_text(json.dumps(raw))
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("process"))
    assert (
        apps_cli._main(
            root, ["stage-system", "espeak-ng", "--offline", "--from", str(src)]
        )
        == 0
    )
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "STAGED"
    assert Path(result["path"]).read_bytes() == src.read_bytes()
