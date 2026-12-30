from pathlib import Path

import pytest
from core import apps_catalog as catalog

ROOT = Path(__file__).resolve().parents[2]


def test_T001_shared_payload():
    row = {
        "id": "demo",
        "pin": "1",
        "origin": "file.zip",
        "integrity": "sha256:" + "a" * 64,
    }
    items = catalog.normalize([dict(row, source="a"), dict(row, source="b")])
    assert list(items) == ["demo"]
    assert items["demo"][0]["sources"] == ["a", "b"]


def test_T001_public_projection():
    c = catalog.load(ROOT)
    assert len(c["items"]) == 52
    assert (
        sum(len(v["sources"]) for a in c["items"].values() for v in a["variants"]) == 61
    )
    assert c["items"]["sqlite"]["variants"][0]["integrity"].startswith("sha3_256:")
    assert c["items"]["agy"]["variants"][0]["integrity"].startswith("sha512:")


@pytest.mark.parametrize("bad", ["../name", "CON", "a/b", "Demo", "", "NUL.txt"])
def test_T002_invalid_identity(bad):
    with pytest.raises(ValueError):
        catalog.normalize(
            [{"id": bad, "source": "a", "pin": "1", "origin": "f", "integrity": ""}]
        )


def test_T004_legacy_profiles():
    import json
    from zipfile import ZipFile

    from core import apps_plan

    c = catalog.load(ROOT)

    with ZipFile(ROOT.parent / "packs/recovery/portakit.zip") as archive:
        source = json.loads(archive.read("toolsets.json"))
    groups = {item["id"]: set(item["tools"]) for item in source["categories"]}
    expected = dict(groups)
    for row in source["profiles"] + source["aliases"]:
        expected[row["id"]] = set(row.get("tools", [])).union(*(groups[k] for k in row["categories"]))
    assert len(expected) == 28
    assert {k: set(v) for k, v in c["profiles"].items()} == {"pk." + k: v for k, v in expected.items()}
    for key, members in expected.items():
        plan = apps_plan.resolve(c, apps_plan.intent(["pk." + key], offline=True), {})
        ids = [action["id"] for action in plan["actions"]]
        prerequisites = {"winps"} if "aegis" in members else set()
        assert set(ids) == members | prerequisites, key
        if "7zip" in members:
            assert ids.index("7zr") < ids.index("7zip")
    assert len(c["profiles"]["pk.all-curated"]) == 20
    assert c["profiles"]["pk.nw"] == []
    assert "compareplus" not in c["profiles"]["pk.all-curated"]


def test_T008_variants():
    c = catalog.load(ROOT)
    assert {k for k, v in c["items"].items() if len(v["variants"]) > 1} == {
        "jq",
        "fd",
        "yq",
    }
    assert "gnu" in c["items"]["fd"]["variants"][0]["origin"]
    assert "msvc" in c["items"]["fd"]["variants"][1]["origin"]


def test_T012_changed_digest():
    row = {
        "id": "demo",
        "pin": "1",
        "origin": "file.zip",
        "source": "a",
        "integrity": "a",
    }
    with pytest.raises(ValueError, match="conflicting"):
        catalog.normalize([row, dict(row, source="b", integrity="b")])


def test_T003_reconcile_override(tmp_path):
    import json
    import shutil

    from core import apps_plan

    shutil.copytree(ROOT / "defaults", tmp_path / "defaults")
    raw = catalog.read(tmp_path / "defaults/runtimes.json")
    original = raw["tools"]["jq"]["version"]
    raw["tools"]["jq"]["version"] = "fixture-pin"
    (tmp_path / "runtimes.json").write_text(json.dumps(raw))
    c = catalog.load(tmp_path)
    row = apps_plan.resolve(c, apps_plan.intent(["jq"], operation="update"), {})[
        "actions"
    ][0]
    assert row["operation"] == "guide"
    assert "fixture-pin" in row["variant"]
    assert original in row["reason"] and "override" in row["reason"]


def test_T007_alias_case_collision(tmp_path):
    import json
    import shutil

    shutil.copytree(ROOT / "defaults", tmp_path / "defaults")
    data = catalog.read(tmp_path / "defaults/tool-catalog.v1.json")
    data["tools"][1]["aliases"].append("CC")
    (tmp_path / "tool-catalog.v1.json").write_text(json.dumps(data))
    with pytest.raises(ValueError, match="ambiguous alias"):
        catalog.load(tmp_path)


def test_T008_six_shared_variants():
    c = catalog.load(ROOT)
    twins = {k for k, v in c["items"].items() if len(v["variants"][0]["sources"]) == 2}
    assert twins == {"ripgrep", "bat", "delta", "fzf", "sd", "hyperfine"}
    for key in twins:
        variants = c["items"][key]["variants"]
        assert len(variants) == 1 and set(variants[0]["sources"]) == {
            "Engram",
            "portakit",
        }


def test_T012_same_variant_reject_changed_mirror():
    row = {
        "id": "demo",
        "source": "test",
        "origin": "one",
        "pin": "1",
        "format": "zip",
        "integrity": "sha256:" + "1" * 64,
    }
    with pytest.raises(ValueError, match="conflicting"):
        catalog.normalize(
            [row, dict(row, origin="two", integrity="sha256:" + "2" * 64)]
        )


def test_T002_orphan_record(tmp_path):
    import json
    import shutil

    shutil.copytree(ROOT / "defaults", tmp_path / "defaults")
    path = tmp_path / "defaults/apps.json"
    data = catalog.read(path)
    data["records"].append(dict(data["records"][0], id="unmapped-item"))
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="unmapped-item"):
        catalog.load(tmp_path)
