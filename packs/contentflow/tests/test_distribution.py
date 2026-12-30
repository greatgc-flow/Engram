from contextlib import redirect_stdout
from importlib import metadata
from io import StringIO
import unittest
from pathlib import Path
import tomllib
from unittest.mock import patch

from contentflow.__main__ import main as contentflow_main
from ai.engram_ai.__main__ import main as ai_main
from test_c1 import ROOT


class DistributionTests(unittest.TestCase):
    def test_standalone_command_and_fixture_are_packaged(self):
        manifest = tomllib.loads((ROOT / "pyproject.toml").read_text())
        self.assertEqual(manifest["project"]["scripts"]["contentflow"], "contentflow.__main__:main")
        self.assertEqual(manifest["project"]["dependencies"], [])
        self.assertTrue(any(Path(ROOT / "contentflow").glob(
            manifest["tool"]["setuptools"]["package-data"]["contentflow"][0])))

    def test_contentflow_version(self):
        self.assert_cli_version(contentflow_main, "contentflow", "contentflow")

    def test_engram_ai_version(self):
        self.assert_cli_version(ai_main, "engram-ai", "engram-ai-pack")

    def assert_cli_version(self, main, command, distribution):
        for installed in (True, False):
            with self.subTest(installed=installed):
                output = StringIO()
                with patch.object(metadata, "version", return_value="1.2.3") as get_version:
                    if not installed:
                        get_version.side_effect = metadata.PackageNotFoundError(distribution)
                    with redirect_stdout(output), self.assertRaises(SystemExit) as exit_status:
                        main(["--version"])
                get_version.assert_called_once_with(distribution)
                self.assertEqual(exit_status.exception.code, 0)
                expected = "1.2.3" if installed else "unknown"
                self.assertEqual(output.getvalue(), f"{command} {expected}\n")
