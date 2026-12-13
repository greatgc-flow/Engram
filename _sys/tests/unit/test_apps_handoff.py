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
