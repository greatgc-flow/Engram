"""Offline rules of the portable install probe; the native run is in its workflow."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from tools.probe_portable_install import minimal_env, relocation_outcome, require_new_directory


class PortableInstallProbeTests(unittest.TestCase):
    def test_output_directory_must_be_new_or_empty(self):
        with TemporaryDirectory() as scratch:
            fresh = Path(scratch) / "포터블 receipt"
            self.assertEqual(require_new_directory(fresh), fresh.resolve())
            self.assertEqual(require_new_directory(fresh), fresh.resolve())
            (fresh / "receipt.json").write_text("{}")
            with self.assertRaisesRegex(SystemExit, "non-empty"):
                require_new_directory(fresh)

    def test_console_scripts_run_without_inherited_python_paths(self):
        with mock.patch.dict(os.environ, {"PYTHONPATH": "checkout", "PYTHONHOME": "base", "VIRTUAL_ENV": "venv"}):
            env = minimal_env("temp")
        self.assertFalse({"PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"} & env.keys())
        self.assertIn("PATH", env)

    def test_relocation_outcome_is_recorded_honestly(self):
        self.assertEqual(relocation_outcome(True, False), "SCRIPTS_RUN_AFTER_MOVE")
        self.assertEqual(relocation_outcome(False, True), "REBUILD_REQUIRED_AND_PASSED")
        self.assertEqual(relocation_outcome(False, False), "FAIL")
