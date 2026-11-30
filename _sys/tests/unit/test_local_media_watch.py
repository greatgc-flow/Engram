"""Watch only complete MarkItDown run receipts and serve a private loopback snapshot."""
from contextlib import closing
import http.client
import json
import os
from threading import Thread

import pytest

from test_local_media_plan import TOOLS, inventory
from test_markitdown_portal import report, row


@pytest.fixture
def portal(monkeypatch):
    monkeypatch.syspath_prepend(str(TOOLS))
    import local_media_portal
    import local_media_watch
    return local_media_portal, local_media_watch


def publish(root, ident, payload, timestamp):
    run = root / ident
    run.mkdir(exist_ok=True)
    target = run / "results.json"
    target.write_text(json.dumps(payload) if not isinstance(payload, str) else payload, encoding="utf-8")
    os.utime(target, ns=(timestamp, timestamp))
    return run


def test_watch_waits_for_published_runs_and_keeps_last_good(portal, tmp_path):
    dashboard, watching = portal
    accept = lambda batch: dashboard.snapshot(inventory(), markitdown_report=batch)
    watch = watching.ReportWatch(tmp_path, accept, interval=0)
    publish(tmp_path, ".markitdown-staging", report(row(source="staging/old.txt")), 1_000_000_000)
    watch.refresh()
    assert watch.status == "waiting" and watch.model is None

    first = publish(tmp_path, "a" * 32, report(row()), 2_000_000_000)
    watch.refresh()
    assert watch.status == "current" and watch.model["findings"][0]["source"] == "inbox/회의자료.pptx"
    revision = watch.revision
    watch.refresh()
    assert watch.revision == revision

    newer = publish(tmp_path, "b" * 32, "{ partially written", 3_000_000_000)
    watch.refresh()
    assert watch.status == "stale" and watch.model["findings"][0]["source"].endswith(".pptx")
    refresh_revision = watch.revision
    watch.refresh()
    assert watch.revision == refresh_revision

    publish(tmp_path, "b" * 32, report(row(source="inbox/new.pdf", reason="ocr_required")), 4_000_000_000)
    watch.refresh()
    assert watch.status == "current" and watch.model["findings"][0]["reason"] == "needs-ocr"
    (newer / "results.json").unlink()
    watch.refresh()
    assert watch.model["findings"][0]["source"] == "inbox/new.pdf" and watch.status == "stale"
    assert (first / "results.json").exists()


def test_watch_ignores_linked_run_and_report_files(portal, tmp_path):
    _, watching = portal
    root = tmp_path / "Reports"
    root.mkdir()
    outside = publish(tmp_path, "outside", report(row()), 2_000_000_000)
    try:
        (root / ("a" * 32)).symlink_to(outside, target_is_directory=True)
        (root / ("b" * 32)).mkdir()
        (root / ("b" * 32) / "results.json").symlink_to(outside / "results.json")
    except OSError:
        pytest.skip("symbolic links unavailable")
    watch = watching.ReportWatch(root, lambda _: pytest.fail("read linked report"), interval=0)
    watch.refresh()
    assert watch.status == "waiting" and watch.model is None
    with pytest.raises(ValueError):
        watching.ReportWatch(root / ("a" * 32), lambda x: x)


def test_live_endpoint_is_read_only_and_only_uses_its_loopback_origin(portal):
    _, watching = portal
    with watching.server(lambda: ('"r1"', b"<!doctype html>portal")) as httpd:
        thread = Thread(target=httpd.serve_forever)
        thread.start()
        port = httpd.server_port
        assert httpd.server_address[0] == "127.0.0.1"
        def request(method, path, **headers):
            with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=5)) as client:
                client.request(method, path, headers=headers)
                response = client.getresponse()
                return response.status, response.headers, response.read()
        try:
            good, headers, content = request("GET", httpd.portal_path)
            assert good == 200 and content.endswith(b"portal")
            assert headers["Cache-Control"] == "no-store" and headers["Referrer-Policy"] == "no-referrer"
            assert request("GET", httpd.portal_path, **{"If-None-Match": '"r1"'})[0] == 304
            assert request("GET", "/")[0] == 404
            assert request("GET", httpd.portal_path, Host="elsewhere.invalid")[0] == 403
            assert request("GET", httpd.portal_path, Origin="https://elsewhere.invalid")[0] == 403
            assert request("POST", httpd.portal_path)[0] == 405
        finally:
            httpd.shutdown()
            thread.join(timeout=5)


def test_snapshot_csp_stays_offline_and_live_enables_only_same_origin(portal):
    dashboard, _ = portal
    initial = dashboard.snapshot(inventory())
    assert "connect-src 'none'" in dashboard.render(initial)
    live = dashboard.render(initial, watch_status="waiting")
    assert "connect-src 'self'" in live and "Waiting for a complete report" in live
