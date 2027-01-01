from pathlib import Path
import json
import shutil
import subprocess

import pytest
from core import apps_catalog as catalog
from core import apps_plan as plan

ROOT = Path(__file__).resolve().parents[2]


def test_retry_command_replays_powershell_arguments():
    import os

    shell = shutil.which("pwsh") or shutil.which("powershell")
    if os.name != "nt" or shell is None:
        pytest.skip("Windows PowerShell command rendering")
    path = "cash$variable and 'quote'.json"
    command = plan.retry_command("update", ["--add", "demo@shared=2"], output=path)
    result = subprocess.run([shell, "-NoProfile", "-Command",
                             "$variable = 'expanded'; function engram { ConvertTo-Json -Compress -InputObject $args }; "
                             + command.removeprefix("Run ")], capture_output=True, text=True, check=True)
    assert json.loads(result.stdout)[-1] == path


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
    variant = c["items"]["pandoc"]["variants"][0]
    body = resolve(c, operation="update", exact={"pandoc@shared": variant["pin"]},
                   allow_in_use=["pandoc@shared"])
    body["writer_review"] = {"targets": {"file:pandoc@shared": [None, variant["pin"]]}, "consumers": []}
    jsonschema.validate(body, schema)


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


def test_T005_T006_exact_kit(c):
    assert ids(resolve(c, "pk.nw")) == []
    assert ids(resolve(c, "pk.portable-productivity")) == [
        "7zr",
        "7zip",
        "dasel",
        "everything",
        "grepwin",
        "miller",
    ]


def test_T016_no_optional_addons(c):
    assert ids(resolve(c, "notepad++")) == ["notepad++"]


def test_T020_exact_native_speech(c):
    with pytest.raises(ValueError, match="stt-manual"):
        resolve(c, features=["stt"], choices={"speech": "faster-whisper"})
    assert "faster-whisper" in ids(resolve(c, features=["stt-manual"]))


def test_T022_keep_exact_filter(c):
    assert set(ids(resolve(c, "jq", "@json", choices={"json": "dasel"}))) == {
        "jq",
        "dasel",
    }


def test_T004_profile_expansion(c):
    rows = resolve(c, "pk.all-curated")["actions"]
    assert [r["id"] for r in rows if r["owner"] == "external"] == ["winps"]
    selected = [r["id"] for r in rows if r["owner"] != "external"]
    assert len(selected) == 20
    assert set(selected) == set(c["profiles"]["pk.all-curated"])
    assert {"compareplus", "jsontools"}.isdisjoint(selected)


def test_T019_exact_host_reason(c):
    p = resolve(c, "compareplus", "vscode")
    host = next(row for row in p["actions"] if row["id"] == "notepad++")
    assert "compareplus -> notepad++" in host["reason"]


def test_T072_language_with_existing_english(c):
    existing = {
        "installed": {
            "tessdata-eng": plan.digest(c["items"]["tessdata-eng"]["variants"][0])
        }
    }
    p = plan.resolve(c, plan.intent(features=["ocr-ko"]), existing)
    assert "tessdata-eng" not in ids(p)
    assert (
        next(row for row in p["actions"] if row["id"] == "tessdata-kor")["operation"]
        == "install"
    )


def test_T024_pack_pair_existing_runtimes(c):
    facts = {
        "runtimes": {
            k: {"version": ver, "ref": plan.digest(ver)}
            for k, ver in [("py314", "3.14.10"), ("py312", "3.12.16")]
        }
    }
    p = plan.resolve(c, plan.intent(features=["pack-pair"]), facts)
    assert [
        (row["id"], row["operation"])
        for row in p["actions"]
        if row["owner"] == "python"
    ] == [("py312", "retain")]


def test_T046_editor_change_needs_new_plugin_review(c):
    c["items"]["notepad++"]["variants"][0]["pin"] = "9.0.0"
    for key in ("compareplus", "jsontools"):
        result = resolve(c, key)
        assert result["status"] == "BLOCKED"
        assert "compatibility" in result["actions"][-1]["reason"]


def test_T060_existing_host_route(c):
    row = resolve(c, "tesseract", portable_only=True)["actions"][-1]
    assert row["operation"] == "block" and row["download_bytes"] == 0
    assert "check-system tesseract" in row["reason"]


def test_T081_cpu_option(c):
    row = next(
        x
        for x in resolve(c, features=["accelerated"])["actions"]
        if x["id"] == "gpu-driver"
    )
    assert (
        row["operation"] == "guide"
        and "CPU" in row["reason"]
        and "--feature local-existing" in row["reason"]
    )


def test_T074_T077_T078_feature_guidance(c, capsys):
    from core import apps_cli

    request = plan.intent(
        ["render-external"], features=["ocr-ko", "compare-visio", "compare-word"]
    )
    facts = {"installed": {"ffmpeg": plan.digest(c["items"]["ffmpeg"]["variants"][0])}}
    body = plan.resolve(c, request, facts)
    assert (
        next(a for a in body["actions"] if a["id"] == "ffmpeg")["operation"] == "retain"
    )
    apps_cli._print_plan(body)
    preview = capsys.readouterr().out
    assert "ffmpeg" in preview and "no Windows production claim" in preview
    assert "existing inspection" in preview and "identical PDF SHA-256" in preview
    assert "Word desktop COM" in preview and "Visio desktop COM" in preview
    assert "plain text" in preview
    assert body["feature_guidance"]["render-external"] in preview


def test_T078_registration_is_per_format(c, monkeypatch, capsys):
    import json
    from core import apps_cli, apps_handoff

    monkeypatch.setattr(apps_handoff, "office_registered", lambda key: key == "word")
    args = ["check", "--feature", "compare-word", "--feature", "compare-visio", "--json"]
    assert apps_cli._main(ROOT, args) == 3
    rows = {r["id"]: r for r in json.loads(capsys.readouterr().out)["body"]["actions"]}
    assert rows["word"]["operation"] == "guide"
    assert "registered" in rows["word"]["reason"]
    assert rows["visio"]["operation"] == "block"
    assert rows["winmerge"]["operation"] != "block"

from apps_pip_fixture import mutable_original, offline_pip, pip_source, preview as pip_preview
from apps_pip_fixture import runtime_home, wheel as pip_wheel


@pytest.mark.timeout(180)
def test_unknown_pip_origin_resolves_with_editable_direct_set(offline_pip):
    body = pip_preview(offline_pip)["body"]
    assert body["status"] == "READY", body
    assert body["target"]["direct"] == {"greeting": "greeting==1.0"}
    assert sorted(body["target"]["packages"]) == ["greeting", "helper", "pip"]
    assert any("origin" in line.lower() for line in body["notes"])


@pytest.mark.parametrize("source", ["index", "direct", "transitive"])
@pytest.mark.timeout(180)
def test_pip_source_only_preview_names_package_without_running_backend(offline_pip, source):
    from apps_pip_fixture import apply
    root, _, index = offline_pip
    apply(offline_pip)
    marker = root / "backend-ran"
    archive = index / "source_only-1.0.tar.gz"
    import tarfile
    import io
    with tarfile.open(archive, "w:gz") as out:
        data = f"from pathlib import Path; Path({str(marker)!r}).touch()".encode()
        info = tarfile.TarInfo("source_only-1.0/setup.py")
        info.size = len(data)
        out.addfile(info, io.BytesIO(data))
    request = "source-only"
    if source == "direct":
        request += " @ " + archive.as_uri()
    elif source == "transitive":
        pip_wheel(index, "parent-pkg", "1.0", ("source-only @ " + archive.as_uri(),))
        request = "parent-pkg"
    body = pip_preview(offline_pip, operation="add", requirements=[request])["body"]
    assert body["status"] == "BLOCKED"
    assert "source-only" in str(body["notes"])
    assert not marker.exists()


@pytest.mark.timeout(180)
def test_takeover_names_exact_closure_mismatch_and_missing_runtime(mutable_original):
    _, original, index = mutable_original
    (index / "helper-1.0-py3-none-any.whl").rename(index / "withheld")
    pip_wheel(index, "helper", "2.0")
    body = pip_preview(mutable_original)["body"]
    assert body["status"] == "BLOCKED"
    assert "helper" in str(body["notes"])
    config = original / "pyvenv.cfg"
    config.write_text("home = " + str(original / "missing-runtime") + "\nversion = 3.13.0\n")
    body = pip_preview(mutable_original)["body"]
    assert body["status"] == "BLOCKED"
    assert "runtime" in str(body["notes"]).lower()


@pytest.mark.timeout(180)
def test_private_preview_diagnostics_stay_local(offline_pip, capsys):
    import json
    from core import apps_cli
    root, original, index = offline_pip
    private = root.parent / "private-preview.json"
    assert apps_cli._main(root, [
        "environment", "preview", "sample", "--takeover", str(original),
        "--runtime", runtime_home(original),
        "--index", str(index), "--write-plan", str(private),
    ]) == 0
    assert json.loads(private.read_text("utf-8"))["body"]["target"]["original"]["path"] == str(original)
    assert str(original) not in capsys.readouterr().out


def test_embedded_pip_runtime_with_site_override_is_withheld(tmp_path, monkeypatch):
    from core import apps_pip_runtime

    home = tmp_path / "embedded"
    home.mkdir()
    (home / "python313._pth").write_text("python313.zip\nimport site\n", encoding="utf-8")
    original = tmp_path / "venv"
    original.mkdir()
    (original / "pyvenv.cfg").write_text(
        f"home = {home}\nversion = 3.13.1\ninclude-system-site-packages = false\n", encoding="utf-8",
    )
    monkeypatch.setattr(apps_pip_runtime, "_run", lambda *a, **k: pytest.fail("The embedded runtime started."))
    with pytest.raises(ValueError, match=r"\._pth configuration"):
        apps_pip_runtime.select_retained_runtime(tmp_path, original, home, tmp_path / "stage")
