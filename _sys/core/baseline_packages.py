"""Managed baseline: pip distribution specifications and import-module names."""

BASELINE_PACKAGES = (
    ("filelock", "filelock"),
    ("pywinpty", "winpty"),
    ("psutil", "psutil"),
    ("pydantic", "pydantic"),
    ("peerhub", "peerhub"),
)


def runtime_pins(path=None):
    """Read the direct fresh-install requirements (baseline packages plus virtualenv); reject partial manifests."""
    import re
    from pathlib import Path
    path = Path(path) if path is not None else Path(__file__).resolve().parents[1] / "defaults/requirements-runtime.txt"
    pins = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            match = re.fullmatch(r"([a-z][a-z0-9-]*)==([0-9]+(?:\.[0-9]+)*(?:(?:a|b|rc)[0-9]+)?)", line)
            if not match or match[1] in pins:
                raise ValueError("malformed or duplicate pin")
            pins[match[1]] = line
        expected = {name for name, _ in BASELINE_PACKAGES} | {"virtualenv"}
        if set(pins) != expected:
            raise ValueError(f"expected exactly {len(expected)} baseline pins")
    except (OSError, ValueError) as exc:
        raise ValueError(f"Invalid runtime manifest {path}: {exc}") from exc
    return pins
