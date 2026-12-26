"""Reconstruct and exercise the installed AI wheel under a standard Windows token."""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory

REQUIREMENTS = Path(__file__).resolve().with_name("windows-hindsight-cp314.lock.txt")


def verify_lock(path):
    """Reject changes to the reviewed Windows wheel selection before installation."""
    expected = "55fca3cf9f19f9c81a87d0417c67189897664802654cbd0774d80ea614264169"
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise RuntimeError("Unexpected Hindsight lock bytes.")


def probe(args, root):
    sys.path.insert(0, str(args.host_tools.resolve()))
    from windows_python import Artifact, LOCK, footprint, open_verified

    if ctypes.windll.shell32.IsUserAnAdmin():
        raise RuntimeError("A Windows Basic User token is required.")
    archive = json.loads(LOCK.read_bytes())["archive"]
    artifact = Artifact("20261215", "3.14.11", archive["asset_id"], archive["sha256"], archive["size"])
    wheel_files = list(args.wheelhouse.glob("*.whl"))
    if len(wheel_files) != 197:
        raise RuntimeError("Expected the pinned set of 197 Windows wheels.")
    verify_lock(REQUIREMENTS)

    baseline = footprint()
    with open_verified(args.archive, artifact, artifact.identity()) as (payload, _):
        with tarfile.open(fileobj=payload, mode="r:gz") as contents:
            contents.extractall(root, filter="data")

    system = Path(os.environ["SystemRoot"])
    home = root / "empty-home"
    home.mkdir()
    env = {"SystemRoot": str(system), "WINDIR": str(system),
           "COMSPEC": str(system / "System32/cmd.exe"), "PATH": str(system / "System32"),
           "APPDATA": str(home), "LOCALAPPDATA": str(home), "USERPROFILE": str(home),
           "HOME": str(home), "TMP": str(root), "TEMP": str(root), "PIP_CONFIG_FILE": os.devnull}
    base, venv = root / "python", root / "app venv"
    executable = venv / "Scripts/python.exe"

    def command(python, *argv):
        result = subprocess.run([str(python), "-I", "-B", "-X", "utf8", *map(str, argv)],
                                cwd=root, env=env, capture_output=True, encoding="utf-8",
                                errors="replace", timeout=300, check=False)
        if result.returncode:
            raise RuntimeError(f"Child exited {result.returncode}: {result.stderr[-3000:]}")
        return result.stdout

    command(base / "python.exe", "-m", "venv", "--copies", venv)
    pip = ("-m", "pip", "--isolated", "--disable-pip-version-check", "--no-cache-dir")
    command(executable, *pip, "install", "--no-index", "--find-links", args.wheelhouse,
            "--only-binary", ":all:", "--no-deps", "--require-hashes", "--no-compile", "-r", REQUIREMENTS)
    command(executable, *pip, "install", "--no-index", "--no-deps", args.ai_wheel)
    command(executable, *pip, "check")
    status = json.loads(command(executable, "-m", "engram_ai", "hindsight", "check-dependencies",
                                "--base", base, "--venv", venv))
    command(executable, *pip, "install", "--no-index", "--no-deps", "--no-compile",
            "--require-hashes", "--find-links", args.database_wheels,
            "-r", REQUIREMENTS.with_name("windows-pg0.lock.txt"))
    command(executable, *pip, "check")
    storage = json.loads(command(executable, REQUIREMENTS.with_name("probe_database.py")))
    required = ("database", "backup_restore", "fresh_cluster", "restricted_login", "memory", "knowledge")
    if any(storage[key] != "PASS" for key in required):
        raise RuntimeError("Database qualification failed.")
    if status["status"] != "PASS" or footprint() != baseline:
        raise RuntimeError("The dependency check or sampled host footprint failed.")
    return {"status": "PASS", "dependencies": status, "storage": storage,
            "effective_admin": False, "wheel_count": len(wheel_files), "pip_check": "PASS",
            "sampled_host_footprint_equal": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("archive", "wheelhouse", "ai-wheel", "host-tools", "database-wheels"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="ai-pack-proof-") as directory:
        print(json.dumps(probe(args, Path(directory).resolve()), sort_keys=True))


if __name__ == "__main__":
    main()
