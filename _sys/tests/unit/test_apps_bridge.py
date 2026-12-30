from pathlib import Path

import pytest
from core import apps_catalog, apps_plan
from core.pack_update_catalog import validate_source_url

ROOT = Path(__file__).resolve().parents[2]
BASE = "https://github.com/greatgc-flow/"
TAIL = "/releases/download/ai-v0.1.0/ai-0.1.0.zip"


@pytest.mark.parametrize("name", ["ContentFlow", "Engram"])
def test_T090_bridge(name):
    validate_source_url(BASE + name + TAIL)


@pytest.mark.parametrize(
    "name", ["Other", "Engram-copy", "Engram/../Other", "engram", "Engram%2F.."]
)
def test_T091_wrong_repository(name):
    with pytest.raises(ValueError):
        validate_source_url(BASE + name + TAIL)


@pytest.mark.parametrize("path", ["%2e%2e", "%252e%252e", "a%2Fb", "a%5cb", ".."])
def test_T091_ambiguous_segment(path):
    with pytest.raises(ValueError):
        validate_source_url(BASE + "Engram/releases/download/" + path + "/release.zip")


def test_T069_existing_owner_guidance():
    c = apps_catalog.load(ROOT)
    body = apps_plan.resolve(c, apps_plan.intent(["contentflow", "tesseract"]), {})
    reasons = {a["id"]: a["reason"] for a in body["actions"]}
    assert "engram pack install contentflow" in reasons["contentflow"]
    assert "engram python install 3.12" in reasons["py312"]
    assert "stage-system tesseract" in reasons["tesseract"]


def test_T085_local_overlay_is_nonexecutable(tmp_path):
    import json

    p = tmp_path / "local.json"
    p.write_text(
        json.dumps(
            {
                "schema": 1,
                "items": [
                    {
                        "id": "sample",
                        "owner": "file",
                        "route": "P",
                        "baseline": "1",
                        "requires": ["nodejs"],
                    }
                ],
                "choices": {},
                "features": {},
            }
        )
    )
    c = apps_catalog.load(ROOT, p)
    assert c["items"]["sample"]["owner"] == "guide"
    assert (
        apps_plan.resolve(c, apps_plan.intent(["sample"]), {})["status"]
        == "MANUAL_REQUIRED"
    )


def test_T025_T026_T027_T082_local_stack(tmp_path):
    path = tmp_path / "stack.toml"
    path.write_text("""schema = 1
[runner]
version = "3"
url = "https://example.invalid/private"
host = "localhost"
port = 1
[models]
primary = "private"
light = "private"
[manual-js]
version = "1"
node_min = "99.0.0"
package = "private"
[manual-py]
version = "2"
python = "3.13.10"
python_build = "private"
""")
    c = apps_catalog.load(ROOT, path)
    p = apps_plan.resolve(
        c, apps_plan.intent(["manual-js", "manual-py", "model-light"]), {}
    )
    assert "private" not in str(c) and "private" not in str(p)
    rows = {r["id"]: r for r in p["actions"]}
    assert rows["manual-js"]["operation"] == "block"
    assert "99.0.0" in rows["manual-js"]["reason"]
    assert "py313" in rows and "runner" in rows
    message = rows["manual-py"]["reason"]
    assert (
        "distribution" in message
        and "lock" in message
        and "separate" in message
        and "previous" in message
    )
    assert "No global" in rows["manual-js"]["reason"]
    assert not any(r["operation"] in ("install", "update") for r in rows.values())
    path.write_text(path.read_text().replace("99.0.0", "1.0.0"))
    c = apps_catalog.load(ROOT, path)
    p = apps_plan.resolve(c, apps_plan.intent(["manual-js"]), {})
    assert p["status"] == "MANUAL_REQUIRED" and "lock" in p["actions"][-1]["reason"]


def test_T090_old_client_requires_bridge(monkeypatch):
    from core import pack_update_catalog as policy

    with monkeypatch.context() as old:
        old.setattr(
            policy,
            "_SOURCE_PREFIXES",
            ("/greatgc-flow/ContentFlow/releases/download/",),
        )
        policy.validate_source_url(BASE + "ContentFlow" + TAIL)
        with pytest.raises(ValueError):
            policy.validate_source_url(BASE + "Engram" + TAIL)
    policy.validate_source_url(BASE + "Engram" + TAIL)
