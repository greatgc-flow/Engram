"""Prepare pip for full setup using only the embedded standard library."""

import hashlib
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

# Reviewed PyPA bootstrap shared with managed Python updates.
GET_PIP_SHA256 = "5e94c07a6edd97b0253953e677990add4f01a9ae5a56ee3ff00fbfa17156985f"
WHEEL_LOCK = Path(__file__).resolve().parents[1] / "defaults/windows-bootstrap-cp315.lock.txt"


def verify_wheels(wheels, lock):
    """Only the exact reviewed Windows wheel set may reach the offline installer."""
    expected = []
    for line in lock.read_text().splitlines():
        if line:
            spec, digest = line.split(" --hash=sha256:")
            name, version = spec.split("==")
            expected.append((name.replace("-", "_").lower(), version, digest))
    files = list(wheels.iterdir())
    actual = []
    for path in files:
        parts = path.stem.split("-")
        if (path.is_file() and not path.is_symlink() and path.suffix == ".whl"
                and len(parts) in (5, 6)):
            actual.append((parts[0].lower(), parts[1], hashlib.sha256(path.read_bytes()).hexdigest()))
    if not expected or len(files) != len(actual) or sorted(actual) != sorted(expected):
        raise ValueError("Incomplete or changed offline wheel set")


def verify_offline(folder):
    seed = folder / "get-pip.py"
    if seed.is_symlink() or not seed.is_file() or hashlib.sha256(seed.read_bytes()).hexdigest() != GET_PIP_SHA256:
        raise ValueError("Supply the reviewed get-pip.py for offline setup")
    verify_wheels(folder / "wheelhouse", WHEEL_LOCK)


def install_offline(folder):
    """Seed only the current embedded interpreter, without pip configuration or downloads."""
    verify_offline(folder)
    if _ready():
        return
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PIP_")}
    env["PIP_CONFIG_FILE"] = os.devnull
    subprocess.run([sys.executable, "-I", str(folder / "get-pip.py"), "--no-warn-script-location",
                    "--no-index", "--no-cache-dir", "--find-links", str(folder / "wheelhouse")],
                   check=True, timeout=120, env=env)
    if not _ready():
        raise RuntimeError("pip is still unavailable after offline installation.")


def _ready():
    return subprocess.run(
        [sys.executable, "-I", "-m", "pip", "--version"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30,
    ).returncode == 0


def _install(script):
    subprocess.run([sys.executable, "-I", str(script), "--no-warn-script-location"], check=True)
    if not _ready():
        raise RuntimeError("pip is still unavailable after installation.")


def ensure_pip(cache: Path, url: str) -> None:
    if _ready():
        return
    if cache.is_file() and hashlib.sha256(cache.read_bytes()).hexdigest() == GET_PIP_SHA256:
        _install(cache)
        return
    cache.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=cache.parent) as temp:
        script = Path(temp) / cache.name
        subprocess.run(["curl.exe", "-q", "-fsSL", url, "-o", str(script)], check=True, timeout=120)
        if hashlib.sha256(script.read_bytes()).hexdigest() != GET_PIP_SHA256:
            raise RuntimeError("Unexpected get-pip.py checksum. Review the PyPA release.")
        _install(script)
        script.replace(cache)


if __name__ == "__main__":
    try:
        if sys.argv[1] in ("--offline", "--verify-offline"):
            if len(sys.argv) != 3:
                raise SystemExit("Supply one offline bootstrap folder.")
            folder = Path(sys.argv[2]).resolve()
            if sys.argv[1] == "--verify-offline":
                verify_offline(folder)
                print("Verified offline pip bootstrap and locked wheels. No installation.")
            else:
                install_offline(folder)
        else:
            ensure_pip(Path(__file__).resolve().parents[1] / "data/setup-files/get-pip.py", sys.argv[1])
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        detail = str(exc) if isinstance(exc, (RuntimeError, ValueError)) else type(exc).__name__
        retry = "Check offline media." if sys.argv[1].startswith("--") else "Retry full setup."
        print(f"[Error] pip bootstrap failed: {detail} {retry}", file=sys.stderr)
        sys.exit(1)
