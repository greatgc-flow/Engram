"""Install each standalone package into its own venv, then move the whole root.

    python -B tools/probe_portable_install.py bootstrap --python PY NEW_DIR
    python -B tools/probe_portable_install.py run --python PY [--setuptools-wheel WHL] NEW_DIR

Only `bootstrap` uses the network: it downloads the pinned setuptools wheel
from PyPI. `run` builds and installs offline and writes NEW_DIR/receipt.json.
Host facts are read only. Nothing is installed or enabled outside NEW_DIR.
"""
import argparse
from hashlib import sha256
import json
import locale
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SETUPTOOLS = "84.2.1"
SOURCE_DATE_EPOCH = "1795824000"
WINDOWS = sys.platform == "win32"
PORTABLE = "포터블 root"
MOVED = Path("moved target") / "이동된 portable root"
WORKFLOW = ROOT / "design/contentflow-v0.1/examples/workflow.example.json"
BRIEF_SOURCE = "8a458535a74a1631a13c2de8bb62d24574c1234e1f467679aab877f595d5ca45"
DLLS = ("vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll")
TOOLS = ("ffmpeg", "ffprobe", "tesseract", "pdftoppm", "whisper-cli", "espeak-ng", "ollama")


def _json(text, test):
    try:
        return bool(test(json.loads(text)))
    except (ValueError, KeyError, TypeError):
        return False


PACKAGES = {
    "contentflow": {
        "source": ROOT, "module": "contentflow", "script": "contentflow", "venv": "contentflow env",
        "commands": {
            "brief preview --json": (["brief", "preview", "--json"], lambda out: _json(out, lambda d: (
                d["relative_decrease_percent"] == "25" and d["source_sha256"] == BRIEF_SOURCE))),
            "workflow plan --json": (["workflow", "plan", str(WORKFLOW), "--json"], lambda out: _json(
                out, lambda d: d["status"] == "PLANNED" and len(d["steps"]) == 9)),
        },
    },
    "engram-ai-pack": {
        "source": ROOT.parent / "ai", "module": "engram_ai", "script": "engram-ai", "venv": "ai env",
        "commands": {
            "--help": (["--help"], lambda out: out.startswith("usage: engram-ai")),
            "hindsight check-dependencies --help": (["hindsight", "check-dependencies", "--help"],
                                                    lambda out: "--base DIR" in out),
        },
    },
}


def digest(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def _run(argv, **kwargs):
    return subprocess.run([str(part) for part in argv], stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=300, **kwargs)


def _tail(result):
    return (result.stderr or result.stdout).strip()[-600:]


def require_new_directory(path):
    path = Path(path)
    if path.exists() and (not path.is_dir() or any(path.iterdir())):
        raise SystemExit(f"refusing non-empty output directory: {path}")
    path.mkdir(parents=True, exist_ok=True)
    return path.resolve()


def build_env():
    env = {k: v for k, v in os.environ.items() if not k.startswith("PIP_")
           and k not in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV")}
    return env | {"PIP_NO_INDEX": "1", "PIP_DISABLE_PIP_VERSION_CHECK": "1",
                  "PIP_CONFIG_FILE": os.devnull, "SOURCE_DATE_EPOCH": SOURCE_DATE_EPOCH}


def minimal_env(temp):
    if WINDOWS:
        system = os.environ["SystemRoot"]
        return {"SystemRoot": system, "SystemDrive": os.environ.get("SystemDrive", "C:"),
                "PATH": str(Path(system) / "System32"), "TEMP": str(temp), "TMP": str(temp)}
    return {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "TMPDIR": str(temp)}


def relocation_outcome(scripts_after_move, rebuild_passed):
    if scripts_after_move:
        return "SCRIPTS_RUN_AFTER_MOVE"
    return "REBUILD_REQUIRED_AND_PASSED" if rebuild_passed else "FAIL"


def _bin(venv, name):
    return Path(venv) / ("Scripts" if WINDOWS else "bin") / (name + (".exe" if WINDOWS else ""))


def _incompatible(result):
    return "requires a different python" in (result.stdout + result.stderr).lower()


def _build(python, name, spec, out, wheels, *, source_date_epoch=SOURCE_DATE_EPOCH):
    src = out / "src" / name
    src.mkdir(parents=True)
    shutil.copy2(spec["source"] / "pyproject.toml", src)
    license_file = spec["source"] / "LICENSE"
    if license_file.is_file():
        shutil.copy2(license_file, src)
    shutil.copytree(spec["source"] / spec["module"], src / spec["module"],
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    before = set(wheels.glob("*.whl"))
    result = _run([python, "-B", "-m", "pip", "wheel", "--no-index", "--no-build-isolation", "--no-deps",
                   "-w", wheels, src], env=build_env() | {"SOURCE_DATE_EPOCH": str(source_date_epoch)})
    built = sorted(set(wheels.glob("*.whl")) - before)
    if result.returncode or len(built) != 1:
        status = "INCOMPATIBLE_PYTHON" if _incompatible(result) else "BUILD_FAILED"
        return None, {"status": status, "detail": _tail(result)}
    return built[0], {"status": "BUILT", "wheel": built[0].name, "sha256": digest(built[0])}


def _install(python, venv, wheel):
    for argv in ([python, "-B", "-m", "venv", venv],
                 [_bin(venv, "python"), "-B", "-m", "pip", "install", "--no-index", "--no-deps", wheel]):
        result = _run(argv, env=build_env())
        if result.returncode:
            status = "INCOMPATIBLE_PYTHON" if _incompatible(result) else "INSTALL_FAILED"
            return {"status": status, "detail": _tail(result)}
    return {"status": "INSTALLED"}


def _checks(name, venv, cwd, env):
    spec = PACKAGES[name]
    commands = {}
    for label, (args, valid) in spec["commands"].items():
        result = _run([_bin(venv, spec["script"]), *args], cwd=cwd, env=env)
        commands[label] = {"returncode": result.returncode, "ok": result.returncode == 0 and valid(result.stdout)}
        if not commands[label]["ok"]:
            commands[label]["detail"] = _tail(result)
    python = _bin(venv, "python")
    # json.dumps escapes non-ASCII paths, so the ANSI code page of the pipe does not matter.
    own = _run([python, "-I", "-B", "-c", f"import json, {spec['module']} as m; print(json.dumps(m.__file__))"],
               cwd=cwd, env=env)
    own_ok = own.returncode == 0 and _json(own.stdout, lambda f: Path(f).resolve().is_relative_to(
        Path(venv).resolve()))
    sibling = next(other["module"] for key, other in PACKAGES.items() if key != name)
    refused = _run([python, "-I", "-B", "-c", f"import {sibling}"], cwd=cwd, env=env)
    sibling_ok = refused.returncode != 0 and "ModuleNotFoundError" in refused.stderr
    return {"commands": commands, "own_module_inside_venv": own_ok, "sibling_import_refused": sibling_ok,
            "ok": own_ok and sibling_ok and all(c["ok"] for c in commands.values())}


def _together(python, venv, wheels, cwd, env):
    """Install every built wheel into one venv and run each package's commands there."""
    for argv in ([python, "-B", "-m", "venv", venv],
                 [_bin(venv, "python"), "-B", "-m", "pip", "install", "--no-index", "--no-deps", *wheels]):
        result = _run(argv, env=build_env())
        if result.returncode:
            return {"status": "INSTALL_FAILED", "detail": _tail(result)}
    commands = {}
    for name, spec in PACKAGES.items():
        for label, (args, valid) in spec["commands"].items():
            result = _run([_bin(venv, spec["script"]), *args], cwd=cwd, env=env)
            commands[f"{spec['script']} {label}"] = result.returncode == 0 and valid(result.stdout)
    return {"status": "PASS" if all(commands.values()) else "CHECKS_FAILED", "commands": commands}


def _windows_facts(base_prefix):
    import ctypes
    import winreg

    def value(path, name):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
                return winreg.QueryValueEx(key, name)[0]
        except OSError:
            return None

    nt = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"
    system32 = Path(os.environ["SystemRoot"]) / "System32"
    try:
        gpu = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                    "Get-CimInstance Win32_VideoController | ForEach-Object Name"])
        adapters = [line.strip() for line in gpu.stdout.splitlines() if line.strip()] if not gpu.returncode else None
    except (OSError, subprocess.TimeoutExpired):
        adapters = None
    return {
        "product_name": value(nt, "ProductName"), "display_version": value(nt, "DisplayVersion"),
        "build": f"{value(nt, 'CurrentBuild')}.{value(nt, 'UBR')}", "machine": platform.machine(),
        "long_paths_enabled": value(r"SYSTEM\CurrentControlSet\Control\FileSystem", "LongPathsEnabled"),
        "vc_redist_x64_version": value(r"SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64", "Version"),
        "system32_dlls": {name: (system32 / name).is_file() for name in DLLS},
        "base_python_bundled_dlls": {name: (Path(base_prefix) / name).is_file() for name in DLLS},
        "ansi_encoding": locale.getencoding(),
        "effective_admin": bool(ctypes.windll.shell32.IsUserAnAdmin()),
        "tools_on_path": {name: shutil.which(name) is not None for name in TOOLS},
        "gpu_adapters": adapters,
    }


def bootstrap(python, dest):
    dest = require_new_directory(dest)
    result = _run([python, "-m", "pip", "download", "--no-deps", "--only-binary=:all:",
                   f"setuptools=={SETUPTOOLS}", "-d", dest],
                  env=build_env() | {"PIP_NO_INDEX": "0"})
    wheels = list(dest.glob(f"setuptools-{SETUPTOOLS}-*.whl"))
    if result.returncode or len(wheels) != 1:
        raise SystemExit(f"setuptools download failed: {_tail(result)}")
    print(json.dumps({"setuptools_wheel": str(wheels[0]), "sha256": digest(wheels[0])}))
    return 0


def run(python, out, packages, setuptools_wheel=None):
    out = require_new_directory(out)
    temp, cwd = out / "tmp", out / "unrelated cwd"
    temp.mkdir()
    cwd.mkdir()
    info = json.loads(_run([python, "-I", "-c", "import json, platform, sys; print(json.dumps({"
                            "'executable': sys.executable, 'version': platform.python_version(), "
                            "'implementation': platform.python_implementation(), 'base_prefix': sys.base_prefix, "
                            "'bits': 64 if sys.maxsize > 2**32 else 32}))"]).stdout)
    receipt = {"probe": "portable-install", "python": info, "source_date_epoch": SOURCE_DATE_EPOCH,
               "packages": {}, "relocation": {}}
    builder = Path(python)
    if setuptools_wheel:
        receipt["setuptools_wheel"] = {"name": Path(setuptools_wheel).name, "sha256": digest(setuptools_wheel)}
        failure = _install(python, out / "build venv", setuptools_wheel)
        if failure["status"] != "INSTALLED":
            raise SystemExit(f"build venv failed: {failure}")
        builder = _bin(out / "build venv", "python")
    version = _run([builder, "-I", "-c", "import setuptools; print(setuptools.__version__)"]).stdout.strip()
    if version != SETUPTOOLS:
        raise SystemExit(f"setuptools {SETUPTOOLS} required, found {version or 'none'}; run bootstrap first")
    receipt["setuptools"] = version

    root = out / PORTABLE
    wheels = root / "wheels"
    wheels.mkdir(parents=True)
    env = minimal_env(temp)
    installed = {}
    for name in packages:
        wheel, built = _build(builder, name, PACKAGES[name], out, wheels)
        entry = receipt["packages"][name] = built
        if wheel is None:
            continue
        venv = root / PACKAGES[name]["venv"]
        entry.update(_install(python, venv, wheel))
        if entry["status"] != "INSTALLED":
            continue
        entry["checks"] = _checks(name, venv, cwd, env)
        entry["status"] = "PASS" if entry["checks"]["ok"] else "CHECKS_FAILED"
        if entry["status"] == "PASS":
            installed[name] = wheel.name
    receipt["longest_path_chars"] = max(len(str(path)) for path in root.rglob("*"))
    if len(installed) == len(PACKAGES):
        # Both packages side by side in one environment, as a managed pairing would load them.
        receipt["together"] = _together(python, out / "combined env",
                                        [wheels / name for name in installed.values()], cwd, env)

    moved = out / MOVED
    moved.parent.mkdir()
    old_paths = {name: str(_bin(root / PACKAGES[name]["venv"], "python")) for name in installed}
    os.rename(root, moved)
    receipt["relocation"] = {"from": str(root), "to": str(moved), "method": "os.rename", "packages": {}}
    for name, wheel_name in installed.items():
        venv, entry = moved / PACKAGES[name]["venv"], receipt["packages"][name]
        launcher = _bin(venv, PACKAGES[name]["script"]).read_bytes()
        after = _checks(name, venv, cwd, env)
        args, valid = next(iter(PACKAGES[name]["commands"].values()))
        module = _run([_bin(venv, "python"), "-I", "-B", "-m", PACKAGES[name]["module"], *args], cwd=cwd, env=env)
        after["python_m_entry_ok"] = module.returncode == 0 and valid(module.stdout)
        shutil.rmtree(venv)
        rebuilt = _install(python, venv, moved / "wheels" / wheel_name)
        if rebuilt["status"] == "INSTALLED":
            rebuilt["checks"] = _checks(name, venv, cwd, env)
            rebuilt["ok"] = rebuilt["checks"]["ok"]
        receipt["relocation"]["packages"][name] = {
            "wheel_sha256_unchanged": digest(moved / "wheels" / wheel_name) == entry["sha256"],
            "launcher_embeds_old_interpreter_path": old_paths[name].encode("utf-8") in launcher,
            "after_move": after, "rebuild": rebuilt,
            "outcome": relocation_outcome(after["ok"], rebuilt.get("ok", False)),
        }
    receipt["relocation"]["longest_path_chars"] = max(len(str(path)) for path in moved.rglob("*"))
    if WINDOWS:
        receipt["windows"] = _windows_facts(info["base_prefix"])
    together = receipt.get("together", {"status": "PASS"})["status"] == "PASS"
    passed = len(installed) == len(packages) and together and all(
        r["outcome"] != "FAIL" and r["wheel_sha256_unchanged"] for r in receipt["relocation"]["packages"].values())
    receipt["result"] = "PASS" if passed else "FAIL"
    (out / "receipt.json").write_text(json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({"result": receipt["result"], "receipt": str(out / "receipt.json")}, ensure_ascii=False))
    return 0 if passed else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    boot = commands.add_parser("bootstrap", help="download the pinned setuptools wheel from PyPI")
    probe = commands.add_parser("run", help="build, install, relocate and write receipt.json")
    for command in (boot, probe):
        command.add_argument("--python", default=sys.executable, help="target CPython executable")
        command.add_argument("output", help="new or empty output directory")
    probe.add_argument("--setuptools-wheel", help=f"local setuptools {SETUPTOOLS} wheel for a scratch build venv")
    probe.add_argument("--package", action="append", choices=sorted(PACKAGES),
                       help="package to qualify (repeatable; default: both)")
    args = parser.parse_args(argv)
    if args.command == "bootstrap":
        return bootstrap(args.python, args.output)
    return run(args.python, args.output, args.package or list(PACKAGES), args.setuptools_wheel)


if __name__ == "__main__":
    raise SystemExit(main())
