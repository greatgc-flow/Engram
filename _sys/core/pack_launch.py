"""Generate and run the Windows entry points for installed Lite packs."""
from dataclasses import dataclass
from pathlib import Path
import subprocess
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import env_ops, python_registry
from core.pack_installed import _idle, _ordinary_directory, _registry_bytes, _registry_entries, _verify_owner
from core.pack_update_catalog import _ordinary, _require


@dataclass(frozen=True)
class Pack:
    wheel_dist: str
    module: str
    command: str
    python_series: tuple[str, ...]


PACKS = {
    "contentflow": Pack("contentflow", "contentflow", "contentflow", ("3.12",)),
    "ai": Pack("engram_ai_pack", "engram_ai", "engram-ai", ("3.12", "3.13", "3.14")),
}


def shim_path(package):
    return f"bin/{PACKS[package].command}.cmd"


def shim_text(package):
    hint = f"Run: engram pack install {package} --from ^<zip^>"
    return f"""@echo off
setlocal DisableDelayedExpansion
set "PACK_SYS=%~dp0..\\_sys"
if exist "%PACK_SYS%\\core\\pack_launch.py" goto :launch
for /d %%D in ("%~dp0..\\*") do if exist "%%~fD\\core\\pack_launch.py" (
    set "PACK_SYS=%%~fD"
    goto :launch
)
:launch
if not exist "%PACK_SYS%\\env\\python\\python.exe" (
    echo {hint} 1>&2
    exit /b 1
)
"%PACK_SYS%\\env\\python\\python.exe" -I -B -X utf8 "%PACK_SYS%\\core\\pack_launch.py" {package} %*
exit /b %errorlevel%
"""


def venv_relative(slot, generation):
    return f"{slot}/app/venvs/{generation}"


def main(package, argv, *, root=None):
    root = root if root is not None else Path(__file__).resolve().parents[1]
    try:
        journal = _idle(root)
        raw = _registry_bytes(root)
        if raw is not None:
            owner = python_registry._installation(root)
            row = _registry_entries(owner, raw).get(package)
            if row and row["state"] == "INSTALLED":
                _verify_owner(root, owner, row)
                slot, generation = row["slot_rel"], row["active_generation"]
                program = python_registry._plain(root, f"{slot}/app/generations/{generation}")
                _require(_ordinary_directory(program), "pack program generation is missing")
                relative = venv_relative(slot, generation) + "/Scripts/python.exe"
                python = python_registry._plain(root, relative)
                _require(_ordinary(python), "pack venv Python is missing")
                _require(raw == _registry_bytes(root) and journal == _idle(root),
                         "pack state changed during launch")
                return subprocess.run([python, "-I", "-B", "-m", PACKS[package].module, *argv]).returncode
    except (OSError, ValueError, env_ops.JournalError) as exc:
        print(f"Cannot launch {package}: {exc}", file=sys.stderr)
        return 1
    print(f"Run: engram pack install {package} --from <zip>", file=sys.stderr)
    return 1


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in PACKS:
        sys.exit(2)
    sys.exit(main(sys.argv[1], sys.argv[2:]))
