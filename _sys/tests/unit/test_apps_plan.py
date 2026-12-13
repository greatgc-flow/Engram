from pathlib import Path

import pytest
from core import apps_catalog as catalog
from core import apps_plan as plan

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def c():
    return catalog.load(ROOT)


def resolve(c, *keys, **kwargs):
    return plan.resolve(c, plan.intent(keys, **kwargs), {})


def ids(p):
    return [x["id"] for x in p["actions"]]


def test_T013_7zip(c):
    p = resolve(c, "7zip")
    assert ids(p) == ["7zr", "7zip"]
    assert p["actions"][1]["needs"] == ["7zr"]


def test_T015_cycle(c):
    c["items"]["7zr"]["requires"] = ["7zip"]
    with pytest.raises(ValueError, match="7zip -> 7zr -> 7zip"):
        resolve(c, "7zip")


def test_T017_deterministic(c):
    assert resolve(c, "fd", "jq", "fd") == resolve(c, "jq", "fd")
    assert ids(resolve(c, "pk.nw")) == []


def test_T018_choose(c):
    p = resolve(c, "@editor")
    assert p["status"] == "NEEDS_CHOICE"
    assert ids(resolve(c, "@editor", choices={"editor": "vscode"})) == ["vscode"]
    with pytest.raises(ValueError):
        resolve(c, "@editor", choices={"editor": "fd"})


def test_T019_exact_host(c):
    assert set(ids(resolve(c, "compareplus", "vscode"))) == {
        "notepad++",
        "compareplus",
        "vscode",
    }


def test_T023_runtime(c):
    assert ids(resolve(c, "contentflow")) == ["py312", "contentflow"]
    assert ids(resolve(c, features=["pack-pair"])).count("py312") == 1


def test_T060_portable_only(c):
    p = resolve(c, features=["ocr-ko"], portable_only=True)
    assert p["status"] == "BLOCKED"
    assert "tessdata-kor" in ids(p) and "tessdata-eng" not in ids(p)


def test_T062_all_cache_misses(c):
    p = resolve(c, "poppler", "pandoc", offline=True)
    assert p["status"] == "OFFLINE_MISS"
    assert [x["operation"] for x in p["actions"]] == ["block", "block"]


def test_T072_ocr_stt(c):
    assert set(ids(resolve(c, features=["ocr-ko"]))) == {
        "contentflow",
        "py312",
        "inspection",
        "poppler",
        "tesseract",
        "tessdata-kor",
    }
    assert "faster-whisper" not in ids(resolve(c, features=["stt"]))
    assert "whisper-cpp" in ids(resolve(c, features=["stt"]))


def test_contract(c):
    import jsonschema

    schema = catalog.read(ROOT.parent / "docs/design/app-manager/plan.schema.json")
    for f in c["features"]:
        jsonschema.validate(resolve(c, features=[f]), schema)


def test_T014_no_runtime_extractor(c):
    facts = {"installed": {"7zip": plan.digest(c["items"]["7zip"]["variants"][0])}}
    assert ids(plan.resolve(c, plan.intent(["7zip"]), facts)) == ["7zip"]


def test_T067_T068_owner_diagnostics(c):
    for state in (
        "PATCH_CANDIDATE",
        "MIGRATION_REQUIRED",
        "RECOVERY_REQUIRED",
        "CURRENT",
    ):
        facts = {"packs": {"contentflow": {"state": state, "installed": "0.1.0"}}}
        p = plan.resolve(c, plan.intent(["contentflow"], operation="update"), facts)
        row = p["actions"][-1]
        assert state in row["reason"]
        if state == "CURRENT":
            assert row["operation"] == "retain"
        elif state == "PATCH_CANDIDATE":
            assert "engram update --check" in row["reason"]
        elif state == "MIGRATION_REQUIRED":
            assert row["operation"] == "block" and "--verify-only" in row["reason"]
        else:
            assert row["operation"] == "block"


def test_T089_independent_subset(c):
    p = resolve(c, "7zip", "pandoc", "tesseract", "contentflow")
    chosen = plan.file_subset(c, p, {})
    assert ids(chosen) == ["7zr", "7zip", "pandoc"]
    assert chosen["intent"]["requested"] == ["7zip", "pandoc"]
    assert chosen["status"] == "READY" and chosen["intent"]["portable_only"]
    assert plan.digest(p) != plan.digest(chosen)
    assert plan.file_subset(c, resolve(c, "compareplus", "tesseract"), {}) is None
    assert (
        plan.file_subset(c, resolve(c, "pandoc", "tesseract", offline=True), {}) is None
    )
