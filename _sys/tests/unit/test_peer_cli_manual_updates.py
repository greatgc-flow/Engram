# _sys/tests/unit/test_peer_cli_manual_updates.py
"""Peer CLIs (claude, codex, agy) are updated only by hand (PeerHub issue #1154).

The shipped defaults catalog must keep them out of discovery and out of the
updater's self-update list.
"""
from __future__ import annotations

import json
import shutil
import sys

from _sys.core.root import find_root

SYS_DIR = find_root(__file__)
sys.path.insert(0, str(SYS_DIR / "checks"))
sys.path.insert(0, str(SYS_DIR / "core"))

import check_tool_updates as ctu  # noqa: E402

DEFAULTS_CATALOG = SYS_DIR / "defaults" / "tool-catalog.v1.json"


def _load_catalog() -> dict:
    return json.loads(DEFAULTS_CATALOG.read_text(encoding="utf-8"))


def _peer_ids(catalog: dict) -> set[str]:
    ids = {
        tool["tool_id"]
        for tool in catalog["tools"]
        if tool.get("install", {}).get("mechanism") == "npm_peer"
    }
    ids.add("agy")
    return ids


def test_shipped_catalog_marks_peer_clis_manual():
    catalog = _load_catalog()
    tools = {tool["tool_id"]: tool for tool in catalog["tools"]}
    peers = _peer_ids(catalog)
    assert {"claude", "codex", "agy"} <= peers
    for tool_id in peers:
        assert tools[tool_id]["source"].get("discovery_provider") == "manual", tool_id
    # A manual bump still needs to know the npm package.
    assert tools["claude"]["source"]["discovery_id"] == "@anthropic-ai/claude-code"
    assert tools["codex"]["source"]["discovery_id"] == "@openai/codex"


def test_shipped_catalog_has_no_self_update_tools():
    for tool in _load_catalog()["tools"]:
        assert tool.get("update", {}).get("mechanism") != "self_update", tool["tool_id"]


def _use_shipped_catalog(tmp_path, monkeypatch):
    shutil.copyfile(DEFAULTS_CATALOG, tmp_path / "tool-catalog.v1.json")
    runtimes_path = tmp_path / "runtimes.json"
    runtimes_path.write_text(json.dumps({"tools": {}, "runtimes": {}}), encoding="utf-8")
    monkeypatch.setattr(ctu, "RUNTIMES_PATH", runtimes_path)
    monkeypatch.setattr(ctu, "CATALOG_PATH", tmp_path / "tool-catalog.v1.json")
    monkeypatch.setattr(ctu, "ARCHIVE_ROOT", tmp_path / "_archive" / "tool-updates")
    monkeypatch.setattr(ctu, "DISCOVERY_CACHE_PATH", tmp_path / "tool_discovery_cache.json")


def test_iter_discoverable_entries_reports_peers_as_manual(tmp_path, monkeypatch):
    _use_shipped_catalog(tmp_path, monkeypatch)
    peers = _peer_ids(_load_catalog())
    entries = {
        name: (section, provider, error, reason)
        for section, name, _cfg, provider, error, reason
        in ctu._iter_discoverable_entries({"tools": {}, "runtimes": {}})
    }
    for tool_id in peers:
        assert entries[tool_id] == ("catalog", None, None, "manual"), tool_id


def test_discover_updates_never_resolves_peers(tmp_path, monkeypatch):
    _use_shipped_catalog(tmp_path, monkeypatch)
    calls: list[str] = []

    def fake_resolve_latest(**kwargs):
        calls.append(kwargs["tool_name"])
        return {"status": "ok", "latest_version": "999.0.0"}

    monkeypatch.setattr(ctu.version_resolver, "resolve_latest", fake_resolve_latest)
    payload = ctu.discover_updates(only=["claude", "codex", "agy"])[0]

    assert calls == []
    assert payload["errors"] == []
    assert payload["updates_discovered"] == []
    reasons = {item["component"]: item["reason"] for item in payload["not_checked"]}
    assert reasons == {"claude": "manual", "codex": "manual", "agy": "manual"}
