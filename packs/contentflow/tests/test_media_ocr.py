from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from contentflow import media
from contentflow.__main__ import main


class MediaOcrTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = self.root / "source.pdf"
        self.contents = b"%PDF-1.7\nsynthetic"
        self.source.write_bytes(self.contents)
        self.inspection = self.root / "inspection.json"
        self.report = {
            "schema_version": 1, "complete": True, "total_pages": 3, "inspected_pages": 3,
            "pages": [{"number": 1, "role": "text"}, {"number": 2, "role": "ocr"},
                      {"number": 3, "role": "mixed"}], "area_percent": {"ocr": 12.5},
        }
        self.inspection.write_text(json.dumps(self.report))
        self.digest = hashlib.sha256(self.contents).hexdigest()
        self.arguments = [str(self.source), "--inspection", str(self.inspection), "--sha256", self.digest]

    def cli(self, action, *arguments):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(["media", action, *self.arguments, *arguments])
        return code, stdout.getvalue(), stderr.getvalue()

    def test_plan_reports_only_pages_needing_review(self):
        code, output, _ = self.cli("ocr-plan")
        self.assertEqual(code, 0)
        result = json.loads(output)
        self.assertEqual(result["candidates"], [{"page": 2, "role": "ocr"}, {"page": 3, "role": "mixed"}])
        self.assertEqual(result["source_sha256"], self.digest)
        self.assertEqual((result["schema_version"], result["status"]), (1, "PLANNED"))

    def test_refuses_changed_source_and_text_page(self):
        pdf, plan = media.load_ocr_plan(self.source, self.inspection, self.digest)
        with self.assertRaisesRegex(ValueError, "OCR candidate"):
            media.recognize_page(pdf, plan, 1, None, None, None)
        self.source.write_bytes(b"%PDF-1.7 changed")
        code, _, error = self.cli("ocr-plan")
        self.assertEqual(code, 2)
        self.assertIn("hash", error)

    def test_rejects_incomplete_or_inconsistent_inspection(self):
        for data in (self.report | {"complete": False},
                     self.report | {"pages": self.report["pages"][:2]},
                     self.report | {"pages": [self.report["pages"][0]] * 3}):
            with self.subTest(data=data):
                self.inspection.write_text(json.dumps(data))
                with self.assertRaisesRegex(ValueError, "inspection"):
                    media.load_ocr_plan(self.source, self.inspection, self.digest)

    def test_executes_selected_page_and_returns_unreviewed_text(self):
        suffix = ".exe" if os.name == "nt" else ""
        artifacts = []
        for name in ("pdftoppm" + suffix, "tesseract" + suffix, "kor.traineddata"):
            path = self.root / name
            path.write_bytes(name.encode())
            artifacts += [str(path), hashlib.sha256(name.encode()).hexdigest()]
        arguments = ["--page", "2", "--renderer", *artifacts[:2], "--engine", *artifacts[2:4],
                     "--language-data", *artifacts[4:]]
        for text, status in (("Recognized page\n", "PENDING_REVIEW"), ("  \n", "NO_TEXT_DETECTED")):
            with self.subTest(status=status):
                calls = []
                def run(args, *, cwd, **options):
                    calls.append(args)
                    self.assertEqual(options["timeout"], 30)
                    self.assertNotIn("shell", options)
                    if len(calls) == 1:
                        self.assertEqual(args[1:7], ["-f", "2", "-l", "2", "-scale-to", "1800"])
                        self.assertEqual((cwd / "source.pdf").read_bytes(), self.contents)
                        (cwd / "page.png").write_bytes(b"raster test bytes")
                    else:
                        self.assertEqual(args[-2:], ["-l", "kor"])
                        self.assertEqual((cwd / "tessdata/kor.traineddata").read_bytes(), b"kor.traineddata")
                        (cwd / "ocr.txt").write_bytes(text.encode("utf-8"))
                with patch("subprocess.run", run):
                    code, output, _ = self.cli("ocr-page", *arguments)
                self.assertEqual(code, 0)
                result = json.loads(output)
                self.assertEqual((result["schema_version"], result["page"], result["status"]), (1, 2, status))
                self.assertEqual(result["text"], text)
                self.assertEqual(len(result["image_sha256"]), 64)
                self.assertEqual(len(calls), 2)

        Path(artifacts[4]).write_bytes(b"modified")
        with patch("subprocess.run") as run:
            code, _, error = self.cli("ocr-page", *arguments)
            run.assert_not_called()
        self.assertEqual(code, 2)
        self.assertIn("hash", error)
