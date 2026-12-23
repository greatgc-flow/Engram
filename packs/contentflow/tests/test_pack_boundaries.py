import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
AI = ROOT.parent / "ai"


class PackageBoundaries(unittest.TestCase):
    def test_independent_package_build_roots_and_pinned_hindsight_lock(self):
        content = tomllib.loads((ROOT / "pyproject.toml").read_text())
        ai = tomllib.loads((AI / "pyproject.toml").read_text())
        self.assertEqual(content["tool"]["setuptools"]["packages"], ["contentflow"])
        self.assertEqual(ai["tool"]["setuptools"]["packages"], ["engram_ai"])
        self.assertEqual(content["project"]["dependencies"], [])
        self.assertEqual(ai["project"]["dependencies"], [])
        lock = AI / "validation" / "windows-hindsight-cp314.lock.txt"
        from ai.engram_ai import hindsight
        self.assertIn(f"hindsight-api-slim=={hindsight._VERSION} --hash=sha256:", lock.read_text())
        self.assertEqual(hashlib.sha256(lock.read_bytes()).hexdigest(),
                         "1fc8c5af2215bd48b633e2f59f00e56229a5b20e1c98ef7b030d39f10f028bae")

    def test_ai_entrypoint_refuses_unqualified_runtime_before_vendor_import(self):
        for args in (["hindsight", "check-dependencies"], ["hindsight-dependencies"]):
            with self.subTest(args=args):
                command = [sys.executable, "-B", "-m", "engram_ai", *args]
                child = subprocess.run([*command, "--base", "unused-base", "--venv", "unused-venv"],
                                       cwd=AI, env=os.environ | {"PYTHONPATH": ""}, capture_output=True,
                                       text=True, timeout=10)
                self.assertEqual(child.returncode, 2)
                self.assertIn("Expected the pinned Windows", child.stderr)
                self.assertEqual(child.stdout, "")

    def test_T084_dependency_success_is_scoped(self):
        from unittest.mock import patch

        with patch.object(sys, "path", [str(AI), *sys.path]):
            from engram_ai import __main__ as cli

        with patch.object(cli, "check_dependencies", return_value={"status": "PASS"}):
            report = cli._check_hindsight(cli.argparse.Namespace(base=AI, venv=ROOT))
        self.assertEqual(report["scope"], "dependencies")
        self.assertEqual(report["database"], "NOT_CHECKED")
        self.assertEqual(report["round_trip"], "NOT_CHECKED")
