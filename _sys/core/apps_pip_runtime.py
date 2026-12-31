"""Stage and verify an exact CPython distribution for managed environments."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from core import apps_artifact, apps_environment_ops as environments, env_overrides, provisioner, python_registry

_RETAINED_RUNTIME = re.compile(r"r-[a-f0-9]{16}-[a-f0-9]{16}")
_RUNTIME_HOME = "data/apps/runtimes"


_PYTHON_PROBE = """
import sys
site_off = bool(sys.flags.no_site and 'site' not in sys.modules)
import json, sysconfig
from pathlib import Path
if sys.argv[1] == 'embedded':
    from importlib.machinery import PathFinder
    paths = [sys.argv[2]]
    manager = paths[0] if all(PathFinder.find_spec(name, paths) for name in ('pip', 'virtualenv')) else ''
else:
    import ensurepip
    bundle = Path(ensurepip.__file__).parent / '_bundled'
    wheels = sorted(bundle.glob('pip-*.whl'))
    manager = str(wheels[0]) if len(wheels) == 1 else ''
print(json.dumps({
    'site_off': site_off,
    'version': '.'.join(map(str, sys.version_info[:3])),
    'implementation': sys.implementation.name,
    'abi': sys.implementation.cache_tag,
    'platform': sysconfig.get_platform(),
    'free_threaded': bool(sysconfig.get_config_var('Py_GIL_DISABLED')),
    'manager': manager,
}))
"""

def _env_python(folder):
    return folder / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def _site(folder, version):
    if os.name == "nt":
        return folder / "Lib/site-packages"
    return folder / "lib" / ("python" + ".".join(version.split(".")[:2])) / "site-packages"


def _run(exe, arguments, *, label, embedded=False, site_enabled=False, private_errors=False, input_text=None):
    if embedded and not site_enabled and os.name == "nt":
        # The embedded DLL's ._pth can override -S. Give the child a site-free path configuration.
        with tempfile.TemporaryDirectory(prefix="engram-python-") as scratch:
            launch = Path(scratch)
            for source in [exe, *exe.parent.glob("*.dll")]:
                destination = launch / source.name
                try:
                    os.link(source, destination)
                except OSError:
                    shutil.copyfile(source, destination)
            paths = [*exe.parent.glob("python*.zip"), exe.parent]
            (launch / "python._pth").write_text("\n".join(map(str, paths)), encoding="utf-8")
            return _run(launch / exe.name, arguments, label=label, private_errors=private_errors,
                        input_text=input_text)
    environ = {
        key: value for key, value in os.environ.items()
        if not key.upper().startswith(("PYTHON", "PIP_", "ENGRAM_PIP_"))
        and key.upper() not in ("VIRTUAL_ENV", "__PYVENV_LAUNCHER__")
    }
    environ["PIP_CONFIG_FILE"] = os.devnull
    if private_errors:
        environ["ENGRAM_PIP_CWD"] = os.environ.get("ENGRAM_CALLER_CWD") or os.getcwd()
        for name in ("PIP_PROXY", "PIP_CERT", "PIP_CLIENT_CERT"):
            if name in os.environ:
                environ["ENGRAM_" + name] = os.environ[name]
    system = environ.get("SYSTEMROOT") or environ.get("SystemRoot")
    environ["PATH"] = os.pathsep.join(
        [str(exe.parent), str(Path(system) / "System32") if os.name == "nt" and system else os.defpath]
    )
    try:
        result = subprocess.run(
            [str(exe), "-I", "-B", *([] if site_enabled else ["-S"]), *map(str, arguments)], env=environ,
            cwd=exe.parent, capture_output=True, encoding="utf-8", errors="replace", input=input_text,
            timeout=180, check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise ValueError(f"{label} timed out. Review the runtime and wheel inputs before retrying.") from error
    if result.returncode:
        if private_errors:
            detail = next((line.removeprefix("ENGRAM_INDEX: ") for line in result.stdout.splitlines()
                           if line.startswith("ENGRAM_INDEX: ")), "")
            if not detail:
                missing = re.search(r"(?m)^ERROR: No matching distribution found for ([A-Za-z0-9][A-Za-z0-9._-]*)",
                                    result.stderr)
                if missing:
                    detail = f"No compatible wheel found for {missing[1]}."
        else:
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


def _runtime_exclusions(root, home, *, embedded):
    # Full distributions may carry their own installs. Embedded pip and virtualenv
    # are provisioned in site-packages and are part of that runtime.
    excluded = set() if embedded else {"lib/site-packages", "scripts"} if os.name == "nt" else set()
    parent = root.parent
    override = env_overrides.load_override(parent, root)
    defaults = env_overrides.read_legacy_defaults(root) if override is None else {}
    tools = override.tool_env_vars if override is not None else defaults.get("tool_env_vars", {})
    scalars = override.env_vars if override is not None else defaults.get("env_vars", {})
    config = root / "config/environment.json"
    dispatcher = {}
    if config.is_file():
        from core.env_loader import EnvironmentLoader

        dispatcher = EnvironmentLoader(str(config), str(parent), {"sys": str(root)}).get_env_vars()
    for key in ("PIP_CACHE_DIR", "PYTHONUSERBASE", "PYTHONPYCACHEPREFIX"):
        targets = []
        if key in tools:
            spec = tools[key] if override is not None else env_overrides.parse_path(tools[key])
            targets.append(env_overrides.path_target(spec, parent, root))
        if key in scalars:
            targets.append(Path(scalars[key]))
        if key in dispatcher:
            targets.append(Path(dispatcher[key]))
        for target in targets:
            if target != home and target.is_relative_to(home):
                relative = target.relative_to(home).as_posix()
                runtime_path = relative.casefold()
                if (runtime_path in {"lib", "scripts", "dlls", "bin", "lib/site-packages"}
                        or runtime_path.startswith(("lib/site-packages/pip/", "lib/site-packages/virtualenv/"))
                        or runtime_path in {"lib/site-packages/pip", "lib/site-packages/virtualenv"}):
                    raise ValueError(f"Configure {key} in a separate data folder outside the runtime files.")
                excluded.add(relative.casefold() if os.name == "nt" else relative)
    return excluded


def _base_seal(root, home, *, embedded):
    excluded = _runtime_exclusions(root, home, embedded=embedded)
    return environments.generation_digests(home, exclusions=excluded) | {"excluded": sorted(excluded)}


def _copy_runtime(source, destination, exclusions):
    destination.mkdir()
    for relative, path, length in environments._tree_members(source, exclusions=exclusions):
        output = destination / relative
        if length is None:
            output.mkdir(exist_ok=True)
        else:
            shutil.copy2(path, output)


def check_ownership(root, original):
    if original == provisioner.venv_python_exe(root).parents[1]:
        raise ValueError("The main environment belongs to the provisioner. Choose an independent user environment.")
    if original.is_relative_to(root) and original.parent != provisioner.venv_python_exe(root).parents[2]:
        raise ValueError("This installation folder belongs to its existing owner. Choose an independent user environment.")


def select_retained_runtime(root, original, choice, stage):
    home, version = _cfg(original)
    if _unsafe_pth(home):
        if home != provisioner.portable_python_exe(root).parent:
            raise ValueError("Only the provisioner's embedded ._pth configuration can run before publication.")
        if choice is not None and environments.absolute_plain(choice) != home:
            raise ValueError("The reviewed runtime does not match the original Python home.")
        runtime = _embedded_runtime(root)
        if runtime["identity"]["version"] != version:
            raise ValueError("The original environment and its embedded Python report different versions. Repair it first.")
        return runtime, {"path": str(home), "seal": runtime["seal"], "identity": runtime["identity"],
                         "embedded": True}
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
    seal = _base_seal(root, home, embedded=False)
    runtime = {"seal": seal, "base": str(home)}
    retained = retained_runtime(root, runtime)
    staged = retained or stage / "runtime"
    if retained is None:
        _copy_runtime(home, staged, set(seal["excluded"]))
        verify_runtime_seal(root, runtime, folder=staged)
    if _unsafe_pth(staged):
        raise ValueError("The reviewed runtime gained a ._pth startup override. Create a fresh preview.")
    exe = _runtime_exe(staged)
    observed = json.loads(_run(exe, ["-c", _PYTHON_PROBE, "full"], label="Exact Python runtime verification"))
    manager = observed.pop("manager")
    if not observed.pop("site_off") or observed["version"] != version or not manager:
        raise ValueError(f"Python {version} requires an exact, site-disabled distribution with pinned bundled pip.")
    manager_path = environments.absolute_plain(manager)
    if not manager_path.is_relative_to(staged):
        raise ValueError("Bundled pip must come from the reviewed runtime.")
    location = {"retained": staged.name} if retained else {"source": str(staged)}
    original_runtime = {"path": str(home), "seal": seal, "identity": observed}
    return runtime | location | {
        "identity": observed, "build_id": build_id,
        "executable": exe.relative_to(staged).as_posix(), "manager": manager_path.relative_to(staged).as_posix(),
        "manager_sha256": apps_artifact.hashed(manager_path),
    }, original_runtime


def _embedded_runtime(root):
    exe = provisioner.portable_python_exe(root)
    home = exe.parent
    seal = _base_seal(root, home, embedded=True)
    observed = json.loads(_run(exe, ["-c", _PYTHON_PROBE, "embedded", _site(home, "")],
                               label="Provisioned Python verification", embedded=True))
    manager = observed.pop("manager")
    if not observed.pop("site_off") or not manager:
        raise ValueError("The provisioned embedded Python needs its own pip and virtualenv. Repair Python first.")
    runtime = {
        "embedded": True, "seal": seal, "identity": observed,
        "executable": exe.name, "manager": "Lib/site-packages",
        "manager_sha256": apps_artifact.hashed(Path(manager) / "pip/__init__.py"),
    }
    verify_runtime_seal(root, runtime)
    return runtime


# WIRING-EXEMPT: DYNAMIC_ENTRYPOINT reason="Registered by apps_environment_ops for the pip adapter."
def refresh_embedded_runtime(root, runtime):
    if runtime.get("embedded"):
        return _embedded_runtime(root)
    retained = retained_runtime(root, runtime)
    if retained:
        return {**runtime, "retained": retained.name}
    base = Path(runtime["base"])
    verify_runtime_seal(root, runtime, folder=base)
    return {key: value for key, value in runtime.items() if key != "retained"} | {"source": str(base)}


def environment_seal(root, folder, runtime):
    links = provisioner.portable_python_exe(root).parent if runtime.get("embedded") else None
    return environments.generation_digests(folder, runtime_links=links)


def retained_runtime(root, runtime):
    home = python_registry._plain(root, _RUNTIME_HOME)
    prefix = f"r-{runtime['seal']['digest'][:16]}"
    for folder in sorted(home.glob(prefix + "-*")):
        if not _RETAINED_RUNTIME.fullmatch(folder.name):
            continue
        try:
            verify_runtime_seal(root, runtime, folder=folder)
        except (OSError, ValueError):
            continue
        return folder
    return None


def retain_runtime(root, runtime):
    from uuid import uuid4

    if runtime.get("embedded"):
        return runtime
    folder = retained_runtime(root, runtime)
    if folder is None:
        source = verify_runtime_seal(root, runtime)
        home = python_registry._plain(root, _RUNTIME_HOME)
        home.mkdir(parents=True, exist_ok=True)
        name = f"r-{runtime['seal']['digest'][:16]}-{uuid4().hex[:16]}"
        folder = home / name
        if source == Path(runtime["base"]):
            # Copy only the approved files. Local additions to the base are not replay inputs.
            excluded = _sealed_exclusions(root, runtime)
            for name in runtime["seal"]["files"]:
                if environments._under_exclusion(name, excluded):
                    continue
                target = folder / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source / name, target)
            verify_runtime_seal(root, runtime, folder=folder)
        else:
            stage = python_registry._plain(root, "data/temp/apps-resolver")
            if source.parent.parent != stage or not source.parent.name.startswith("preview-") or source.name != "runtime":
                raise ValueError("The approved runtime needs a verified Engram preview folder.")
            source.rename(folder)
    return {key: value for key, value in runtime.items() if key != "source"} | {"retained": folder.name}


def _inputs_path(root, ref):
    parts = apps_artifact.parts(ref)
    if (len(parts) != 5 or parts[:3] != ["data", "apps", "environments"]
            or not re.fullmatch(r"inputs-[a-f0-9]{32}", parts[-1])):
        raise ValueError("Invalid offline input reference.")
    return python_registry._plain(root, ref)


def _runtime_folder(root, runtime):
    if runtime.get("embedded"):
        return provisioner.portable_python_exe(root).parent
    if runtime.get("retained"):
        ref = runtime["retained"]
        if not _RETAINED_RUNTIME.fullmatch(ref):
            raise ValueError("Invalid retained runtime reference.")
        return python_registry._plain(root, f"{_RUNTIME_HOME}/{ref}")
    return environments.absolute_plain(runtime["source"])


def _tools(folder, runtime):
    embedded = runtime.get("embedded")
    if not embedded and _unsafe_pth(folder):
        raise ValueError("The reviewed runtime gained a ._pth startup override. Create a fresh preview.")
    executable = python_registry._plain(folder, "/".join(apps_artifact.parts(runtime["executable"])))
    manager = python_registry._plain(folder, "/".join(apps_artifact.parts(runtime["manager"])))
    manager_file = manager / "pip/__init__.py" if embedded else manager
    if not executable.is_file() or apps_artifact.hashed(manager_file) != runtime["manager_sha256"]:
        raise ValueError("The pinned Python or bundled pip changed. Review the exact runtime.")
    return executable, manager


# WIRING-EXEMPT: DYNAMIC_ENTRYPOINT reason="Registered by apps_environment_ops for the pip adapter."
def verify_original_runtime(root, original, *, fast=False, added=None):
    check_ownership(root, Path(original["path"]))
    runtime = original["runtime"]
    verify_runtime_seal(root, runtime, folder=Path(runtime["path"]), fast=fast, added=added)


def verify_runtime_seal(root, runtime, *, folder=None, fast=False, added=None):
    folder = _runtime_folder(root, runtime) if folder is None else folder
    environments.verify_seal(folder, runtime["seal"], exclusions=_sealed_exclusions(root, runtime),
                             fast=fast, added=added)
    return folder


def _sealed_exclusions(root, runtime):
    embedded = bool(runtime.get("embedded"))
    home = (provisioner.portable_python_exe(root).parent if embedded
            else Path(runtime.get("base", runtime.get("path", root))))
    return set(runtime["seal"].get("excluded", ())) | _runtime_exclusions(root, home, embedded=embedded)


# WIRING-EXEMPT: DYNAMIC_ENTRYPOINT reason="Registered by apps_environment_ops for the pip adapter."
def verify_build_runtime(root, target, generation=None, *, fast=False, added=None):
    runtime = target["runtime"]
    if not (runtime.get("retained") or runtime.get("embedded")):
        raise ValueError("The retained Python runtime is missing. Restore its verified inputs.")
    folder = verify_runtime_seal(root, runtime, fast=fast, added=added)
    if generation is not None and not fast:
        home, version = _cfg(generation)
        if home != (folder / runtime["executable"]).parent or version != runtime["identity"]["version"]:
            raise ValueError("The virtual environment moved. Preview rollback to this generation to rebuild it.")
