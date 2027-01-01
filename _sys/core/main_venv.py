"""Approve in-place package changes to the provisioner's fixed virtualenv."""

from collections import defaultdict
import csv
from importlib import machinery, metadata
import importlib.util
import json
import ntpath
import os
from pathlib import Path
import re
import shutil
import tempfile
import zipfile

from core import (
    apps_artifact, apps_environment_ops as environments, apps_pip, apps_pip_index,
    apps_pip_runtime as pip_runtime, apps_plan, apps_store, env_ops, file_exchange,
    provisioner, python_registry, venv_manager,
)


SCOPE = "main"
RECORD = "data/state/main-venv.json"
INPUTS = "data/state/main-venv-inputs"
_GENERATED_METADATA = {"RECORD", "REQUESTED", "INSTALLER", "direct_url.json"}


def folder(root):
    return provisioner.venv_python_exe(root).parents[1]


def _adopted(root):
    try:
        python_registry._plain(root, RECORD).lstat()
    except FileNotFoundError:
        return False
    return True


def require_legacy(root):
    if _adopted(root):
        command = environments.preview_command(SCOPE)
        raise ValueError(f"The main environment is adopted. Legacy maintenance cannot write to it. "
                         f"Review package changes with {command}")


def _read(root):
    path = python_registry._plain(root, RECORD)
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None, None
    record = json.loads(data)
    if not isinstance(record, dict) or record.get("schema") != 1 or not isinstance(record.get("current"), dict):
        raise ValueError("The main environment record cannot be read. Preserve it and inspect its schema.")
    return data, record


def _declarations(root):
    path = python_registry._plain(root, "defaults/requirements-runtime.txt")
    pins = provisioner.runtime_pins(path)
    return {"sha256": apps_artifact.hashed(path),
            "requirements": {name: pins[name] for name, _ in provisioner.BASELINE_PACKAGES}}


def _runtime(root):
    from pip._vendor.packaging.tags import sys_tags

    live = folder(root)
    python_registry._plain(live, "pyvenv.cfg")
    if not provisioner.venv_python_exe(root).is_file():
        raise ValueError("The main Python launcher is missing. Run engram doctor for interpreter findings.")
    home, version = pip_runtime._cfg(live)
    runtime = pip_runtime._embedded_runtime(root)
    if home != provisioner.portable_python_exe(root).parent or version != runtime["identity"]["version"]:
        raise ValueError(f"Main uses Python {version} at a different runtime than the installed base "
                         f"Python {runtime['identity']['version']}. Repair the interpreter first.")
    exe, manager = pip_runtime._tools(home, runtime)
    tags = [str(tag) for tag in sys_tags()]
    return runtime["identity"] | {"tags": tags, "sha256": runtime["seal"]["digest"]}, exe, manager


def _relative_record_path(stage, site, name):
    if not name or ntpath.splitdrive(name)[0] or name.startswith(("/", "\\")):
        raise ValueError(f"Unsafe RECORD path: {name}")
    if os.name == "nt":
        name = name.replace("\\", "/")
    absolute = Path(os.path.abspath(site / name))
    if not absolute.is_relative_to(stage) or absolute == stage:
        raise ValueError(f"RECORD path leaves the environment: {name}")
    path = absolute.relative_to(stage).as_posix()
    apps_artifact.parts(path)
    return path


def _cached_source(path):
    if path.suffix != ".pyc" or path.parent.name != "__pycache__":
        return None
    try:
        return Path(importlib.util.source_from_cache(str(path))).as_posix()
    except ValueError:
        return None


def _launcher(path, target, *, gui=False):
    if path.suffix.lower() == ".exe":
        interpreter = venv_manager.launcher_embedded_path(path)
    else:
        with path.open("rb") as stream:
            first = stream.readline(4096)
        if not first.startswith(b"#!"):
            return None
        interpreter = first[2:].decode("utf-8", errors="replace").strip().strip('"')
        if not (interpreter.startswith("python") or
                re.search(r"[/\\]pythonw?(?:\.exe)?$", interpreter, re.IGNORECASE)):
            return None
        gui = interpreter.lower().endswith(("pythonw.exe", "pythonw")) or gui
    expected = target.with_name("pythonw.exe") if gui and os.name == "nt" else target
    if not interpreter or os.path.normcase(interpreter) != os.path.normcase(str(expected)):
        raise ValueError(f"Launcher {path.name} must point to {expected}.")
    if not expected.is_file():
        raise ValueError(f"Launcher {path.name} requires {expected}.")
    return str(expected)


def _record_rows(record, name, *, errors="strict"):
    try:
        with record.open(encoding="utf-8", errors=errors, newline="") as stream:
            yield from csv.reader(stream, strict=True)
    except (OSError, UnicodeError, csv.Error) as error:
        raise ValueError(f"{name} has an unreadable ownership RECORD at {record}.") from error


def _claim(owners, path, name):
    prior = owners.setdefault(path.casefold(), name)
    if prior != name:
        raise ValueError(f"{path} is claimed by both {prior} and {name}.")


def _claim_packages(owners, revision):
    for name, package in revision.get("packages", {}).items():
        for path in package["files"]:
            _claim(owners, path, name)


def _check_claims(root, site, files, revision):
    owners, records = {}, {}
    _claim_packages(owners, revision)
    for relative in sorted(files):
        if not relative.casefold().endswith(".dist-info/record"):
            continue
        record = root / relative
        if record.parent.parent != site:
            continue
        name = apps_pip._name(record.parent.stem.rpartition("-")[0])
        for row in _record_rows(record, name, errors="replace"):
            if not row:
                continue
            try:
                path = _relative_record_path(root, site, row[0])
            except ValueError:
                continue  # An invalid path cannot identify a file inside Main.
            if Path(path).name == "__pycache__" and not any(row[1:]):
                continue
            prior = records.setdefault(path.casefold(), record.parent.name)
            if prior != record.parent.name and owners.get(path.casefold()) == name:
                raise ValueError(f"{path} is claimed by both {prior} and {record.parent.name}.")
            _claim(owners, path, name)
    return owners


def _inventory(stage, target, version, *, base=None, damaged=None, recorded=None, claims=None):
    site = pip_runtime._site(stage, version)
    executable = pip_runtime._env_python(target)
    entries = {}
    metadata_members = defaultdict(set)
    files, links, spellings = {}, {}, {}
    for relative, path, size in environments._tree_members(stage, runtime_links=base, include_bytecode=True):
        key = relative.casefold()
        if key in spellings:
            raise ValueError(f"Windows path collision: {spellings[key]} and {relative}")
        spellings[key] = relative
        apps_artifact.parts(relative)
        if size is not None:
            if path.is_symlink():
                links[relative] = os.readlink(path)
            else:
                files[relative] = apps_artifact.hashed(path)
                if path.is_relative_to(site) and path.suffix != ".pyc":
                    first = path.relative_to(site).parts[0]
                    metadata_members[site / first].add(relative)
    if recorded is not None:
        live_claims = _check_claims(stage, site, files, recorded)
        if claims is not None:
            claims.update(live_claims)
    scripts = pip_runtime._env_python(stage).parent.relative_to(stage)
    reserved = {"pyvenv.cfg", (scripts / executable.name).as_posix().casefold(),
                (scripts / "pythonw.exe").as_posix().casefold()}

    def ownership(entry, name):
        record = entry / "RECORD"
        record_relative = record.relative_to(stage).as_posix()
        owned = {}
        for row in _record_rows(record, name):
            if len(row) != 3:
                raise ValueError(f"{name} has an unenumerable RECORD.")
            relative = _relative_record_path(stage, site, row[0])
            cache_path = Path(relative)
            if cache_path.suffix == ".pyc" or cache_path.name == "__pycache__" and not any(row[1:]):
                continue
            key = relative.casefold()
            if key in reserved or relative in owned or relative not in files:
                raise ValueError(f"{name} has a missing, unsafe or multiply owned RECORD path: {relative}")
            owned[relative] = files[relative]
        if record_relative not in owned or metadata_members[entry] - owned.keys():
            raise ValueError(f"{name} cannot account for its distribution metadata in RECORD.")
        return owned

    packages, bindings, _, origins = apps_pip._installed(stage, version, verify_launchers=False,
                                                        locations=entries, damaged=damaged, ownership=ownership)
    editable = sorted(name for name, origin in origins.items() if origin.get("dir_info", {}).get("editable"))
    if editable:
        raise ValueError("Editable installs have files outside the environment: " + ", ".join(editable))
    named_launchers = {binding["name"] + (".exe" if os.name == "nt" else ""): binding
                       for binding in bindings.values()}
    owner = {}
    for name, package in packages.items():
        owned = package["files"]
        for relative in owned:
            key = relative.casefold()
            if key in owner:
                raise ValueError(f"{name} has a missing, unsafe or multiply owned RECORD path: {relative}")
            owner[key] = name
        package["metadata"] = entries[name].relative_to(stage).as_posix()
        package["compiled"] = any(Path(path).suffix.lower() in {".pyd", ".dll", ".so", ".dylib"}
                                  for path in owned)
        package["launchers"] = {}
        for relative in owned:
            path = Path(relative)
            if path.parent != scripts:
                continue
            binding = named_launchers.get(path.name)
            if binding and binding["package"] != name:
                raise ValueError(f"{name} owns another package's launcher: {relative}")
            if binding or path.suffix.lower() != ".exe":
                interpreter = _launcher(stage / path, executable,
                                        gui=bool(binding and binding["kind"] == "gui_scripts"))
                if interpreter:
                    package["launchers"][relative] = interpreter
    for filename, binding in named_launchers.items():
        path = (scripts / filename).as_posix()
        if path not in packages[binding["package"]]["launchers"]:
            raise ValueError(f"{binding['package']} has no owned launcher for {binding['name']}.")
    cache = {path: checksum for path, checksum in files.items()
             if (source := _cached_source(Path(path))) and source.casefold() in owner}
    scaffold = {path: checksum for path, checksum in files.items()
                if path.casefold() not in owner and path not in cache}
    return {"packages": packages, "bindings": bindings, "scaffold": scaffold, "links": links}, cache


def _observe(root, identity, damaged=None, *, recorded=None, claims=None):
    return _inventory(folder(root), folder(root), identity["version"],
                      base=provisioner.portable_python_exe(root).parent,
                      damaged=set() if damaged is None else damaged, recorded=recorded, claims=claims)


def _blob(root, checksum):
    if not re.fullmatch(r"[a-f0-9]{64}", checksum):
        raise ValueError("Invalid main environment input hash.")
    return python_registry._plain(root, f"{INPUTS}/files/{checksum}")


def _wheel_input(root, artifact):
    checksum = artifact["sha256"]
    _blob(root, checksum)
    filename = artifact["file"]
    if len(apps_artifact.parts(filename)) != 1 or not filename.endswith(".whl"):
        raise ValueError("Invalid retained wheel name.")
    return python_registry._plain(root, f"{INPUTS}/wheels/{checksum}/{filename}")


def _verified(path, checksum):
    if file_exchange.digest(path) != checksum:
        raise ValueError(f"Missing or changed approved input: {path}")
    return path


def _retain(source, destination, checksum, work):
    if destination.exists():
        _verified(destination, checksum)
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    prepared = work / "retained-input"
    file_exchange._copy(source, prepared, checksum)
    prepared.rename(destination)
    file_exchange._sync_dir(destination.parent)


def _payload(package):
    generated = {package["metadata"] + "/" + name for name in _GENERATED_METADATA}
    return {path: checksum for path, checksum in package["files"].items() if path not in generated}


def _launcher_payload(path):
    # Distlib appends one ZIP member to its launcher and timestamps the ZIP at install time.
    with path.open("rb") as stream, zipfile.ZipFile(stream) as archive:
        info, = archive.infolist()
        if info.filename != "__main__.py" or archive.comment:
            raise ValueError("Unexpected generated launcher archive.")
        script = archive.read(info)
        stream.seek(0)
        return stream.read(info.header_offset), script


def _same_payload(live, staged, installed, replayed):
    old, new = _payload(installed), _payload(replayed)
    if old.keys() != new.keys() or installed["launchers"] != replayed["launchers"]:
        return False
    for path in old:
        if old[path] == new[path]:
            continue
        if not path.endswith(".exe") or path not in replayed["launchers"]:
            return False
        try:
            if _launcher_payload(live / path) != _launcher_payload(staged / path):
                return False
        except (OSError, ValueError, zipfile.BadZipFile):
            return False
    return True


def _compatible(filename, tags):
    parts = filename.removesuffix(".whl").rsplit("-", 3)
    if len(parts) != 4:
        return False
    _, python, abi, platform = parts
    return any(f"{py}-{binary}-{os_tag}" in tags for py in python.split(".")
               for binary in abi.split(".") for os_tag in platform.split("."))


def _match_wheels(current, stage, live, identity, exe, manager, wheelhouse, candidates, previous):
    tags = set(identity["tags"])
    pending = {}
    for name, row in current["packages"].items():
        old = previous.get(name, {})
        if old.get("artifact", {}).get("file") and {key: value for key, value in old.items() if key != "artifact"} == row:
            row["artifact"] = old["artifact"]
            continue
        row["artifact"] = {"unknown": True, "kept": "files"}
        pending[name] = []
    for filename, candidate in sorted(candidates.items()):
        name = candidate["name"]
        if (name in pending and candidate["version"] == current["packages"][name]["version"]
                and _compatible(filename, tags)):
            pending[name].append({"file": filename, "sha256": candidate["sha256"]})
    while batch := {name: choices.pop(0) for name, choices in pending.items() if choices}:
        # Install separately on a collision so every candidate is compared to its own payload.
        with tempfile.TemporaryDirectory(prefix="m-", dir=stage) as scratch:
            batch_folder = Path(scratch) / "b"
            try:
                replayed = _stage_packages(batch_folder, live, identity, exe, manager, wheelhouse, batch)
                locations = dict.fromkeys(replayed, batch_folder)
            except (OSError, ValueError):
                replayed = {}
                locations = {}
                for name, candidate in batch.items():
                    location = Path(scratch) / name
                    try:
                        replayed.update(_stage_packages(location, live, identity, exe, manager, wheelhouse, {name: candidate}))
                    except (OSError, ValueError):
                        continue
                    locations[name] = location
            for name, observed in replayed.items():
                row = current["packages"][name]
                if _same_payload(live, locations[name], row, observed):
                    row["artifact"] = batch[name]
                    del pending[name]


def _stage_packages(destination, live, identity, exe, manager, wheelhouse, artifacts):
    destination.mkdir()
    if not artifacts:
        return {}
    apps_pip.install_reviewed(exe, manager, destination, pip_runtime._env_python(live), wheelhouse,
                              artifacts, embedded=True)
    observed, _ = _inventory(destination, live, identity["version"])
    if observed["scaffold"] or set(observed["packages"]) != artifacts.keys():
        raise ValueError("Wheel replay produced unowned files or missing distributions.")
    return observed["packages"]


def _files(revision):
    return {path: checksum for package in revision["packages"].values()
            for path, checksum in package["files"].items()}


def _affected_cache(before, after, cache, claims=None):
    affected = {}
    for path, checksum in cache.items():
        source = _cached_source(Path(path))
        if source in before and before[source] != after.get(source):
            if claims is not None:
                _claim(claims, path, claims[source.casefold()])
            affected[path] = checksum
    return affected


def _paths(live, current, target, cache, claims, prepared):
    before, after = _files(current), _files(target)
    unchanged = {path for path in before.keys() & after.keys() if before[path] == after[path]}
    before.update(_affected_cache(before, after, cache, claims))
    blocked = current["scaffold"].keys() | current["links"].keys()
    by_case = {path.casefold(): path for path in blocked}
    proposed = {path.casefold(): path for path in after}
    for path in blocked:
        for parent in Path(path).parents:
            if claimed := proposed.get(parent.as_posix().casefold()):
                raise ValueError(f"File and directory conflict: {claimed} and {path}.")
    for path in after:
        for parent in (Path(path), *Path(path).parents):
            if prior := by_case.get(parent.as_posix().casefold()):
                raise ValueError(f"Unowned file {prior} conflicts with package path {path}.")
    changes = [
        file_exchange.Change(path=live / path, before=before.get(path), after=after.get(path),
                             prepared=prepared(path, after[path]) if path in after else None)
        for path in sorted((before.keys() | after.keys()) - unchanged)
    ]
    file_exchange.validate_paths(live, [change.path for change in changes])
    return changes


def _pins(observed, previous, declarations, notes, *, action, request, older):
    direct = dict(previous.get("direct", {}))
    found = {}
    old_packages = previous.get("packages", {})
    for name, package in observed["packages"].items():
        version = package["version"]
        old = old_packages.get(name, {}).get("version")
        if previous:
            if old != version:
                found[name] = [old, version]
            elif package["files"] != old_packages[name]["files"]:
                notes.append(f"Found changed files in installed {name} {version}.")
        if (name not in declarations["requirements"] and name not in direct) or name in found and name in direct:
            direct[name] = apps_pip.keep_extras(direct.get(name, ""), f"{name}=={version}")
        if action in {"adopt", "reconcile"} and name in found and old is not None and name not in direct:
            direct[name] = f"{name}=={version}"
    for name in direct.keys() - observed["packages"].keys():
        notes.append(f"{direct[name]} is recorded but missing from the live environment.")
    if selected := request.get("direct"):
        direct.update(apps_pip.select_installed_roots(observed["packages"], selected))
    if action == "adopt":
        direct = {name: spec for name, spec in direct.items() if name in observed["packages"]}

    target = dict(older["direct"]) if older else direct.copy()
    edited, removed = set(), set()
    for spec in request.get("requirements", []):
        name = apps_pip._gate_requirement(spec, "Package request")
        if name in edited or name in removed:
            raise ValueError(f"{name} appears more than once in the request.")
        if action == "remove":
            if name not in observed["packages"] or not apps_pip._NAME.fullmatch(spec.strip()):
                raise ValueError(f"Name an installed distribution to remove: {spec}")
            if name in declarations["requirements"] or name == "pip":
                raise ValueError(f"{name} is required by the provisioner and cannot be removed.")
            target.pop(name, None)
            removed.add(name)
        else:
            if action == "add" and name in observed["packages"]:
                raise ValueError(f"{name} is installed. Use --update to change or pin it.")
            if action == "update" and name not in observed["packages"]:
                raise ValueError(f"{name} is missing. Use --add to install it.")
            target[name] = apps_pip.keep_extras(target.get(name, ""), spec.strip())
            edited.add(name)
    return direct, found, target, edited, removed


def _declared_roots(requirements, direct):
    return {name: requirements[name] for name in requirements.keys() - direct.keys()}


def _carry_wheels(root, wheelhouse, candidates, revisions):
    for revision in revisions:
        if not revision:
            continue
        for name, package in revision["packages"].items():
            artifact = package["artifact"]
            if "file" not in artifact:
                continue
            filename = artifact["file"]
            source = _verified(_wheel_input(root, artifact), artifact["sha256"])
            if filename in candidates:
                if candidates[filename]["sha256"] != artifact["sha256"]:
                    raise ValueError(f"{filename} differs from the retained wheel for {name}. "
                                     "Use a different version or omit the conflicting wheel.")
                continue
            shutil.copyfile(source, wheelhouse / filename)
            _, metadata, bindings = apps_pip._wheel(wheelhouse / filename, raw_scripts=True)
            candidates[filename] = metadata | artifact | {
                "name": name, "bindings": bindings, "origin": source.as_uri(),
            }


def _resolver_metadata(live, stage, observed, candidates, wheelhouse, removed):
    """Give pip metadata for retained versions without letting it install their stand-ins."""
    inputs = stage / "resolve" / "wheels"
    inputs.mkdir(parents=True)
    kept = {name for name, row in observed["packages"].items()
            if row["artifact"].get("unknown") and name not in removed}
    synthetic = {}
    available = {}
    for filename, row in candidates.items():
        if row["name"] in kept and row["version"] == observed["packages"][row["name"]]["version"]:
            continue
        try:
            os.link(wheelhouse / filename, inputs / filename)
        except OSError:
            shutil.copyfile(wheelhouse / filename, inputs / filename)
        available[filename] = row
    for name in sorted(kept):
        row = observed["packages"][name]
        distribution = name.replace("-", "_")
        version = row["version"]
        filename = f"{distribution}-{version}-py3-none-any.whl"
        info = f"{distribution}-{version}.dist-info"
        for dependency in row["dependencies"]:
            apps_pip._gate_requirement(dependency, name)
        with zipfile.ZipFile(inputs / filename, "w") as archive:
            archive.write(live / row["metadata"] / "METADATA", info + "/METADATA")
            archive.writestr(info + "/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
            archive.writestr(info + "/RECORD", info + "/RECORD,,\n")
        checksum = apps_artifact.hashed(inputs / filename)
        synthetic[name] = checksum
        available[filename] = {"name": name, "version": version, "dependencies": row["dependencies"],
                               "bindings": {key: value for key, value in observed["bindings"].items()
                                            if value["package"] == name},
                               "origin": None, "sha256": checksum}
    return inputs, available, synthetic


def _resolve(root, stage, observed, direct, declarations, request, exe, manager, wheelhouse, candidates, rejected,
             *, edited, removed, older, changed):
    installed = observed["packages"]
    declared = _declared_roots(declarations["requirements"], direct) if changed is None else changed
    if changed is not None:
        edited.update(declared)
    restore = {}
    if older:
        removed = installed.keys() - older["packages"].keys() - declarations["requirements"].keys() - {"pip"}
        restore = {name: f"{name}=={row['version']}" for name, row in older["packages"].items()
                   if name not in declared}
        edited.update(restore)
    live = folder(root)
    inputs, available, synthetic = _resolver_metadata(live, stage, observed, candidates, wheelhouse, removed)
    roots = declared | restore | direct
    requested = sorted(set(roots.values()) | (installed.keys() - roots.keys() - removed))
    online = request.get("index") is None

    def resolve(released):
        constraints = [f"{name}=={row['version']}" for name, row in sorted(installed.items())
                       if name not in released and name not in removed
                       and name not in declared]
        constraints.extend(restore[name] for name in sorted(restore.keys() & direct.keys()))
        return apps_pip.resolve_pip(exe, manager, inputs, requested, constraints, available, rejected,
                                    embedded=True, online=online, pip_site=live, raw_scripts=True)

    if online:
        apps_pip_index.checked_environment()
    try:
        packages, bindings, artifacts = resolve(edited)
    except ValueError:
        release = apps_pip._reachable(installed, edited) - direct.keys()
        if not release - edited:
            raise
        packages, bindings, artifacts = resolve(edited | release)
    if still_needed := removed & packages.keys():
        reasons = ", ".join(f"{name} required by {', '.join(sorted(parent for parent, row in packages.items() if any(apps_pip._requirement_name(dep) == name for dep in row['dependencies']))) or 'the selected closure'}"
                            for name in sorted(still_needed))
        raise ValueError(f"Cannot remove {reasons}.")
    retained, install = {}, {}
    for name, artifact in artifacts.items():
        old = installed.get(name)
        if artifact["sha256"] == synthetic.get(name) or (
            old and old["artifact"].get("sha256") == artifact["sha256"]
        ):
            retained[name] = old
        else:
            raw = inputs / artifact["file"]
            destination = wheelhouse / raw.name
            if destination.exists():
                _verified(destination, artifact["sha256"])
            else:
                shutil.copyfile(raw, destination)
            install[name] = {key: artifact[key] for key in ("file", "sha256")}
    return packages, bindings, retained, install, removed


def _project(preserved, installed, bindings, selected, install):
    result = preserved | {name: row | {"artifact": install[name]} for name, row in installed.items()}
    actual = {name: {key: row[key] for key in ("version", "dependencies")} for name, row in result.items()}
    if actual != selected:
        raise ValueError("The prepared packages differ from the resolved closure.")
    paths = {}
    for name, row in result.items():
        for path in row["files"]:
            key = path.casefold()
            if key in paths:
                raise ValueError(f"{name} would replace {paths[key]} at {path}.")
            paths[key] = f"{name} ({path})"
    return {"packages": result, "bindings": bindings}


def _verify_closure(target):
    from pip._vendor.packaging.requirements import Requirement

    packages = target["packages"]
    extras = {name: set(Requirement(spec).extras) for name, spec in target["direct"].items() if name in packages}
    checked = set()
    while remaining := {(name, extra) for name in packages for extra in extras.get(name, set()) | {""}} - checked:
        for name, extra in sorted(remaining):
            checked.add((name, extra))
            for text in packages[name]["dependencies"]:
                requirement = Requirement(text)
                if requirement.marker and not requirement.marker.evaluate({"extra": extra}):
                    continue
                dependency = apps_pip._name(requirement.name)
                installed = packages.get(dependency, {}).get("version")
                if not installed or not requirement.specifier.contains(installed, prereleases=True):
                    raise ValueError(f"{name} requires {requirement.name}{requirement.specifier}, "
                                     f"found {installed or 'missing'}.")
                extras.setdefault(dependency, set()).update(requirement.extras)


def _verify_removals(live, version, current, target, changes):
    removed = current["packages"].keys() - target["packages"].keys()
    if not removed:
        return
    site = pip_runtime._site(live, version)
    metadata.MetadataPathFinder().invalidate_caches()
    for name in sorted(removed):
        if next(metadata.distributions(name=name, path=[str(site)]), None) is not None:
            raise ValueError(f"{name} is still discoverable through Python distribution metadata.")

    owned = {live / path for name in removed for path in current["packages"][name]["files"]}
    paths = {change.path for change in changes
             if change.after is None and change.path in owned and change.path.is_relative_to(site)}
    names = set()
    for path in paths:
        first, *rest = path.relative_to(site).parts
        if not rest:
            first = next((first[:-len(suffix)] for suffix in machinery.all_suffixes() if first.endswith(suffix)), "")
        if first.isidentifier() and first != "__pycache__":
            names.add(first)
    # A shared namespace or another distribution's module can legitimately remain.
    normalized = {os.path.normcase(str(path)) for path in paths}
    for name, spec in pip_runtime.site_specs(site, sorted(names)).items():
        if spec is None:
            continue
        if spec.origin is not None and os.path.normcase(spec.origin) not in normalized:
            continue
        if spec.origin is None and any(any(Path(path).iterdir()) for path in spec.submodule_search_locations or ()):
            continue
        raise ValueError(f"{name} is still discoverable through Python import lookup.")


def _previous(root, record, current, identity, declarations):
    revision = record and record.get("previous")
    if revision is None:
        raise ValueError("There is no previous main revision to undo to.")
    if revision["python"] != identity:
        old_version = revision["python"]["version"]
        command = environments.preview_command(SCOPE, "--restore-previous")
        raise ValueError(f"Undo requires Python {old_version}. Main uses Python {identity['version']}. "
                         f"Review the previous package set for this Python with {command}")
    if revision["declarations"] != declarations:
        raise ValueError("Provisioner declarations changed since the previous revision. "
                         "Review the previous package set against the current declarations with "
                         + environments.preview_command(SCOPE, "--restore-previous"))
    for path, checksum in _files(revision).items():
        try:
            _verified(_blob(root, checksum), checksum)
        except ValueError as error:
            raise ValueError(f"Cannot undo {path}: {error}") from error
    for package in revision["packages"].values():
        artifact = package["artifact"]
        if "file" in artifact:
            _verified(_wheel_input(root, artifact), artifact["sha256"])
    return revision | {"scaffold": current["scaffold"], "links": current["links"]}


def _check_pending(root):
    if active := env_ops.active_journal(root):
        raise ValueError(f"An environment operation is unfinished. Run {env_ops.recovery_command(active, root)}.")


def _check_drift(actual, expected, before, *, adopted):
    if apps_plan.digest(actual) != expected:
        prior = _installed_image(before)
        packages = prior["packages"].keys() | actual["packages"].keys()
        changed = [name for name in sorted(packages) if prior["packages"].get(name) != actual["packages"].get(name)]
        for group in ("scaffold", "links"):
            paths = prior[group].keys() | actual[group].keys()
            changed.extend(path for path in sorted(paths) if prior[group].get(path) != actual[group].get(path))
        differences = ", ".join(changed[:10]) + (f" and {len(changed) - 10} more" if len(changed) > 10 else "")
        action = "--adopt" if adopted else "--takeover"
        raise apps_store.Stale(f"Main files changed since preview: {differences or 'inventory evidence'}. "
                               "Review the live environment with " + environments.preview_command(SCOPE, action))


def _installed_image(revision):
    return {key: revision[key] for key in ("bindings", "scaffold", "links")} | {
        "packages": {
            name: {key: value for key, value in row.items() if key != "artifact"}
            for name, row in revision["packages"].items()
        },
    }


def preview(root, request, body):
    _check_pending(root)
    raw, record = _read(root)
    previous = record["current"] if record else {}
    action = request["operation"]
    if action in {"repair", "reinstall"}:
        if not previous:
            raise ValueError("Take over Main before repairing owned package files.")
        return _preview_repair(root, request, body, raw, previous)
    if action == "auto" and not previous:
        action = body["operation"] = "takeover"
    if action == "takeover" and previous:
        raise ValueError("Main is already adopted. Review manual changes with "
                         + environments.preview_command(SCOPE, "--adopt"))
    if action not in {"auto", "takeover", "adopt", "add", "update", "remove", "rollback", "restore_previous"}:
        raise ValueError("Use main preview to take over, adopt, add, update, remove or undo.")
    if not previous and action != "takeover":
        raise ValueError("Adopt the main environment first with " + environments.preview_command(SCOPE, "--takeover"))
    identity, exe, manager = _runtime(root)
    declarations = _declarations(root)
    old_requirements = previous.get("declarations", {}).get("requirements", {})
    requirements = declarations["requirements"]
    changed = {name for name in requirements.keys() | old_requirements.keys()
               if requirements.get(name) != old_requirements.get(name)}
    if action == "auto":
        action = body["operation"] = "reconcile" if changed else "adopt"
    damaged = set()
    claims = {}
    observed, cache = _observe(root, identity, damaged, recorded=previous, claims=claims)
    notes = body["notes"]
    if damaged:
        notes.append("Damaged distributions, keep unowned bytes: " + ", ".join(sorted(damaged)) + ".")
    older = record.get("previous") if action == "restore_previous" else None
    if action == "restore_previous" and not older:
        raise ValueError("There is no previous main revision.")
    direct, found, target_pins, edited, removed = _pins(
        observed, previous, declarations, notes, action=action, request=request, older=older)
    body.update(before=file_exchange._hash(raw), observations={"main": apps_plan.digest(observed)},
                previous=bool(record and record.get("previous")))
    stage_parent = python_registry._plain(root, environments.PREVIEW_HOME)
    stage_parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix="preview-", dir=stage_parent))
    (stage / "scope").write_text(SCOPE, encoding="utf-8")
    bundled = Path(manager) / "virtualenv/seed/wheels/embed"
    wheels = [] if action == "rollback" else sorted(bundled.glob("*.whl"))
    wheelhouse, candidates, rejected = apps_pip._stage_index(
        request.get("index"), stage, manager, [*request.get("wheels", []), *wheels], raw_scripts=True,
    )
    if action != "rollback":
        _carry_wheels(root, wheelhouse, candidates, (previous, record.get("previous") if record else None))
    _match_wheels(observed, stage, folder(root), identity, exe, manager, wheelhouse, candidates,
                  previous.get("packages", {}))
    current = observed | {"python": identity, "declarations": declarations, "direct": direct}
    baseline = current if action == "takeover" else previous
    if action == "rollback":
        target = _previous(root, record, current, identity, declarations)
    elif action in {"takeover", "adopt"}:
        target = current
        if action == "adopt" and changed:
            target = current | {"declarations": previous["declarations"]}
            notes.append("Provisioner changes remain available with " + environments.preview_command(SCOPE))
        for name, declaration in declarations["requirements"].items():
            version = observed["packages"].get(name, {}).get("version")
            if version != declaration.split("==")[1]:
                notes.append(f"Provisioner declares {declaration}; installed {name} is {version or 'absent'}.")
        notes.append("Record the observed environment without writing to it.")
    else:
        selected = None
        if action == "reconcile":
            selected = _declared_roots({name: requirements[name] for name in changed & requirements.keys()}, target_pins)
            for name in sorted(changed):
                before = old_requirements.get(name, "undeclared")
                after = requirements.get(name, "undeclared")
                pinned = f" Keeping user requirement {direct[name]}." if name in direct else ""
                notes.append(f"Provisioner declaration for {name} changed from {before} to {after}.{pinned}")
        target = current
        if selected is None or selected:
            packages, bindings, preserved, install, removed = _resolve(
                root, stage, observed, target_pins, declarations, request, exe, manager, wheelhouse, candidates, rejected,
                edited=edited, removed=removed, older=older, changed=selected,
            )
            staged = _stage_packages(stage / "staged", folder(root), identity, exe, manager, wheelhouse, install)
            target = current | _project(preserved, staged, bindings, packages, install) | {"direct": target_pins}
    _verify_closure(target)
    _claim_packages(claims, target)
    _paths(folder(root), current, target, cache, claims, lambda path, checksum: None)
    _check_pending(root)
    if _read(root)[0] != raw:
        raise apps_store.Stale("The main record changed during preview. Create a fresh preview.")
    unknown = [name for name, row in target["packages"].items() if row["artifact"].get("unknown")]
    if unknown:
        notes.append("Unknown wheel, keep exact installed bytes: " + ", ".join(sorted(unknown)) + ".")
    unknown_pyc = sorted(path for path in observed["scaffold"] if Path(path).suffix == ".pyc")
    if unknown_pyc:
        notes.append("Preserve unowned bytecode: " + ", ".join(unknown_pyc) + ".")
    observation = (None, observed["packages"], None, None, observed["bindings"])
    body.update(environments._review_transition(observation, baseline, target,
                                                 rollback="previous" if action == "rollback" else None,
                                                 approved_removals=removed))
    if action == "adopt":
        body["removed"].update({name: "removed by hand" for name in sorted(
            previous["packages"].keys() - observed["packages"].keys()
        )})
    prior = (None if not record else previous if action == "adopt" else current)
    if action == "rollback":
        prior = current
    body.update(main_before=current, target=target | {"found_by_hand": found}, main_previous=prior,
                main_stage=stage.name)


def apply(root, body, *, crash_after=None):
    from core import env_lock

    op_id = env_ops.new_op_id(env_ops.FILE_EXCHANGE_KIND)
    try:
        with env_lock.guard(root, op_id, settle_exchange=False) as held:
            return _apply_locked(root, body, held, crash_after=crash_after)
    except env_lock.EnvLockBusy as exc:
        return {"status": "failed", "operation": env_ops.FILE_EXCHANGE_KIND, "op_id": op_id,
                "phase": None, "detail": str(exc), "failed_step": None, "exit_code": 11}


def _check_approval(root, body):
    raw, record = _read(root)
    if file_exchange._hash(raw) != body["before"]:
        raise apps_store.Stale("The main record changed. Create a fresh preview.")
    current = body["main_before"]
    if _declarations(root) != current["declarations"]:
        raise apps_store.Stale("Main provisioner declarations changed. Create a fresh preview.")
    identity = current["python"]
    if _runtime(root)[0] != identity:
        raise apps_store.Stale("Main Python runtime changed. Create a fresh preview.")
    claims = {}
    observed, cache = _observe(root, identity, recorded=record["current"] if record else {}, claims=claims)
    _claim_packages(claims, body["target"])
    _check_drift(observed, body["observations"][SCOPE], current, adopted=raw is not None)
    if _installed_image(current) != observed:
        raise ValueError("Main before-image does not match the approved live inventory.")
    return raw, cache, claims


def _apply_locked(root, body, held, *, crash_after=None):
    from core import env_lock

    _check_pending(root)
    if body["operation"] in {"repair", "reinstall"}:
        return _apply_repair(root, body, held, crash_after)
    raw, cache, claims = _check_approval(root, body)
    live = folder(root)
    current, prior = body["main_before"], body["main_previous"]
    target = {key: value for key, value in body["target"].items() if key != "found_by_hand"}
    if not re.fullmatch(r"preview-[a-z0-9_]{8}", body["main_stage"]):
        raise ValueError("Invalid main preview folder.")
    stage = python_registry._plain(root, f"{environments.PREVIEW_HOME}/{body['main_stage']}")
    identity = current["python"]
    live_files = _files(current)
    target_files = _files(target)

    def prepared(path, checksum):
        staged = python_registry._plain(stage, f"staged/{path}")
        if staged.is_file() and file_exchange.digest(staged) == checksum:
            return staged
        return _verified(_blob(root, checksum), checksum)

    changes = _paths(live, current, target, cache, claims, prepared)
    record_path = python_registry._plain(root, RECORD)
    after = json.dumps({"schema": 1, "current": target, "previous": prior},
                       ensure_ascii=True, sort_keys=True).encode("ascii") + b"\n"

    def recheck(work):
        retained = set()
        for revision in (prior, target):
            if revision is None:
                continue
            for path, checksum in _files(revision).items():
                destination = _blob(root, checksum)
                if checksum in retained:
                    continue
                retained.add(checksum)
                if destination.exists():
                    _verified(destination, checksum)
                    continue
                source = live / path if live_files.get(path) == checksum else prepared(path, checksum)
                _retain(source, destination, checksum, work)
            for row in revision["packages"].values():
                artifact = row["artifact"]
                if "file" in artifact:
                    destination = _wheel_input(root, artifact)
                    source = destination if destination.exists() else python_registry._plain(stage, "wheels/" + artifact["file"])
                    _retain(source, destination, artifact["sha256"], work)

    def verify():
        actual, actual_cache = _observe(root, identity)
        if actual != _installed_image(target):
            raise ValueError("Main package ownership, payload or bindings differ from the approved revision.")
        if _affected_cache(live_files, target_files, actual_cache):
            raise ValueError("A changed source acquired new bytecode. Close users of main before retrying.")
        _verify_removals(live, identity["version"], current, target, changes)

    env_lock.settle_writer(root)
    _, actual_cache, actual_claims = _check_approval(root, body)
    if _affected_cache(live_files, target_files, actual_cache, actual_claims) != _affected_cache(live_files, target_files, cache):
        raise apps_store.Stale("Affected bytecode changed since apply started. Close users of main and retry.")
    record_path.parent.mkdir(parents=True, exist_ok=True)
    return file_exchange.execute(root, changes, record_path, raw, after, verify=verify, recheck=recheck,
                                 crash_after=crash_after, environment_lock=held)


def _repair_inventory(root):
    live = folder(root)
    files, links, directories = {}, {}, []
    for relative, path, size in environments._tree_members(
        live, runtime_links=provisioner.portable_python_exe(root).parent, include_bytecode=True,
    ):
        if size is None:
            directories.append(relative)
        elif path.is_symlink():
            links[relative] = os.readlink(path)
        else:
            checksum = file_exchange.digest(path)
            if checksum is None:
                raise ValueError(f"File disappeared during Main inventory: {path}")
            files[relative] = checksum
    return {"files": files, "links": links, "directories": sorted(directories)}


def _repair_paths(root, revision, image, desired, allowed, owners, prepared):
    live, files = folder(root), image["files"]
    owned = _files(revision)
    protected = {path.casefold(): path for path in files.keys() | owned.keys() if path not in allowed}
    new_paths = {path.casefold(): path for path in desired.keys() - allowed}
    if new_paths:
        for path in protected.values():
            for parent in Path(path).parents:
                if claimed := new_paths.get(parent.as_posix().casefold()):
                    raise ValueError(f"{claimed} conflicts with a user, unknown or other package path: {path}")
    for path in desired:
        apps_artifact.parts(path)
        for member in (Path(path), *Path(path).parents):
            if obstruction := protected.get(member.as_posix().casefold()):
                raise ValueError(f"{path} conflicts with a user, unknown or other package path: {obstruction}")
    edits = {path: checksum for path, checksum in desired.items() if files.get(path) != checksum}
    changed = {path.casefold() for path in edits.keys() & owned.keys()}
    caches = {path: _cached_source(Path(path)) for path in files.keys() - revision["scaffold"].keys() - owned.keys()}
    for path, source in caches.items():
        if source and source.casefold() in changed:
            _claim(owners, path, owners[source.casefold()])
            edits[path] = None
    changes = [file_exchange.Change(live / path, files.get(path),
                                    prepared(path, checksum) if checksum is not None else None, checksum)
               for path, checksum in sorted(edits.items())]
    file_exchange.validate_paths(live, [item.path for item in changes])
    accounted = files.keys() | image["links"].keys() | set(image["directories"])
    parents = {Path(path).parent.as_posix() for path in accounted}
    unknown = accounted - owned.keys() - edits.keys() - (set(image["directories"]) & parents)
    paths = {path: {"action": "kept"} for path in unknown if caches.get(path) not in owned}
    for path, after in edits.items():
        action = ("removed" if after is None else "added" if path not in owned
                  else "replaced" if path in files else "restored")
        paths[path] = {"action": action, "after": after}
    return changes, dict(sorted(paths.items()))


def _repair_inputs(root, package):
    for checksum in sorted(set(package["files"].values())):
        _verified(_blob(root, checksum), checksum)


def _preview_reinstall(root, request, revision, identity, exe, manager):
    names, wheels = request["requirements"], request["wheels"]
    if len(names) != 1 or len(wheels) > 1 or request.get("index"):
        raise ValueError("Reinstall needs one package name and at most one local --wheel.")
    name = apps_pip._name(names[0])
    package = revision["packages"].get(name)
    if not package:
        raise ValueError(f"Main has no recorded package named {name}.")
    if not wheels:
        artifact = package["artifact"]
        if "file" not in artifact:
            raise ValueError(f"Supply a reviewed wheel for {name}=={package['version']} with --wheel.")
        wheels = [_verified(_wheel_input(root, artifact), artifact["sha256"])]
    parent = python_registry._plain(root, environments.PREVIEW_HOME)
    parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix="preview-", dir=parent))
    (stage / "scope").write_text(SCOPE, encoding="utf-8")
    wheelhouse, candidates, rejected = apps_pip._stage_index(None, stage, manager, wheels, raw_scripts=True)
    filename = wheels[0].name
    candidate = candidates.get(filename)
    if not candidate:
        raise ValueError(f"Cannot stage {filename}: {rejected}")
    if (candidate["name"] != name or candidate["version"] != package["version"]
            or not _compatible(filename, set(identity["tags"]))):
        raise ValueError(f"Supply a compatible wheel for {name}=={package['version']}.")
    artifact = {"file": filename, "sha256": candidate["sha256"]}
    staged = _stage_packages(stage / "staged", folder(root), identity, exe, manager, wheelhouse, {name: artifact})
    bindings = {key: value for key, value in revision["bindings"].items() if value["package"] != name}
    if bindings.keys() & candidate["bindings"].keys():
        raise ValueError(f"Entry points for {name} overlap those of another package.")
    replacement = staged[name] | {"artifact": artifact}
    return {"name": name, "package": replacement, "bindings": bindings | candidate["bindings"], "stage": stage.name}


def _reinstall_revision(revision, reinstall):
    target = revision | {"packages": revision["packages"] | {reinstall["name"]: reinstall["package"]},
                         "bindings": reinstall["bindings"]}
    _verify_closure(target)
    old = revision["packages"][reinstall["name"]]["files"]
    desired = dict.fromkeys(old) | reinstall["package"]["files"]
    return target, desired, old.keys()


def _reinstall_inputs(root, selection):
    stage = python_registry._plain(root, f"{environments.PREVIEW_HOME}/{selection['stage']}")
    package = selection["package"]
    artifact = package["artifact"]
    inputs = {_blob(root, checksum): (f"staged/{path}", checksum) for path, checksum in package["files"].items()}
    inputs[_wheel_input(root, artifact)] = ("wheels/" + artifact["file"], artifact["sha256"])
    return [file_exchange.Change(path, before, _verified(python_registry._plain(stage, source), checksum), checksum)
            for path, (source, checksum) in sorted(inputs.items()) if (before := file_exchange.digest(path)) != checksum]


def _preview_repair(root, request, body, raw, revision):
    if request["operation"] == "repair" and (request.get("wheels") or request.get("index")):
        raise ValueError("Repair uses retained files. Omit --index and --wheel.")
    identity, exe, manager = _runtime(root)
    if identity != revision["python"]:
        raise ValueError("Main Python changed since adoption. Run engram doctor for interpreter findings.")
    image = _repair_inventory(root)
    notes = body["notes"]
    nonfiles = image["links"].keys() | set(image["directories"])
    live = folder(root)
    site = pip_runtime._site(live, identity["version"])
    owners = _check_claims(live, site, image["files"], revision)
    target = revision
    desired = {}
    for name, package in sorted(revision["packages"].items()):
        damage = {path: checksum for path, checksum in package["files"].items()
                  if image["files"].get(path) != checksum}
        for path in sorted(damage):
            condition = "Obstructed" if path in nonfiles else "Damaged" if path in image["files"] else "Missing"
            notes.append(f"{condition} {name}: {path}.")
        if not damage or request["operation"] == "reinstall":
            continue
        try:
            _repair_inputs(root, package)
        except (OSError, ValueError) as error:
            spec = f"{name}=={package['version']}"
            options = ["--wheel", "REVIEWED_WHEEL.whl"]
            artifact = package["artifact"]
            if "file" in artifact:
                try:
                    _verified(_wheel_input(root, artifact), artifact["sha256"])
                except (OSError, ValueError):
                    pass
                else:
                    options = []
            command = environments.preview_command(SCOPE, "--reinstall", name, *options)
            guidance = f"With a compatible {spec} wheel, run" if options else "Use the retained wheel with"
            notes.append(f"Skip {name}. {error}. {guidance} {command}")
        else:
            desired.update(damage)
    if request["operation"] == "reinstall":
        selection = _preview_reinstall(root, request, revision, identity, exe, manager)
        target, desired, allowed = _reinstall_revision(revision, selection)
        _claim_packages(owners, target)
        body["main_reinstall"] = selection
        notes.append(f"Reinstall {selection['name']} from {selection['package']['artifact']['file']}.")
        retained = _reinstall_inputs(root, selection)
        body["main_inputs"] = {item.path.relative_to(root).as_posix(): item.before for item in retained}
        before, after = revision["bindings"], target["bindings"]
        for action, keys in (("Added", after.keys() - before.keys()), ("Removed", before.keys() - after.keys()),
                             ("Replaced", {key for key in before.keys() & after.keys() if before[key] != after[key]})):
            if keys:
                notes.append(f"{action} entry points: " + ", ".join(sorted(keys)) + ".")
    else:
        if not notes:
            raise ValueError("Recorded Main package files match their hashes.")
        if not desired:
            raise ValueError("No damaged owned files can be restored from retained bytes.")
        allowed = desired.keys()
    _, paths = _repair_paths(root, revision, image, desired, allowed, owners, lambda *_: None)
    for action in ("added", "restored", "replaced", "removed", "kept"):
        if names := [path for path, row in paths.items() if row["action"] == action]:
            label = "Keep user or unknown paths" if action == "kept" else f"{action.title()} paths"
            notes.append(f"{label}: " + ", ".join(names) + ".")
    if target != revision:
        notes.append(f"Replace Main record: {RECORD}.")
    for path, checksum in body.get("main_inputs", {}).items():
        notes.append(f"{'Replace' if checksum else 'Add'} retained input: {path}.")
    _check_pending(root)
    if _read(root)[0] != raw:
        raise apps_store.Stale("The main record changed during preview. Create a fresh preview.")
    body.update(before=file_exchange._hash(raw), observations={SCOPE: apps_plan.digest(image)},
                main_declarations=_declarations(root), main_paths=paths,
                changes={}, removed={}, direct=revision["direct"])


def _apply_repair(root, body, held, crash_after):
    from core import env_lock

    if "main_paths" not in body:
        raise apps_store.Stale("The Main repair plan needs a fresh preview.")

    def approved():
        raw, record = _read(root)
        if not record or file_exchange._hash(raw) != body["before"]:
            raise apps_store.Stale("The main record changed. Create a fresh preview.")
        if _runtime(root)[0] != record["current"]["python"] or _declarations(root) != body["main_declarations"]:
            raise apps_store.Stale("Main Python or declarations changed. Create a fresh preview.")
        image = _repair_inventory(root)
        revision = record["current"]
        target = _reinstall_revision(revision, body["main_reinstall"])[0] if body["operation"] == "reinstall" else revision
        live = folder(root)
        owners = _check_claims(live, pip_runtime._site(live, revision["python"]["version"]), image["files"], revision)
        _claim_packages(owners, target)
        if apps_plan.digest(image) != body["observations"][SCOPE]:
            raise apps_store.Stale("Main files changed since preview. Create a fresh preview.")
        return raw, record, image, owners

    approved()
    env_lock.settle_writer(root)
    raw, record, image, owners = approved()
    revision = record["current"]
    after = raw
    live = folder(root)
    retained = []
    if body["operation"] == "reinstall":
        selection = body["main_reinstall"]
        target, desired, allowed = _reinstall_revision(revision, selection)
        if not re.fullmatch(r"preview-[a-z0-9_]{8}", selection["stage"]):
            raise ValueError("Invalid Main reinstall plan.")
        stage = python_registry._plain(root, f"{environments.PREVIEW_HOME}/{selection['stage']}")

        def prepared(path, checksum):
            return _verified(python_registry._plain(stage, f"staged/{path}"), checksum)

        retained = _reinstall_inputs(root, selection)
        if {item.path.relative_to(root).as_posix(): item.before for item in retained} != body.get("main_inputs"):
            raise apps_store.Stale("Retained inputs changed since preview. Create a fresh preview.")
        if target != revision:
            after = json.dumps(record | {"current": target}, sort_keys=True).encode("ascii") + b"\n"
    else:
        desired = {path: row["after"] for path, row in body["main_paths"].items()
                   if row["action"] in {"restored", "replaced"}}
        allowed = desired.keys()
        owned = _files(revision)
        if not desired or any(not checksum or owned.get(path) != checksum for path, checksum in desired.items()):
            raise ValueError("Repair may only restore recorded owned files.")
        for package in revision["packages"].values():
            if desired.keys() & package["files"].keys():
                _repair_inputs(root, package)

        def prepared(path, checksum):
            return _verified(_blob(root, checksum), checksum)

    changes, paths = _repair_paths(root, revision, image, desired, allowed, owners, prepared)
    if paths != body["main_paths"]:
        raise apps_store.Stale("Main path changes differ from the preview. Create a fresh preview.")
    expected_files = image["files"].copy()
    for item in changes:
        path = item.path.relative_to(live).as_posix()
        if item.after is None:
            del expected_files[path]
        else:
            expected_files[path] = item.after

    def verify():
        actual = _repair_inventory(root)
        if actual["files"] != expected_files or actual["links"] != image["links"]:
            raise ValueError("Main files changed during repair. Close users of Main and retry.")

    return file_exchange.execute(root, changes + retained, python_registry._plain(root, RECORD),
                                 raw, after, verify=verify, crash_after=crash_after, environment_lock=held)


def managed_inventory(root):
    _check_pending(root)
    _, record = _read(root)
    damaged = set()
    if (folder(root) / "pyvenv.cfg").is_file():
        _observe(root, {"version": pip_runtime._cfg(folder(root))[1]}, damaged)
    return (record or {"schema": 1, "current": None, "previous": None}) | {"damaged": sorted(damaged)}
