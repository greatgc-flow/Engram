"""Offline receipts for the optional tool catalog and its CLI."""
from contextlib import redirect_stderr, redirect_stdout
import csv
from hashlib import sha256
from http.client import IncompleteRead
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
import unittest
from unittest.mock import patch
from urllib.request import Request
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from contentflow import tool_catalog, tools_cli
from contentflow.__main__ import main
from tools import refresh_tool_catalog


REAL_CANARY = tools_cli.run_canary


def entry(kind="zip", name="bin/fake.exe", **fields):
    return {
        "id": "fake",
        "title": "Fixture tool",
        "kind": kind,
        "group": "ocr",
        "version": "1.0",
        "homepage": "https://example.invalid/",
        "url": "https://example.invalid/tool/1.0",
        "sha256": "TBD",
        "max_bytes": 1024 * 1024,
        "bins": [name],
        "canary": {"argv": [name, "--version"], "expect_regex": r"^fixture 1\.0$", "timeout_sec": 5},
        "notes": "Use the fixture tool.",
    } | fields


class ToolCatalogTests(unittest.TestCase):
    def setUp(self):
        self.scratch = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = self.scratch / "tool storage"
        self.destination = self.root / "fake/1.0"
        self.enterContext(patch.object(tools_cli, "run_canary", side_effect=self.fake_canary))

    @staticmethod
    def fake_canary(path, arguments, timeout):
        if path.name == "fake.exe":
            return 0, ["fixture 1.0"], ""
        return REAL_CANARY(path, arguments, timeout)

    def cli(self, tool, *argv):
        stdout, stderr = StringIO(), StringIO()
        entries = [tool] if isinstance(tool, dict) else tool
        with (patch.object(tool_catalog, "catalog", return_value={row["id"]: row for row in entries}),
              redirect_stdout(stdout), redirect_stderr(stderr)):
            code = main(["tools", *map(str, argv), "--tools-dir", str(self.root)])
        return code, stdout.getvalue().strip(), stderr.getvalue().strip()

    def archive(self, *members):
        source = self.scratch / "fixture.zip"
        with ZipFile(source, "w") as archive:
            archive.writestr("bin/fake.exe", b"synthetic executable")
            for member in members:
                archive.writestr(member, b"synthetic payload")
        return source, entry(sha256=sha256(source.read_bytes()).hexdigest(), size=source.stat().st_size)

    def assert_clean(self):
        self.assertFalse(self.destination.exists())
        self.assertEqual(list(self.root.rglob("*.partial")), [])
        self.assertEqual(list(self.root.rglob(".staging-*")), [])

    def test_link_download_host_matches_homepage_or_is_explained(self):
        for tool in tool_catalog.catalog().values():
            if tool["kind"] != "link":
                continue
            with self.subTest(tool=tool["id"]):
                host = urlsplit(tool["url"]).hostname
                if host != urlsplit(tool["homepage"]).hostname:
                    self.assertIn(host, tool["notes"])

    def test_bundled_windows_catalog_shape_and_ownership(self):
        entries = tool_catalog.catalog()
        self.assertEqual(set(entries), {
            "markitdown-gc", "poppler", "tesseract", "tessdata-eng", "tessdata-kor",
            "whisper-cpp", "whisper-model-base", "espeak-ng", "ffmpeg", "pandoc",
            "graphviz", "libreoffice", "faster-whisper", "mermaid-cli",
        })
        self.assertFalse(set(entries) & set(
            "ripgrep rg bat fd delta fzf jq gh sqlite sqlite3 oh-my-posh exiftool yq sd hyperfine "
            "dust ouch python node nodejs git vscode vs-code pwsh powershell".split()
        ))
        groups = {
            "ocr": {"poppler", "tesseract", "tessdata-eng", "tessdata-kor"},
            "speech": {"whisper-cpp", "whisper-model-base", "espeak-ng", "faster-whisper"},
            "media": {"ffmpeg", "graphviz", "mermaid-cli"},
            "docs": {"markitdown-gc", "pandoc", "libreoffice"},
        }
        required = {"id", "title", "version", "homepage", "license", "kind", "group", "url", "sha256",
                    "max_bytes", "bins", "canary", "used_by", "notes"}
        for tool in entries.values():
            with self.subTest(tool=tool["id"]):
                self.assertEqual(set(tool) - {"size"}, required)
                self.assertIn(tool["id"], groups[tool["group"]])
                for key in ("title", "version", "license", "notes"):
                    self.assertTrue(isinstance(tool[key], str) and tool[key])
                for key in ("url", "homepage"):
                    tool_catalog.require_https(tool[key])
                self.assertNotIn("latest", tool["url"].lower())
                self.assertIn(tool["kind"], {"zip", "file", "link"})
                self.assertRegex(tool["sha256"], r"^(?:[a-f0-9]{64}|TBD)$")
                self.assertIs(type(tool["max_bytes"]), int)
                self.assertIsInstance(tool["used_by"], list)
                self.assertTrue(all(isinstance(use, str) for use in tool["used_by"]))
                self.assertIsInstance(tool["bins"], list)
                if not tool["bins"]:
                    self.assertEqual(tool["kind"], "link")
                    self.assertIsNone(tool["canary"])
                    continue
                self.assertEqual(len(set(tool["bins"])), len(tool["bins"]))
                for name in tool["bins"]:
                    tools_cli.safe_parts(name)
                canary = tool["canary"]
                self.assertEqual(set(canary), {"argv", "expect_regex", "timeout_sec"})
                self.assertIsInstance(canary["argv"], list)
                self.assertTrue(all(isinstance(arg, str) for arg in canary["argv"]))
                self.assertGreater(canary["timeout_sec"], 0)
                re.compile(canary["expect_regex"])
                if tool["kind"] in {"zip", "file"}:
                    self.assertIn(tool["version"], tool["url"])
                    self.assertGreater(tool["max_bytes"], 0)
                    if "size" in tool:
                        self.assertGreater(tool["size"], 0)
                        self.assertLessEqual(tool["size"], tool["max_bytes"])
                if tool["kind"] == "file":
                    self.assertEqual(len(tool["bins"]), 1)
                else:
                    self.assertTrue(canary["argv"])

    def test_zip_success_publishes_only_after_extraction_and_lists_paths(self):
        source, tool = self.archive("bin/support.dll")
        with patch.object(Path, "rename", autospec=True, side_effect=self._publish) as rename:
            self.assertEqual(self.cli(tool, "install", "fake", "--from", source)[0], 0)
        self.assertEqual(rename.call_count, 2)
        executable = self.destination / "bin/fake.exe"
        self.assertTrue(executable.is_file())
        self.assertTrue((self.destination / "bin/support.dll").is_file())
        self.assertEqual(set(self.root.iterdir()), {self.root / "fake", self.root / ".locks"})
        self.assertEqual(self.cli(tool, "path", "fake", "fake")[1],
                         f"{executable}\t{sha256(executable.read_bytes()).hexdigest()}")
        report = self.cli(tool, "list", "--json")
        self.assertEqual(json.loads(report[1]), [tool | {
            "installed": True, "installed_version": "1.0", "status": "current",
        }])
        source.write_bytes(b"bad ZIP")
        self.assertEqual(self.cli(tool, "install", "fake", "--from", source)[0], 2)
        self.assertTrue(executable.is_file())

    def _publish(self, staged, destination):
        self.assertFalse(destination.exists())
        if destination != self.destination:
            self.assertEqual(destination.name, tools_cli.RECEIPT)
            return os.rename(staged, destination)
        self.assertTrue((staged / "bin/fake.exe").is_file())
        self.assertEqual(json.loads((staged / tools_cli.RECEIPT).read_text(encoding="utf-8")), {
            "id": "fake", "version": "1.0", "sha256": sha256((self.scratch / "fixture.zip").read_bytes()).hexdigest(),
            "bins": {"bin/fake.exe": sha256((staged / "bin/fake.exe").read_bytes()).hexdigest()},
            "files": {name: sha256((staged / name).read_bytes()).hexdigest()
                      for name in ("bin/fake.exe", "bin/support.dll")},
        })
        os.rename(staged, destination)

    def test_refuses_bad_hash_oversize_and_tbd_before_extraction(self):
        source, tool = self.archive()
        for fields, expected in [
            ({"sha256": "0" * 64}, "hash or size mismatch"),
            ({"max_bytes": source.stat().st_size - 1}, "exceeds max_bytes"),
            ({"sha256": "TBD"}, "requires a verified catalog SHA-256"),
        ]:
            with self.subTest(fields=fields), patch.object(tools_cli, "extract_zip") as extract:
                code, _, error = self.cli(tool | fields, "install", "fake", "--from", source)
                self.assertEqual(code, 2)
                self.assertIn(expected, error)
                extract.assert_not_called()
                self.assert_clean()

    def test_refuses_zip_slip_absolute_drive_symlink_and_collisions(self):
        link = ZipInfo("bin/link")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for member in ("../outside", "/absolute", "C:/absolute", r"..\escape", "bin/x:ads",
                       "bin/CON.exe", "bin/FAKE.EXE", link):
            with self.subTest(member=member):
                source, tool = self.archive(member)
                code, _, error = self.cli(tool, "install", "fake", "--from", source)
                self.assertEqual(code, 2)
                self.assertIn("unsafe", error)
                self.assert_clean()

    def test_refuses_excessive_zip_member_count_and_uncompressed_size(self):
        source = self.scratch / "fixture.zip"
        with ZipFile(source, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("bin/fake.exe", b"a" * 8192)
            archive.writestr("bin/support.dll", b"fixture")
        size = source.stat().st_size
        tool = entry(sha256=sha256(source.read_bytes()).hexdigest(), size=size, max_bytes=size)
        for cap, expected in [(1, "member count limit"), (100_000, "uncompressed size limit")]:
            with self.subTest(cap=cap), patch.object(tools_cli, "MAX_ZIP_MEMBERS", cap):
                code, _, error = self.cli(tool, "install", "fake", "--from", source)
                self.assertEqual(code, 2)
                self.assertIn(expected, error)
                self.assert_clean()

    def test_file_install_path_and_integrity_canary(self):
        source = self.scratch / "source"
        source.write_bytes(b"fixture data")
        digest = sha256(source.read_bytes()).hexdigest()
        tool = entry("file", "model/data.bin", sha256=digest)
        expected = self.destination / "model/data.bin"
        self.assertEqual(self.cli(tool, "install", "fake", "--from", source)[0], 0)
        self.assertEqual(self.cli(tool, "path", "fake")[1], f"{expected}\t{digest}")
        self.assertEqual(self.cli(tool, "check", "fake"), (0, f"fake OK\t{expected}\t1.0", ""))
        expected.write_bytes(b"changed")
        code, output, _ = self.cli(tool, "check")
        self.assertEqual(code, 1)
        self.assertIn("bin hash mismatch", output)
        self.assertEqual(self.cli(tool, "path", "fake")[0], 2)
        self.assertIn("bin hash mismatch", self.cli(tool, "path", "fake")[2])

    def test_link_prints_instructions_and_use_path_for_real_canary(self):
        executable = Path(sys.executable).resolve()
        tool = entry("link", executable.name, canary={
            "argv": [executable.name, "-I", "-c", "print('fixture 1.0')"],
            "expect_regex": r"^fixture 1\.0$", "timeout_sec": 10,
        })
        with patch.dict(os.environ, {"PATH": str(executable.parent)}):
            self.assertEqual(self.cli(tool, "install", "fake"),
                             (0, "Fixture tool: https://example.invalid/\nUse the fixture tool.", ""))
            self.assertEqual(self.cli(tool, "check"), (0, f"fake (not managed) found\t{executable}\tfixture 1.0", ""))
        self.assertFalse(self.root.exists())

    def test_link_version_drift_is_informational_and_uses_console_script(self):
        tool = tool_catalog.catalog()["markitdown-gc"]
        console = self.scratch / "markitdown-gc.exe"
        console.touch()
        with (patch.dict(os.environ, {"PATH": str(self.scratch)}),
              patch.object(tools_cli, "run_canary", return_value=(0, ["warning", "markitdown-gc 0.3.7"], "")) as run):
            self.assertEqual(self.cli(tool, "check"),
                             (0, f"markitdown-gc (not managed) found (catalog 0.3.12)\t{console}\tmarkitdown-gc 0.3.7", ""))
            run.assert_called_once_with(console, ["--version"], 10)

    def test_link_checks_report_missing_and_manual_tools_without_running_a_canary(self):
        manual = tool_catalog.catalog()["faster-whisper"]
        with (patch.dict(os.environ, {"PATH": str(self.scratch)}), patch.object(tools_cli, "run_canary") as run):
            code, output, error = self.cli([entry("link"), manual], "check")
            run.assert_not_called()
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(output.splitlines(), ["fake (not managed) not found",
                                               "faster-whisper (not managed) manual; not checked"])

    def test_link_probe_error_reports_found_without_traceback(self):
        tool = tool_catalog.catalog()["markitdown-gc"]
        console = self.scratch / "markitdown-gc.exe"
        console.touch()
        with (patch.dict(os.environ, {"PATH": str(self.scratch)}), patch.object(
                tools_cli, "run_canary", return_value=(1, ["Traceback (most recent call last):"], ""))):
            self.assertEqual(self.cli(tool, "check", "markitdown-gc"),
                             (0, f"markitdown-gc (not managed) found\t{console}\tversion unavailable", ""))

    def test_zip_canary_uses_absolute_path_and_redirects_to_file(self):
        source, tool = self.archive()
        self.assertEqual(self.cli(tool, "install", "fake", "--from", source)[0], 0)
        executable = self.destination / "bin/fake.exe"
        def start(argv, **options):
            self.assertEqual(argv, [executable, "--version"])
            self.assertFalse(options["shell"])
            self.assertEqual(options["stderr"], subprocess.STDOUT)
            options["stdout"].write(b"fixture 1.0\n")
            return popen.return_value

        with (patch.object(tools_cli, "run_canary", wraps=REAL_CANARY),
              patch.object(subprocess, "Popen", side_effect=start) as popen):
            process = popen.return_value
            process.wait.return_value = 0
            self.assertEqual(self.cli(tool, "check", "fake"), (0, f"fake OK\t{executable}\tfixture 1.0", ""))
            process.wait.assert_called_once_with(timeout=5)

    def test_timed_out_canary_never_publishes(self):
        source, tool = self.archive()
        with patch.object(tools_cli, "run_canary", return_value=(0, ["fixture 1.0"], "timed out")) as canary:
            code, _, error = self.cli(tool, "install", "fake", "--from", source)
        self.assertEqual(code, 2)
        self.assertIn("canary failed", error)
        canary.assert_called_once()
        self.assert_clean()
        self.assertIn("not installed", self.cli(tool, "list")[1])
        self.assertEqual(self.cli(tool, "path", "fake")[0], 2)

    @unittest.skipUnless(os.name == "nt", "Windows process tree")
    def test_canary_timeout_kills_child_and_grandchild(self):
        child_pid, grandchild_pid = self.scratch / "child.pid", self.scratch / "grandchild.pid"
        grandchild = (f"import os, time; from pathlib import Path; "
                      f"Path({str(grandchild_pid)!r}).write_text(str(os.getpid())); time.sleep(15)")
        child = (f"import os, subprocess, sys, time; from pathlib import Path; "
                 f"Path({str(child_pid)!r}).write_text(str(os.getpid())); "
                 f"subprocess.Popen([sys.executable, '-I', '-c', {grandchild!r}]); time.sleep(15)")
        parent = f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-I', '-c', {child!r}]); time.sleep(15)"
        _, _, detail = REAL_CANARY(Path(sys.executable).resolve(), ["-I", "-c", parent], 5)
        self.assertIn("timed out", detail)
        pids = {int(path.read_text()) for path in (child_pid, grandchild_pid)}
        try:
            import psutil
        except ImportError:
            tasklist = Path(os.environ["SystemRoot"]) / "System32/tasklist.exe"
            result = subprocess.run([tasklist, "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, f"{detail}: {result.stderr}")
            running = {int(row[1]) for row in csv.reader(result.stdout.splitlines()) if len(row) > 1 and row[1].isdigit()}
        else:
            running = {pid for pid in pids if psutil.pid_exists(pid)}
        self.assertFalse(pids & running, detail)

    def test_remove_retires_selected_version_intact_then_retires_the_rest(self):
        _, tool = self.archive()
        self.seed_version(tool, "0.9")
        self.seed_version(tool, "1.0")
        old = self.destination.with_name("0.9")
        (old / "user.txt").write_text("keep me", encoding="utf-8")
        unowned = self.destination.with_name("unowned")
        unowned.mkdir()
        self.assertEqual(self.cli(tool, "remove", "fake", "--version", "../outside")[0], 2)
        code, output, _ = self.cli(tool, "remove", "fake", "--version", "0.9")
        moved, = (self.root / ".retired").glob("fake-0.9-*")
        self.assertEqual(code, 0)
        self.assertIn(f"{moved}. You may delete it.", output)
        self.assertEqual((moved / "user.txt").read_text(encoding="utf-8"), "keep me")
        self.assertTrue((moved / tools_cli.RECEIPT).is_file())
        self.assertFalse(old.exists())
        self.assertTrue(self.destination.is_dir())
        self.assertEqual(self.cli(tool, "remove", "fake")[0], 0)
        self.assertFalse(self.destination.exists())
        self.assertTrue(unowned.is_dir())

    def test_path_and_remove_show_link_guidance(self):
        for action in ("path", "remove"):
            with self.subTest(action=action):
                self.assertEqual(self.cli(entry("link"), action, "fake"),
                                 (0, "Fixture tool: https://example.invalid/\nUse the fixture tool.", ""))
        self.assertFalse(self.root.exists())

    def test_busy_tool_rejects_install_and_remove(self):
        source, tool = self.archive()
        with tools_cli.tool_lock(self.root, "fake"):
            for args in [("install", "fake", "--from", source), ("remove", "fake")]:
                code, _, error = self.cli(tool, *args)
                self.assertEqual(code, 2)
                self.assertIn("another tools command is using fake", error)

    def test_tools_directory_precedence_uses_engram_shim_layout(self):
        pack_sys = self.scratch / "renamed-system"
        slot = pack_sys / "ContentFlow"
        prefix = slot / "app/venvs" / ("gen-" + "a" * 64)
        with patch.dict(os.environ, {"PACK_SYS": str(pack_sys), "LOCALAPPDATA": str(self.scratch)}, clear=True):
            self.assertEqual(tools_cli.tools_directory(None), self.scratch / "ContentFlow/tools")
            with patch.object(sys, "prefix", str(prefix)):
                self.assertEqual(tools_cli.tools_directory(None), slot / "tools")
                with patch.dict(os.environ, {"CONTENTFLOW_TOOLS_DIR": str(self.root)}):
                    self.assertEqual(tools_cli.tools_directory(None), self.root)
                    self.assertEqual(tools_cli.tools_directory(self.scratch), self.scratch)

    def stub_download(self, source):
        payload = source.read_bytes()
        return patch.object(tool_catalog, "download", side_effect=lambda url, limit, target:
                            tool_catalog.copy_artifact(BytesIO(payload), limit, target))

    def seed_version(self, tool, version):
        directory = self.destination.with_name(version)
        binary = directory / tool["bins"][0]
        binary.parent.mkdir(parents=True)
        binary.write_bytes(b"synthetic executable")
        files = {tool["bins"][0]: sha256(binary.read_bytes()).hexdigest()}
        (directory / tools_cli.RECEIPT).write_text(json.dumps({
            "id": tool["id"], "version": version, "sha256": tool["sha256"],
            "bins": files, "files": files,
        }), encoding="utf-8")

    def test_install_all_continues_after_failure_and_prints_manual_tools_last(self):
        source, tool = self.archive()
        self.assertEqual(self.cli(tool, "install", "fake", "--from", source)[0], 0)
        failing = tool | {"id": "broken", "sha256": "0" * 64}
        manual = entry("link", id="manual", title="Manual tool")
        another = tool | {"id": "another"}
        with self.stub_download(source) as download:
            code, output, error = self.cli([manual, failing, tool, another], "install", "--all")
        self.assertEqual(code, 2)
        self.assertEqual(download.call_count, 2)
        self.assertIn("broken", error)
        self.assertFalse((self.root / "broken/1.0").exists())
        self.assertTrue((self.root / "another/1.0").is_dir())
        self.assertIn(f"another 1.0: {self.root / 'another/1.0'}\nManual tool: {manual['homepage']}", output)
        self.assertIn(manual["notes"], output)
        self.assertTrue(output.endswith("installed=1, current=1, skipped-link=1, failed=1"))

    def test_batch_reports_truncated_download_and_continues(self):
        source, tool = self.archive()
        payload = source.read_bytes()
        truncated = tool | {"id": "truncated", "url": "https://example.invalid/truncated/1.0"}

        def download(url, limit, target):
            if url == truncated["url"]:
                target.write(payload[:12])
                raise IncompleteRead(payload[:12], len(payload) - 12)
            return tool_catalog.copy_artifact(BytesIO(payload), limit, target)

        with patch.object(tool_catalog, "download", side_effect=download):
            code, output, error = self.cli([truncated, tool], "install", "--all")
        self.assertEqual(code, 2)
        self.assertIn("tools: truncated: IncompleteRead", error)
        self.assertIn("installed=1, current=0, skipped-link=0, failed=1", output)
        self.assertTrue(self.destination.is_dir())
        self.assertEqual(list((self.root / "truncated").iterdir()), [])

    def test_changed_or_extra_dll_blocks_check_and_path(self):
        source, tool = self.archive("bin/support.dll")
        self.assertEqual(self.cli(tool, "install", "fake", "--from", source)[0], 0)
        support = self.destination / "bin/support.dll"
        extra = support.with_name("evil.dll")
        original = support.read_bytes()
        with patch.object(tools_cli, "run_canary") as canary:
            support.write_bytes(b"changed")
            self.assert_ineligible(tool)
            support.write_bytes(original)
            extra.write_bytes(b"unexpected")
            self.assert_ineligible(tool)
            self.assertEqual(extra.read_bytes(), b"unexpected")
            canary.assert_not_called()
        extra.unlink()
        support.with_name("notes.txt").write_bytes(b"keep")
        self.assertEqual(self.cli(tool, "check", "fake")[0], 0)
        self.assertEqual(self.cli(tool, "path", "fake")[0], 0)

    def assert_ineligible(self, tool):
        for args, expected in [(("check",), 1), (("check", "fake"), 1), (("path", "fake"), 2)]:
            result = self.cli(tool, *args)
            self.assertEqual(result[0], expected, result)
            self.assertIn("contentflow tools install fake", " ".join(result[1:]))
            self.assertNotIn(str(self.destination.with_name("0.9")), " ".join(result[1:]))

    def test_ineligible_receipt_blocks_every_route(self):
        source, tool = self.archive("bin/support.dll")
        self.seed_version(tool, "0.9")
        self.assertEqual(self.cli(tool, "install", "fake", "--from", source)[0], 0)
        marker = self.destination / tools_cli.RECEIPT
        receipt = json.loads(marker.read_text(encoding="utf-8"))
        for broken in (
            {key: value for key, value in receipt.items() if key != "files"},
            receipt | {"files": {"bin/support.dll": sha256(b"synthetic payload").hexdigest()}},
            receipt | {"files": receipt["bins"]},
            receipt | {"sha256": "0" * 64},
        ):
            with self.subTest(receipt=broken), patch.object(tools_cli, "run_canary") as canary:
                marker.write_text(json.dumps(broken), encoding="utf-8")
                self.assert_ineligible(tool)
                canary.assert_not_called()
                self.assertTrue(json.loads(self.cli(tool, "list", "--json")[1])[0]["installed"])

    def test_canary_mutation_blocks_publication(self):
        source, tool = self.archive("bin/support.dll")
        self.seed_version(tool, "0.9")

        def mutate(path, arguments, timeout):
            path.with_name("support.dll").write_bytes(b"changed by canary")
            return self.fake_canary(path, arguments, timeout)

        with patch.object(tools_cli, "run_canary", side_effect=mutate) as canary:
            self.assertEqual(self.cli(tool, "install", "fake", "--from", source)[0], 2)
            canary.assert_called_once()
        self.assert_clean()
        code, output, _ = self.cli(tool, "path", "fake")
        self.assertEqual(code, 0)
        self.assertIn(str(self.destination.with_name("0.9")), output)

    def test_large_inventory_receipt_round_trips(self):
        source, tool = self.archive(*(f"data/member-{index:04}.txt" for index in range(1999)))
        self.assertEqual(self.cli(tool, "install", "fake", "--from", source)[0], 0)
        marker = self.destination / tools_cli.RECEIPT
        self.assertGreater(marker.stat().st_size, 64 * 1024)
        self.assertEqual(len(json.loads(marker.read_text(encoding="utf-8"))["files"]), 2000)
        self.assertEqual(self.cli(tool, "path", "fake")[0], 0)

    def test_manual_pip_tools_are_guidance_by_id_and_skipped_in_bulk(self):
        catalog = tool_catalog.catalog()
        rows = [catalog[name] for name in ("markitdown-gc", "faster-whisper")]
        with patch.object(tools_cli, "install_version") as install:
            for action in ("install", "update"):
                for tool in rows:
                    code, output, error = self.cli(rows, action, tool["id"])
                    self.assertEqual((code, error), (0, ""))
                    self.assertIn(tool["notes"], output)
                for selector in (("--group", "docs", "--group", "speech"), ("--all",)):
                    code, output, error = self.cli(rows, action, *selector)
                    self.assertEqual((code, error), (0, ""))
                    self.assertIn("skipped-link=2", output)
                    for tool in rows:
                        self.assertIn(tool["notes"], output)
            install.assert_not_called()
        self.assertFalse(self.root.exists())

    def test_missing_receipted_bin_can_be_repaired_by_install_and_update(self):
        name = "bin/second.exe"
        source, tool = self.archive(name)
        tool["bins"].append(name)
        self.assertEqual(self.cli(tool, "install", "fake", "--from", source)[0], 0)
        binary, user_file = self.destination / name, self.destination / "user.txt"
        for command in (("install", "fake", "--from", source), ("update", "fake")):
            with self.subTest(command=command[0]), self.stub_download(source):
                binary.unlink()
                user_file.write_text(command[0], encoding="utf-8")
                self.assertIn("\tcurrent\t", self.cli(tool, "list")[1])
                with patch.object(tools_cli, "run_canary", return_value=(1, [], "")):
                    self.assertEqual(self.cli(tool, *command)[0], 2)
                self.assertTrue(user_file.is_file())
                self.assertFalse(binary.exists())
                with patch.object(tools_cli, "run_canary", side_effect=self.fake_canary) as canary:
                    code, output, error = self.cli(tool, *command)
                self.assertEqual((code, error), (0, ""))
                canary.assert_called_once()
                self.assertIn(f"broken (missing {name})", output)
                self.assertIn("\tcurrent\t", self.cli(tool, "list")[1])
                self.assertTrue(binary.is_file())
                self.assertIn(command[0], {path.read_text(encoding="utf-8")
                                           for path in (self.root / ".retired").glob("fake-1.0-*/user.txt")})

    def test_install_and_update_repair_corrupt_or_legacy_receipt(self):
        source, tool = self.archive("bin/support.dll")
        self.assertEqual(self.cli(tool, "install", "fake", "--from", source)[0], 0)
        marker = self.destination / tools_cli.RECEIPT
        sentinel = self.destination / "user.txt"
        support = self.destination / "bin/support.dll"
        for action in ("install", "update"):
            for problem in ("payload", "legacy", "artifact"):
                with self.subTest(action=action, problem=problem):
                    receipt = json.loads(marker.read_text(encoding="utf-8"))
                    if problem == "payload":
                        support.write_bytes(b"changed")
                    elif problem == "legacy":
                        del receipt["files"]
                    else:
                        receipt["sha256"] = "0" * 64
                    marker.write_text(json.dumps(receipt), encoding="utf-8")
                    original = f"{action}-{problem}\n".encode()
                    sentinel.write_bytes(original)
                    args = ("--from", source) if action == "install" else ()
                    with self.stub_download(source):
                        result = self.cli(tool, action, "fake", *args)
                    self.assertEqual(result[0], 0, result)
                    self.assertEqual(support.read_bytes(), b"synthetic payload")
                    self.assertEqual(self.cli(tool, "path", "fake")[0], 0)
                    self.assertFalse(sentinel.exists())
                    retired = list((self.root / ".retired").glob("fake-1.0-*/user.txt"))
                    matches = [path for path in retired if path.read_bytes() == original]
                    self.assertEqual(len(matches), 1)
                    self.assertIn(str(matches[0].parent), result[1])

    def test_remove_collision_or_sharing_failure_preserves_trees(self):
        _, tool = self.archive()
        self.seed_version(tool, "1.0")
        sentinel = self.destination / "user.txt"
        sentinel.write_bytes(b"live bytes")
        retired = self.root / ".retired/fake-1.0-42"
        retired.mkdir(parents=True)
        prior = retired / "user.txt"
        prior.write_bytes(b"retired bytes")
        with patch.object(tools_cli, "time_ns", return_value=42):
            collision = self.cli(tool, "remove", "fake")
        self.assertEqual(collision[0], 2)
        self.assertIn(str(retired), collision[2])
        with (patch.object(tools_cli, "time_ns", return_value=43),
              patch.object(Path, "rename", side_effect=PermissionError("sharing violation"))):
            sharing = self.cli(tool, "remove", "fake")
        self.assertEqual(sharing[0], 2)
        self.assertIn(str(self.destination), sharing[2])
        self.assertIn("contentflow tools remove fake", sharing[2])
        self.assertEqual(sentinel.read_bytes(), b"live bytes")
        self.assertEqual(prior.read_bytes(), b"retired bytes")

    def test_repair_interrupted_between_renames_can_be_retried(self):
        source, tool = self.archive("bin/support.dll")
        self.assertEqual(self.cli(tool, "install", "fake", "--from", source)[0], 0)
        original = b"user data\r\n"
        (self.destination / "user.txt").write_bytes(original)
        (self.destination / "bin/support.dll").unlink()

        def interrupt_publish(path, destination):
            if destination == self.destination and path.name == "staged":
                raise KeyboardInterrupt
            os.rename(path, destination)
            return destination

        with (patch.object(Path, "rename", autospec=True, side_effect=interrupt_publish),
              redirect_stderr(StringIO()) as recovery, self.assertRaises(KeyboardInterrupt)):
            tools_cli.install_tool(tool, self.root, self.destination, source)
        self.assertFalse(self.destination.exists())
        retired, = (self.root / ".retired").glob("fake-1.0-*")
        self.assertEqual((retired / "user.txt").read_bytes(), original)
        self.assertIn(str(retired), recovery.getvalue())
        self.assertIn("contentflow tools install fake", recovery.getvalue())
        self.assertEqual(self.cli(tool, "path", "fake")[0], 2)

        stale = self.destination.parent / ".staging-dead/staged"
        stale.mkdir(parents=True)
        marker = stale / tools_cli.RECEIPT
        receipt = (retired / tools_cli.RECEIPT).read_bytes()
        marker.write_bytes(receipt)
        (stale / "bin").mkdir()
        (stale / "bin/fake.exe").write_bytes(b"synthetic executable")
        (stale / "bin/support.dll").write_bytes(b"synthetic payload")
        with patch.object(tools_cli, "run_canary") as canary:
            self.assertIn("not installed", self.cli(tool, "list")[1])
            self.assertEqual(self.cli(tool, "check")[0], 0)
            self.assertEqual(self.cli(tool, "check", "fake")[0], 1)
            self.assertEqual(self.cli(tool, "path", "fake")[0], 2)
            self.assertEqual(self.cli(tool, "remove", "fake")[0], 2)
            canary.assert_not_called()
        self.assertEqual(marker.read_bytes(), receipt)
        self.assertEqual(self.cli(tool, "install", "fake", "--from", source)[0], 0)
        self.assertEqual(self.cli(tool, "path", "fake")[0], 0)
        self.assertEqual((retired / "user.txt").read_bytes(), original)
        self.assertEqual(marker.read_bytes(), receipt)

    def test_remove_retry_retires_only_remaining_versions(self):
        _, tool = self.archive()
        expected = {version: f"data {version}\r\n".encode() for version in ("0.9", "1.0")}
        for version, payload in expected.items():
            self.seed_version(tool, version)
            (self.destination.with_name(version) / "user.txt").write_bytes(payload)
        real_rename = Path.rename
        attempted = []

        def fail_second(path, destination):
            attempted.append(path.name)
            if len(attempted) == 2:
                raise PermissionError("sharing violation")
            return real_rename(path, destination)

        with patch.object(Path, "rename", autospec=True, side_effect=fail_second):
            self.assertEqual(self.cli(tool, "remove", "fake")[0], 2)
        self.assertFalse(self.destination.with_name(attempted[0]).exists())
        self.assertTrue(self.destination.with_name(attempted[1]).exists())
        self.assertEqual(self.cli(tool, "remove", "fake")[0], 0)
        repeated = self.cli(tool, "remove", "fake")
        self.assertEqual(repeated[0], 2)
        self.assertIn("already absent", repeated[2])
        for version, payload in expected.items():
            retired, = (self.root / ".retired").glob(f"fake-{version}-*")
            self.assertEqual((retired / "user.txt").read_bytes(), payload)

    def test_install_groups_run_once_in_catalog_order_and_exclude_other_groups(self):
        source, tool = self.archive()
        speech = tool | {"id": "speaker", "group": "speech"}
        docs = tool | {"id": "writer", "group": "docs"}
        catalog = [speech, tool, docs]
        with self.stub_download(source) as download:
            code, output, _ = self.cli(catalog, "install", "--group", "ocr", "--group", "speech", "--group", "ocr")
            invalid = self.cli(catalog, "install", "--group", "ocr", "--from", source)
        self.assertEqual(code, 0)
        self.assertEqual(download.call_count, 2)
        self.assertLess(output.index("speaker 1.0"), output.index("fake 1.0"))
        self.assertIn("--from requires a tool ID", invalid[2])
        self.assertFalse((self.root / "writer").exists())
        with self.assertRaises(SystemExit) as conflict:
            self.cli(catalog, "install", "fake", "--all")
        self.assertEqual(conflict.exception.code, 2)

    def test_update_checks_new_version_under_lock_and_keeps_old_versions(self):
        source, tool = self.archive()
        for version in ("0.9", "1.0"):
            self.seed_version(tool, version)
        unowned = self.destination.parent / "unowned"
        unowned.mkdir()
        new = tool | {"version": "2.0"}
        candidate = self.destination.with_name("2.0")
        manual = entry("link", id="manual", title="Manual tool", version="5.0")
        missing = tool | {"id": "missing", "group": "docs"}

        def canary(path, arguments, timeout):
            self.assertEqual(path.relative_to(path.parents[3]), Path(path.parents[2].name) / "staged/bin/fake.exe")
            self.assertTrue(path.parents[2].name.startswith(".staging-"))
            self.assertFalse((path.parents[1] / tools_cli.RECEIPT).exists())
            self.assertTrue(self.destination.is_dir())
            self.assertIn(str(self.destination), self.cli(new, "path", "fake")[1])
            self.assertIn("another tools command", self.cli(new, "remove", "fake")[2])
            return 0, ["fixture 1.0"], ""

        with self.stub_download(source) as download, patch.object(tools_cli, "run_canary", side_effect=canary):
            code, output, error = self.cli([new, manual, missing], "update", "--all")
        self.assertEqual((code, error), (0, ""))
        download.assert_called_once()
        self.assertIn("Manual tool 5.0", output)
        self.assertTrue(output.endswith("updated=1, current=0, not installed=1, skipped-link=1, failed=0"))
        self.assertIn("older version 1.0 kept; run `contentflow tools remove fake --version 1.0` to retire it", output)
        self.assertEqual(set(candidate.parent.iterdir()), {candidate, unowned, self.destination, self.destination.with_name("0.9")})
        self.assertIn(str(candidate), self.cli(new, "path", "fake")[1])

    def test_failed_update_keeps_previous_version_and_uses_its_receipt(self):
        source, old = self.archive()
        self.assertEqual(self.cli(old, "install", "fake", "--from", source)[0], 0)
        old_binary = self.destination / "bin/fake.exe"
        current = old | {"version": "2.0", "bins": ["changed/fake.exe"], "canary": {
            "argv": ["fake.exe", "--version"], "expect_regex": r"^fixture 2\.0$", "timeout_sec": 5,
        }}
        with ZipFile(source, "w") as archive:
            archive.writestr("changed/fake.exe", b"new synthetic executable")
        current.update(sha256=sha256(source.read_bytes()).hexdigest(), size=source.stat().st_size)
        with self.stub_download(source), patch.object(tools_cli, "run_canary", return_value=(0, ["fixture 1.0"], "")):
            code, output, error = self.cli(current, "update", "--group", "ocr")
            self.assertEqual(code, 2)
            self.assertIn("failed=1", output)
            self.assertIn("canary failed for fake 2.0", error)
            self.assertFalse(self.destination.with_name("2.0").exists())
            self.assertIn(str(old_binary), self.cli(current, "path", "fake")[1])
            self.assertEqual(self.cli(current, "check", "fake"), (0, f"fake OK\t{old_binary}\t1.0", ""))

    def test_list_status_prefers_catalog_and_falls_back_to_newest_older_version(self):
        source, tool = self.archive()
        for version in ("2.10", "2.9"):
            self.seed_version(tool, version)
        current = tool | {"id": "current"}
        self.assertEqual(self.cli(current, "install", "current", "--from", source)[0], 0)
        catalog = [tool | {"version": "3.0"}, current, entry(id="missing"), entry("link", id="manual")]
        expected = ["update available (installed 2.10 → catalog 3.0)", "current", "not installed", "link"]
        self.assertEqual([line.split("\t")[3] for line in self.cli(catalog, "list")[1].splitlines()], expected)
        state = json.loads(self.cli(catalog, "list", "--json")[1])
        self.assertEqual([row["status"] for row in state], expected)
        self.assertEqual([row["installed_version"] for row in state], ["2.10", "1.0", None, None])
        self.assertIn(str(self.destination.with_name("2.10")), self.cli(catalog, "path", "fake")[1])
        catalog[0]["version"] = "2.9"
        self.assertIn(str(self.destination.with_name("2.9")), self.cli(catalog, "path", "fake")[1])

    def test_first_install_canary_failure_leaves_no_receipt(self):
        source, tool = self.archive()
        with patch.object(tools_cli, "run_canary", return_value=(1, [], "")) as canary:
            code, _, error = self.cli(tool, "install", "fake", "--from", source)
        self.assertEqual(code, 2)
        self.assertIn("canary failed for fake 1.0", error)
        canary.assert_called_once()
        self.assert_clean()
        self.assertIn("not installed", self.cli(tool, "list")[1])
        self.assertEqual(self.cli(tool, "path", "fake")[0], 2)

    def test_unreceipted_or_invalid_version_is_invisible(self):
        source, tool = self.archive()
        binary = self.destination / "bin/fake.exe"
        binary.parent.mkdir(parents=True)
        binary.touch()
        marker = self.destination / tools_cli.RECEIPT
        with self.stub_download(source) as download:
            for contents in (None, "bad JSON", '{"id":"fake","version":"0.9","bins":[]}'):
                with self.subTest(contents=contents):
                    if contents is not None:
                        marker.write_text(contents, encoding="utf-8")
                    self.assertIn("not installed", self.cli(tool, "list")[1])
                    self.assertEqual(self.cli(tool, "check", "fake")[0], 1)
                    self.assertEqual(self.cli(tool, "path", "fake")[0], 2)
                    self.assertIn("not installed=1", self.cli(tool, "update", "fake")[1])
                    self.assertTrue(binary.is_file())
        download.assert_not_called()

    def test_download_and_redirects_offline(self):
        source, tool = self.archive()
        response = BytesIO(source.read_bytes())
        response.geturl = lambda: "https://cdn.example.invalid/tool"
        with patch.object(tool_catalog, "build_opener") as opener:
            opener.return_value.open.return_value = response
            self.assertEqual(self.cli(tool, "install", "fake")[0], 0)
            opener.return_value.open.assert_called_once_with(tool["url"], timeout=30)
        with patch.object(tool_catalog, "build_opener") as opener:
            opener.return_value.open.return_value = BytesIO(b"oversize")
            opener.return_value.open.return_value.geturl = response.geturl
            with self.assertRaisesRegex(ValueError, "exceeds max_bytes"):
                tool_catalog.download(tool["url"], 1)
            with self.assertRaisesRegex(ValueError, "require HTTPS"):
                tool_catalog.download("http://example.invalid/tool", 100)
        redirect = tool_catalog.HTTPSRedirects()
        request = Request(tool["url"])
        self.assertEqual(redirect.redirect_request(request, None, 302, "", {}, response.geturl()).full_url,
                         response.geturl())
        with self.assertRaisesRegex(ValueError, "require HTTPS"):
            redirect.redirect_request(request, None, 302, "", {}, "http://example.invalid/tool")

    def test_refresh_writes_stable_hashes_and_size_and_check_is_read_only(self):
        path = self.scratch / "tools.json"
        tool = entry("file")
        manual = entry("link", id="manual")
        original = json.dumps([tool, manual]).encode()
        path.write_bytes(original)
        digest = sha256(b"fixture").hexdigest()
        with (patch.object(refresh_tool_catalog, "CATALOG", path),
              patch.object(tool_catalog, "download", return_value=(digest, 7)) as download,
              redirect_stdout(StringIO()), redirect_stderr(StringIO())):
            self.assertEqual(refresh_tool_catalog.main(["--check"]), 1)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(refresh_tool_catalog.main([]), 0)
            updated = path.read_bytes()
            self.assertEqual(json.loads(updated), [tool | {"sha256": digest, "size": 7}, manual])
            self.assertEqual(refresh_tool_catalog.main(["--check"]), 0)
            self.assertEqual(refresh_tool_catalog.main([]), 0)
            self.assertEqual(path.read_bytes(), updated)
            self.assertEqual(download.call_count, 4)


class CanaryRunnerTests(unittest.TestCase):
    def test_noisy_canary_times_out_and_reads_at_most_64_kib(self):
        script = "import sys, time; sys.stdout.buffer.write(b'x' * 1048576); sys.stdout.flush(); time.sleep(30)"
        timeout = 3
        started = monotonic()
        code, lines, detail = REAL_CANARY(Path(sys.executable).resolve(), ["-I", "-c", script], timeout)
        self.assertLessEqual(monotonic() - started, timeout + 10)
        self.assertNotEqual(code, 0)
        self.assertIn("timed out", detail)
        self.assertEqual(lines, ["x" * (64 * 1024)])

    def test_canary_cleanup_wait_is_bounded(self):
        with (patch.object(subprocess, "Popen") as popen,
              patch.object(subprocess, "run"),
              patch.object(os, "killpg", create=True)):
            process = popen.return_value
            process.pid = 1234
            expired = subprocess.TimeoutExpired("fixture", 1)
            process.wait.side_effect = [expired, expired]
            code, _, detail = REAL_CANARY(Path(sys.executable).resolve(), [], 1)
        self.assertEqual(code, 1)
        self.assertIn("cleanup", detail)
        self.assertEqual(process.wait.call_count, 2)
        self.assertEqual(process.wait.call_args_list[0].kwargs, {"timeout": 1})
        self.assertGreaterEqual(process.wait.call_args.kwargs["timeout"], 0)
        self.assertLessEqual(process.wait.call_args.kwargs["timeout"], 10)
        process.__exit__.assert_not_called()
