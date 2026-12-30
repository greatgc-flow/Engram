"""Stage and verify an exact CPython distribution for managed environments."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess

from core import apps_artifact, apps_environment_ops as environments, provisioner, python_registry


_PYTHON_PROBE = """
import sys
site_off = bool(sys.flags.no_site and 'site' not in sys.modules)
import ensurepip, json, sysconfig
from pathlib import Path
bundle = Path(ensurepip.__file__).parent / '_bundled'
wheels = sorted(bundle.glob('pip-*.whl'))
print(json.dumps({
    'site_off': site_off,
    'version': '.'.join(map(str, sys.version_info[:3])),
    'implementation': sys.implementation.name,
    'abi': sys.implementation.cache_tag,
    'platform': sysconfig.get_platform(),
    'free_threaded': bool(sysconfig.get_config_var('Py_GIL_DISABLED')),
    'manager': str(wheels[0]) if len(wheels) == 1 else '',
}))
"""

def _env_python(folder):
    return folder / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def _site(folder, version):
    if os.name == "nt":
        return folder / "Lib/site-packages"
    return folder / "lib" / ("python" + ".".join(version.split(".")[:2])) / "site-packages"


def _run(exe, arguments, *, label):
    environ = {
        key: value for key, value in os.environ.items()
        if not key.upper().startswith(("PYTHON", "PIP_")) and key.upper() not in ("VIRTUAL_ENV", "__PYVENV_LAUNCHER__")
    }
    environ["PIP_CONFIG_FILE"] = os.devnull
    system = environ.get("SYSTEMROOT") or environ.get("SystemRoot")
    environ["PATH"] = os.pathsep.join(
        [str(exe.parent), str(Path(system) / "System32") if os.name == "nt" and system else os.defpath]
    )
    try:
        result = subprocess.run(
            [str(exe), "-I", "-S", "-B", *map(str, arguments)], env=environ,
            cwd=exe.parent, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=180, check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise ValueError(f"{label} timed out. Review the runtime and wheel inputs before retrying.") from error
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()[-1800:]
        raise ValueError(f"{label} failed. {detail}")
    return result.stdout


def _cfg(folder):
    path = folder / "pyvenv.cfg"
    try:
        with path.open(encoding="utf-8") as stream:
            settings = dict(line.strip().split(" = ", 1) for line in stream if " = " in line)
        version_info = settings.get("version", settings.get("version_info", ""))
        version = re.fullmatch(r"(\d+\.\d+\.\d+)(?:\.final\.0)?", version_info)
        home = Path(settings["home"])
        if version is None or not home.is_absolute() or not home.is_dir():
            raise ValueError
        home = environments.absolute_plain(home)
    except (KeyError, OSError, ValueError) as error:
        raise ValueError("The exact original Python runtime is missing or unverified. Check pyvenv.cfg and the runtime.") from error
    if settings.get("include-system-site-packages", "").casefold() != "false":
        raise ValueError("The original environment shares base packages. Review an independent environment.")
    return home, version[1]


def _runtime_exe(folder):
    return folder / ("python.exe" if os.name == "nt" else "bin/python3")


def _unsafe_pth(folder):
    return any(folder.glob("*._pth")) or any((folder / "bin").glob("*._pth"))


def _copy_runtime(source, destination):
    destination.mkdir()
    for relative, path, length in environments._tree_members(source, skip_runtime_local=True, omit_caches=True):
        output = destination / relative
        if length is None:
            output.mkdir(exist_ok=True)
        else:
            shutil.copy2(path, output)


def check_ownership(root, original):
    if original.is_relative_to(root) and original.parent != provisioner.venv_python_exe(root).parents[2]:
        raise ValueError("This installation folder belongs to its existing owner. Choose an independent user environment.")


def select_retained_runtime(root, original, choice, stage):
    home, version = _cfg(original)
    if _unsafe_pth(home):
        raise ValueError(
            f"Python {version} uses an embedded ._pth configuration that can start site despite -S. "
            "Keep the original environment in service until a startup-safe exact runtime is available."
        )
    view = python_registry.inventory(root)
    registered = (view["registry"] or {}).get("builds", {})
    build_id = next((
        key for key, row in registered.items()
        if row["version"] == version and (root / row["executable_rel"]).parent == home
    ), None)
    if choice is not None:
        if environments.absolute_plain(choice) != home:
            raise ValueError("The reviewed runtime does not match the original Python home.")
    elif build_id is None:
        raise ValueError(f"Review the exact Python {version} home and supply it with --runtime.")
    source_seal = environments.generation_digests(home, runtime=True, omit_caches=True)
    staged = stage / "runtime"
    _copy_runtime(home, staged)
    seal = environments.generation_digests(staged, runtime=True)
    if seal != source_seal or _unsafe_pth(staged):
        raise ValueError("The Python runtime changed during preview. Create a fresh preview.")
    exe = _runtime_exe(staged)
    observed = json.loads(_run(exe, ["-c", _PYTHON_PROBE], label="Exact Python runtime verification"))
    manager = observed.pop("manager")
    if not observed.pop("site_off") or observed["version"] != version or not manager:
        raise ValueError(f"Python {version} requires an exact, site-disabled distribution with pinned bundled pip.")
    manager_path = environments.absolute_plain(manager)
    if not manager_path.is_relative_to(staged):
        raise ValueError("Bundled pip must come from the reviewed runtime.")
    original_runtime = {
        "path": str(home), "seal": environments.generation_digests(home, runtime=True), "identity": observed,
    }
    return {
        "source": str(staged), "seal": seal, "identity": observed, "build_id": build_id,
        "executable": exe.relative_to(staged).as_posix(), "manager": manager_path.relative_to(staged).as_posix(),
        "manager_sha256": apps_artifact.hashed(manager_path),
    }, original_runtime


def _inputs_path(root, ref):
    parts = apps_artifact.parts(ref)
    if (len(parts) != 5 or parts[:3] != ["data", "apps", "environments"]
            or not re.fullmatch(r"inputs-[a-f0-9]{32}", parts[-1])):
        raise ValueError("Invalid offline input reference.")
    return python_registry._plain(root, ref)


def _runtime_folder(root, runtime):
    if runtime.get("inputs"):
        return _inputs_path(root, runtime["inputs"]) / "runtime"
    return environments.absolute_plain(runtime["source"])


def _tools(folder, runtime):
    if _unsafe_pth(folder):
        raise ValueError("The reviewed runtime gained a ._pth startup override. Create a fresh preview.")
    executable = python_registry._plain(folder, "/".join(apps_artifact.parts(runtime["executable"])))
    manager = python_registry._plain(folder, "/".join(apps_artifact.parts(runtime["manager"])))
    if not executable.is_file() or apps_artifact.hashed(manager) != runtime["manager_sha256"]:
        raise ValueError("The pinned Python or bundled pip changed. Review the exact runtime.")
    return executable, manager


# WIRING-EXEMPT: DYNAMIC_ENTRYPOINT reason="Registered by apps_environment_ops for the pip adapter."
def verify_original_runtime(root, original):
    check_ownership(root, Path(original["path"]))
    runtime = original["runtime"]
    if environments.generation_digests(Path(runtime["path"]), runtime=True) != runtime["seal"]:
        raise ValueError("The original Python runtime changed. Select generation 1.")


def verify_build_runtime(root, target, generation=None):
    runtime = target["runtime"]
    folder = _runtime_folder(root, runtime)
    if not runtime.get("inputs") or environments.generation_digests(folder, runtime=True) != runtime["seal"]:
        raise ValueError("The retained Python runtime changed or is missing. Restore its verified inputs.")
    _tools(folder, runtime)
    if generation is not None:
        home, version = _cfg(generation)
        if home != (folder / runtime["executable"]).parent or version != runtime["identity"]["version"]:
            raise ValueError("The virtual environment moved. Preview rollback to this generation to rebuild it.")
