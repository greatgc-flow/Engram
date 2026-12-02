import importlib.util
import sys
from pathlib import Path

from _sys.core.root import find_root

repo_root = find_root(__file__).parent
if str(repo_root) in sys.path:
    sys.path.remove(str(repo_root))
sys.path.insert(0, str(repo_root))

_BUILD_PACKAGE_PATH = repo_root / "tools" / "winget" / "build_package.py"
_BUILD_PACKAGE_SPEC = importlib.util.spec_from_file_location(
    "engram_winget_build_package", _BUILD_PACKAGE_PATH
)
assert _BUILD_PACKAGE_SPEC is not None and _BUILD_PACKAGE_SPEC.loader is not None
_BUILD_PACKAGE = importlib.util.module_from_spec(_BUILD_PACKAGE_SPEC)
_BUILD_PACKAGE_SPEC.loader.exec_module(_BUILD_PACKAGE)

generate_manifest_version = _BUILD_PACKAGE.generate_manifest_version
generate_manifest_installer = _BUILD_PACKAGE.generate_manifest_installer
generate_manifest_locale_en = _BUILD_PACKAGE.generate_manifest_locale_en
generate_manifest_locale_ko = _BUILD_PACKAGE.generate_manifest_locale_ko
collect_package_files = _BUILD_PACKAGE.collect_package_files
create_portable_archive = _BUILD_PACKAGE.create_portable_archive
ROOT_FILES_ALLOW = _BUILD_PACKAGE.ROOT_FILES_ALLOW


def test_collect_package_files_ships_only_reviewed_pack_inputs(tmp_path):
    shipped = {
        "_sys/defaults/packages/update-trust.json",
        "_sys/defaults/packages/update-catalog.json",
        "_sys/defaults/packages/update-catalog.sig",
        f"_sys/defaults/packages/manifests/{'a' * 64}.json",
        "_sys/core/pack-verifier/openssl.exe",
        "_sys/core/licenses/OpenSSL-LICENSE.txt",
    }
    excluded = {
        "_sys/defaults/packages/artifacts/pack.zip",
        "_sys/defaults/packages/Artifacts/nested/pack.zip",
        "_sys/defaults/packages/draft.json",
        "_sys/defaults/packages/manifests/readme.txt",
        "_sys/defaults/packages/manifests/nested/manifest.json",
        "_sys/defaults/manifests/unrelated.json",
        "_sys/core/pack-verifier/LICENSE.txt",
        "_sys/core/pack-verifier/unpinned.dll",
        "_sys/tools/release/pack_catalog.py",
        "manifests/winget.yaml",
        "tools/release/pack_catalog.py",
    }
    for relative in shipped | excluded:
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fixture")

    assert {name for _, name in collect_package_files(tmp_path)} == shipped


def test_manifest_generation():
    version = "3.9.0"
    sha256 = "1234567890ABCDEF1234567890ABCDEF1234567890ABCDEF1234567890ABCDEF"
    url = "https://example.com/installer.zip"
    
    # 1. Version manifest
    v_yaml = generate_manifest_version(version)
    assert "PackageVersion: 3.9.0" in v_yaml

    # 2. Installer manifest
    i_yaml = generate_manifest_installer(version, sha256, url)
    assert "PackageVersion: 3.9.0" in i_yaml
    assert f"InstallerSha256: {sha256}" in i_yaml

    # 3. Locale EN manifest
    l_en_yaml = generate_manifest_locale_en(version)
    
    # Assert no stale AI-product claims
    l_en_lower = l_en_yaml.lower()
    assert "multi-agent" not in l_en_lower
    assert "orchestrates" not in l_en_lower
    
    # Both locales use English tags for global discoverability.
    expected_tags = ["portable", "developer-tools", "workflow", "automation", "windows", "virtual-environment"]
    for generate in (generate_manifest_locale_en, generate_manifest_locale_ko):
        tags = generate(version).split("Tags:\n", 1)[1].split("ReleaseNotes:", 1)[0]
        assert [line.strip()[2:] for line in tags.splitlines() if line.startswith("  - ")] == expected_tags

    # Check tags
    assert "- ai\n" not in l_en_lower
    assert "- agent\n" not in l_en_lower
    assert "- peerhub\n" not in l_en_lower
    assert "- telemetry\n" not in l_en_lower

    # 4. Locale KO manifest
    l_ko_yaml = generate_manifest_locale_ko(version)
    
    assert "멀티 에이전트" not in l_ko_yaml
    assert "에이전트" not in l_ko_yaml
    assert "통합 조율" not in l_ko_yaml
    assert "오케스트레이션" not in l_ko_yaml
    assert "텔레메트리" not in l_ko_yaml
    # A tag-line mention of peerhub (claiming Engram itself IS/bundles peerhub)
    # is still forbidden, matching the EN "- peerhub\n" tag check above; a
    # prose mention that peerhub is a separate, optional companion package
    # is accurate post-separation and is allowed (DESC_KO says exactly that).
    assert "\n  - peerhub\n" not in l_ko_yaml.lower()


def test_root_files_allow_matches_p1_10_contract():
    """P1-10: ROOT_FILES_ALLOW is exactly the 4 files the ratified doc names."""
    assert ROOT_FILES_ALLOW == {"engram.cmd", "Engram.exe", "README.md", "LICENSE"}


def test_portable_archive_matches_p1_10_contract(tmp_path):
    """P1-10: build a real archive from this checkout and verify its contents.

    create_portable_archive always writes _sys/core/release-manifest.json and
    _sys/core/release-manifests/<version>.json into the real repo tree as a
    side effect (that's the release-manifest-generation contract, not a test
    artifact) -- use an unmistakably disposable version string and delete
    both afterward so no fake entry lingers in the historical manifests dir.
    """
    import json
    import zipfile

    version = "0.0.0-test-p1-10"
    manifest_path = repo_root / "_sys" / "core" / "release-manifest.json"
    version_manifest_path = (
        repo_root / "_sys" / "core" / "release-manifests" / f"{version}.json"
    )
    assert not version_manifest_path.exists(), (
        "disposable test version manifest already exists; pick a different "
        "version string or investigate why it wasn't cleaned up last run"
    )

    try:
        zip_path, sha256_hex, count, total_uncompressed = create_portable_archive(
            repo_root, tmp_path, version
        )

        with zipfile.ZipFile(zip_path) as zf:
            names = set(zf.namelist())

        root_entries = {n for n in names if "/" not in n}
        assert root_entries == {"engram.cmd", "Engram.exe", "README.md", "LICENSE"}
        assert any(n == "_sys/" or n.startswith("_sys/") for n in names)

        excluded_dir_prefixes = (
            "_sys/env/",
            "_sys/tools/",
            "_sys/tests/",
            "_sys/data/state/",
            "_sys/data/logs/",
            "_sys/data/temp/",
            "_sys/data/backups/",
        )
        for name in names:
            assert not name.startswith(excluded_dir_prefixes), name

        assert "_sys/runtimes.json" not in names
        assert "_sys/tool-catalog.v1.json" not in names
        assert "_sys/data/operational_errors.jsonl" not in names
        assert not any(n.endswith(".jsonl") for n in names)
        assert not any(n.startswith(".ai/") or n == ".ai" for n in names)
        assert not any(n.startswith("_archive/") or n == "_archive" for n in names)
        assert not any(n.endswith(".bat") and "/" not in n for n in names)
        assert not any(n.endswith("wrapper.cs") for n in names)

        assert "_sys/core/release-manifest.json" in names
        assert "_sys/core/licenses/OpenSSL-LICENSE.txt" in names
        with zipfile.ZipFile(zip_path) as zf:
            manifest_data = json.loads(zf.read("_sys/core/release-manifest.json"))
        assert manifest_data["version"] == version
        manifest_files = manifest_data["files"]
        # Every zip entry except the manifest itself must appear in its own
        # file list with a matching hash, and the manifest must not list any
        # file that isn't actually in the zip.
        assert set(manifest_files) == (names - {"_sys/core/release-manifest.json"})
        for arcname, expected_hash in manifest_files.items():
            with zipfile.ZipFile(zip_path) as zf:
                import hashlib

                actual = hashlib.sha256(zf.read(arcname)).hexdigest().upper()
            assert actual == expected_hash, arcname
    finally:
        manifest_path.unlink(missing_ok=True)
        version_manifest_path.unlink(missing_ok=True)


def test_collect_package_files_excludes_backups_and_runtime_data(tmp_path: Path):
    """Regression test (finding H-2): backups and mutable operational_errors.jsonl must never be packaged."""
    for rf in ("engram.cmd", "Engram.exe", "README.md", "LICENSE"):
        (tmp_path / rf).write_text("root file", encoding="utf-8")

    sys_dir = tmp_path / "_sys"
    (sys_dir / "core").mkdir(parents=True)
    (sys_dir / "core" / "dispatcher.py").write_text("# core", encoding="utf-8")
    (sys_dir / "tests" / "unit").mkdir(parents=True)
    (sys_dir / "tests" / "unit" / "test_dev_only.py").write_text(
        "# source-only test", encoding="utf-8"
    )

    data_dir = sys_dir / "data"
    (data_dir / "backups").mkdir(parents=True)
    (data_dir / "backups" / "engram_backup_20260920_120000.zip").write_bytes(b"PK00fakezip")
    (data_dir / "operational_errors.jsonl").write_text('{"error": "ephemeral"}\n', encoding="utf-8")
    (data_dir / "logs").mkdir(parents=True)
    (data_dir / "logs" / "session.log").write_text("log", encoding="utf-8")
    (data_dir / "state").mkdir(parents=True)
    (data_dir / "state" / "install.state.json").write_text("{}", encoding="utf-8")

    collected = collect_package_files(tmp_path)
    arcnames = {arcname for _, arcname in collected}

    # Assert required files are included
    assert "engram.cmd" in arcnames
    assert "README.md" in arcnames
    assert "_sys/core/dispatcher.py" in arcnames

    # Assert excluded files/directories are NOT packaged
    assert not any("backups" in a for a in arcnames)
    assert not any(a.startswith("_sys/data/") for a in arcnames)
    assert not any(a.startswith("_sys/tests/") for a in arcnames)
    assert "_sys/data/operational_errors.jsonl" not in arcnames
    assert not any(a.endswith(".jsonl") for a in arcnames)


def test_changelog_extraction_selects_exact_version(tmp_path):
    import pytest
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(
        "# Changelog\n\n## [3.9.2] - Unreleased\n\n### Fixed\n\n- New fix.\n\n"
        "## [3.9.1]\n\n- Previous fix.\n\n## [3.9.0]\n\n- Older fix.\n",
        encoding="utf-8")
    notes = _BUILD_PACKAGE.get_release_notes_en("3.9.1", changelog)
    assert notes == "- Previous fix."
    with pytest.raises(ValueError, match=r"section \[3.8.9\] is missing"):
        _BUILD_PACKAGE.get_release_notes_en("3.8.9", changelog)
    changelog.write_text("## [3.9.1]\n\n## [3.9.0]\n- Older fix.\n")
    with pytest.raises(ValueError, match="missing or empty"):
        _BUILD_PACKAGE.get_release_notes_en("3.9.1", changelog)


def test_release_body_and_both_manifest_locales_share_changelog():
    notes = _BUILD_PACKAGE.get_release_notes_en("3.9.2")
    for generate in (generate_manifest_locale_en, generate_manifest_locale_ko):
        manifest = generate("3.9.2")
        body = manifest.split("ReleaseNotes: |-\n", 1)[1].split("ReleaseNotesUrl:", 1)[0]
        assert "\n".join(line[2:] for line in body.splitlines()) == notes
    workflow = (repo_root / ".github/workflows/sandbox-gate.yml").read_text(encoding="utf-8")
    assert "get_release_notes_en(sys.argv[1])" in workflow
    assert "--notes-file release/release-notes.md" in workflow
    assert "--generate-notes" not in workflow
    assert "GITHUB_REF_NAME -replace '^v', ''" in workflow


def test_package_missing_changelog_fails_before_archive(monkeypatch, capsys):
    def unexpected(*a, **k):
        raise AssertionError("archive must not be created")
    monkeypatch.setattr(_BUILD_PACKAGE, "create_portable_archive", unexpected)
    assert _BUILD_PACKAGE.main(["--version", "999.0.0"]) == 1
    assert "CHANGELOG section [999.0.0] is missing" in capsys.readouterr().err


def test_core_archive_omits_optional_package_slots_and_payloads(tmp_path: Path):
    from zipfile import ZipFile
    sys_dir = tmp_path / "_sys"
    (sys_dir / "core").mkdir(parents=True)
    (sys_dir / "core" / "fixture.py").write_bytes(b"core sentinel")
    # Case and flavor vary because the same names share a Windows identity.
    for slot in ("aI", "ContentFlow", "pAcKaGeS/third"):
        for suffix in ("config/key.bin", "models/model.bin", "workspaces/content.db",
                       "app/generations/build/output.mp4", "foreign/secret.txt"):
            member = sys_dir / slot / suffix
            member.parent.mkdir(parents=True, exist_ok=True)
            member.write_bytes(b"private sentinel")
    archive, _, _, _ = create_portable_archive(tmp_path, tmp_path / "dist", "0.0.0")
    with ZipFile(archive) as zipped:
        assert set(zipped.namelist()) == {"_sys/core/fixture.py", "_sys/core/release-manifest.json"}
        assert all(b"private sentinel" not in zipped.read(member) for member in zipped.namelist())


def test_collect_package_files_excludes_installed_multi_python_and_app_assets(tmp_path):
    private = (
        "_sys/env/python/python.exe",
        "_sys/env/python-versions/3.14/build-a/python.exe",
        "_sys/env/python-envs/demo/env-a/pyvenv.cfg",
        "_sys/env/PYTHON-ENVS/demo/env-b/marker.json",
        "_sys/AI/apps/demo/envs/env-c/Scripts/python.exe",
        "_sys/AI/runtime/service.bin",
        "_sys/AI/private-settings.toml",
        "_sys/AI/core/local-override.json",
        "_sys/data/setup-files/python-wheels/synthetic.whl",
    )
    public = (
        "_sys/core/python_rebind.py",
        "_sys/defaults/python-offline-artifacts.json",
    )
    for name in (*private, *public):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"synthetic packaging sentinel")
    assert {name for _, name in collect_package_files(tmp_path)} == set(public)
