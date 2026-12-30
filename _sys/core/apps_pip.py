"""Offline pip preview and wheel replay with trusted, site-disabled Python."""

import configparser
from email import policy
from email.parser import BytesParser
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
from urllib.parse import urlsplit
from urllib.request import url2pathname
import zipfile

from core import apps_artifact, apps_environment_ops as environments, python_registry
from core.apps_pip_runtime import (
    _cfg, _env_python, _inputs_path, _run, _runtime_folder, _site, _tools,
    check_ownership, select_retained_runtime, verify_build_runtime,
)


_BOOTSTRAP = {"pip", "setuptools", "wheel"}
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_OBJECT = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", re.ASCII)
_VERSION = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9.!+_-]*")
_PIP = """
import sys
assert sys.flags.no_site and 'site' not in sys.modules
manager, interpreter, *arguments = sys.argv[1:]
sys.path.insert(0, manager)
from pip._internal.cli.main import main
if interpreter:
    from pip._internal.operations.install import wheel
    Original = wheel.PipScriptMaker
    class TargetScriptMaker(Original):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.executable = interpreter
    wheel.PipScriptMaker = TargetScriptMaker
else:
    from pathlib import Path
    from pip._vendor.packaging.requirements import Requirement
    for option in ('-r', '-c'):
        path = Path(arguments[arguments.index(option) + 1])
        for line in path.read_text(encoding='utf-8').splitlines():
            if line and Requirement(line).url is not None:
                sys.exit('Package source references require a reviewed wheel.')
assert sys.flags.no_site
sys.exit(main(arguments))
"""
_LAUNCH = """
import importlib, sys
module, name, program = sys.argv[1:4]
sys.argv = [program, *sys.argv[4:]]
function = importlib.import_module(module)
for component in name.split('.'):
    function = getattr(function, component)
sys.exit(function())
"""


def _name(text):
    return re.sub(r"[-_.]+", "-", text).lower()


def _metadata(raw):
    message = BytesParser(policy=policy.compat32).parsebytes(raw, headersonly=True)
    names = message.get_all("Name", [])
    versions = message.get_all("Version", [])
    if (message.defects or len(names) != 1 or len(versions) != 1 or
            not _NAME.fullmatch(str(names[0])) or not _VERSION.fullmatch(str(versions[0]))):
        raise ValueError("Malformed Python package name, version or metadata.")
    dependencies = sorted(str(dep).replace("\r", " ").replace("\n", " ")
                          for dep in message.get_all("Requires-Dist", []))
    return _name(str(names[0])), {"version": str(versions[0]), "dependencies": dependencies}


def _bindings(raw, package):
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    try:
        parser.read_string(raw)
    except configparser.Error as error:
        raise ValueError(f"Invalid installed entry points for {package}.") from error
    result = {}
    for group in ("console_scripts", "gui_scripts"):
        if group not in parser:
            continue
        for name, target in parser[group].items():
            module, colon, attribute = target.strip().partition(":")
            if (not colon or not _OBJECT.fullmatch(module) or not _OBJECT.fullmatch(attribute)
                    or not _NAME.fullmatch(name) or name.casefold() == "python" or name.casefold() in result):
                raise ValueError(f"Unsupported entry point {name} in {package}.")
            result[name.casefold()] = {
                "kind": group, "name": name, "module": module, "attribute": attribute, "package": package,
            }
    return result


def _installed(folder, version):
    site = _site(folder, version)
    if not site.is_dir() or not _env_python(folder).is_file():
        raise ValueError("Choose a complete Python virtual environment.")
    packages, bindings, requested, origins = {}, {}, set(), {}
    for info in sorted(site.iterdir()):
        if info.name.endswith((".egg-info", ".egg-link", ".egg")):
            raise ValueError(f"{info.name} uses legacy package metadata. Supply a reviewed wheel before takeover.")
        if not info.name.endswith(".dist-info"):
            continue
        name, row = _metadata((info / "METADATA").read_bytes())
        if name in packages:
            raise ValueError(f"Multiple installed copies of {name} need manual review.")
        entry = info / "entry_points.txt"
        if entry.is_file():
            scripts = _bindings(entry.read_text("utf-8"), name)
            if bindings.keys() & scripts.keys():
                raise ValueError(f"Installed entry points collide for {name}.")
            bindings.update(scripts)
        packages[name] = row
        if (info / "REQUESTED").is_file():
            requested.add(name)
        if (info / "direct_url.json").is_file():
            origins[name] = json.loads((info / "direct_url.json").read_text("utf-8"))
    scripts = _env_python(folder).parent
    for binding in bindings.values():
        filename = binding["name"] + (".exe" if os.name == "nt" else "")
        if not (scripts / filename).is_file():
            raise ValueError(f"The entry point {binding['name']} is missing its launcher in {binding['package']}.")
    return packages, bindings, requested, origins


def _requirement_name(requirement):
    name = _NAME.match(requirement.strip())
    return _name(name[0]) if name else requirement[:80]


def _gate_requirement(requirement, parent):
    spec = requirement.strip()
    if (not _NAME.match(spec) or any(char in spec for char in "\r\n\x00\\#")
            or re.search(r"@|://|[\\/]", spec.split(";", 1)[0])):
        raise ValueError(f"{parent}: {_requirement_name(spec)} needs an approved wheel. Source references are blocked.")
    return _requirement_name(spec)


def read_desired_set(packages, requested):
    dependencies = {
        _requirement_name(requirement) for row in packages.values() for requirement in row["dependencies"]
    }
    inferred = packages.keys() - dependencies - _BOOTSTRAP - requested
    roots = (requested | inferred) - _BOOTSTRAP
    return {name: f"{name}=={packages[name]['version']}" for name in sorted(roots)}, sorted(inferred)


def _wheel(path):
    with zipfile.ZipFile(path) as archive:
        names = set()
        metadata = []
        for info in archive.infolist():
            member = info.filename.rstrip("/")
            parts = apps_artifact.parts(member)
            kind = stat.S_IFMT(info.external_attr >> 16)
            if (info.orig_filename != info.filename or member.casefold() in names
                    or kind not in (0, stat.S_IFREG, stat.S_IFDIR)):
                raise ValueError(f"Unexpected wheel member in {path.name}.")
            names.add(member.casefold())
            if parts[0].endswith(".data") and (len(parts) < 2 or parts[1] not in ("purelib", "platlib", "headers")):
                if not info.is_dir():
                    raise ValueError(f"{path.name} has a raw script or data outside site-packages. Review a portable wheel.")
            if parts[0].endswith(".dist-info") and len(parts) == 2 and parts[1] == "METADATA":
                metadata.append(member)
        if len(metadata) != 1:
            raise ValueError(f"{path.name} has ambiguous wheel metadata.")
        metadata_file = metadata[0]
        name, row = _metadata(archive.read(metadata_file))
        entry = metadata_file.rsplit("/", 1)[0] + "/entry_points.txt"
        bindings = _bindings(archive.read(entry).decode("utf-8"), name) if entry.casefold() in names else {}
    return name, row, bindings


def _stage_index(index, stage, manager, approved):
    wheelhouse = stage / "wheels"
    wheelhouse.mkdir()
    candidates = {}
    rejected = {}
    approved_paths = [environments.absolute_plain(p) for p in approved]
    if any(path.suffix.lower() != ".whl" or not path.is_file() for path in approved_paths):
        raise ValueError("An approved file is missing or is outside the supported wheel format.")
    paths = [manager, *approved_paths]
    if index:
        folder = environments.absolute_plain(index)
        paths += [path for _, path, size in environments._tree_members(folder) if size is not None]
    for path in paths:
        if path.suffix.lower() != ".whl":
            continue
        name = _name(path.name.split("-")[0])
        try:
            dest = wheelhouse / path.name
            checksum = apps_artifact.hashed(path)
            if dest.name in candidates:
                if candidates[dest.name]["sha256"] != checksum:
                    raise ValueError(f"Different wheels use the same file name {dest.name}.")
                continue
            # Validate the copied bytes before making them visible to pip.
            shutil.copyfile(path, dest)
            package, package_row, bindings = _wheel(dest)
            for requirement in package_row["dependencies"]:
                _gate_requirement(requirement, package)
            if apps_artifact.hashed(dest) != checksum:
                raise ValueError(f"{path.name} changed while copying.")
            candidates[dest.name] = {
                "name": package, **package_row, "bindings": bindings, "sha256": checksum,
                "origin": path.as_uri(),
            }
        except (ValueError, OSError, zipfile.BadZipFile) as error:
            rejected.setdefault(name, []).append(str(error))
            if dest.name not in candidates and dest.exists():
                dest.rename(stage / f"rejected-{dest.name}")
    return wheelhouse, candidates, rejected


def _pip(exe, manager, args, *, interpreter=""):
    return _run(
        exe, ["-c", _PIP, manager, interpreter, "--isolated", "--disable-pip-version-check",
              "--no-cache-dir", "--no-input", *args],
        label="Wheel resolution or installation",
    )


def resolve_pip(exe, manager, wheelhouse, requested, constraints, candidates, rejected):
    if not requested:
        return {}, {}, {}
    stage = wheelhouse.parent
    requirements = stage / "requested.txt"
    pins = stage / "constraints.txt"
    requirements.write_text("\n".join(requested) + "\n", encoding="utf-8")
    pins.write_text("\n".join(constraints) + "\n", encoding="utf-8")
    report = stage / "report.json"
    try:
        _pip(exe, manager, [
            "install", "--dry-run", "--ignore-installed", "--report", report, "--only-binary=:all:",
            "--no-index", "--find-links", wheelhouse, "-r", requirements, "-c", pins,
        ])
    except ValueError as error:
        rejected_details = [detail for name in sorted(rejected) for detail in rejected[name]]
        raise ValueError(
            "Resolution needs compatible wheels from the reviewed index. "
            + str(error) + (" Rejected wheels: " + " ".join(rejected_details) if rejected_details else "")
        ) from error
    packages, bindings, artifacts = {}, {}, {}
    for item in json.loads(report.read_text("utf-8"))["install"]:
        info = item["download_info"]
        url = urlsplit(info["url"])
        path = Path(url2pathname(url.path))
        if url.scheme != "file" or url.netloc or path.parent != wheelhouse or path.name not in candidates:
            raise ValueError("Pip selected a file outside the reviewed wheelhouse.")
        row = candidates[path.name]
        name = row["name"]
        if (name != _name(item["metadata"]["name"]) or row["version"] != item["metadata"]["version"]
                or info.get("archive_info", {}).get("hashes", {}).get("sha256") != row["sha256"]):
            raise ValueError(f"The wheel report differs from the approved bytes for {name}.")
        if bindings.keys() & row["bindings"].keys():
            raise ValueError(f"An entry point for {name} conflicts with another package.")
        bindings.update(row["bindings"])
        packages[name] = {key: row[key] for key in ("version", "dependencies")}
        artifacts[name] = {key: row[key] for key in ("sha256", "origin")} | {"file": path.name}
    return packages, bindings, artifacts


def _reachable(packages, names):
    seen = set()
    frontier = set(names)
    while frontier:
        name = frontier.pop()
        if name not in seen:
            seen.add(name)
            frontier.update(_requirement_name(dep) for dep in packages.get(name, {}).get("dependencies", []))
    return seen


# WIRING-EXEMPT: DYNAMIC_ENTRYPOINT reason="Registered by apps_environment_ops for the pip adapter."
def preview(root, request, previous, notes):
    stage_parent = python_registry._plain(root, "data/temp/apps-resolver")
    stage_parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix="preview-", dir=stage_parent))
    operation = request["operation"]
    original = None
    if operation == "takeover":
        folder = environments.absolute_plain(request["original"])
        check_ownership(root, folder)
        seal = environments.generation_digests(folder)
        runtime, original_runtime = select_retained_runtime(root, folder, request.get("runtime"), stage)
        packages, bindings, requested, origins = _installed(folder, runtime["identity"]["version"])
        direct, inferred = read_desired_set(packages, requested)
        if request.get("direct"):
            names = {_name(item) for item in request["direct"]}
            if names - packages.keys() or names & _BOOTSTRAP:
                raise ValueError("Choose direct packages from the installed set, excluding the pinned bootstrap tools.")
            direct = {name: f"{name}=={packages[name]['version']}" for name in sorted(names)}
        if inferred or packages.keys() - _reachable(packages, direct.keys() | _BOOTSTRAP):
            notes.append("Some direct packages were inferred. Review the editable direct set and dependency edges.")
        original = {
            "adapter": "pip", "path": str(folder), "seal": seal, "runtime": original_runtime,
            "bindings": bindings,
        }
        notes.append("Installed index origin may be unknown. Wheel identity is reviewed against the configured index.")
        requirements = list(direct.values())
    else:
        runtime = previous["runtime"]
        packages = previous["packages"]
        bindings, origins = {}, {}
        direct = dict(previous["direct"])
        requirements = request.get("requirements", [])
        if not requirements:
            raise ValueError(f"Name at least one package to {operation}.")
    changes = set()
    for requirement in requirements:
        name = _gate_requirement(requirement, "Package request")
        if name in _BOOTSTRAP:
            raise ValueError(f"{name} is a separately pinned bootstrap tool.")
        if operation == "add" and name in direct:
            raise ValueError(f"{name} is already a direct package. Use update.")
        if operation == "update" and name not in direct:
            raise ValueError(f"{name} is outside the direct set. Add it explicitly first.")
        if name in changes:
            raise ValueError(f"{name} appears more than once in the direct request.")
        changes.add(name)
        direct[name] = requirement.strip()
    runtime_folder = _runtime_folder(root, runtime)
    exe, manager = _tools(runtime_folder, runtime)
    wheelhouse, candidates, rejected = _stage_index(
        request.get("index"), stage, manager, request.get("wheels", []),
    )
    if previous:
        old_wheels = _inputs_path(root, previous["inputs"]) / "wheels"
        for name, artifact in previous["artifacts"].items():
            file = artifact["file"]
            if file in candidates:
                if candidates[file]["sha256"] != artifact["sha256"]:
                    raise ValueError(f"{file} differs from the retained lock. Review a fresh wheel with a new version.")
                continue
            source = old_wheels / file
            if apps_artifact.hashed(source) != artifact["sha256"]:
                raise ValueError(f"The retained wheel for {name} has changed.")
            shutil.copyfile(source, wheelhouse / file)
            _, row, scripts = _wheel(wheelhouse / file)
            candidates[file] = {**row, **artifact, "name": name, "bindings": scripts}
    bootstrap = [f"{name}=={packages[name]['version']}" for name in sorted(_BOOTSTRAP & packages.keys())]
    pinned = lambda except_names: [f"{name}=={row['version']}" for name, row in sorted(packages.items())
                                    if name not in except_names]
    requested_specs = list(direct.values()) + bootstrap
    if operation == "takeover":
        requested_specs = sorted(set(requested_specs) | set(pinned(set())))
    release = changes if operation == "update" else set()
    try:
        resolved, scripts, artifacts = resolve_pip(
            exe, manager, wheelhouse, requested_specs, pinned(release), candidates, rejected,
        )
    except ValueError:
        reachable = _reachable(packages, release)
        if reachable == release:
            raise
        resolved, scripts, artifacts = resolve_pip(
            exe, manager, wheelhouse, requested_specs, pinned(reachable - _BOOTSTRAP), candidates, rejected,
        )
    if operation == "takeover":
        differences = sorted(name for name in packages.keys() | resolved.keys()
                             if packages.get(name) != resolved.get(name))
        if differences or scripts != bindings:
            raise ValueError("The exact installed closure or entry points could not be reproduced: "
                             + ", ".join(differences or sorted(bindings.keys() | scripts.keys())))
        for name, origin in origins.items():
            archive_info = origin.get("archive_info", {})
            checksum = archive_info.get("hashes", {}).get("sha256")
            if checksum != artifacts[name]["sha256"]:
                raise ValueError(f"{name} has a local, Git or private source without matching approved wheel evidence.")
    elif previous["bindings"].keys() - scripts.keys():
        raise ValueError("The proposed change removes a required entry point. Review the package request.")
    return {
        "adapter": "pip", "direct": direct, "packages": resolved, "bindings": scripts, "artifacts": artifacts,
        "runtime": runtime, "staged_wheels": str(wheelhouse),
        "changes": {name: [packages.get(name), resolved.get(name)] for name in sorted(packages.keys() | resolved.keys())
                    if packages.get(name) != resolved.get(name)},
        **({"original": original} if original else {}),
    }


def _checked_wheels(wheelhouse, target):
    if target["artifacts"].keys() != target["packages"].keys():
        raise ValueError("The wheel lock and approved package set differ. Create a fresh preview.")
    for name, artifact in target["artifacts"].items():
        file = artifact["file"]
        if (not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name)
                or len(apps_artifact.parts(file)) != 1 or not file.endswith(".whl")):
            raise ValueError("Invalid wheel filename in the approved lock.")
        wheel = python_registry._plain(wheelhouse, file)
        if apps_artifact.hashed(wheel) != artifact["sha256"]:
            raise ValueError(f"The approved wheel {file} changed. Create a fresh preview.")


# WIRING-EXEMPT: DYNAMIC_ENTRYPOINT reason="Registered by apps_environment_ops for the pip adapter."
def verify_staged(target, root=None):
    try:
        _checked_wheels(environments.absolute_plain(target["staged_wheels"]), target)
    except (KeyError, OSError) as error:
        raise ValueError("The approved wheels are missing. Create a fresh preview.") from error
    if root is not None:
        runtime = target["runtime"]
        folder = _runtime_folder(root, runtime)
        if environments.generation_digests(folder, runtime=True) != runtime["seal"]:
            raise ValueError("The reviewed Python runtime changed. Create a fresh preview.")
        _tools(folder, runtime)


def inputs_match(root, target, ref):
    try:
        folder = _inputs_path(root, ref)
        _checked_wheels(folder / "wheels", target)
        runtime = target["runtime"]
        # An interrupted first build may already have retained the exact runtime.
        local_runtime = folder / "runtime"
        if local_runtime.is_dir():
            _tools(local_runtime, runtime)
            return environments.generation_digests(local_runtime, runtime=True) == runtime["seal"]
        verify_build_runtime(root, target)
    except (KeyError, OSError, ValueError):
        return False
    return True


# WIRING-EXEMPT: DYNAMIC_ENTRYPOINT reason="Registered by apps_environment_ops for the pip adapter."
def verify_inputs(root, target):
    if not inputs_match(root, target, target["inputs"]):
        raise ValueError("Offline replay requires the verified retained wheels and runtime. Restore them before rollback.")


# WIRING-EXEMPT: DYNAMIC_ENTRYPOINT reason="Registered by apps_environment_ops for the pip adapter."
def recover_inputs(root, target, previous):
    runtime = target["runtime"]
    for ref in (previous.get("runtime"), previous.get("inputs")):
        if not ref or runtime.get("inputs"):
            continue
        folder = _inputs_path(root, ref) / "runtime"
        try:
            _tools(folder, runtime)
            if environments.generation_digests(folder, runtime=True) == runtime["seal"]:
                runtime = {key: value for key, value in runtime.items() if key != "source"} | {"inputs": ref}
        except (OSError, ValueError):
            continue
    target = {**target, "runtime": runtime}
    if previous.get("inputs"):
        staged = _inputs_path(root, previous["inputs"]) / "wheels"
        try:
            _checked_wheels(staged, target)
        except (OSError, ValueError):
            pass
        else:
            target["staged_wheels"] = str(staged)
    return target


# WIRING-EXEMPT: DYNAMIC_ENTRYPOINT reason="Registered by apps_environment_ops for the pip adapter."
def attempt_inputs(target, attempt):
    return {**attempt, "runtime": target["runtime"].get("inputs", attempt["inputs"])}


# WIRING-EXEMPT: DYNAMIC_ENTRYPOINT reason="Registered by apps_environment_ops for the pip adapter."
def retain_inputs(destination, root, target):
    destination.mkdir()
    runtime = target["runtime"]
    if not runtime.get("inputs"):
        source = _runtime_folder(root, runtime)
        staging = python_registry._plain(root, "data/temp/apps-resolver")
        if source.parent.parent != staging or not source.parent.name.startswith("preview-") or source.name != "runtime":
            raise ValueError("The approved runtime needs a verified Engram preview folder. Create a fresh preview.")
        source.rename(destination / "runtime")
    wheels = destination / "wheels"
    wheels.mkdir()
    staged = environments.absolute_plain(target["staged_wheels"])
    for artifact in target["artifacts"].values():
        file = artifact["file"]
        shutil.copyfile(python_registry._plain(staged, file), wheels / file)
    _checked_wheels(wheels, target)


# WIRING-EXEMPT: DYNAMIC_ENTRYPOINT reason="Registered by apps_environment_ops for the pip adapter."
def build_generation(folder, root, target, inputs):
    if not inputs_match(root, target, inputs):
        raise ValueError("Exact approved replay inputs are missing or changed. Create a fresh preview.")
    inputs_folder = _inputs_path(root, inputs)
    runtime = {key: value for key, value in target["runtime"].items() if key != "source"}
    if (inputs_folder / "runtime").is_dir():
        runtime["inputs"] = inputs
    runtime_folder = _runtime_folder(root, runtime)
    exe, manager = _tools(runtime_folder, runtime)
    interpreter = _env_python(folder)
    if os.name == "nt" and len(str(interpreter)) >= 240:
        raise ValueError("The generation path is too long for Windows launchers. Use a shorter installation path.")
    folder.mkdir()
    _run(exe, ["-m", "venv", "--copies", "--without-pip", folder], label="Candidate virtual environment creation")
    bootstrap = {
        name: apps_artifact.hashed(path)
        for name, path, size in environments._tree_members(folder)
        if size is not None
    }
    replay = inputs_folder / "wheels"
    # Requirements include only file URLs generated from verified local inputs.
    requirement_bytes = "".join(
        f"{name} @ {(replay / artifact['file']).as_uri()} --hash=sha256:{artifact['sha256']}\n"
        for name, artifact in sorted(target["artifacts"].items())
    )
    if requirement_bytes:
        requirement_file = folder / ".engram-replay.txt"
        with requirement_file.open("x", encoding="utf-8") as stream:
            stream.write(requirement_bytes)
        _pip(exe, manager, [
            "install", "--prefix", folder, "--ignore-installed", "--only-binary=:all:", "--no-index",
            "--require-hashes", "--no-deps", "--no-compile", "-r", requirement_file,
        ], interpreter=str(interpreter))
    for name, checksum in bootstrap.items():
        path = python_registry._plain(folder, name)
        if not path.is_file() or apps_artifact.hashed(path) != checksum:
            raise ValueError(f"A wheel replaced a Python environment file ({name}). Review the approved bindings.")
    installed, bindings, _, _ = _installed(folder, runtime["identity"]["version"])
    if installed != target["packages"] or bindings != target["bindings"]:
        raise ValueError("The installed closure or entry points differ from the approved plan.")
    home, version = _cfg(folder)
    if home != exe.parent or version != runtime["identity"]["version"]:
        raise ValueError("The candidate virtual environment points to a different Python runtime.")
    keep = ("adapter", "direct", "packages", "bindings", "artifacts")
    return {key: target[key] for key in keep} | {
        "seal": environments.generation_digests(folder), "runtime": runtime,
    }


# WIRING-EXEMPT: DYNAMIC_ENTRYPOINT reason="Registered by apps_environment_ops for the pip adapter."
def resolve_entry_point(folder, row, entry, *, launcher_only=False):
    python = _env_python(folder)
    if not python.is_file():
        raise ValueError("The selected Python executable is missing.")
    if entry.casefold() == "python":
        return python, ["-I", "-B"]
    binding = row["bindings"].get(entry.casefold())
    if not binding:
        raise ValueError("Choose an entry point from the selected environment.")
    if launcher_only:
        filename = binding["name"] + (".exe" if os.name == "nt" else "")
        launcher = python.parent / filename
        if not launcher.is_file():
            raise ValueError("The selected launcher is missing. Preview rollback to restore its generation.")
        return launcher, []
    if binding["kind"] == "gui_scripts" and os.name == "nt":
        python = python.with_name("pythonw.exe")
        if not python.is_file():
            raise ValueError("The selected Python GUI executable is missing.")
    return python, ["-I", "-B", "-c", _LAUNCH, binding["module"], binding["attribute"], binding["name"]]
