"""Wheel-only pip preview and offline replay from trusted Python."""

import configparser
from email import policy
from email.parser import BytesParser
from importlib import metadata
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

from core import apps_artifact, apps_environment_ops as environments, apps_pip_index, provisioner, python_registry
from core.apps_pip_runtime import (
    _cfg, _env_python, _inputs_path, _run, _runtime_folder, _site, _tools,
    check_ownership, environment_seal, retain_runtime, select_retained_runtime, verify_runtime_seal,
)


_BOOTSTRAP = {"pip", "setuptools", "wheel"}
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_OBJECT = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", re.ASCII)
_VERSION = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9.!+_-]*")
_EXTRAS = r"\[\s*[A-Za-z0-9._-]+(?:\s*,\s*[A-Za-z0-9._-]+)*\s*\]"
_WITH_EXTRAS = re.compile(rf"({_NAME.pattern})\s*({_EXTRAS})?")
_PIP = r"""
import sys
manager, interpreter, mode, *arguments = sys.argv[1:]
assert mode == 'embedded' or (sys.flags.no_site and 'site' not in sys.modules)
sys.path.insert(0, manager)
from pip._internal.cli.main import main
if interpreter:
    import os
    from pathlib import Path
    from pip._internal.operations.install import wheel
    from pip._vendor.distlib.scripts import enquote_executable
    python = Path(interpreter)
    Original = wheel.PipScriptMaker
    class TargetScriptMaker(Original):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.executable = enquote_executable(str(python))
    wheel.PipScriptMaker = TargetScriptMaker
    def fix_script(path):
        script = Path(path)
        first, newline, body = script.read_bytes().partition(b'\n')
        if first.rstrip(b'\r') not in (b'#!python', b'#!pythonw'):
            return False
        executable = python.with_name('pythonw.exe') if os.name == 'nt' and first.rstrip(b'\r') == b'#!pythonw' else python
        script.write_bytes(b'#!' + os.fsencode(enquote_executable(str(executable))) + os.linesep.encode('ascii') + body)
        return True
    wheel.fix_script = fix_script
else:
    from pathlib import Path
    from pip._vendor.packaging.requirements import Requirement
    for option in ('-r', '-c'):
        path = Path(arguments[arguments.index(option) + 1])
        for line in path.read_text(encoding='utf-8').splitlines():
            if line and Requirement(line).url is not None:
                sys.exit('Package source references require a reviewed wheel.')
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
            module, colon, attribute = re.sub(rf"\s*{_EXTRAS}\s*$", "", target).strip().partition(":")
            module, attribute = module.strip(), attribute.strip()
            if (not colon or not _OBJECT.fullmatch(module) or not _OBJECT.fullmatch(attribute)
                    or not _NAME.fullmatch(name) or name.casefold() == "python" or name.casefold() in result):
                raise ValueError(f"Unsupported entry point {name} in {package}.")
            result[name.casefold()] = {
                "kind": group, "name": name, "module": module, "attribute": attribute, "package": package,
            }
    return result


def _installed(folder, version, *, verify_launchers=True, locations=None, damaged=None, ownership=None):
    site = _site(folder, version)
    environments.absolute_plain(site)
    if not verify_launchers and not site.exists():
        return {}, {}, set(), {}
    if not site.is_dir() or (verify_launchers and not _env_python(folder).is_file()):
        raise ValueError("Choose a complete Python virtual environment.")
    packages, bindings, requested, origins = {}, {}, set(), {}
    discovered = {dist._path for dist in metadata.distributions(path=[site])
                  if isinstance(dist, metadata.PathDistribution)} if locations is not None else None
    for info in sorted(set(site.iterdir()) | (discovered or set())):
        suffix_source = info.name if locations is None else info.suffix.lower()
        if suffix_source.endswith((".egg-info", ".egg-link", ".egg")):
            if damaged is not None:
                damaged.add(info.name)
                continue
            raise ValueError(f"{info.name} uses legacy package metadata. Supply a reviewed wheel before takeover.")
        if not suffix_source.endswith(".dist-info"):
            continue
        try:
            if discovered is not None and info not in discovered:
                raise ValueError(f"Package discovery missed {info.name}.")
            name, row = _metadata(python_registry._plain(info, "METADATA").read_bytes())
            if ownership is not None:
                row["files"] = ownership(info, name)
        except (OSError, ValueError):
            if damaged is None:
                raise
            damaged.add(info.name)
            continue
        if name in packages:
            raise ValueError(f"Multiple installed copies of {name} need manual review.")
        entry = python_registry._plain(info, "entry_points.txt")
        if entry.is_file():
            scripts = _bindings(entry.read_text("utf-8"), name)
            if bindings.keys() & scripts.keys():
                raise ValueError(f"Installed entry points collide for {name}.")
            bindings.update(scripts)
        packages[name] = row
        if locations is not None:
            locations[name] = info
        if (info / "REQUESTED").is_file():
            requested.add(name)
        origin = python_registry._plain(info, "direct_url.json")
        if origin.is_file():
            origins[name] = json.loads(origin.read_text("utf-8"))
    scripts = _env_python(folder).parent
    for binding in bindings.values() if verify_launchers else ():
        filename = binding["name"] + (".exe" if os.name == "nt" else "")
        if not (scripts / filename).is_file():
            raise ValueError(f"The entry point {binding['name']} is missing its launcher in {binding['package']}.")
    return packages, bindings, requested, origins


# WIRING-EXEMPT: DYNAMIC_ENTRYPOINT reason="Registered by apps_environment_ops for the pip adapter."
def observe_generation(target, folder):
    from core.apps_plan import digest

    installed, bindings, requested, origins = _installed(
        folder, target["runtime"]["identity"]["version"], verify_launchers=False,
    )
    # Only the archive hash is needed to match a direct install to a reviewed wheel.
    hashes = {name: origin.get("archive_info", {}).get("hashes", {}).get("sha256")
              for name, origin in origins.items()}
    snapshot = digest([installed, bindings, sorted(requested), hashes])
    return snapshot, installed, requested, hashes, bindings


# WIRING-EXEMPT: DYNAMIC_ENTRYPOINT reason="Registered by apps_environment_ops for the pip adapter."
def package_for_file(root, target, relative):
    site = _site(Path(), target["runtime"]["identity"]["version"])
    relative = Path(relative)
    if relative.parent == _env_python(Path()).parent:
        binding = target["bindings"].get(relative.stem.casefold())
        return binding["package"] if binding else None
    if not relative.is_relative_to(site):
        return None
    member = relative.relative_to(site).as_posix()
    wheels = _inputs_path(root, target["inputs"]) / "wheels"
    for name, artifact in target["artifacts"].items():
        distribution = "-".join(artifact["file"].split("-", 2)[:2])
        if member.partition("/")[0].casefold() == (distribution + ".dist-info").casefold():
            return name
        try:
            with zipfile.ZipFile(python_registry._plain(wheels, artifact["file"])) as archive:
                members = set(archive.namelist())
                if member in members:
                    return name
                if any(f"{distribution}.data/{library}/{member}" in members for library in ("purelib", "platlib")):
                    return name
        except (OSError, ValueError, zipfile.BadZipFile):
            continue
    return None


def _requirement_name(requirement):
    name = _NAME.match(requirement.strip())
    return _name(name[0]) if name else "invalid requirement"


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


def select_installed_roots(packages, selectors, *, excluded=()):
    result = {}
    for item in selectors:
        selection = _WITH_EXTRAS.fullmatch(item.strip())
        name = _name(selection[1]) if selection else ""
        if name not in packages or name in excluded:
            raise ValueError("Choose direct packages from the installed set, excluding separately pinned tools.")
        if name in result:
            raise ValueError(f"{name} appears more than once in the direct request.")
        result[name] = f"{name}{selection[2] or ''}=={packages[name]['version']}"
    return result


def keep_extras(prior, spec):
    old, new = _WITH_EXTRAS.match(prior), _WITH_EXTRAS.match(spec)
    if old and new and old[2] and not new[2]:
        return new[1] + old[2] + spec[new.end():]
    return spec


def _wheel(path, *, raw_scripts=False):
    schemes = {"purelib", "platlib", "headers"}
    if raw_scripts:
        schemes.add("scripts")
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
            if parts[0].endswith(".data") and (len(parts) < 2 or parts[1] not in schemes):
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


def _stage_index(index, stage, manager, approved, *, raw_scripts=False):
    wheelhouse = stage / "wheels"
    wheelhouse.mkdir()
    candidates = {}
    rejected = {}
    approved_paths = [environments.absolute_plain(p) for p in approved]
    if any(path.suffix.lower() != ".whl" or not path.is_file() for path in approved_paths):
        raise ValueError("An approved file is missing or is outside the supported wheel format.")
    paths = [manager, *approved_paths]
    if index:
        if "://" in str(index):
            raise ValueError("Custom or credentialed indexes are blocked. Use pip's default HTTPS index or a wheel directory.")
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
            package, package_row, bindings = _wheel(dest, raw_scripts=raw_scripts)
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


def _pip(exe, manager, args, *, interpreter="", embedded=False, online=()):
    script = _PIP + (apps_pip_index.SCRIPT if online else "") + "\nsys.exit(main(arguments))\n"
    return _run(
        exe, ["-c", script, manager, interpreter, "embedded" if embedded else "full",
              *online, "--isolated", "--disable-pip-version-check", "--no-cache-dir", "--no-input", *args],
        label="Wheel resolution or installation", embedded=embedded, private_errors=bool(online),
    )


def install_reviewed(exe, manager, folder, interpreter, wheelhouse, artifacts, *, embedded=False):
    """Replay hash-pinned local wheels into a private prefix with final script paths."""
    if not artifacts:
        return
    with tempfile.TemporaryDirectory(prefix="replay-", dir=folder.parent) as scratch:
        requirements = Path(scratch) / "wheels.txt"
        requirements.write_text("".join(
            f"{name} @ {(wheelhouse / artifact['file']).as_uri()} --hash=sha256:{artifact['sha256']}\n"
            for name, artifact in sorted(artifacts.items())
        ), encoding="utf-8")
        _pip(exe, manager, [
            "install", "--prefix", folder, "--ignore-installed", "--only-binary=:all:", "--no-index",
            "--require-hashes", "--no-deps", "--no-compile", "-r", requirements,
        ], interpreter=str(interpreter), embedded=embedded)


def resolve_pip(exe, manager, wheelhouse, requested, constraints, candidates, rejected, *,
                embedded=False, online=False, pip_site=None, dependencies=True, raw_scripts=False,
                python_version=None):
    if not requested:
        return {}, {}, {}
    stage = wheelhouse.parent
    requirements = stage / "requested.txt"
    pins = stage / "constraints.txt"
    requirements.write_text("\n".join(requested) + "\n", encoding="utf-8")
    pins.write_text("\n".join(constraints) + "\n", encoding="utf-8")
    report = stage / "report.json"
    downloads = Path(tempfile.mkdtemp(prefix="downloads-", dir=stage)) if online else None
    index_options = ["--no-index"]
    if downloads is not None:
        index_options = ["--index-url", apps_pip_index.DEFAULT_URL, "--retries", "0", "--timeout", "10"]
    try:
        _pip(exe, manager, [
            "install", "--dry-run", "--ignore-installed", "--report", report, "--only-binary=:all:",
            *([] if dependencies else ["--no-deps"]),
            *index_options, "--find-links", wheelhouse, "-r", requirements, "-c", pins,
        ], embedded=embedded, online=(apps_pip_index.DEFAULT_URL, downloads, os.environ.get("PIP_CONFIG_FILE", ""),
                                     pip_site or "")
        if downloads is not None else ())
    except ValueError as error:
        rejected_details = [detail for name in sorted(rejected) for detail in rejected[name]]
        raise ValueError(
            "Resolution needs compatible wheels from the reviewed index. Source distributions are blocked. "
            + str(error) + (" Requested packages: " + ", ".join(map(_requirement_name, requested)) if online else "")
            + (" Rejected wheels: " + " ".join(rejected_details) if rejected_details else "")
        ) from error
    packages, bindings, artifacts = {}, {}, {}
    resolved = json.loads(report.read_text("utf-8"))
    if python_version is not None and resolved["environment"]["python_full_version"] != python_version:
        raise ValueError(f"The resolver ran with a different Python than the reviewed {python_version} runtime.")
    for item in resolved["install"]:
        info = item["download_info"]
        url = urlsplit(info["url"])
        if url.scheme == "file":
            path = Path(url2pathname(url.path))
            if url.netloc or path.parent != wheelhouse or path.name not in candidates:
                raise ValueError("Pip selected a file outside the reviewed wheelhouse.")
            row = candidates[path.name]
        else:
            path, address = apps_pip_index.acquired_wheel(downloads, url)
            filename = path.name
            name, metadata, scripts = _wheel(path, raw_scripts=raw_scripts)
            for requirement in metadata["dependencies"]:
                _gate_requirement(requirement, name)
            row = {"name": name, **metadata, "bindings": scripts,
                   "sha256": apps_artifact.hashed(path), "origin": address}
            dest = wheelhouse / filename
            # A resumed resolution can prefer the remote copy over a previously staged wheel.
            if dest.exists() and apps_artifact.hashed(dest) != row["sha256"]:
                raise ValueError(f"{filename} differs from a reviewed local wheel.")
            if not dest.exists():
                path.rename(dest)
            candidates[filename] = row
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
    stage_parent = python_registry._plain(root, environments.PREVIEW_HOME)
    stage_parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix="preview-", dir=stage_parent))
    try:
        return _preview(root, request, previous, notes, stage)
    finally:
        (stage / "scope").write_text(request["scope"], encoding="utf-8")


def _preview(root, request, previous, notes, stage):
    operation = request["operation"]
    original = None
    found, manual_requested, manual_hashes = {}, set(), {}
    if operation == "takeover":
        folder = environments.absolute_plain(request["original"])
        pip_site = folder
        check_ownership(root, folder)
        runtime, original_runtime = select_retained_runtime(root, folder, request.get("runtime"), stage)
        seal = environment_seal(root, folder, original_runtime)
        packages, bindings, requested, origins = _installed(folder, runtime["identity"]["version"])
        direct, inferred = read_desired_set(packages, requested)
        if request.get("direct"):
            direct = select_installed_roots(packages, request["direct"], excluded=_BOOTSTRAP)
        if inferred or packages.keys() - _reachable(packages, direct.keys() | _BOOTSTRAP):
            notes.append("Some direct packages were inferred. Review the editable direct set and dependency edges.")
        original = {
            "adapter": "pip", "path": str(folder), "seal": seal, "runtime": original_runtime,
            "bindings": bindings,
        }
        notes.append("Installed index origin may be unknown. Wheel identity is reviewed against the configured index.")
        requirements = list(direct.values())
    else:
        pip_site = request.get("pip_site")
        runtime = request["rebuild_runtime"] if operation == "rebuild" else previous["runtime"]
        packages = dict(previous["packages"])
        bindings, origins = {}, {}
        direct = dict(previous["direct"])
        if observed := request.get("observed"):
            _, installed, manual_requested, manual_hashes, _ = observed
            for name, row in installed.items():
                old = packages.get(name)
                if old is None or old["version"] != row["version"]:
                    found[name] = [old["version"] if old else None, row["version"]]
                    packages[name] = row
                    if name in direct:
                        direct[name] = keep_extras(direct[name], f"{name}=={row['version']}")
            lost = previous["packages"].keys() - installed.keys()
            if lost:
                notes.append("The new generation will restore manually removed packages: " + ", ".join(sorted(lost)))
        requirements = request.get("requirements", [])
        if operation == "adopt" and not found:
            raise ValueError("No newly installed packages or versions were found. Preview rollback to undo file edits.")
        if not requirements and operation not in ("adopt", "rebuild"):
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
        spec = requirement.strip()
        if operation == "update":
            spec = keep_extras(direct[name], spec)
        direct[name] = spec
    for name in (found.keys() & manual_requested) - direct.keys() - _BOOTSTRAP:
        direct[name] = f"{name}=={packages[name]['version']}"
    runtime_folder = verify_runtime_seal(root, runtime) if runtime.get("embedded") else _runtime_folder(root, runtime)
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
    release = changes - found.keys() if operation == "update" else set()

    embedded = bool(runtime.get("embedded"))
    online = request.get("index") is None
    if online:
        apps_pip_index.checked_environment()

    for name, (_, version) in sorted(found.items()):
        spec = f"{name}=={version}"
        try:
            try:
                resolve_pip(exe, manager, wheelhouse, [spec], [], candidates, rejected,
                            embedded=embedded, dependencies=False)
            except ValueError:
                if not online:
                    raise
                resolve_pip(exe, manager, wheelhouse, [spec], [], candidates, rejected,
                            embedded=embedded, online=True, pip_site=pip_site, dependencies=False)
        except ValueError as error:
            scope, generation = request["scope"], request["generation"]
            command = None
            if operation != "rebuild":
                try:
                    environments.resolve_entry_point(root, scope, "python")
                except (OSError, ValueError):
                    pass
                else:
                    command = environments.format_command("engram", "apps", "run", f"{scope}:python",
                                                          "--", "-m", "pip", "uninstall", name)
            if command is None:
                command = environments.preview_command(scope, "--rollback", "1" if generation == "original" else generation)
            raise ValueError(f"{spec} was installed by hand and has no usable wheel for the selected Python. "
                             f"{error} Supply a reviewed wheel or run `{command}`, then repeat the preview "
                             "after uninstalling the package or reviewing and applying the rollback.") from error

    def resolve(unpinned, *, use_index=online):
        pins = [f"{name}=={row['version']}" for name, row in sorted(packages.items()) if name not in unpinned]
        specs = sorted(set(direct.values()) | {name for name in packages if name not in direct})
        return resolve_pip(
            exe, manager, wheelhouse, specs, pins, candidates, rejected,
            embedded=embedded, online=use_index, pip_site=pip_site, python_version=runtime["identity"]["version"],
        )

    try:
        if operation == "rebuild":
            try:
                resolved, scripts, artifacts = resolve(release, use_index=False)
            except ValueError:
                if not online:
                    raise
                resolved, scripts, artifacts = resolve(release)
        else:
            resolved, scripts, artifacts = resolve(release)
    except ValueError:
        reachable = _reachable(packages, release)
        if reachable == release:
            raise
        resolved, scripts, artifacts = resolve(reachable - _BOOTSTRAP - found.keys())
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
    for name in found.keys() & manual_hashes.keys():
        if name in artifacts and manual_hashes[name] != artifacts[name]["sha256"]:
            raise ValueError(f"{name} has a direct install without matching reviewed wheel evidence.")
    return {
        "adapter": "pip", "direct": direct, "packages": resolved, "bindings": scripts, "artifacts": artifacts,
        "runtime": runtime, "staged_wheels": str(wheelhouse),
        "index": {"url": apps_pip_index.DEFAULT_URL} if online else {"wheel_directory": str(request["index"])},
        "found_by_hand": found,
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
def retained_wheels(root, generations, versions):
    for row in generations:
        for name, artifact in row["artifacts"].items():
            package = (name, row["packages"][name]["version"])
            if package not in versions:
                continue
            try:
                wheel = python_registry._plain(_inputs_path(root, row["inputs"]), "wheels/" + artifact["file"])
                if apps_artifact.hashed(wheel) == artifact["sha256"]:
                    yield package, wheel
            except (OSError, ValueError):
                continue


# WIRING-EXEMPT: DYNAMIC_ENTRYPOINT reason="Registered by apps_environment_ops for the pip adapter."
def cleanup_packages(folder):
    if os.name == "nt":
        versions = [""]
    else:
        versions = [path.name.removeprefix("python") for path in (folder / "lib").glob("python*")]
    return {(name, row["version"]) for version in versions
            for name, row in _installed(folder, version, verify_launchers=False)[0].items()}


# WIRING-EXEMPT: DYNAMIC_ENTRYPOINT reason="Registered by apps_environment_ops for the pip adapter."
def verify_staged(target, root=None):
    try:
        _checked_wheels(environments.absolute_plain(target["staged_wheels"]), target)
    except (KeyError, OSError) as error:
        raise ValueError("The approved wheels are missing. Create a fresh preview.") from error
    if root is not None:
        runtime = target["runtime"]
        folder = verify_runtime_seal(root, runtime)
        _tools(folder, runtime)


def inputs_match(root, target, ref):
    try:
        folder = _inputs_path(root, ref)
        _checked_wheels(folder / "wheels", target)
    except (KeyError, OSError, ValueError):
        return False
    return True


# WIRING-EXEMPT: DYNAMIC_ENTRYPOINT reason="Registered by apps_environment_ops for the pip adapter."
def verify_inputs(root, target):
    if not inputs_match(root, target, target["inputs"]):
        raise ValueError("Offline replay requires the verified retained wheels. Restore them before rollback.")
    verify_runtime_seal(root, target["runtime"])


# WIRING-EXEMPT: DYNAMIC_ENTRYPOINT reason="Registered by apps_environment_ops for the pip adapter."
def validate_rebuild(root, target, runtime):
    exe, manager = _tools(_runtime_folder(root, runtime), runtime)
    wheels = _inputs_path(root, target["inputs"]) / "wheels"
    pins = [f"{name}=={row['version']}" for name, row in target["packages"].items()]
    if not pins:
        return
    stage_parent = python_registry._plain(root, "data/temp/apps-resolver")
    stage_parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="rebuild-", dir=stage_parent) as stage:
        requirements = Path(stage) / "requirements.txt"
        requirements.write_text("\n".join([*pins, *target["direct"].values()]) + "\n", encoding="utf-8")
        constraints = Path(stage) / "constraints.txt"
        constraints.touch()
        try:
            _pip(exe, manager, [
                "install", "--dry-run", "--ignore-installed", "--only-binary=:all:", "--no-index",
                "--find-links", wheels, "-r", requirements, "-c", constraints,
            ], embedded=True)
        except ValueError as error:
            raise ValueError("The retained wheels cannot reproduce this generation with the current Python. "
                             "Restore the prior runtime or review compatible wheels. " + str(error)) from error


# WIRING-EXEMPT: DYNAMIC_ENTRYPOINT reason="Registered by apps_environment_ops for the pip adapter."
def retain_inputs(destination, root, target):
    destination.mkdir()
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
    runtime = retain_runtime(root, target["runtime"])
    runtime_folder = _runtime_folder(root, runtime)
    exe, manager = _tools(runtime_folder, runtime)
    interpreter = _env_python(folder)
    if os.name == "nt" and len(str(interpreter)) >= 240:
        raise ValueError("The generation path is too long for Windows launchers. Use a shorter installation path.")
    folder.mkdir()
    if runtime.get("embedded"):
        command = provisioner.virtualenv_command(exe, folder, seed=False)
        with tempfile.TemporaryDirectory(prefix="v-", dir=folder.parent) as app_data:
            _run(exe, [*command[1:], "--app-data", app_data], label="Candidate virtualenv creation", embedded=True)
    else:
        _run(exe, ["-m", "venv", "--copies", "--without-pip", folder], label="Candidate virtual environment creation")
    script_names = {item.name.casefold() for item in interpreter.parent.iterdir()}
    for binding in target["bindings"].values():
        filename = binding["name"] + (".exe" if os.name == "nt" else "")
        if filename.casefold() in script_names:
            raise ValueError(f"The entry point {binding['name']} would replace a Python environment file.")
    links = runtime_folder if runtime.get("embedded") else None
    bootstrap_files = {
        name: os.readlink(path) if path.is_symlink() else apps_artifact.hashed(path)
        for name, path, size in environments._tree_members(folder, runtime_links=links)
        if size is not None
    }
    install_reviewed(exe, manager, folder, interpreter, inputs_folder / "wheels", target["artifacts"],
                     embedded=bool(runtime.get("embedded")))
    for name, path, size in environments._tree_members(folder, runtime_links=links):
        if size is not None and name in bootstrap_files:
            actual = os.readlink(path) if path.is_symlink() else apps_artifact.hashed(path)
            if bootstrap_files.pop(name) == actual:
                continue
            raise ValueError(f"A wheel replaced a Python environment file ({name}). Review the approved bindings.")
    if bootstrap_files:
        raise ValueError("A wheel removed Python environment files. Review the approved bindings.")
    installed, bindings, _, _ = _installed(folder, runtime["identity"]["version"])
    if installed != target["packages"] or bindings != target["bindings"]:
        raise ValueError("The installed closure or entry points differ from the approved plan.")
    home, version = _cfg(folder)
    if home != exe.parent or version != runtime["identity"]["version"]:
        raise ValueError("The candidate virtual environment points to a different Python runtime.")
    keep = ("adapter", "direct", "packages", "bindings", "artifacts")
    return {key: target[key] for key in keep} | {
        "seal": environment_seal(root, folder, runtime), "runtime": runtime,
    }


# WIRING-EXEMPT: DYNAMIC_ENTRYPOINT reason="Registered by apps_environment_ops for the pip adapter."
def resolve_entry_point(folder, row, entry, *, launcher_only=False):
    python = _env_python(folder)
    if not python.is_file():
        raise ValueError("The selected Python executable is missing.")
    if entry.casefold() == "python":
        return python, ["-I"]
    binding = row["bindings"].get(entry.casefold())
    if not binding:
        entries = ", ".join(sorted({"python", *row["bindings"]}))
        raise ValueError(f"Choose an entry point from the selected environment: {entries}.")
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
    return python, ["-I", "-c", _LAUNCH, binding["module"], binding["attribute"], binding["name"]]
