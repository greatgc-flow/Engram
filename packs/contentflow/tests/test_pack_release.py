"""Offline checks for the release format and its refusal paths."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import tomllib
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from tools import build_pack_release as build
from tools import verify_pack_release as verify


class PackReleaseTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"GITHUB_REF_NAME": "", "GITHUB_REF_TYPE": ""}))

    def _version(self, package):
        project = build.PROBE_SPECS[package]["source"] / "pyproject.toml"
        return tomllib.loads(project.read_text(encoding="utf-8"))["project"]["version"]

    def _fixture_wheel(self, package, version, scratch, setuptools_wheel, epoch):
        # An inert stand-in for pip's output. The release workflow builds and installs real wheels.
        wheel = scratch / build.wheel_name(package, version)
        wheel.write_bytes(b"synthetic wheel bytes")
        return wheel

    def _build(self, package, output):
        with patch.object(build, "_build_wheel", side_effect=self._fixture_wheel):
            return build.build_release(package, output, f"greatgc-flow-{package}", source_date_epoch=1795824000)

    def test_second_build_is_byte_identical_and_zip_is_normalized(self):
        for package in ("contentflow", "ai"):
            with self.subTest(package=package):
                first, second = self.root / f"{package}-first", self.root / f"{package}-second"
                self._build(package, first)
                self._build(package, second)
                for path in first.iterdir():
                    self.assertEqual(path.read_bytes(), (second / path.name).read_bytes(), path.name)
                with ZipFile(next(first.glob("*.zip"))) as archive:
                    expected = sorted([build.wheel_name(package, self._version(package)), "runtime.lock"])
                    self.assertEqual(archive.namelist(), expected)
                    self.assertEqual(archive.read("runtime.lock"), b"")
                    for entry in archive.infolist():
                        self.assertEqual(entry.date_time, (1980, 1, 1, 0, 0, 0))
                        self.assertEqual(entry.compress_type, ZIP_DEFLATED)
                        self.assertEqual((entry.extra, entry.external_attr), (b"", 0))

    def test_manifest_has_engram_closed_field_set(self):
        output = self.root / "release"
        self._build("contentflow", output)
        raw = next(output.glob("*.manifest.json")).read_bytes()
        manifest = json.loads(raw)
        self.assertEqual(set(manifest), {
            "fixture_only", "schema_version", "manager_protocol", "host", "package_id", "profile",
            "signing_key_id", "version", "runtime_lock_sha256", "license_evidence_ref", "workspace_schema",
            "artifact_sha256", "artifact_bytes", "members",
        })
        self.assertIs(manifest["fixture_only"], False)
        self.assertEqual(manifest["profile"], "lite")
        self.assertEqual(raw, json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8"))

    def test_tag_mismatch_is_refused_before_build(self):
        for tag in ("contentflow-v0.0.0", f"ai-v{self._version('contentflow')}"):
            with self.subTest(tag=tag), patch.dict(os.environ, {"GITHUB_REF_NAME": tag}):
                with self.assertRaisesRegex(ValueError, "tag mismatch"):
                    self._build("contentflow", self.root / "release")
        self.assertFalse((self.root / "release").exists())

    def test_non_empty_output_is_refused(self):
        path = self.root / "keep.txt"
        path.write_bytes(b"preserve")
        with self.assertRaisesRegex(SystemExit, "non-empty"):
            self._build("ai", self.root)
        self.assertEqual(list(self.root.iterdir()), [path])
        self.assertEqual(path.read_bytes(), b"preserve")

    def test_wheel_version_mismatch_is_refused(self):
        version = self._version("ai")
        wheel = self.root / build.wheel_name("ai", version)
        with ZipFile(wheel, "w") as archive:
            archive.writestr(f"engram_ai_pack-{version}.dist-info/METADATA", "Name: engram-ai-pack\nVersion: 0.0.0\n")
        with self.assertRaisesRegex(ValueError, "wheel metadata name or version mismatch"):
            build.check_wheel(wheel, "ai", version)

    def test_verify_detects_tampered_member_with_matching_outer_hashes(self):
        output = self.root / "release"
        manifest = self._build("ai", output)
        artifact = next(output.glob("*.zip"))
        wheel = build.wheel_name("ai", manifest["version"])
        with ZipFile(artifact, "w") as archive:
            archive.writestr(wheel, b"altered library bytes")
            archive.writestr("runtime.lock", b"")
        manifest["artifact_sha256"] = build.portable.digest(artifact)
        manifest["artifact_bytes"] = artifact.stat().st_size
        next(output.glob("*.manifest.json")).write_bytes(build.canonical_json(manifest))
        names = [path.name for path in output.iterdir() if path.name != "SHA256SUMS"]
        (output / "SHA256SUMS").write_bytes(build.checksum_list(output, names))
        with patch.object(verify.portable, "_install") as install:
            with self.assertRaisesRegex(ValueError, "member digest or inventory mismatch"):
                verify.verify_release(output)
            install.assert_not_called()
