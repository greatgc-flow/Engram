"""Exercise source lineage, retention and tombstone replay with synthetic data."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
import unittest

from contentflow.assets import AssetStore

NOW = datetime(2026, 11, 28, tzinfo=timezone.utc)
LATER = NOW + timedelta(days=1)


def test_sources_init_help_mentions_asset_store():
    from contextlib import redirect_stdout
    from io import StringIO

    import pytest

    from contentflow.__main__ import main

    stdout = StringIO()
    with redirect_stdout(stdout), pytest.raises(SystemExit) as exc:
        main(["sources", "init", "--help"])
    assert exc.value.code == 0
    assert "assets init" in stdout.getvalue()


class SourceRecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "live workspace"
        self.root.mkdir()
        self.workspace = uuid4()
        self.first = uuid4()
        self.second = uuid4()
        with AssetStore.create(self.root) as store:
            self.first_digest = store.put(b"synthetic first", sha256(b"synthetic first").hexdigest())
            self.second_digest = store.put(b"synthetic second", sha256(b"synthetic second").hexdigest())

    def add(self, ledger, source, digest, *, expected=0, rights=("read", "backup"), expires=LATER):
        return ledger.record(source, expected, digest=digest, acquired_at=NOW, retain_until=expires,
                             license_ref="fixture-license", rights=rights)

    def test_durable_revision_and_policy(self):
        from contentflow.sources import SourceLedger
        with SourceLedger.create(self.root, self.workspace) as ledger:
            self.assertEqual(self.add(ledger, self.first, self.first_digest), 1)
            self.assertEqual(self.add(ledger, self.first, self.second_digest, expected=1), 2)
            with self.assertRaises(ValueError):
                self.add(ledger, self.first, self.first_digest, expected=1)
            with self.assertRaises(ValueError):
                self.add(ledger, self.second, "f"*64)
        with SourceLedger.open(self.root, self.workspace) as ledger:
            self.assertEqual(ledger.latest(self.first)["digest"], self.second_digest)
            self.assertEqual(ledger.eligible(NOW)[str(self.first)]["revision"], 2)
            self.assertEqual(ledger.eligible(LATER), {})
        with self.assertRaises(ValueError):
            SourceLedger.open(self.root, uuid4())

    def test_old_snapshot_replays_tombstone_and_uses_current_policy(self):
        from contentflow.sources import SourceLedger, checkpoint_sources, restore_sources
        snapshot, restored = self.base / "snapshot", self.base / "restored"
        with SourceLedger.create(self.root, self.workspace) as live:
            self.add(live, self.first, self.first_digest)
            self.add(live, self.second, self.second_digest)
            checkpoint_sources(live, snapshot, NOW)
            live.retire(self.first, expected_revision=1)
            self.assertEqual(live.retire(self.first, expected_revision=1), 2)
        with SourceLedger.open(self.root, self.workspace) as live:
            self.assertIsNone(live.latest(self.first))
            self.assertEqual(restore_sources(live, snapshot, restored, NOW), (str(self.second),))
            self.assertTrue((live.root / "objects/sha256" / self.first_digest[:2] / self.first_digest).exists())
        with SourceLedger.open(restored, self.workspace) as copy:
            self.assertIsNone(copy.latest(self.first))
            with self.assertRaises(ValueError):
                self.add(copy, self.first, self.second_digest)
            self.assertEqual(copy.latest(self.second)["digest"], self.second_digest)
        with AssetStore.open(restored) as store:
            with self.assertRaises(ValueError):
                store.read(self.first_digest)
            self.assertEqual(store.read(self.second_digest), b"synthetic second")

    def test_read_only_rights_deduplicated_data_and_expiry(self):
        from contentflow.sources import SourceLedger, checkpoint_sources, restore_sources
        from contentflow.checkpoint import verify
        snapshot, restored = self.base / "snapshot", self.base / "restored"
        with SourceLedger.create(self.root, self.workspace) as live:
            self.add(live, self.first, self.first_digest, rights=("read",))
            self.add(live, self.second, self.first_digest)
            checkpoint_sources(live, snapshot, NOW)
            self.assertEqual(set(verify(snapshot / "assets")), {self.first_digest})
            self.assertEqual(restore_sources(live, snapshot, restored, LATER), ())
        with AssetStore.open(restored) as store:
            with self.assertRaises(ValueError):
                store.read(self.first_digest)

    def test_foreign_or_tampered_snapshot_never_creates_destination(self):
        from contentflow.sources import SourceLedger, checkpoint_sources, restore_sources
        snapshot, restored = self.base / "snapshot", self.base / "restored"
        with SourceLedger.create(self.root, self.workspace) as live:
            self.add(live, self.first, self.first_digest)
            checkpoint_sources(live, snapshot, NOW)
            marker = snapshot / "sources.json"
            original = marker.read_bytes()
            marker.write_bytes(original.replace(str(self.workspace).encode(), str(uuid4()).encode()))
            with self.assertRaises(ValueError):
                restore_sources(live, snapshot, restored, NOW)
            self.assertFalse(restored.exists())
            marker.write_bytes(original)
            asset = snapshot / "assets/objects/sha256" / self.first_digest[:2] / self.first_digest
            asset.write_bytes(b"changed")
            with self.assertRaises(ValueError):
                restore_sources(live, snapshot, restored, NOW)
            self.assertFalse(restored.exists())

    def test_broad_asset_checkpoint_is_blocked_and_revised_rights_win(self):
        from contentflow.checkpoint import checkpoint
        from contentflow.sources import SourceLedger, checkpoint_sources, restore_sources
        snapshot, restored = self.base / "snapshot", self.base / "restored"
        with SourceLedger.create(self.root, self.workspace) as live:
            self.add(live, self.first, self.first_digest)
            checkpoint_sources(live, snapshot, NOW)
            self.add(live, self.first, self.first_digest, expected=1, rights=("read",))
            with AssetStore.open(self.root) as store:
                with self.assertRaises(ValueError):
                    checkpoint(store, self.base / "bypass")
            self.assertEqual(restore_sources(live, snapshot, restored, NOW), ())
        self.assertFalse((self.base / "bypass").exists())

    def test_sources_show_returns_current_revision_without_writing(self):
        import json
        from contextlib import redirect_stderr, redirect_stdout
        from io import StringIO
        from unittest.mock import patch

        from contentflow.__main__ import main
        from contentflow.assets import SOURCE_DB
        from contentflow.sources import SourceLedger, _connect

        def run(action, *extra, root=self.root, workspace=self.workspace, expected_exit=0):
            stdout, stderr = StringIO(), StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                code = main(["sources", action, str(root), "--workspace-id", str(workspace),
                             *map(str, extra)])
            self.assertEqual(code, expected_exit, stderr.getvalue())
            return json.loads((stderr if code else stdout).getvalue())

        def show(source, **kwargs):
            with patch("contentflow.sources._connect", wraps=_connect) as connect:
                result = run("show", source, **kwargs)
                for call in connect.call_args_list:
                    self.assertEqual(call.args[1], "ro")
                return result

        missing = self.base / "missing"
        for root in (missing, self.root):
            self.assertEqual(show(self.first, root=root, expected_exit=2)["status"], "INVALID_INPUT")
        self.assertFalse(missing.exists())
        self.assertFalse((self.root / SOURCE_DB).exists())

        with SourceLedger.create(self.root, self.workspace) as ledger:
            self.add(ledger, self.first, self.first_digest)
            record = ledger.latest(self.first)
        before = {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}
        current = show(self.first)
        self.assertEqual(current["status"], "FOUND")
        self.assertEqual(current["record"], record)
        self.assertEqual(show(self.second)["status"], "NOT_FOUND")
        foreign = show(self.first, workspace=uuid4(), expected_exit=2)
        self.assertEqual(foreign["status"], "INVALID_INPUT")
        self.assertIn("identity", foreign["reason"])
        self.assertEqual({path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}, before)

        revised = run("record", self.first, "--sha256", self.second_digest,
                      "--expected", current["record"]["revision"],
                      "--acquired-at", NOW.isoformat(), "--retain-until", LATER.isoformat(),
                      "--license-ref", "fixture-license")
        self.assertEqual(revised["revision"], current["record"]["revision"] + 1)
        current = show(self.first)
        self.assertEqual(current["record"]["revision"], revised["revision"])
        self.assertEqual(current["record"]["digest"], self.second_digest)
        run("retire", self.first, "--expected", current["record"]["revision"])
        self.assertEqual(show(self.first)["status"], "NOT_FOUND")

    def test_standalone_cli_source_round_trip(self):
        import os
        import subprocess
        import sys
        import json
        from test_c1 import ROOT

        def run(action, *extra):
            invocation = [sys.executable, "-B", "-m", "contentflow", "sources", action,
                          str(self.root), "--workspace-id", str(self.workspace), *map(str, extra)]
            proc = subprocess.run(invocation, cwd=self.base, env=dict(os.environ, PYTHONPATH=str(ROOT)),
                                  capture_output=True, text=True, timeout=15)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return json.loads(proc.stdout)

        self.assertEqual(run("init")["status"], "INITIALIZED")
        self.assertEqual(
            run("record", self.first, "--sha256", self.first_digest, "--expected", 0,
                "--acquired-at", "2025-01-01T00:00:00Z", "--retain-until", "2099-01-01T00:00:00Z",
                "--license-ref", "fixture-license", "--allow-backup")["revision"], 1)
        snapshot, restored = self.base / "checkpoint", self.base / "restored"
        self.assertEqual(run("checkpoint", snapshot)["status"], "CHECKPOINTED")
        self.assertEqual(run("restore", snapshot, restored)["sources"], [str(self.first)])
        self.assertEqual(run("retire", self.first, "--expected", 1)["revision"], 2)
