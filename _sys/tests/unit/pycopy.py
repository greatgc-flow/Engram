"""Test helper: place a runnable copy of the *base* interpreter at ``dest_exe``.

``sys.executable`` is a DLL-less launcher when pytest runs under a venv, so copying it alone fails with
0xC0000135. Preserve the embedded interpreter's layout. For a full installation, use the same
``._pth`` mechanism to reach the base standard library and extensions without copying its tree.
"""
import shutil
import sys
from pathlib import Path


def base_python_exe() -> Path:
    return Path(getattr(sys, "_base_executable", None) or sys.executable)


def copy_python(dest_exe: str | Path) -> Path:
    dest_exe = Path(dest_exe)
    dest_exe.parent.mkdir(parents=True, exist_ok=True)
    base = base_python_exe()
    base_dir = base.parent
    shutil.copy(base, dest_exe)
    base_pth = base.with_suffix("._pth")
    dest_pth = dest_exe.with_suffix("._pth")
    for f in base_dir.iterdir():
        if f.is_file() and f.suffix.lower() in (".dll", ".pyd", ".zip", "._pth"):
            shutil.copy(f, dest_pth if f == base_pth else dest_exe.parent / f.name)
    if not (base_pth.is_file() or any(base_dir.glob("python*._pth"))):
        # With a colocated pyvenv.cfg, Python 3.14's path initialization and site
        # disagree about the environment prefix. This executable is a portable base.
        dest_pth.write_text(
            f".\n{base_dir / 'Lib'}\n{base_dir / 'DLLs'}\nimport site\n", encoding="utf-8",
        )
    return dest_exe
