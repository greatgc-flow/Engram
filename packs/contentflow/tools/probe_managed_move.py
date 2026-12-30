"""Rebuild a registered signed ContentFlow environment across native Windows volumes."""
import argparse
from contextlib import ExitStack
import ctypes
from datetime import datetime, timedelta, timezone
from hashlib import file_digest, sha256
import json
from pathlib import Path
import shutil
import sys

if __package__:
    from .probe_signed_engram import BASELINE, _CONTRACTS, _check, _release, _setup_ledgers, _signer
else:
    from probe_signed_engram import BASELINE, _CONTRACTS, _check, _release, _setup_ledgers, _signer

BUILD = "fixture-cpython-312"
ENV = "contentflow-cross-volume"
ENV_REL = f"env/python-envs/contentflow/{ENV}"
BASE_REL = f"env/python-versions/3.12/{BUILD}"
APP = """
from contextlib import redirect_stdout
import ctypes
from io import StringIO
import json
from pathlib import Path
import sys

effective_admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
assert not effective_admin, "signed child must run as a standard user"
# The signed fixture launches with -S. On CPython 3.12 the venv's
# pyvenv.cfg and executable, rather than sys.prefix, identify that environment.
prefix = Path(sys.executable).resolve().parents[1]
assert (prefix / "pyvenv.cfg").is_file()
library = (prefix / "Lib" / "site-packages").resolve()
assert library.is_relative_to(prefix) and library.is_dir()
sys.path.insert(0, str(library))
import contentflow
assert Path(contentflow.__file__).resolve().is_relative_to(library)
from contentflow.__main__ import main
output = StringIO()
with redirect_stdout(output):
    exit_code = main(["brief", "preview", "--json"])
if exit_code:
    raise SystemExit(exit_code)
receipt = json.loads(output.getvalue())
receipt["effective_admin"] = effective_admin
print(json.dumps(receipt))
"""


def _digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def require_standard_user(effective_admin):
    _check(effective_admin is False, "the paired probe requires explicit standard-user authority")
    return effective_admin


def fingerprint(root):
    return {path.relative_to(root).as_posix(): _digest(path)
            for path in sorted(root.rglob("*")) if path.is_file()}


def runtime_lock(base_sha, wheel, payload):
    return json.dumps({"schema": 1, "build_sha256": base_sha,
                       "wheels": [{"filename": wheel.name, "sha256": sha256(payload).hexdigest()}]},
                      sort_keys=True, separators=(",", ":")).encode("ascii")


def _copy_base(destination):
    original = Path(sys.base_prefix)
    destination.mkdir(parents=True)
    for binary in sorted({original / "python.exe", *original.glob("*.dll")}):
        shutil.copy2(binary, destination / binary.name)
    for directory in ("DLLs", "Lib"):
        shutil.copytree(original / directory, destination / directory,
                        ignore=shutil.ignore_patterns("site-packages", "__pycache__"))
    return sha256(json.dumps(fingerprint(destination), sort_keys=True).encode("ascii")).hexdigest()


def probe(engram, wheel_path, wheel_sha, openssl):
    _check(sys.platform == "win32" and sys.version_info[:3] == (3, 12, 10),
           "The native paired fixture requires the reviewed Windows CPython 3.12.10 CI interpreter.")
    effective_admin = require_standard_user(bool(ctypes.windll.shell32.IsUserAnAdmin()))
    for name, expected in _CONTRACTS.items():
        _check(_digest(BASELINE / "contracts" / f"{name}.schema.json") == expected, "fixture wire changed")
    sys.path.insert(0, str(engram / "tools/feasibility"))
    from pack_catalog import load_fixtures
    from optional_pack_group import initialize_fixture
    from optional_pack_release import TrustPolicy, admit, install_signed, launch_signed
    from windows_python_env_move import repair_scope, volumes
    from core import env_manifest, env_ops, python_registry

    candidate = engram / "_sys/tests/fixtures/optional-pack/cf.descriptor.json"
    _check(candidate.read_bytes() == (BASELINE / "fixtures/cf.descriptor.json").read_bytes(),
           "fixture descriptor differs across projects")
    descriptor, = load_fixtures([candidate])
    wheel = wheel_path.read_bytes()
    _check(sha256(wheel).hexdigest() == wheel_sha, "wheel differs from reviewed input")

    with ExitStack() as stack:
        first, second = volumes(stack)
        _check(first.stat().st_dev != second.stat().st_dev, "the test must use distinct native volumes")
        source = first / "source 한글" / "system"
        target = second / "destination 한글" / "renamed system"
        source.mkdir(parents=True)
        target.parent.mkdir()
        initialize_fixture(source)
        env_manifest.write_manifest(source, {"schema_version": 1, "install_id": "fixture-contentflow-move",
                                             "root": {"physical": str(source.parent), "logical": str(source.parent)}})
        base_sha = _copy_base(source / BASE_REL)
        raw_lock = runtime_lock(base_sha, wheel_path, wheel)
        lock_digest = sha256(raw_lock).hexdigest()
        lock_ref = f"sha256-{lock_digest}"
        cache = source / "data/setup-files"
        (cache / "python-locks").mkdir(parents=True)
        (cache / "python-locks" / f"{lock_ref}.json").write_bytes(raw_lock)
        cached_wheel = Path("data/setup-files/python-wheels") / wheel_path.name
        (source / cached_wheel).parent.mkdir()
        (source / cached_wheel).write_bytes(wheel)

        registry = python_registry.new_document(source)
        registry["series"]["3.12"] = {"channel": "stable", "active_build": BUILD, "policy": "compatible_patch"}
        registry["builds"][BUILD] = {"implementation": "cpython", "version": "3.12.10", "series": "3.12",
                                     "abi": "cp312", "arch": "win_amd64", "provider": "actions-toolcache-fixture",
                                     "flavor": "full", "sha256": base_sha, "artifact_ref": "ci-reviewed-base",
                                     "executable_rel": f"{BASE_REL}/python.exe", "state": "ACTIVE", "owner": "engram"}
        registry["environments"][ENV] = {"owner": "contentflow", "generation": 1, "build_id": BUILD,
                                         "root_rel": ENV_REL, "lock_ref": lock_ref}
        registry["bindings"]["contentflow"] = {"kind": "app", "build_id": BUILD, "env_id": ENV,
                                               "constraint_ref": "offline-fixture"}
        registry["revision"] = 1
        now = datetime.now(timezone.utc)
        public, sign = _signer(openssl, first)
        policy = TrustPolicy(openssl, _digest(openssl), "synthetic-key", public, now + timedelta(minutes=10),
                             False, lock_digest, wheel_sha, "fixture-license")
        manifest, archive = _release(wheel, APP, policy)
        admitted = admit(descriptor, policy, manifest, sign(manifest), archive, sha256(manifest).hexdigest(), now)
        _setup_ledgers(source, now)
        installed = install_signed(source, descriptor, 0, BUILD, admitted, policy=policy, now=now,
                                   registry_proposal=(0, registry))
        _check(installed["phase"] == "COMMITTED", "registered signed install did not commit")

        def brief(root):
            exe = root / ENV_REL / "Scripts/python.exe"
            data = json.loads(launch_signed(root, descriptor, admitted, exe, _digest(exe), policy=policy, now=now))
            _check(data["test_only"] and data["relative_decrease_percent"] == "25", "incorrect signed app result")
            return require_standard_user(data.get("effective_admin"))

        def verify_rebuild(root, result):
            faults = [entry["error"] for entry in env_ops.read_journal(root) if "error" in entry]
            _check(result["exit_code"] == 0, f"managed rebuild failed: {result.get('detail')}; {faults}")

        verify_rebuild(source, repair_scope(source, "--apply", "--yes"))
        brief(source)
        before = fingerprint(source / "ContentFlow")
        _check(bool(before) and any(name.endswith("outbox.sqlite3") for name in before), "fixture data not seeded")
        registry_bytes = python_registry.registry_path(source).read_bytes()

        shutil.copytree(source, target)
        preserved_source = source.with_name("preserved source")
        source.rename(preserved_source)
        _check(not source.exists(), "old absolute executable path is still available")
        stale = repair_scope(target, "--dry-run")
        _check(stale["exit_code"] == 11 and "stale base path" in stale["detail"], "stale venv was not detected")
        config = target / ENV_REL / "pyvenv.cfg"
        prior_config = config.read_bytes()
        removed = second / wheel_path.name
        (target / cached_wheel).rename(removed)
        blocked = repair_scope(target, "--apply", "--yes", verb="relocate")
        _check(blocked["exit_code"] == 11 and wheel_path.name in blocked["detail"], "missing local wheel was accepted")
        _check(config.read_bytes() == prior_config, "missing wheel altered the stale environment")
        removed.rename(target / cached_wheel)
        verify_rebuild(target, repair_scope(target, "--apply", "--yes", verb="relocate"))
        child_effective_admin = brief(target)
        previous, = (target / ENV_REL).parent.glob(f".{ENV}.previous-*")
        _check((previous / "pyvenv.cfg").read_bytes() == prior_config, "stale venv backup changed")
        _check(python_registry.registry_path(target).read_bytes() == registry_bytes, "Python registry bytes changed")
        _check(fingerprint(target / "ContentFlow") == fingerprint(preserved_source / "ContentFlow") == before,
               "signed program or workspace data changed")
        return {"different_windows_volumes": True, "effective_admin": effective_admin,
                "signed_child_effective_admin": child_effective_admin,
                "wheel_sha256": wheel_sha, "runtime_lock_sha256": lock_digest,
                "release_sha256": admitted.manifest_sha256, "retained_files": len(before), "brief_percent": "25",
                "offline_rebuild": "PASS", "missing_wheel_blocked": True, "previous_environment_preserved": True}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--engram", type=Path, required=True)
    cli.add_argument("--wheel", type=Path, required=True)
    cli.add_argument("--wheel-sha256", required=True)
    cli.add_argument("--openssl", type=Path, required=True)
    args = cli.parse_args()
    print(json.dumps(probe(args.engram.resolve(), args.wheel.resolve(), args.wheel_sha256, args.openssl.resolve())))
