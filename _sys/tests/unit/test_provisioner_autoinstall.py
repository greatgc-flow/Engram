"""Tests for provisioner.py's D10 ensure_tool/ensure_peer_cli auto-install path.

All filesystem operations happen under tmp_path (never the real _sys/tools).
The tests control network, npm and process visibility. Extraction, flattening,
checksum and manifest logic run for real.
"""
import json
import sys
import zipfile
import pytest
from pathlib import Path

from _sys.core.root import find_root

SYS_DIR = find_root(__file__)  # _sys/
sys.path.insert(0, str(SYS_DIR / "core"))
import provisioner as pv  # noqa: E402


@pytest.fixture(autouse=True)
def idle_processes(monkeypatch):
    import psutil

    monkeypatch.setattr(psutil, "process_iter", lambda attrs: ())


def _make_sys_dir(tmp_path: Path, tools: dict | None = None, peers: dict | None = None, catalog_tools: list | None = None) -> Path:
    sys_dir = tmp_path / "_sys"
    sys_dir.mkdir(parents=True, exist_ok=True)
    (sys_dir / "runtimes.json").write_text(
        json.dumps({"_comment": "test", "runtimes": {}, "tools": tools or {}}), encoding="utf-8"
    )
    if catalog_tools is not None:
        (sys_dir / "tool-catalog.v1.json").write_text(
            json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", "tools": catalog_tools}), encoding="utf-8"
        )
    elif peers:
        converted = []
        for p_id, p_cfg in peers.items():
            t_cfg = (tools or {}).get(p_id, {})
            mech = t_cfg.get("install_mechanism")
            if not mech:
                mech = "exe_tool" if "native_binary" in p_cfg else "npm_peer"
            converted.append({
                "tool_id": p_id,
                "enabled": True,
                "aliases": [p_id] + (p_cfg.get("node_ids") or []),
                "version": t_cfg.get("version"),
                "source": {

                    "url": t_cfg.get("url", ""),
                    "discovery_provider": "npm" if mech == "npm_peer" else "manual",
                    "discovery_id": p_cfg.get("npm_package") or t_cfg.get("discovery_id"),
                },
                "install": {
                    "mechanism": mech,
                    "bin": f"{p_id}.cmd" if mech == "npm_peer" else f"{p_id}.exe",
                    "install_subdir": f"tools/{p_id}",
                },
                "canary": t_cfg.get("canary"),
            })
        (sys_dir / "tool-catalog.v1.json").write_text(
            json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", "tools": converted}), encoding="utf-8"
        )
    else:
        (sys_dir / "tool-catalog.v1.json").write_text(
            json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", "tools": []}), encoding="utf-8"
        )
    (sys_dir / "tools").mkdir(parents=True, exist_ok=True)
    (sys_dir / "data" / "setup-files").mkdir(parents=True, exist_ok=True)
    return sys_dir



def test_review_delegated_refuses_foreign_launcher(tmp_path, monkeypatch):
    entry = {"tool_id": "demo", "enabled": True, "install": {"mechanism": "exe_tool"},
             "update": {"mechanism": "self_update"}}
    root = _make_sys_dir(tmp_path, catalog_tools=[entry])
    prefix = pv.npm_global_dir(root)
    prefix.mkdir(parents=True)
    (prefix / "demo.cmd").touch()
    monkeypatch.setattr(pv.subprocess, "run", lambda *a, **kw: pytest.fail("started foreign launcher"))
    result = pv.self_update_peer("demo", root)
    assert result["status"] == "in_use_deferred"
    assert "belongs to npm" in result["detail"] and "update the package" in result["detail"]
    assert not (root / "tools/demo/.install_manifest.json").exists()


@pytest.mark.parametrize("fault", ["read", "write"])
def test_review_unavailable_queue_keeps_current_launch(tmp_path, monkeypatch, capsys, fault):
    cfg = {"version": "2", "bin": "demo.exe"}
    root = _make_sys_dir(tmp_path, {"demo": cfg})
    active = root / "tools/demo"
    active.mkdir()
    (active / "demo.exe").touch()
    (active / ".install_manifest.json").write_text(
        json.dumps({"declared_version": "2", "source_config_hash": pv._canon_hash(cfg)}))
    pv._add_deferred(root, "other", "runtime")
    queue = pv._get_deferred_path(root)
    original = queue.read_bytes()
    monkeypatch.setattr(pv, "ensure_runtime", lambda *a: {"status": "already_current"})

    def fail(*args):
        raise PermissionError("queue unavailable")

    monkeypatch.setattr(pv, "_load_deferred" if fault == "read" else "_save_deferred", fail)
    assert pv.ensure_tool("demo", sys_dir=root)["status"] == "already_current"
    assert queue.read_bytes() == original
    assert len(capsys.readouterr().err.splitlines()) == 1


def test_review_current_ensure_does_not_unpin_recovery(tmp_path, monkeypatch):
    from core import backups

    cfg = {"version": "2", "bin": "demo.exe", "preserve_paths": ["settings"]}
    root = _make_sys_dir(tmp_path, {"demo": cfg})
    active = root / "tools/demo"
    active.mkdir()
    (active / "demo.exe").touch()
    ref = backups.create(root, "legacy-old", active, reason="test", op_id="provision-demo", label="demo")
    backups.pin(ref)
    active.mkdir()
    (active / "demo.exe").touch()
    (active / ".install_manifest.json").write_text(
        json.dumps({"declared_version": "2", "source_config_hash": pv._canon_hash(cfg)}))
    marker = ref.path / backups.MARKER
    original = marker.read_bytes()
    assert pv.ensure_tool("demo", sys_dir=root, isolated=True)["status"] == "already_current"
    assert marker.read_bytes() == original


@pytest.mark.parametrize("entry", [
    {"kind": "tool", "name": []}, {"kind": [], "name": "bad"}, None,
    {"kind": "peer", "name": "bad", "attempts": "5"},
])
def test_malformed_queue_keeps_launch_and_other_entries(tmp_path, monkeypatch, capsys, entry):
    cfg = {"version": "2", "bin": "demo.exe"}
    root = _make_sys_dir(tmp_path, {"demo": cfg})
    active = root / "tools/demo"
    active.mkdir()
    (active / "demo.exe").touch()
    (active / ".install_manifest.json").write_text(
        json.dumps({"declared_version": "2", "source_config_hash": pv._canon_hash(cfg)}))
    queue = pv._get_deferred_path(root)
    pv._save_deferred(root, {"peer:bad": entry, "runtime:other": {"kind": "runtime", "name": "other"}})
    monkeypatch.setattr(pv, "ensure_runtime", lambda *a: {"status": "already_current"})
    assert pv.ensure_tool("demo", sys_dir=root)["status"] == "already_current"
    assert json.loads(queue.read_text()) == {"peer:bad": entry}
    assert len(capsys.readouterr().err.splitlines()) == 1


@pytest.mark.parametrize("error", ["denied", "damaged", "busy"])
def test_native_lock_creation_failure_keeps_launch(tmp_path, monkeypatch, capsys, error):
    from core import env_lock, env_ops

    cfg = {"version": "2", "bin": "demo.exe", "url": "https://example.invalid/demo.exe"}
    root = _make_sys_dir(tmp_path, {"demo": cfg})
    active = root / "tools/demo"
    active.mkdir()
    (active / "demo.exe").write_bytes(b"old")
    monkeypatch.setattr(pv, "_default_sys_dir", lambda: root)
    monkeypatch.setattr(pv, "_secure_download", lambda *a: pytest.fail("download after lock denial"))

    def deny(*args):
        if error == "damaged":
            raise env_ops.JournalDamaged("cannot create writer lock")
        if error == "busy":
            raise env_lock.EnvLockBusy({"op_id": "cannot create writer lock", "pid": 1})
        raise PermissionError("cannot create writer lock")

    monkeypatch.setattr(env_lock, "acquire", deny)
    assert pv._cli_ensure_tool(["demo"]) == 0
    output = capsys.readouterr()
    assert not output.out and output.err.count("\n") == 1
    assert "cannot create writer lock" in output.err
    assert (active / "demo.exe").read_bytes() == b"old"


def _npm_package(prefix, name, version):
    manifest = prefix / "node_modules" / name / "package.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({"name": name, "version": version}))


def _make_fixture_zip(dest: Path, exe_name: str, nested: bool = True) -> None:
    with zipfile.ZipFile(dest, "w") as zf:
        arcname = f"{exe_name}-1.0.0/{exe_name}" if nested else exe_name
        zf.writestr(arcname, b"fake binary contents")


def _make_deploy_ctx(tmp_path: Path, runtimes: dict) -> tuple[Path, dict]:
    sys_dir = _make_sys_dir(tmp_path, {})
    (sys_dir / "runtimes.json").write_text(
        json.dumps({"runtimes": runtimes, "tools": {}}), encoding="utf-8"
    )
    venv_py = sys_dir / "env" / "venv" / "Scripts" / "python.exe"
    venv_py.parent.mkdir(parents=True)
    venv_py.write_bytes(b"fake venv python")
    return sys_dir, {
        "base_dir": tmp_path,
        "sys_dir": sys_dir,
        "args": [],
        "state": {},
    }


class TestDeployOutcomeTruthfulness:
    @pytest.mark.parametrize("returncode", [0, 0xC0000135, -1073741515])
    def test_windows_canary_diagnoses_missing_runtime(self, monkeypatch, tmp_path, returncode):
        monkeypatch.setattr(pv.sys, "platform", "win32")
        monkeypatch.setattr(pv.subprocess, "run", lambda *args, **kwargs:
                            pv.subprocess.CompletedProcess(args, returncode, b"", b""))
        ok, detail = pv._run_canary(tmp_path, {"argv": ["fixture.exe"]})
        assert ok is (returncode == 0)
        if returncode:
            assert "Microsoft Visual C++ v14 Redistributable (x64)" in detail
            assert "0xC0000135" in detail

    def test_scoped_current_tool_does_not_require_system_dlls(self, monkeypatch, tmp_path):
        sys_dir, ctx = _make_deploy_ctx(tmp_path, {})
        (sys_dir / "runtimes.json").write_text(json.dumps({
            "runtimes": {}, "tools": {"fixture": {
                "version": "1", "windows_runtime_dlls": ["vcruntime140_1.dll"],
            }},
        }), encoding="utf-8")
        dest = sys_dir / "tools/fixture"
        dest.mkdir(parents=True)
        (dest / "fixture.exe").touch()
        (dest / "vcruntime140_1.dll").touch()
        ctx["only"] = ["fixture"]
        monkeypatch.setattr(pv.sys, "platform", "win32")
        monkeypatch.setenv("SystemRoot", str(tmp_path))
        monkeypatch.setattr(pv, "_already_current", lambda *args: True)
        monkeypatch.setattr(pv, "_install_atomic", lambda *args, **kwargs: pytest.fail("started install"))
        assert pv.deploy(ctx)["status"] == "success"

    def test_success_result_with_missing_postcondition_fails_deploy(self, monkeypatch, tmp_path):
        sys_dir, ctx = _make_deploy_ctx(tmp_path, {
            "nodejs": {"version": "1.0.0", "url": "https://example/node.zip"}
        })
        monkeypatch.setattr(
            pv, "ensure_runtime",
            lambda *_args, **_kwargs: {"status": "success", "detail": "reported success"},
        )
        monkeypatch.setattr(
            pv.subprocess, "run",
            lambda *args, **kwargs: type("R", (), {"returncode": 0})(),
        )

        result = pv.deploy(ctx)

        assert result["status"] == "failed"
        assert result["failed"] == [{
            "component": "nodejs",
            "status": "postcondition_failed",
            "detail": "installer reported success but the expected installed path is absent",
        }]
        assert ctx["state"]["failed"] == result["failed"]
        assert not (sys_dir / "env" / "nodejs" / "node.exe").exists()

    def test_deploy_stops_at_refused_target(self, monkeypatch, tmp_path):
        _sys_dir, ctx = _make_deploy_ctx(tmp_path, {
            "nodejs": {"version": "1.0.0", "url": "https://example/node.zip"},
            "git": {"version": "2.0.0", "url": "https://example/git.zip"},
        })
        ctx["only"] = ["nodejs", "git"]
        calls = []

        def ensure(name, **kwargs):
            calls.append(name)
            return {"status": "in_use_deferred", "detail": "active lease"}

        monkeypatch.setattr(
            pv, "ensure_runtime", ensure,
        )
        monkeypatch.setattr(
            pv.subprocess, "run",
            lambda *args, **kwargs: type("R", (), {"returncode": 0})(),
        )

        result = pv.deploy(ctx)

        assert calls == ["nodejs"]
        assert result["status"] == "failed"
        assert result["failed"] == []
        assert result["deferred"] == [{
            "component": "nodejs",
            "status": "in_use_deferred",
            "detail": "active lease",
        }]
        assert result["completed"] == []
        assert result["refused"] == "nodejs"
        assert result["untouched"] == ["git"]
        assert pv._exit_code(result) != 0


class TestEnsureToolZip:
    def test_missing_tool_installs_and_flattens_nested_zip(self, monkeypatch, tmp_path):
        sys_dir = _make_sys_dir(tmp_path, {
            "ripgrep": {
                "version": "15.1.0",
                "url": "https://example/ripgrep.zip",
                "install_mechanism": "zip_tool",
                "bin": "rg.exe",
            }
        })

        def fake_download(url, dest_path):
            _make_fixture_zip(dest_path, "rg.exe", nested=True)

        monkeypatch.setattr(pv, "_secure_download", fake_download)

        res = pv.ensure_tool("ripgrep", sys_dir=sys_dir)

        assert res["status"] == "success"
        active_exe = sys_dir / "tools" / "ripgrep" / "rg.exe"
        assert active_exe.exists()
        assert active_exe.read_bytes() == b"fake binary contents"

        manifest = json.loads((sys_dir / "tools" / "ripgrep" / ".install_manifest.json").read_text(encoding="utf-8"))
        assert manifest["declared_version"] == "15.1.0"
        assert manifest["checksum_source"] == "computed_tls_trust"

        # temp dirs are gone, no _extract/_tmp leftovers
        leftovers = [p.name for p in (sys_dir / "tools").iterdir() if p.name != "ripgrep"]
        assert leftovers == []

    def test_already_current_skips_download(self, monkeypatch, tmp_path):
        cfg = {"version": "15.1.0", "url": "https://example/ripgrep.zip", "install_mechanism": "zip_tool"}
        sys_dir = _make_sys_dir(tmp_path, {"ripgrep": cfg})
        dest_dir = sys_dir / "tools" / "ripgrep"
        dest_dir.mkdir()
        (dest_dir / "ripgrep.exe").write_bytes(b"already installed")
        (dest_dir / ".install_manifest.json").write_text(
            json.dumps({"declared_version": "15.1.0", "source_config_hash": pv._canon_hash(cfg)}),
            encoding="utf-8",
        )

        called = []
        monkeypatch.setattr(pv, "_secure_download", lambda url, dest: called.append(url))

        res = pv.ensure_tool("ripgrep", sys_dir=sys_dir)

        assert res["status"] == "already_current"
        assert called == []

    def test_already_current_reinstalls_when_source_config_hash_changed(self, monkeypatch, tmp_path):
        """D11: a URL/checksum/canary change with no version bump must still
        be detected and trigger a reinstall (the version-only check used to
        miss this)."""
        cfg = {"version": "15.1.0", "url": "https://example/ripgrep-NEW.zip", "install_mechanism": "zip_tool"}
        sys_dir = _make_sys_dir(tmp_path, {"ripgrep": cfg})
        dest_dir = sys_dir / "tools" / "ripgrep"
        dest_dir.mkdir()
        (dest_dir / "ripgrep.exe").write_bytes(b"already installed")
        (dest_dir / ".install_manifest.json").write_text(
            json.dumps({"declared_version": "15.1.0", "source_config_hash": "stale-hash-from-old-url"}),
            encoding="utf-8",
        )

        def fake_download(url, dest_path):
            with zipfile.ZipFile(dest_path, "w") as zf:
                zf.writestr("ripgrep.exe", b"reinstalled")

        monkeypatch.setattr(pv, "_secure_download", fake_download)

        res = pv.ensure_tool("ripgrep", sys_dir=sys_dir)

        assert res["status"] == "success"
        assert (dest_dir / "ripgrep.exe").read_bytes() == b"reinstalled"

    def test_already_current_reinstalls_when_binary_missing(self, monkeypatch, tmp_path):
        """D11: a manually-deleted binary must not be silently reported as
        already_current just because the manifest still matches."""
        cfg = {"version": "15.1.0", "url": "https://example/ripgrep.zip", "install_mechanism": "zip_tool"}
        sys_dir = _make_sys_dir(tmp_path, {"ripgrep": cfg})
        dest_dir = sys_dir / "tools" / "ripgrep"
        dest_dir.mkdir()
        (dest_dir / ".install_manifest.json").write_text(
            json.dumps({"declared_version": "15.1.0", "source_config_hash": pv._canon_hash(cfg)}),
            encoding="utf-8",
        )
        # ripgrep.exe deliberately NOT created - simulates manual deletion

        def fake_download(url, dest_path):
            with zipfile.ZipFile(dest_path, "w") as zf:
                zf.writestr("ripgrep.exe", b"reinstalled")

        monkeypatch.setattr(pv, "_secure_download", fake_download)

        res = pv.ensure_tool("ripgrep", sys_dir=sys_dir)

        assert res["status"] == "success"
        assert (dest_dir / "ripgrep.exe").read_bytes() == b"reinstalled"

    def test_checksum_mismatch_is_governance_required_and_cleans_up(self, monkeypatch, tmp_path):
        sys_dir = _make_sys_dir(tmp_path, {
            "ripgrep": {
                "version": "15.1.0",
                "url": "https://example/ripgrep.zip",
                "install_mechanism": "zip_tool",
                "sha256": "0" * 64,
            }
        })

        def fake_download(url, dest_path):
            dest_path.write_bytes(b"not the real file")

        monkeypatch.setattr(pv, "_secure_download", fake_download)

        res = pv.ensure_tool("ripgrep", sys_dir=sys_dir)

        assert res["status"] == "governance_required"
        assert "Checksum mismatch" in res["detail"]
        assert list((sys_dir / "tools").iterdir()) == []

    def test_unknown_tool_errors(self, tmp_path):
        sys_dir = _make_sys_dir(tmp_path, {})
        res = pv.ensure_tool("nonexistent", sys_dir=sys_dir)
        assert res["status"] == "error"


class TestEnsureToolExe:
    def test_exe_tool_mechanism_installs(self, monkeypatch, tmp_path):
        sys_dir = _make_sys_dir(tmp_path, {
            "jq": {
                "version": "1.8.1",
                "url": "https://example/jq-windows-amd64.exe",
                "install_mechanism": "exe_tool",
                "bin": "jq.exe",
            }
        })

        def fake_download(url, dest_path):
            dest_path.write_bytes(b"fake jq binary")

        monkeypatch.setattr(pv, "_secure_download", fake_download)

        res = pv.ensure_tool("jq", sys_dir=sys_dir)

        assert res["status"] == "success"
        assert (sys_dir / "tools" / "jq" / "jq.exe").read_bytes() == b"fake jq binary"


class TestEnsurePeerCliNativeBinary:
    def test_antigravity_installs_exe_from_catalog(self, monkeypatch, tmp_path):
        catalog = [{
            "tool_id": "agy",
            "enabled": True,
            "aliases": ["agy", "ag", "antigravity"],
            "version": "1.0.7",
            "source": {"url": "https://example/agy.exe"},
            "install": {"mechanism": "exe_tool", "bin": "agy.exe"},
        }]
        sys_dir = _make_sys_dir(tmp_path, catalog_tools=catalog)

        monkeypatch.setattr(pv, "_secure_download", lambda url, dest: dest.write_bytes(b"fake agy exe"))

        res = pv.ensure_peer_cli("antigravity", sys_dir=sys_dir)
        assert res["status"] == "success"
        assert (sys_dir / "tools" / "agy" / "agy.exe").read_bytes() == b"fake agy exe"

    def test_resolves_via_node_id(self, monkeypatch, tmp_path):
        catalog = [{
            "tool_id": "agy",
            "enabled": True,
            "aliases": ["agy", "ag", "antigravity"],
            "version": "1.0.7",
            "source": {"url": "https://example/agy.exe"},
            "install": {"mechanism": "exe_tool", "bin": "agy.exe"},
        }]
        sys_dir = _make_sys_dir(tmp_path, catalog_tools=catalog)

        monkeypatch.setattr(pv, "_secure_download", lambda url, dest: dest.write_bytes(b"fake agy exe"))

        res = pv.ensure_peer_cli("ag", sys_dir=sys_dir)
        assert res["status"] == "success"
        assert (sys_dir / "tools" / "agy" / "agy.exe").read_bytes() == b"fake agy exe"

    def test_unknown_peer_errors(self, tmp_path):
        sys_dir = _make_sys_dir(tmp_path, catalog_tools=[])
        res = pv.ensure_peer_cli("nope", sys_dir=sys_dir)
        assert res["status"] == "error"



class TestEnsurePeerCliNpm:
    def _setup_npm_env(self, sys_dir: Path) -> None:
        node_exe = sys_dir / "env" / "nodejs" / "node.exe"
        node_exe.parent.mkdir(parents=True, exist_ok=True)
        node_exe.write_bytes(b"fake node")

    def test_npm_peer_installs_pinned_version(self, monkeypatch, tmp_path):
        sys_dir = _make_sys_dir(
            tmp_path,
            tools={"claude": {"version": "2.1.206", "discovery_id": "@anthropic-ai/claude-code", "install_mechanism": "npm_peer"}},
            peers={"claude": {"npm_package": "@anthropic-ai/claude-code", "node_ids": ["cc", "ca"]}},
        )
        self._setup_npm_env(sys_dir)

        calls = []

        class FakeCompleted:
            def __init__(self, stdout):
                self.stdout = stdout

        def fake_run(argv, **kwargs):
            calls.append(argv)
            if "view" in argv:
                return FakeCompleted('"sha512-fakeintegrity"')
            prefix = pv.npm_global_dir(sys_dir)
            _npm_package(prefix, "@anthropic-ai/claude-code", "2.1.206")
            (prefix / "claude.cmd").touch()
            return FakeCompleted("")

        monkeypatch.setattr(pv.subprocess, "run", fake_run)

        res = pv.ensure_peer_cli("claude", sys_dir=sys_dir)

        assert res["status"] == "success"
        install_call = [c for c in calls if "install" in c][0]
        assert f"@anthropic-ai/claude-code@2.1.206" in install_call

        manifest = json.loads((sys_dir / "tools" / "claude" / ".install_manifest.json").read_text(encoding="utf-8"))
        assert manifest["declared_version"] == "2.1.206"
        assert manifest["checksum_source"] == "registry_integrity"

    def test_npm_peer_already_current_uses_peer_key_cmd_not_node_id(self, monkeypatch, tmp_path):
        catalog_entry = {
            "tool_id": "claude",
            "enabled": True,
            "aliases": ["claude", "cc", "ca"],
            "version": "2.1.206",
            "source": {
                "discovery_id": "@anthropic-ai/claude-code",
            },
            "install": {
                "mechanism": "npm_peer",
                "bin": "claude.cmd",
                "install_subdir": "tools/claude",
            },
        }
        sys_dir = _make_sys_dir(tmp_path, catalog_tools=[catalog_entry])
        self._setup_npm_env(sys_dir)

        npm_global = sys_dir / "env" / "nodejs" / "npm-global"
        npm_global.mkdir(parents=True)
        (npm_global / "claude.cmd").write_text("@echo off\n", encoding="utf-8")

        manifest_dir = sys_dir / "tools" / "claude"
        manifest_dir.mkdir(parents=True)
        (manifest_dir / ".install_manifest.json").write_text(
            json.dumps({"declared_version": "2.1.206", "source_config_hash": pv._canon_hash(catalog_entry)}),
            encoding="utf-8",
        )

        subprocess_calls = []

        def fail_if_called(*args, **kwargs):
            subprocess_calls.append((args, kwargs))
            raise AssertionError("already-current peer CLI must not invoke npm")

        monkeypatch.setattr(pv.subprocess, "run", fail_if_called)


        res = pv.ensure_peer_cli("claude", sys_dir=sys_dir)

        assert res["status"] == "already_current"
        assert subprocess_calls == []
        assert (npm_global / "claude.cmd").exists()
        assert not (npm_global / "cc.cmd").exists()

    def test_npm_peer_without_nodejs_errors(self, tmp_path):
        sys_dir = _make_sys_dir(
            tmp_path,
            tools={"claude": {"version": "2.1.206", "install_mechanism": "npm_peer"}},
            peers={"claude": {"npm_package": "@anthropic-ai/claude-code", "node_ids": ["cc"]}},
        )
        res = pv.ensure_peer_cli("claude", sys_dir=sys_dir)
        assert res["status"] == "error"
        assert "Node.js" in res["detail"]

    def test_npm_peer_without_declared_version_errors(self, tmp_path):
        sys_dir = _make_sys_dir(
            tmp_path,
            tools={},
            peers={"claude": {"npm_package": "@anthropic-ai/claude-code", "node_ids": ["cc"]}},
        )
        self._setup_npm_env(sys_dir)
        res = pv.ensure_peer_cli("claude", sys_dir=sys_dir)
        assert res["status"] == "error"
        assert "No version declared" in res["detail"]


class TestDeferredRetry:
    def test_add_load_remove_roundtrip(self, tmp_path):
        sys_dir = _make_sys_dir(tmp_path, {})
        pv._add_deferred(sys_dir, "ripgrep", "tool")
        data = pv._load_deferred(sys_dir)
        assert data == {"tool:ripgrep": {"kind": "tool", "name": "ripgrep"}}

        pv._remove_deferred(sys_dir, "ripgrep", "tool")
        assert pv._load_deferred(sys_dir) == {}


class TestDeferredDrainDispatch:
    def test_lazy_drain_processes_and_clears_queue(self, monkeypatch, tmp_path):
        sys_dir = _make_sys_dir(tmp_path, {})
        pv._add_deferred(sys_dir, "ripgrep", "tool")

        calls = []
        monkeypatch.setattr(pv, "ensure_tool", lambda name, *args: calls.append(name) or {"status": "success"})

        pv._drain_deferred_lazy(None, sys_dir)

        assert calls == ["ripgrep"]
        assert pv._load_deferred(sys_dir) == {}

    def test_lazy_drain_dispatches_runtime_kind(self, monkeypatch, tmp_path):
        sys_dir = _make_sys_dir(tmp_path, {})
        pv._add_deferred(sys_dir, "nodejs", "runtime")

        calls = []
        monkeypatch.setattr(pv, "ensure_runtime", lambda name, *args: calls.append(name) or {"status": "success"})

        pv._drain_deferred_lazy(None, sys_dir)

        assert calls == ["nodejs"]
        assert pv._load_deferred(sys_dir) == {}


class TestEnsureRuntime:
    def test_python_matches_running_interpreter_is_already_current(self, tmp_path):
        sys_dir = _make_sys_dir(tmp_path, {})
        running_version = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
        (sys_dir / "runtimes.json").write_text(json.dumps({
            "runtimes": {"python": {"version": running_version, "url": "https://example/python.zip"}},
            "tools": {},
        }), encoding="utf-8")

        res = pv.ensure_runtime("python", sys_dir=sys_dir)

        assert res["status"] == "already_current"
        manifest = json.loads((sys_dir / "env" / "python" / ".install_manifest.json").read_text(encoding="utf-8"))
        assert manifest["declared_version"] == running_version

    def test_python_version_mismatch_errors_without_touching_disk(self, tmp_path):
        sys_dir = _make_sys_dir(tmp_path, {})
        (sys_dir / "runtimes.json").write_text(json.dumps({
            "runtimes": {"python": {"version": "99.99.99", "url": "https://example/python.zip"}},
            "tools": {},
        }), encoding="utf-8")

        res = pv.ensure_runtime("python", sys_dir=sys_dir)

        assert res["status"] == "error"
        assert "mismatch" in res["detail"]
        assert not (sys_dir / "env" / "python").exists()

    @pytest.mark.parametrize("precreated", [False, True])
    def test_preserve_tree_strip_components_1_unwraps_nodejs_style_zip(self, monkeypatch, tmp_path, precreated):
        import psutil

        sys_dir = _make_sys_dir(tmp_path, {})
        if precreated:
            (sys_dir / "env/nodejs").mkdir(parents=True)

        def no_process_visibility(attrs):
            raise PermissionError("Process visibility is unavailable")

        monkeypatch.setattr(psutil, "process_iter", no_process_visibility)
        (sys_dir / "runtimes.json").write_text(json.dumps({
            "runtimes": {"nodejs": {
                "version": "22.22.3",
                "url": "https://example/node.zip",
                "install_mechanism": "zip_tool",
                "archive_layout": "preserve_tree",
                "strip_components": 1,
            }},
            "tools": {},
        }), encoding="utf-8")

        def fake_download(url, dest_path):
            with zipfile.ZipFile(dest_path, "w") as zf:
                zf.writestr("node-v22.22.3-win-x64/node.exe", b"fake node")
                zf.writestr("node-v22.22.3-win-x64/node_modules/npm/package.json", b"{}")

        monkeypatch.setattr(pv, "_secure_download", fake_download)

        res = pv.ensure_runtime("nodejs", sys_dir=sys_dir)

        assert res["status"] == "success"
        dest_dir = sys_dir / "env" / "nodejs"
        assert (dest_dir / "node.exe").read_bytes() == b"fake node"
        assert (dest_dir / "node_modules" / "npm" / "package.json").exists()

    def test_preserve_tree_strip_components_0_keeps_flat_layout(self, monkeypatch, tmp_path):
        sys_dir = _make_sys_dir(tmp_path, {})
        (sys_dir / "runtimes.json").write_text(json.dumps({
            "runtimes": {"vscode": {
                "version": "1.100.2",
                "url": "https://example/vscode.zip",
                "install_mechanism": "zip_tool",
                "archive_layout": "preserve_tree",
                "strip_components": 0,
            }},
            "tools": {},
        }), encoding="utf-8")

        def fake_download(url, dest_path):
            with zipfile.ZipFile(dest_path, "w") as zf:
                zf.writestr("Code.exe", b"fake code")
                zf.writestr("resources/app/package.json", b"{}")

        monkeypatch.setattr(pv, "_secure_download", fake_download)

        res = pv.ensure_runtime("vscode", sys_dir=sys_dir)

        assert res["status"] == "success"
        dest_dir = sys_dir / "env" / "vscode"
        assert (dest_dir / "Code.exe").read_bytes() == b"fake code"
        assert (dest_dir / "resources" / "app" / "package.json").exists()

    def test_sfx_exe_mechanism_runs_installer_with_o_and_y_flags(self, monkeypatch, tmp_path):
        sys_dir = _make_sys_dir(tmp_path, {})
        (sys_dir / "runtimes.json").write_text(json.dumps({
            "runtimes": {"git": {
                "version": "2.49.0",
                "url": "https://example/PortableGit.7z.exe",
                "install_mechanism": "sfx_exe",
            }},
            "tools": {},
        }), encoding="utf-8")

        def fake_download(url, dest_path):
            dest_path.write_bytes(b"fake sfx installer")

        sfx_calls = []

        def fake_run(argv, **kwargs):
            sfx_calls.append(argv)
            dest_arg = argv[1]
            assert dest_arg.startswith("-o")
            assert argv[2] == "-y"
            dest_path = Path(dest_arg[2:])
            (dest_path / "cmd").mkdir(parents=True, exist_ok=True)
            (dest_path / "cmd" / "git.exe").write_bytes(b"fake git")
            return type("Completed", (), {"returncode": 0})()

        monkeypatch.setattr(pv, "_secure_download", fake_download)
        monkeypatch.setattr(pv.subprocess, "run", fake_run)

        res = pv.ensure_runtime("git", sys_dir=sys_dir)

        assert res["status"] == "success"
        assert len(sfx_calls) == 1
        assert (sys_dir / "env" / "git" / "cmd" / "git.exe").read_bytes() == b"fake git"

    def test_force_bypasses_already_current(self, monkeypatch, tmp_path):
        cfg = {"version": "22.22.3", "url": "https://example/node.zip", "archive_layout": "preserve_tree", "strip_components": 1}
        sys_dir = _make_sys_dir(tmp_path, {})
        (sys_dir / "runtimes.json").write_text(json.dumps({"runtimes": {"nodejs": cfg}, "tools": {}}), encoding="utf-8")

        dest_dir = sys_dir / "env" / "nodejs"
        dest_dir.mkdir(parents=True)
        (dest_dir / "node.exe").write_bytes(b"old node")
        (dest_dir / ".install_manifest.json").write_text(
            json.dumps({"declared_version": "22.22.3", "source_config_hash": pv._canon_hash({**cfg, "install_mechanism": "zip_tool", "preserve_paths": ["npm-global"]})}),
            encoding="utf-8",
        )

        downloads = []

        def fake_download(url, dest_path):
            downloads.append(url)
            with zipfile.ZipFile(dest_path, "w") as zf:
                zf.writestr("node-v22.22.3-win-x64/node.exe", b"new node")

        monkeypatch.setattr(pv, "_secure_download", fake_download)

        res_skip = pv.ensure_runtime("nodejs", sys_dir=sys_dir, force=False)
        assert res_skip["status"] == "already_current"
        assert downloads == []

        res_force = pv.ensure_runtime("nodejs", sys_dir=sys_dir, force=True)
        assert res_force["status"] == "success"
        assert downloads == [cfg["url"]]
        assert (dest_dir / "node.exe").read_bytes() == b"new node"

    def test_unknown_runtime_errors(self, tmp_path):
        sys_dir = _make_sys_dir(tmp_path, {})
        res = pv.ensure_runtime("nonexistent", sys_dir=sys_dir)
        assert res["status"] == "error"


class TestPreservePathsMigration:
    @pytest.mark.parametrize("fault", ["identity", "restore-marker", "commit-marker", "rollback-locked"])
    def test_tool_update_keeps_settings_after_backup_error(self, monkeypatch, tmp_path, fault):
        from core import backups

        sys_dir = _make_sys_dir(tmp_path, {"demo": {
            "version": "2", "url": "https://example.invalid/demo.exe",
            "install_mechanism": "exe_tool", "preserve_paths": ["data"],
        }})
        active = sys_dir / "tools" / "demo"
        settings = active / "data" / "settings.txt"
        settings.parent.mkdir(parents=True)
        settings.write_text("original settings", encoding="utf-8")
        (active / "demo.exe").write_bytes(b"old")
        monkeypatch.setattr(pv, "_secure_download", lambda url, path: path.write_bytes(b"new"))
        identity = backups._identity
        write_meta = backups._write_meta
        rename = pv._safe_rename
        failed = []

        def read_identity(path):
            if fault != "commit-marker" and path.name == backups.PAYLOAD and path.is_dir() and not failed:
                failed.append("identity")
                raise PermissionError("post-move identity read")
            return identity(path)

        def write_marker(path, meta, **kwargs):
            if (fault, meta["state"]) in {("restore-marker", "restored"), ("commit-marker", "committed")}:
                failed.append("marker")
                raise PermissionError("post-move marker write")
            return write_meta(path, meta, **kwargs)

        def rename_tool(source, target):
            if fault == "rollback-locked" and source.name == backups.PAYLOAD and target == active:
                failed.append("rollback")
                raise PermissionError("post-move rollback locked")
            return rename(source, target)

        with monkeypatch.context() as inject:
            inject.setattr(backups, "_identity", read_identity)
            inject.setattr(backups, "_write_meta", write_marker)
            inject.setattr(pv, "_safe_rename", rename_tool)
            result = pv.ensure_tool("demo", sys_dir=sys_dir, isolated=True)
        assert failed == {
            "identity": ["identity"], "restore-marker": ["identity", "marker"], "commit-marker": ["marker"],
            "rollback-locked": ["identity", "rollback"],
        }[fault]
        assert "post-move" in result["detail"]
        assert (result["status"] == "success") == (fault == "rollback-locked")
        assert settings.read_text(encoding="utf-8") == "original settings"
        assert pv.ensure_tool("demo", sys_dir=sys_dir, isolated=True)["status"] in {"success", "already_current"}
        assert (active / "demo.exe").read_bytes() == b"new"
        assert settings.read_text(encoding="utf-8") == "original settings"

    def test_nodejs_update_preserves_npm_global(self, monkeypatch, tmp_path):
        """The critical D11 fix: a routine nodejs version bump must not
        destroy npm-global (where claude/codex actually live)."""
        sys_dir = _make_sys_dir(tmp_path, {})
        (sys_dir / "runtimes.json").write_text(json.dumps({
            "runtimes": {"nodejs": {
                "version": "22.22.4",
                "url": "https://example/node-new.zip",
                "install_mechanism": "zip_tool",
                "archive_layout": "preserve_tree",
                "strip_components": 1,
                "preserve_paths": ["npm-global"],
            }},
            "tools": {},
        }), encoding="utf-8")

        old_dir = sys_dir / "env" / "nodejs"
        old_dir.mkdir(parents=True)
        (old_dir / "node.exe").write_bytes(b"old node")
        npm_global = old_dir / "npm-global"
        npm_global.mkdir()
        (npm_global / "claude.cmd").write_text("@echo off\n", encoding="utf-8")
        (old_dir / ".install_manifest.json").write_text(
            json.dumps({"declared_version": "22.22.3", "source_config_hash": "stale"}), encoding="utf-8"
        )

        def fake_download(url, dest_path):
            with zipfile.ZipFile(dest_path, "w") as zf:
                zf.writestr("node-v22.22.4-win-x64/node.exe", b"new node")

        monkeypatch.setattr(pv, "_secure_download", fake_download)

        res = pv.ensure_runtime("nodejs", sys_dir=sys_dir)

        assert res["status"] == "success"
        new_dir = sys_dir / "env" / "nodejs"
        assert (new_dir / "node.exe").read_bytes() == b"new node"
        assert (new_dir / "npm-global" / "claude.cmd").exists(), "npm-global (installed peer CLIs) must survive the swap"


class TestInUseGate:
    @pytest.mark.parametrize("argument", ["--require=entry.js", "-e", "cli"])
    def test_portable_node_uses_head_ownership(self, tmp_path, monkeypatch, argument):
        import psutil
        from types import SimpleNamespace

        exe = str(tmp_path / "tools/another-runtime/node.exe")
        process = SimpleNamespace(info={"name": "node.exe", "exe": exe},
                                  cwd=lambda: str(tmp_path), cmdline=lambda: [exe, argument])
        monkeypatch.setattr(psutil, "process_iter", lambda attrs: [process])
        assert pv._is_component_in_use(tmp_path, "codex", paths=(pv.npm_global_dir(tmp_path),),
                                       names=("node.exe",))

    @pytest.mark.parametrize("cwd_known", [True, False])
    def test_portable_node_extensionless_entry(self, tmp_path, monkeypatch, cwd_known):
        import psutil
        from types import SimpleNamespace

        prefix = pv.npm_global_dir(tmp_path)
        exe = str(tmp_path / "tools/another-runtime/node.exe")

        def cwd():
            if not cwd_known:
                raise psutil.AccessDenied(123)
            return str(prefix / "node_modules/example")

        process = SimpleNamespace(info={"name": "node.exe", "exe": exe},
                                  cwd=cwd, cmdline=lambda: [exe, "cli"])
        monkeypatch.setattr(psutil, "process_iter", lambda attrs: [process])
        assert pv._is_component_in_use(tmp_path, "example", paths=(prefix,), names=("node.exe",))

    @pytest.mark.parametrize("launcher", ["node", "git"])
    def test_probe_covers_relative_launcher_and_unreadable_helper(self, tmp_path, monkeypatch, launcher):
        import psutil
        from types import SimpleNamespace

        if launcher == "node":
            prefix = pv.npm_global_dir(tmp_path)
            exe = str(prefix.parent / "node.exe")
            process = SimpleNamespace(info={"name": "node.exe", "exe": exe},
                                      cwd=lambda: str(prefix),
                                      cmdline=lambda: [exe, "node_modules/example/cli.js"])
            names = ("node.exe",)
        else:
            prefix, names = pv.declaration_location(tmp_path, "runtime", "git", {})
            process = SimpleNamespace(info={"name": "git-remote-https.exe", "exe": None})
        monkeypatch.setattr(psutil, "process_iter", lambda attrs: [process])
        assert pv._is_component_in_use(tmp_path, launcher, paths=(prefix,), names=names)

    """The install/update interlock now observes real OS process ownership.

    Session/lease bookkeeping moved to the separately-installed peerhub
    package with the Engram/peerhub separation, so the provisioner no longer
    reads .ai/leases.json -- it checks whether the binary it is about to
    replace is actually running inside THIS portable install.
    """

    def _fake_proc(self, name, exe):
        class _P:
            info = {"name": name, "exe": exe}
        return _P()

    def test_in_use_true_when_peer_process_runs_inside_this_install(self, monkeypatch, tmp_path):
        sys_dir = tmp_path / "_sys"
        sys_dir.mkdir()
        running = self._fake_proc("codex.exe", str(sys_dir / "env" / "nodejs" / "codex.exe"))
        monkeypatch.setattr(
            pv, "psutil",
            type("m", (), {"process_iter": staticmethod(lambda attrs=None: [running]),
                           "NoSuchProcess": Exception, "AccessDenied": Exception})(),
            raising=False,
        )
        import sys as _sys
        monkeypatch.setitem(_sys.modules, "psutil", pv.psutil)
        assert pv._is_component_in_use(sys_dir, "codex", paths=(sys_dir / "env/nodejs",)) is True

    def test_in_use_false_for_unrelated_host_process(self, monkeypatch, tmp_path):
        sys_dir = tmp_path / "_sys"
        sys_dir.mkdir()
        # Same executable name, but living outside this portable install.
        running = self._fake_proc("codex.exe", r"C:\Program Files\other\codex.exe")
        fake = type("m", (), {"process_iter": staticmethod(lambda attrs=None: [running]),
                              "NoSuchProcess": Exception, "AccessDenied": Exception})()
        import sys as _sys
        monkeypatch.setitem(_sys.modules, "psutil", fake)
        assert pv._is_component_in_use(sys_dir, "codex", paths=(sys_dir / "env/nodejs",)) is False

    def test_in_use_false_when_nothing_runs(self, monkeypatch, tmp_path):
        sys_dir = tmp_path / "_sys"
        sys_dir.mkdir()
        fake = type("m", (), {"process_iter": staticmethod(lambda attrs=None: []),
                              "NoSuchProcess": Exception, "AccessDenied": Exception})()
        import sys as _sys
        monkeypatch.setitem(_sys.modules, "psutil", fake)
        assert pv._is_component_in_use(sys_dir, "codex", paths=(sys_dir / "env/nodejs",)) is False

    def test_unmapped_tool_is_reported_in_use(self, tmp_path):
        sys_dir = tmp_path / "_sys"
        sys_dir.mkdir()
        assert pv._is_component_in_use(sys_dir, "some-unknown-tool", paths=()) is True

    def test_no_longer_reads_ai_leases_json(self, tmp_path, monkeypatch):
        """Regression guard: .ai/leases.json is peerhub's concern, not Engram's."""
        sys_dir = tmp_path / "_sys"
        sys_dir.mkdir()
        ai_dir = tmp_path / ".ai"
        ai_dir.mkdir()
        future = (pv.datetime.datetime.now() + pv.datetime.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")
        (ai_dir / "leases.json").write_text(json.dumps({
            "11111111-1111-1111-1111-111111111111":
                {"peer_id": "cx", "status": "open", "expires_at": future}
        }), encoding="utf-8")
        import psutil
        monkeypatch.setattr(psutil, "process_iter", lambda attrs: [])
        # An open lease file must NOT by itself gate the install anymore.
        assert pv._is_component_in_use(sys_dir, "codex", paths=(sys_dir / "env/nodejs",)) is False

    def test_in_use_agy_process(self, monkeypatch, tmp_path):
        sys_dir = tmp_path / "_sys"
        sys_dir.mkdir()
        running = self._fake_proc("agy.exe", str(sys_dir / "tools" / "agy" / "agy.exe"))
        fake = type("m", (), {"process_iter": staticmethod(lambda attrs=None: [running]),
                              "NoSuchProcess": Exception, "AccessDenied": Exception})()
        import sys as _sys
        monkeypatch.setitem(_sys.modules, "psutil", fake)
        assert pv._is_component_in_use(sys_dir, "agy", paths=(sys_dir / "tools/agy",)) is True

    def test_in_use_false_for_sibling_dir_sharing_prefix(self, monkeypatch, tmp_path):
        base_dir = tmp_path / "engram"
        sys_dir = base_dir / "_sys"
        sys_dir.mkdir(parents=True)
        sibling_dir = tmp_path / "engram-other" / "_sys"
        running = self._fake_proc("agy.exe", str(sibling_dir / "tools" / "agy" / "agy.exe"))
        fake = type("m", (), {"process_iter": staticmethod(lambda attrs=None: [running]),
                              "NoSuchProcess": Exception, "AccessDenied": Exception})()
        import sys as _sys
        monkeypatch.setitem(_sys.modules, "psutil", fake)
        # Because sibling_dir shares the prefix 'engram', a naive startswith would match.
        # Boundary matching with trailing separator must return False!
        assert pv._is_component_in_use(sys_dir, "agy", paths=(sys_dir / "tools/agy",)) is False



class TestNpmPeerCanaryAndRetry:
    def _base_setup(self, tmp_path, declared_version="2.1.206", canary=None):
        catalog_entry = {
            "tool_id": "claude",
            "enabled": True,
            "aliases": ["claude", "cc", "ca"],
            "version": declared_version,
            "source": {
                "url": f"https://example/claude-{declared_version}.tgz",
                "discovery_id": "@anthropic-ai/claude-code",
                "discovery_provider": "npm",
            },
            "install": {
                "mechanism": "npm_peer",
                "bin": "claude.cmd",
                "install_subdir": "tools/claude",
            },
        }
        if canary:
            catalog_entry["canary"] = canary
        sys_dir = _make_sys_dir(tmp_path, catalog_tools=[catalog_entry])
        node_exe = sys_dir / "env" / "nodejs" / "node.exe"
        node_exe.parent.mkdir(parents=True, exist_ok=True)
        node_exe.write_bytes(b"fake node")
        return sys_dir, catalog_entry

    def test_npm_damaged_lock_keeps_launch(self, monkeypatch, tmp_path, capsys):
        from core import env_lock, env_ops

        root, _ = self._base_setup(tmp_path)
        prefix = pv.npm_global_dir(root)
        prefix.mkdir()
        launcher = prefix / "claude.cmd"
        launcher.write_bytes(b"working")
        monkeypatch.setattr(pv, "_default_sys_dir", lambda: root)
        monkeypatch.setattr(pv.subprocess, "run", lambda *a, **k: pytest.fail("started npm"))

        def deny(*args):
            raise env_ops.JournalDamaged("repair damaged journal")

        monkeypatch.setattr(env_lock, "acquire", deny)
        assert pv._cli_ensure_peer_cli(["claude"]) == 0
        assert capsys.readouterr().err.splitlines() == ["Installed copy kept. repair damaged journal"]
        assert launcher.read_bytes() == b"working"

    @pytest.mark.parametrize("restored", [False, True])
    def test_exact_npm_missing_metadata_enters_rollback(self, monkeypatch, tmp_path, restored):
        from core import consumers

        root, entry = self._base_setup(tmp_path)
        prefix = pv.npm_global_dir(root)
        prefix.mkdir()
        launcher = prefix / "claude.cmd"
        launcher.write_bytes(b"old")
        receipt = root / "tools/claude/.install_manifest.json"
        receipt.parent.mkdir(parents=True)
        receipt.write_text('{"declared_version":"1.0.0"}')
        package = pv.npm_peer_package(entry)
        installs = []

        def npm(argv, **kwargs):
            if "view" in argv:
                return pv.subprocess.CompletedProcess(argv, 0, stdout='"sha512-fake"')
            installs.append(argv[-1])
            launcher.write_bytes(b"new" if len(installs) == 1 else b"old")
            if len(installs) == 2 and restored:
                _npm_package(prefix, package, "1.0.0")
            return pv.subprocess.CompletedProcess(argv, 0)

        monkeypatch.setattr(pv.subprocess, "run", npm)
        with consumers.approval(root, {f"npm:{package}@npm": entry["version"]}, (), None):
            result = pv.ensure_peer_cli("claude", sys_dir=root, isolated=True)
        assert installs == [f'{package}@{entry["version"]}', f"{package}@1.0.0"]
        assert ("rolled back" in result["detail"]) == restored

    @pytest.mark.parametrize("pin", [True, False])
    def test_forced_ensure_keeps_installed_copy_when_pinned_or_running(self, monkeypatch, tmp_path, pin):
        from core import provisioner

        sys_dir, _ = self._base_setup(tmp_path)
        prefix = pv.npm_global_dir(sys_dir)
        prefix.mkdir()
        command = prefix / "claude.cmd"
        command.write_text("working", encoding="utf-8")
        if pin:
            consumer = sys_dir / "data/state/tool-consumers.json"
            consumer.parent.mkdir(parents=True)
            consumer.write_text('{"Example":{"cc@npm":{"pin":"2.1.0"}}}', encoding="utf-8")
        monkeypatch.setattr(provisioner, "_is_component_in_use", lambda *args, **kwargs: not pin)

        monkeypatch.setattr(pv.subprocess, "run", lambda *a, **k: pytest.fail("started npm"))
        result = pv.ensure_peer_cli("cc", sys_dir=sys_dir, force=True)
        assert result["status"] == "in_use_deferred" and result["retained"]
        assert command.read_text(encoding="utf-8") == "working"

    def test_canary_runs_after_install_before_manifest_write(self, monkeypatch, tmp_path):
        sys_dir, _ = self._base_setup(tmp_path, canary={"argv": ["claude.cmd", "--version"], "expect_regex": "2\\.1\\.206"})

        npm_global = sys_dir / "env" / "nodejs" / "npm-global"

        def fake_run(argv, **kwargs):
            if "view" in argv:
                return type("R", (), {"stdout": '"sha512-fake"', "returncode": 0})()
            if "install" in argv:
                npm_global.mkdir(parents=True, exist_ok=True)
                (npm_global / "claude.cmd").write_text("@echo 2.1.206\n", encoding="utf-8")
                _npm_package(npm_global, "@anthropic-ai/claude-code", "2.1.206")
                return type("R", (), {"returncode": 0})()
            if argv[0].endswith("claude.cmd"):
                return type("R", (), {"stdout": b"2.1.206", "stderr": b"", "returncode": 0})()
            raise AssertionError(f"unexpected call: {argv}")

        monkeypatch.setattr(pv.subprocess, "run", fake_run)

        res = pv.ensure_peer_cli("claude", sys_dir=sys_dir)

        assert res["status"] == "success"
        manifest = json.loads((sys_dir / "tools" / "claude" / ".install_manifest.json").read_text(encoding="utf-8"))
        assert manifest["canary_output"]

    def test_bootstrap_canary_failure_is_hard_error_no_manifest(self, monkeypatch, tmp_path):
        sys_dir, _ = self._base_setup(tmp_path, canary={"argv": ["claude.cmd", "--version"], "expect_regex": "NEVER_MATCHES"})

        npm_global = sys_dir / "env" / "nodejs" / "npm-global"

        def fake_run(argv, **kwargs):
            if "view" in argv:
                return type("R", (), {"stdout": '"sha512-fake"', "returncode": 0})()
            if "install" in argv:
                npm_global.mkdir(parents=True, exist_ok=True)
                (npm_global / "claude.cmd").write_text("@echo off\n", encoding="utf-8")
                return type("R", (), {"returncode": 0})()
            if argv[0].endswith("claude.cmd"):
                return type("R", (), {"stdout": b"", "stderr": b"", "returncode": 0})()
            raise AssertionError(f"unexpected call: {argv}")

        monkeypatch.setattr(pv.subprocess, "run", fake_run)

        res = pv.ensure_peer_cli("claude", sys_dir=sys_dir)

        assert res["status"] == "npm_canary_failed"
        assert not (sys_dir / "tools" / "claude" / ".install_manifest.json").exists()

    def test_update_canary_failure_rolls_back_to_old_version(self, monkeypatch, tmp_path):
        sys_dir, _tool_cfg = self._base_setup(tmp_path, declared_version="3.0.0", canary={"argv": ["claude.cmd", "--version"], "expect_regex": "\\d+\\.\\d+\\.\\d+"})

        manifest_dir = sys_dir / "tools" / "claude"
        manifest_dir.mkdir(parents=True)
        (manifest_dir / ".install_manifest.json").write_text(
            json.dumps({"declared_version": "2.1.206", "source_config_hash": "irrelevant-old-hash"}), encoding="utf-8"
        )

        npm_global = sys_dir / "env" / "nodejs" / "npm-global"
        install_calls = []
        current_version = {"v": None}

        def fake_run(argv, **kwargs):
            if "view" in argv:
                return type("R", (), {"stdout": '"sha512-fake"', "returncode": 0})()
            if "install" in argv:
                pkg_at_version = argv[argv.index("install") + 2]
                install_calls.append(pkg_at_version)
                current_version["v"] = pkg_at_version.split("@")[-1]
                _npm_package(npm_global, "@anthropic-ai/claude-code", current_version["v"])
                npm_global.mkdir(parents=True, exist_ok=True)
                (npm_global / "claude.cmd").write_text("@echo off\n", encoding="utf-8")
                return type("R", (), {"returncode": 0})()
            if argv[0].endswith("claude.cmd"):
                if current_version["v"] == "3.0.0":
                    # simulate a broken 3.0.0 build that fails its version check
                    return type("R", (), {"stdout": b"", "stderr": b"fatal error", "returncode": 1})()
                return type("R", (), {"stdout": current_version["v"].encode("utf-8"), "stderr": b"", "returncode": 0})()
            raise AssertionError(f"unexpected call: {argv}")

        monkeypatch.setattr(pv.subprocess, "run", fake_run)

        res = pv.ensure_peer_cli("claude", sys_dir=sys_dir)

        assert res["status"] == "error"
        assert "rolled back to 2.1.206" in res["detail"]
        assert install_calls == ["@anthropic-ai/claude-code@3.0.0", "@anthropic-ai/claude-code@2.1.206"]

    def test_npm_install_failure_classified_as_retry_deferred_not_lock_specific(self, monkeypatch, tmp_path):
        sys_dir, _ = self._base_setup(tmp_path)

        def fake_run(argv, **kwargs):
            if "view" in argv:
                return type("R", (), {"stdout": '"sha512-fake"', "returncode": 0})()

            if "install" in argv:
                raise pv.subprocess.CalledProcessError(1, argv)
            raise AssertionError(f"unexpected call: {argv}")

        monkeypatch.setattr(pv.subprocess, "run", fake_run)

        res = pv.ensure_peer_cli("claude", sys_dir=sys_dir)

        assert res["status"] == "npm_install_retry_deferred"
        deferred = pv._load_deferred(sys_dir)
        entry = deferred["peer:claude"]
        assert entry["attempts"] == 1
        assert entry["version"] == "2.1.206"
        assert entry["last_exit_code"] == 1

    def test_npm_install_hard_fails_after_max_retries(self, monkeypatch, tmp_path):
        sys_dir, _ = self._base_setup(tmp_path)

        def fake_run(argv, **kwargs):
            if "view" in argv:
                return type("R", (), {"stdout": '"sha512-fake"', "returncode": 0})()
            if "install" in argv:
                raise pv.subprocess.CalledProcessError(1, argv)
            raise AssertionError(f"unexpected call: {argv}")

        monkeypatch.setattr(pv.subprocess, "run", fake_run)

        for _ in range(pv.MAX_NPM_INSTALL_RETRIES - 1):
            res = pv.ensure_peer_cli("claude", sys_dir=sys_dir)
            assert res["status"] == "npm_install_retry_deferred"

        res_final = pv.ensure_peer_cli("claude", sys_dir=sys_dir)
        assert res_final["status"] == "npm_install_failed"

        # further calls short-circuit without even attempting npm view/install
        calls_after = []

        def fail_if_called(*a, **k):
            calls_after.append(a)
            raise AssertionError("should not be called")

        monkeypatch.setattr(pv.subprocess, "run", fail_if_called)
        res_blocked = pv.ensure_peer_cli("claude", sys_dir=sys_dir)
        assert res_blocked["status"] == "error"
        assert "npm_install_failed" in res_blocked["detail"]
        assert calls_after == []

    def test_declared_version_change_resets_retry_counter(self, monkeypatch, tmp_path):
        sys_dir, _ = self._base_setup(tmp_path, declared_version="2.1.206")

        def fake_run_fail(argv, **kwargs):
            if "view" in argv:
                return type("R", (), {"stdout": '"sha512-fake"', "returncode": 0})()
            if "install" in argv:
                raise pv.subprocess.CalledProcessError(1, argv)
            raise AssertionError(f"unexpected call: {argv}")

        monkeypatch.setattr(pv.subprocess, "run", fake_run_fail)
        for _ in range(pv.MAX_NPM_INSTALL_RETRIES):
            pv.ensure_peer_cli("claude", sys_dir=sys_dir)

        deferred = pv._load_deferred(sys_dir)
        assert deferred["peer:claude"]["attempts"] == pv.MAX_NPM_INSTALL_RETRIES

        # bump declared_version in tool-catalog.v1.json - counter must reset
        catalog_path = sys_dir / "tool-catalog.v1.json"
        raw = json.loads(catalog_path.read_text(encoding="utf-8"))
        raw["tools"][0]["version"] = "2.2.0"
        catalog_path.write_text(json.dumps(raw), encoding="utf-8")


        npm_global = sys_dir / "env" / "nodejs" / "npm-global"

        def fake_run_succeed(argv, **kwargs):
            if "view" in argv:
                return type("R", (), {"stdout": '"sha512-fake"', "returncode": 0})()
            if "install" in argv:
                npm_global.mkdir(parents=True, exist_ok=True)
                (npm_global / "claude.cmd").write_text("@echo off\n", encoding="utf-8")
                _npm_package(npm_global, "@anthropic-ai/claude-code", "2.2.0")
                return type("R", (), {"returncode": 0})()
            raise AssertionError(f"unexpected call: {argv}")

        monkeypatch.setattr(pv.subprocess, "run", fake_run_succeed)
        res = pv.ensure_peer_cli("claude", sys_dir=sys_dir)
        assert res["status"] == "success"

    def test_canary_direct_binary_claude_bypasses_cmd_exe(self, monkeypatch, tmp_path):
        monkeypatch.setattr(sys, "platform", "win32")
        sys_dir, _ = self._base_setup(tmp_path, canary={"argv": ["claude.cmd", "--version"], "expect_regex": "2\\.1\\.206"})
        npm_global = sys_dir / "env" / "nodejs" / "npm-global"
        real_exe = npm_global / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"

        recorded_canary = {}

        def fake_run(argv, **kwargs):
            if "view" in argv:
                return type("R", (), {"stdout": '"sha512-fake"', "returncode": 0})()
            if "install" in argv:
                npm_global.mkdir(parents=True, exist_ok=True)
                (npm_global / "claude.cmd").write_text("@echo off\n", encoding="utf-8")
                real_exe.parent.mkdir(parents=True, exist_ok=True)
                real_exe.write_bytes(b"fake claude.exe binary")
                _npm_package(npm_global, "@anthropic-ai/claude-code", "2.1.206")
                return type("R", (), {"returncode": 0})()
            if argv[0] == str(real_exe):
                recorded_canary["argv"] = list(argv)
                recorded_canary["shell"] = kwargs.get("shell")
                return type("R", (), {"stdout": b"2.1.206", "stderr": b"", "returncode": 0})()
            raise AssertionError(f"unexpected call: {argv}")

        monkeypatch.setattr(pv.subprocess, "run", fake_run)
        res = pv.ensure_peer_cli("claude", sys_dir=sys_dir)

        assert res["status"] == "success"
        assert recorded_canary["argv"] == [str(real_exe), "--version"]
        assert recorded_canary["shell"] is False

    def test_canary_direct_binary_codex_bypasses_cmd_exe(self, monkeypatch, tmp_path):
        monkeypatch.setattr(sys, "platform", "win32")
        catalog_entry = {
            "tool_id": "codex",
            "enabled": True,
            "aliases": ["codex", "cx"],
            "version": "0.144.6",
            "source": {
                "url": "https://example/codex-0.144.6.tgz",
                "discovery_id": "@openai/codex",
                "discovery_provider": "npm",
            },
            "install": {
                "mechanism": "npm_peer",
                "bin": "codex.cmd",
                "install_subdir": "tools/codex",
            },
            "canary": {
                "argv": ["codex.cmd", "--version"],
                "expect_regex": "0\\.144\\.6",
            },
        }
        sys_dir = _make_sys_dir(tmp_path, catalog_tools=[catalog_entry])
        node_exe = sys_dir / "env" / "nodejs" / "node.exe"
        node_exe.parent.mkdir(parents=True, exist_ok=True)
        node_exe.write_bytes(b"fake node")

        npm_global = sys_dir / "env" / "nodejs" / "npm-global"
        codex_js = npm_global / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"

        recorded_canary = {}

        def fake_run(argv, **kwargs):
            if "view" in argv:
                return type("R", (), {"stdout": '"sha512-fake"', "returncode": 0})()
            if "install" in argv:
                npm_global.mkdir(parents=True, exist_ok=True)
                (npm_global / "codex.cmd").write_text("@echo off\n", encoding="utf-8")
                codex_js.parent.mkdir(parents=True, exist_ok=True)
                codex_js.write_text("// fake codex.js", encoding="utf-8")
                _npm_package(npm_global, "@openai/codex", "0.144.6")
                return type("R", (), {"returncode": 0})()
            if argv[0] == str(node_exe) and argv[1] == str(codex_js):
                recorded_canary["argv"] = list(argv)
                recorded_canary["shell"] = kwargs.get("shell")
                return type("R", (), {"stdout": b"0.144.6", "stderr": b"", "returncode": 0})()
            raise AssertionError(f"unexpected call: {argv}")

        monkeypatch.setattr(pv.subprocess, "run", fake_run)
        res = pv.ensure_peer_cli("codex", sys_dir=sys_dir)

        assert res["status"] == "success"
        assert recorded_canary["argv"] == [str(node_exe), str(codex_js), "--version"]
        assert recorded_canary["shell"] is False

    def test_canary_direct_binary_fallback_when_underlying_missing(self, monkeypatch, tmp_path):
        monkeypatch.setattr(sys, "platform", "win32")
        sys_dir, _ = self._base_setup(tmp_path, canary={"argv": ["claude.cmd", "--version"], "expect_regex": "2\\.1\\.206"})
        npm_global = sys_dir / "env" / "nodejs" / "npm-global"

        recorded_canary = {}

        def fake_run(argv, **kwargs):
            if "view" in argv:
                return type("R", (), {"stdout": '"sha512-fake"', "returncode": 0})()
            if "install" in argv:
                npm_global.mkdir(parents=True, exist_ok=True)
                (npm_global / "claude.cmd").write_text("@echo 2.1.206\n", encoding="utf-8")
                _npm_package(npm_global, "@anthropic-ai/claude-code", "2.1.206")
                return type("R", (), {"returncode": 0})()
            if argv[0] == "claude.cmd":
                recorded_canary["argv"] = list(argv)
                recorded_canary["shell"] = kwargs.get("shell")
                return type("R", (), {"stdout": b"2.1.206", "stderr": b"", "returncode": 0})()
            raise AssertionError(f"unexpected call: {argv}")

        monkeypatch.setattr(pv.subprocess, "run", fake_run)
        res = pv.ensure_peer_cli("claude", sys_dir=sys_dir)

        assert res["status"] == "success"
        assert recorded_canary["argv"] == ["claude.cmd", "--version"]
        assert recorded_canary["shell"] is True

    def test_resolve_canary_direct_binary_unit(self, monkeypatch, tmp_path):
        monkeypatch.setattr(sys, "platform", "win32")
        target = tmp_path / "claude.cmd"
        target.write_text("@echo off\n", encoding="utf-8")

        # 1. Missing underlying binary -> None
        assert pv._resolve_canary_direct_binary(target, ["claude.cmd", "--version"]) is None

        # 2. claude.exe exists -> resolves directly
        real_exe = tmp_path / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
        real_exe.parent.mkdir(parents=True, exist_ok=True)
        real_exe.write_bytes(b"MZfake")
        res = pv._resolve_canary_direct_binary(target, ["claude.cmd", "--version"])
        assert res == [str(real_exe), "--version"]

        # 3. codex.cmd + codex.js + node.exe -> resolves [node.exe, codex.js, --version]
        target_codex = tmp_path / "codex.cmd"
        target_codex.write_text("@echo off\n", encoding="utf-8")
        codex_js = tmp_path / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
        codex_js.parent.mkdir(parents=True, exist_ok=True)
        codex_js.write_text("// codex", encoding="utf-8")
        node_dir = tmp_path / "nodejs"
        node_dir.mkdir()
        node_exe = node_dir / "node.exe"
        node_exe.write_bytes(b"node")

        res_codex = pv._resolve_canary_direct_binary(
            target_codex, ["codex.cmd", "--version"], nodejs_dir=node_dir
        )
        assert res_codex == [str(node_exe), str(codex_js), "--version"]

        # 4. Unrecognized command -> None
        target_other = tmp_path / "other.cmd"
        target_other.write_text("@echo off\n", encoding="utf-8")
        assert pv._resolve_canary_direct_binary(target_other, ["other.cmd", "--version"]) is None


def test_deploy_respects_only_filter(monkeypatch, tmp_path):
    base_dir = tmp_path / "install"
    sys_dir = base_dir / "_sys"
    sys_dir.mkdir(parents=True)
    runtimes_file = sys_dir / "runtimes.json"
    runtimes_file.write_text(json.dumps({
        "runtimes": {"nodejs": {"version": "22.0.0"}},
        "tools": {
            "ripgrep": {"version": "14.0.0", "install_mechanism": "exe_tool"},
            "bat": {"version": "0.24.0", "install_mechanism": "exe_tool"},
        }
    }), encoding="utf-8")
    (sys_dir / "tool-catalog.v1.json").write_text(json.dumps({"tools": []}), encoding="utf-8")

    called_runtimes = []
    called_tools = []
    monkeypatch.setattr(pv, "ensure_runtime", lambda name, **kw: called_runtimes.append(name) or {"status": "success"})
    monkeypatch.setattr(pv, "ensure_tool", lambda name, **kw: called_tools.append(name) or {"status": "success"})
    monkeypatch.setattr(pv, "_runtime_postcondition", lambda *a: lambda: True)
    monkeypatch.setattr(pv, "_tool_postcondition", lambda *a: lambda: True)
    monkeypatch.setattr(pv, "_check_python_version", lambda *a: None)

    ctx = {
        "base_dir": base_dir,
        "sys_dir": sys_dir,
        "args": [],
        "state": {},
        "only": {"ripgrep"},
    }
    pv.deploy(ctx)
    assert called_tools == ["ripgrep"]
    assert "nodejs" not in called_runtimes


def test_drain_deferred_lazy_retires_terminal_failure(tmp_path, monkeypatch):
    root = _make_sys_dir(tmp_path)
    pv._add_deferred(root, "demo", "tool")
    calls = []

    def fail(name, *args):
        calls.append(name)
        return {"status": "governance_required", "detail": "Download rejected"}

    monkeypatch.setattr(pv, "ensure_tool", fail)
    pv._drain_deferred_lazy(None, root)
    pv._drain_deferred_lazy(None, root)
    assert calls == ["demo"]
    assert pv._load_deferred(root) == {}


def test_drain_deferred_lazy_rechecks_entry_after_lock(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from core import consumers

    root = _make_sys_dir(tmp_path)
    pv._add_deferred(root, "demo", "tool")

    @contextmanager
    def acquire(*args):
        pv._remove_deferred(root, "demo", "tool")
        yield

    monkeypatch.setattr(consumers, "writer", acquire)
    monkeypatch.setattr(pv, "ensure_tool", lambda *a: pytest.fail("Retried an already retired entry"))
    pv._drain_deferred_lazy(None, root)
    assert pv._load_deferred(root) == {}


def test_drain_deferred_lazy_keeps_refused_item(tmp_path, monkeypatch):
    sys_dir = tmp_path / "_sys"
    def_file = pv._get_deferred_path(sys_dir)
    def_file.parent.mkdir(parents=True, exist_ok=True)

    # Pre-populate deferred items: ripgrep and sqlite
    deferred_initial = {
        "tool:ripgrep": {"kind": "tool", "name": "ripgrep", "attempts": 1},
        "tool:sqlite": {"kind": "tool", "name": "sqlite", "attempts": 1},
    }
    def_file.write_text(json.dumps(deferred_initial), encoding="utf-8")

    def ensure(name, *args, **kwargs):
        return {"status": "success" if name == "sqlite" else "in_use_deferred"}

    monkeypatch.setattr(pv, "ensure_tool", ensure)
    pv._drain_deferred_lazy(None, sys_dir)

    remaining = json.loads(def_file.read_text(encoding="utf-8"))
    assert "tool:ripgrep" in remaining
    assert "tool:sqlite" not in remaining


def test_ensure_runtime_python_mismatch_uses_canonical_verbs(tmp_path, monkeypatch):
    """ensure_runtime('python') mismatch must recommend canonical engram verbs, never internal batch scripts."""
    sys_dir = tmp_path / "_sys"
    sys_dir.mkdir(parents=True)
    (sys_dir / "runtimes.json").write_text(json.dumps({
        "runtimes": {"python": {"version": "99.99.99"}}
    }), encoding="utf-8")

    res = pv.ensure_runtime("python", sys_dir=sys_dir)
    assert res.get("status") == "error"
    detail = res.get("detail", "").lower()
    assert "engram" in detail
    assert ".bat" not in detail


def test_safe_rename_retries_transient_error(tmp_path, monkeypatch):
    """_safe_rename retries on transient OSError and succeeds once lock clears."""
    src = tmp_path / "src_dir"
    dst = tmp_path / "dst_dir"
    src.mkdir()

    attempts = 0
    orig_rename = Path.rename

    def flaky_rename(self, target):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise OSError(5, "Access is denied (transient mock lock)")
        return orig_rename(self, target)

    monkeypatch.setattr(Path, "rename", flaky_rename)
    pv._safe_rename(src, dst, max_retries=5, initial_delay=0.001)

    assert dst.exists()
    assert not src.exists()
    assert attempts == 3


def test_safe_rename_raises_after_max_retries(tmp_path, monkeypatch):
    """_safe_rename raises OSError if all retries are exhausted."""
    src = tmp_path / "src_dir"
    dst = tmp_path / "dst_dir"
    src.mkdir()

    def always_fail(self, target):
        raise OSError(5, "Persistent access denied")

    monkeypatch.setattr(Path, "rename", always_fail)
    import pytest
    with pytest.raises(OSError) as exc:
        pv._safe_rename(src, dst, max_retries=3, initial_delay=0.001)
    assert "Persistent access denied" in str(exc.value)


def test_install_atomic_swap_locked_defers_and_rolls_back(tmp_path, monkeypatch):
    """When swap to active is locked, _install_atomic restores old_dir and returns in_use_retry_at_session_boundary."""
    sys_dir = tmp_path / "_sys"
    target_root = sys_dir / "tools"
    target_root.mkdir(parents=True)

    tool_dir = target_root / "test_tool"
    tool_dir.mkdir()
    (tool_dir / "bin.exe").write_text("old_content")

    monkeypatch.setattr(pv, "_secure_download", lambda url, dest: dest.write_text("dummy"))
    monkeypatch.setattr(pv, "_hash_file", lambda path, algo: "hash123")
    monkeypatch.setattr(pv, "_run_canary", lambda tmp_dir, canary: (True, "v1.0"))

    # Mock _safe_rename so that renaming tmp_dir to active_dir raises OSError
    orig_safe_rename = pv._safe_rename
    def mock_safe_rename(src, dst, *args, **kwargs):
        if "tmp" in src.name and dst == tool_dir:
            raise OSError(5, "Mock Windows lock on swap")
        return orig_safe_rename(src, dst, *args, **kwargs)

    monkeypatch.setattr(pv, "_safe_rename", mock_safe_rename)

    cfg = {
        "url": "https://example.com/tool.zip",
        "version": "2.0.0",
        "install_mechanism": "exe_tool",
        "bin": "bin.exe",
    }
    manifest_path = target_root / "test_tool" / ".install_manifest.json"

    res = pv._install_atomic("test_tool", cfg, manifest_path, target_root, sys_dir)

    assert res["status"] == "in_use_retry_at_session_boundary"
    assert "Swap to active locked" in res["detail"]
    assert pv._ensure_result(res) == 0

    # Active dir must have been safely restored from old_dir
    assert tool_dir.exists()
    assert (tool_dir / "bin.exe").read_text() == "old_content"

    # Component must have been added to deferred retries
    deferred = pv._load_deferred(sys_dir)
    assert "tool:test_tool" in deferred


@pytest.mark.parametrize("fault", ["first_rename_locked", "backup_rename", "guided_restore", "settings_rename", "swap_rename",
                                   "locked_return", "locked_settings"])
def test_node_update_keeps_complete_npm_global_outside_stage(tmp_path, monkeypatch, fault):
    from core import backups

    sys_dir = _make_sys_dir(tmp_path)
    active = sys_dir / "env/nodejs"
    stage = active.with_name("nodejs_v2_tmp")
    settings = active / "npm-global/node_modules/example/package.json"
    settings.parent.mkdir(parents=True)
    settings.write_bytes(b'{"name":"example"}')
    cfg = {"url": "https://example.invalid/node.exe", "version": "2",
           "install_mechanism": "exe_tool", "bin": "node.exe"}
    (sys_dir / "runtimes.json").write_text(json.dumps({"runtimes": {"nodejs": cfg}}))
    monkeypatch.setattr(pv, "_secure_download", lambda url, dest: dest.write_bytes(b"new Node"))
    rename, move = pv._safe_rename, pv.shutil.move

    def interrupt_rename(src, dst, *args, **kwargs):
        if fault == "first_rename_locked" and dst.name == backups.PAYLOAD:
            raise PermissionError("first rename locked")
        if fault == "locked_return" and (src == stage or src.name == backups.PAYLOAD):
            raise PermissionError("swap and backup restore locked")
        if fault == "locked_settings" and src.name == "npm-global":
            raise PermissionError("settings restore locked")
        rename(src, dst, *args, **kwargs)
        if ((fault in {"backup_rename", "guided_restore"} and dst.name == backups.PAYLOAD)
                or (fault == "settings_rename" and src.name == "npm-global")
                or (fault == "swap_rename" and src == stage)):
            raise SystemExit("interrupted after rename")

    def interrupt_legacy_move(src, dst):
        if Path(src).parent == stage and fault == "locked_return":
            raise PermissionError("legacy settings return locked")
        move(src, dst)
        if fault == "settings_rename" and Path(src).name == "npm-global":
            raise SystemExit("interrupted after settings rename")

    with monkeypatch.context() as faults:
        faults.setattr(pv, "_safe_rename", interrupt_rename)
        faults.setattr(pv.shutil, "move", interrupt_legacy_move)
        if fault in {"first_rename_locked", "locked_return", "locked_settings"}:
            assert pv.ensure_runtime("nodejs", sys_dir=sys_dir, force=True)["status"] != "success"
        else:
            with pytest.raises(SystemExit, match="interrupted"):
                pv.ensure_runtime("nodejs", sys_dir=sys_dir, force=True)

    ref, = backups.scan(sys_dir).valid
    kept = ref.path / backups.PAYLOAD / settings.relative_to(active)
    assert settings.is_file() or kept.is_file()
    if fault == "guided_restore":
        blocked = pv.ensure_runtime("nodejs", sys_dir=sys_dir, force=True)
        assert f"engram snapshots restore {ref.path.name} --apply" in blocked["detail"]
        backups.restore(ref)
        assert not kept.exists()
    if kept.exists():
        assert ref.meta["pinned"]
        retry = pv.ensure_runtime("nodejs", sys_dir=sys_dir, force=True)
        assert retry["status"] == "error"
        assert str(ref.path / backups.PAYLOAD / "npm-global") in retry["detail"]
        assert kept.read_bytes() == b'{"name":"example"}'
    else:
        assert settings.read_bytes() == b'{"name":"example"}'
        assert pv.ensure_runtime("nodejs", sys_dir=sys_dir, force=True)["status"] == "success"
        assert settings.read_bytes() == b'{"name":"example"}'
        reviewed = next(entry for entry in backups.scan(sys_dir).valid if entry.path == ref.path)
        assert not reviewed.meta["pinned"]


def test_seed_vscode_default_settings_disables_update_mode(tmp_path):
    vscode_dir = tmp_path / "env" / "vscode"
    pv.seed_vscode_default_settings(vscode_dir)

    settings_path = vscode_dir / "data" / "user-data" / "User" / "settings.json"
    assert settings_path.exists()
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    assert settings["update.mode"] == "none"


def test_seed_vscode_default_settings_merges_missing_update_mode(tmp_path):
    vscode_dir = tmp_path / "env" / "vscode"
    settings_path = vscode_dir / "data" / "user-data" / "User" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text('{"editor.fontSize": 16}', encoding="utf-8")

    pv.seed_vscode_default_settings(vscode_dir)

    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    assert settings == {"editor.fontSize": 16, "update.mode": "none"}


def test_seed_vscode_default_settings_preserves_explicit_update_mode(tmp_path):
    vscode_dir = tmp_path / "env" / "vscode"
    settings_path = vscode_dir / "data" / "user-data" / "User" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    original = '{"editor.fontSize": 16, "update.mode": "manual"}'
    settings_path.write_text(original, encoding="utf-8")

    pv.seed_vscode_default_settings(vscode_dir)

    assert settings_path.read_text(encoding="utf-8") == original


def test_seed_vscode_default_settings_preserves_malformed_existing_file(tmp_path, capsys):
    vscode_dir = tmp_path / "env" / "vscode"
    settings_path = vscode_dir / "data" / "user-data" / "User" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    original = '{"editor.fontSize": 16'
    settings_path.write_text(original, encoding="utf-8")

    pv.seed_vscode_default_settings(vscode_dir)

    assert settings_path.read_text(encoding="utf-8") == original
    assert "[WARNING] Could not parse existing VS Code settings" in capsys.readouterr().out


def test_resolve_declared_config_live_priority(tmp_path):
    sys_dir = tmp_path / "_sys"
    defaults_dir = sys_dir / "defaults"
    defaults_dir.mkdir(parents=True)
    live_file = sys_dir / "runtimes.json"
    default_file = defaults_dir / "runtimes.json"
    live_file.write_text('{"source": "live"}', encoding="utf-8")
    default_file.write_text('{"source": "default"}', encoding="utf-8")

    assert pv.resolve_declared_config(sys_dir, "runtimes.json") == live_file


def test_resolve_declared_config_defaults_fallback(tmp_path):
    sys_dir = tmp_path / "_sys"
    defaults_dir = sys_dir / "defaults"
    defaults_dir.mkdir(parents=True)
    default_file = defaults_dir / "runtimes.json"
    default_file.write_text('{"source": "default"}', encoding="utf-8")

    assert pv.resolve_declared_config(sys_dir, "runtimes.json") == default_file


def test_resolve_declared_config_missing(tmp_path):
    sys_dir = tmp_path / "_sys"
    sys_dir.mkdir(parents=True)

    assert pv.resolve_declared_config(sys_dir, "nonexistent.json") == sys_dir / "nonexistent.json"


def test_load_tool_catalog_and_runtimes_defaults_fallback(tmp_path):
    sys_dir = tmp_path / "_sys"
    defaults_dir = sys_dir / "defaults"
    defaults_dir.mkdir(parents=True)
    (defaults_dir / "tool-catalog.v1.json").write_text('{"tools": [{"tool_id": "test_tool"}]}', encoding="utf-8")
    (defaults_dir / "runtimes.json").write_text(json.dumps({
        "runtimes": {"python": {"version": "3.14.5"}},
        "tools": {"test_tool": {}},
    }), encoding="utf-8")

    cat = pv._load_tool_catalog(sys_dir)
    assert cat.get("tools", [])[0]["tool_id"] == "test_tool"

    V, URLS, tools = pv._load_runtimes(sys_dir)
    assert V["Python"] == "3.14.5"
    assert "test_tool" in tools


class TestRequiredPayload:
    @pytest.mark.parametrize("code,output,expected", [(7, b"tool 1.0", False),
                                                        (0, b"wrong", False),
                                                        (0, b"tool 1.0", True)])
    def test_canary_requires_exit_zero_and_matching_output(self, tmp_path, monkeypatch, code, output, expected):
        import subprocess
        monkeypatch.setattr(pv.subprocess, "run", lambda *a, **k:
                            subprocess.CompletedProcess(a, code, output, b""))
        ok, detail = pv._run_canary(tmp_path, {"argv": ["tool.exe"], "expect_regex": "tool"})
        assert ok is expected
        if code:
            assert str(code) in detail

    def test_required_directory_install_and_damage(self, tmp_path, monkeypatch):
        cfg = {"version": "1", "url": "https://example/tool.zip", "bin": "tool.exe",
               "install_mechanism": "zip_tool", "archive_layout": "preserve_tree",
               "strip_components": 0, "required_paths": ["payload"]}
        sd = _make_sys_dir(tmp_path, {"tool": cfg})
        def download(url, dest):
            with zipfile.ZipFile(dest, "w") as z:
                z.writestr("tool.exe", b"exe")
                z.writestr("payload/lib.dll", b"dependency")
        monkeypatch.setattr(pv, "_secure_download", download)
        assert pv.ensure_tool("tool", sys_dir=sd)["status"] == "success"
        root = sd / "tools/tool"
        manifest = root / ".install_manifest.json"
        assert (root / "payload/lib.dll").read_bytes() == b"dependency"
        assert pv._already_current(root, manifest, cfg, "1", "tool.exe")
        import shutil
        shutil.rmtree(root / "payload")
        assert not pv._already_current(root, manifest, cfg, "1", "tool.exe")
        (root / "payload").write_text("damaged: directory replaced by file")
        assert not pv._already_current(root, manifest, cfg, "1", "tool.exe")

    def test_incomplete_staging_preserves_active_install(self, tmp_path, monkeypatch):
        cfg = {"version": "2", "url": "https://example/tool.zip", "bin": "tool.exe",
               "install_mechanism": "zip_tool", "archive_layout": "preserve_tree",
               "required_paths": ["payload"]}
        sd = _make_sys_dir(tmp_path, {"tool": cfg})
        active = sd / "tools/tool"
        active.mkdir()
        (active / "tool.exe").write_bytes(b"old")
        monkeypatch.setattr(pv, "_secure_download", lambda url, dest:
                            _make_fixture_zip(dest, "tool.exe", nested=False))
        result = pv.ensure_tool("tool", sys_dir=sd)
        assert result["status"] == "error"
        assert "required" in result["detail"].lower()
        assert (active / "tool.exe").read_bytes() == b"old"


class TestShippedCanaryPatterns:
    """Real `--version` output of each added tool (captured from the pinned releases) must satisfy its canary regex."""

    SAMPLES = {
        "exiftool": "perl: warning: Setting locale failed.\n13.59\n",
        "yq": "yq (https://github.com/mikefarah/yq/) version v4.54.1\n",
        "sd": "sd 1.0.0\n",
        "hyperfine": "hyperfine 2.0.0\n",
        "dust": "Dust 1.2.6\n",
        "ouch": "ouch 0.8.3\n",
    }

    @pytest.mark.parametrize("name", sorted(SAMPLES))
    def test_sample_output_matches_canary_regex(self, name):
        import re
        tools = json.loads((SYS_DIR / "defaults" / "runtimes.json").read_text(encoding="utf-8"))["tools"]
        assert re.search(tools[name]["canary"]["expect_regex"], self.SAMPLES[name])


def test_official_exiftool_archive_keeps_runtime_and_command(tmp_path, monkeypatch):
    import hashlib
    import shutil

    cfg = json.loads((SYS_DIR / "defaults/runtimes.json").read_bytes())["tools"]["exiftool"]
    archive = tmp_path / "vendor.zip"
    prefix = f"exiftool-{cfg['version']}_64/"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr(prefix + "exiftool(-k).exe", b"launcher")
        z.writestr(prefix + "exiftool_files/perl.exe", b"runtime")
    cfg["sha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
    system = _make_sys_dir(tmp_path, {"exiftool": cfg})
    monkeypatch.setattr(pv, "_secure_download", lambda url, path: shutil.copyfile(archive, path))
    monkeypatch.setattr(pv, "_run_canary", lambda folder, canary: (
        (folder / canary["argv"][0]).is_file(), cfg["version"]))
    result = pv.ensure_tool("exiftool", sys_dir=system)
    assert result["status"] == "success", result
    installed = system / "tools/exiftool"
    assert (installed / "ExifTool.exe").read_bytes() == b"launcher"
    assert (installed / "exiftool_files/perl.exe").read_bytes() == b"runtime"


def test_exiftool_mirror_preserves_exact_https_asset():
    from urllib.request import Request
    from urllib.error import URLError

    asset = "/project/exiftool/exiftool-13.70_64.zip"
    request = Request("https://downloads.sourceforge.net" + asset)
    handler = pv._SameHostRedirectHandler()
    mirror = "https://example.dl.sourceforge.net" + asset
    assert handler.redirect_request(request, None, 302, "", {}, mirror).full_url == mirror
    for other in (mirror + ".exe", mirror.replace("https:", "http:"),
                  mirror.replace(".dl.sourceforge.net", ".dl.sourceforge.net.invalid")):
        with pytest.raises(URLError):
            handler.redirect_request(request, None, 302, "", {}, other)


@pytest.mark.parametrize("status,recovers", [(503, True), (503, False), (403, False)])
def test_download_retries_one_transient_http_failure_before_writing(tmp_path, monkeypatch, status, recovers):
    from io import BytesIO
    from unittest.mock import Mock
    from urllib.error import HTTPError

    url = "https://downloads.sourceforge.net/project/exiftool/exiftool-13.70_64.zip"
    target = tmp_path / "tool.zip"
    target.write_bytes(b"previous")
    response = BytesIO(b"verified later")
    response.headers = {"Content-Length": "14"}
    opener = Mock()
    errors = [HTTPError(url, status, "unavailable", {}, None) for _ in range(2)]
    opener.open.side_effect = [errors[0], response if recovers else errors[1]]
    monkeypatch.setattr(pv.urllib.request, "build_opener", lambda handler: opener)
    delays = []
    monkeypatch.setattr(pv.time, "sleep", delays.append)
    if recovers:
        assert pv._secure_download(url, target) == {"bytes_written": 14, "expected_length": 14}
        assert target.read_bytes() == b"verified later"
    else:
        with pytest.raises(HTTPError):
            pv._secure_download(url, target)
        assert target.read_bytes() == b"previous"
    assert [call.args[0].full_url for call in opener.open.call_args_list] == [url] * (2 if status == 503 else 1)
    assert len(delays) == (1 if status == 503 else 0)


@pytest.mark.parametrize("reason,attempts", [(ConnectionResetError(10054, "reset"), 2),
                                             ("redirect refused", 1)])
def test_download_retry_distinguishes_reset_from_policy_failure(tmp_path, monkeypatch, reason, attempts):
    from unittest.mock import Mock
    from urllib.error import URLError

    target = tmp_path / "sqlite.zip"
    target.write_bytes(b"prior")
    opener = Mock()
    opener.open.side_effect = URLError(reason)
    monkeypatch.setattr(pv.urllib.request, "build_opener", lambda handler: opener)
    monkeypatch.setattr(pv.time, "sleep", lambda seconds: None)
    with pytest.raises(URLError):
        pv._secure_download("https://www.sqlite.org/2026/sqlite-tools-win-x64-3550000.zip", target)
    assert opener.open.call_count == attempts
    assert target.read_bytes() == b"prior"
