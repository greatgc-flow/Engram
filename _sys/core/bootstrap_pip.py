"""Prepare pip for full setup using only the embedded standard library."""

import hashlib
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

# Reviewed PyPA bootstrap shared with managed Python updates.
GET_PIP_SHA256 = "5e94c07a6edd97b0253953e677990add4f01a9ae5a56ee3ff00fbfa17156985f"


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
        ensure_pip(Path(__file__).resolve().parents[1] / "data/setup-files/get-pip.py", sys.argv[1])
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        detail = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
        print(f"[Error] pip bootstrap failed: {detail} Retry full setup.", file=sys.stderr)
        sys.exit(1)
