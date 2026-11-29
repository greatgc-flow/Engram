"""Import the actual markitdown-gc local-only batch report into the media portal."""
from collections import Counter
import json
from pathlib import Path
import subprocess
import sys

import pytest

from test_local_media_plan import TOOLS, inventory


def row(**changes):
    return {"source": "inbox/회의자료.pptx", "status": "review", "reason": "office_content_requires_review",
            "member": None, "detail": "ppt/charts/chart1.xml", "next_action": "Review the source.",
            "sha256": "a" * 64, "output": None} | changes


def report(*rows, mode="preview"):
    counts = dict.fromkeys(("eligible", "saved", "reused", "review", "error"), 0)
    counts.update(Counter(item["status"] for item in rows))
    return {"schema": 1, "mode": mode, "counts": counts, "files": list(rows)}


@pytest.fixture
def portal(monkeypatch):
    monkeypatch.syspath_prepend(str(TOOLS))
    import local_media_portal
    return local_media_portal


def test_imports_ordinary_exclusions_even_when_the_rest_are_eligible(portal):
    clean = row(source="inbox/notes.md", status="eligible", reason="complete", detail=None, next_action=None)
    empty = row(source="inbox/empty.txt", reason="empty", detail=None)
    model = portal.snapshot(inventory(), markitdown_report=report(clean, row(), empty))
    assert model["batch"]["eligible"] == 1
    assert [(item["source"], item["reason"], item["capability"]) for item in model["findings"]] == [
        ("inbox/empty.txt", "fidelity-review", "plain-text"),
        ("inbox/회의자료.pptx", "fidelity-review", "office-structure"),
    ]
    assert model["findings"][1]["locator"] == "ppt/charts/chart1.xml"


def test_archive_members_and_unread_sources_remain_visible(portal):
    blob = row(source="inbox/자료.zip", reason="archive_members_require_review", detail=None, members=[
        {"reason": "ocr_required", "member": "images/scan.png", "detail": None, "next_action": "Run OCR."},
        {"reason": "unsupported", "member": "nested/archive.zip / clip.bin", "detail": None,
         "next_action": "Review the source."},
    ])
    missing = row(source="inbox/unreadable.pdf", status="error", reason="io_error", detail="PermissionError",
                  sha256=None, source_path="C:\\private\\unreadable.pdf")
    model = portal.snapshot(inventory(), markitdown_report=report(blob, missing))
    findings = model["findings"]
    assert len(findings) == 3 and findings[0]["source_sha256"] is None
    assert any(item["locator"] == "images/scan.png" and item["reason"] == "needs-ocr" for item in findings)
    assert any(item["locator"] == "nested/archive.zip / clip.bin" for item in findings)
    html = portal.render(model)
    assert "Source hash unavailable" in html and "C:\\private" not in html
    assert "2 sources" in html and "1 error" in html


def test_converter_report_keeps_both_reported_case_collision_paths(portal):
    report_rows = [row(source=path, reason="output_name_collision")
                   for path in ("inbox/File.txt", "inbox/file.txt")]
    model = portal.snapshot(inventory(), markitdown_report=report(*report_rows))
    assert {item["source"] for item in model["findings"]} == {"inbox/File.txt", "inbox/file.txt"}


@pytest.mark.parametrize("change", ["count", "status", "digest", "missing output", "path"])
def test_invalid_conversion_receipt_does_not_look_clean(portal, change):
    converted = row(status="saved", reason="complete", output="Complete/a.md", detail=None, next_action=None)
    payload = report(converted, mode="convert")
    if change == "count":
        payload["counts"]["saved"] = 0
    elif change == "status":
        converted["status"] = "eligible"
    elif change == "digest":
        converted["sha256"] = None
    elif change == "missing output":
        converted["output"] = None
    elif change == "path":
        converted["source"] = "../outside"
    with pytest.raises(ValueError):
        portal.snapshot(inventory(), markitdown_report=payload)


def test_cli_opens_a_native_results_report_without_converting_again(tmp_path):
    host, results, output = (tmp_path / name for name in ("host.json", "results.json", "portal.html"))
    host.write_text(json.dumps(inventory()), encoding="utf-8")
    payload = report(row(reason="ocr_required", source="inbox/scanned.pdf", detail=None))
    results.write_text(json.dumps(payload), encoding="utf-8")
    original = results.read_bytes()
    args = [sys.executable, "-I", "-B", str(TOOLS / "local_media_portal.py"), str(host),
            "--markitdown-report", str(results), "--output", str(output)]
    result = subprocess.run(args, cwd=tmp_path, capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert "OCR required" in output.read_text(encoding="utf-8")
    assert results.read_bytes() == original
