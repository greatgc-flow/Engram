"""Static component and installed package inventory for portable installations."""

import os
import re
import sys
import tomllib
from collections import Counter, defaultdict
from datetime import UTC, datetime
from functools import cached_property
from pathlib import Path, PurePosixPath
from time import perf_counter
from typing import NamedTuple

from core import (
    apps_catalog, apps_pip, apps_pip_runtime, apps_store, pack_installed, pack_update_catalog,
    provisioner, python_install, python_registry,
)
from core.apps_inventory_scan import (
    MODELS, NODE_LOCKS, PACKAGE_DIRS, PYTHON, SERVICES, InventoryScan, join, parent, path_key, plain_absolute,
    bounded_entries, bounded_metadata, metadata_json, native, owned_path,
)

MANAGERS = {
    ".pnpm": "pnpm", ".pnpm-store": "pnpm", "pnpm-store": "pnpm",
    ".yarn": "yarn", ".bun": "bun", "conda": "conda", "miniconda3": "conda",
    "mambaforge": "conda", "pipx": "pipx", "uv-python": "uv", "uv-cache": "uv",
    ".cargo": "cargo", ".rustup": "rustup", "winget": "winget", ".pixi": "pixi",
    ".dotnet": "dotnet", "scoop": "scoop", "chocolatey": "chocolatey",
}
MANAGER_PROGRAMS = {
    "uv.exe": "uv", "uvx.exe": "uv", "pipx.exe": "pipx", "pnpm.exe": "pnpm",
    "bun.exe": "bun", "micromamba.exe": "micromamba",
}
PACKAGE = re.compile(r"(?:@[\w.-]+/)?[\w][\w.+-]{0,149}", re.ASCII)
VERSION = re.compile(r"[vV]?[0-9][0-9A-Za-z.+!_~-]{0,89}")
NPM_VERSION = re.compile(r"[vV]?[0-9]+(?:\.[0-9]+){0,2}(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?")
PIP_METADATA = {".dist-info": "metadata", ".egg-info": "pkg-info", ".egg": "EGG-INFO/pkg-info"}
PIP_FALLBACK = re.compile(r"(.+?)-([0-9][0-9A-Za-z.+!_~-]*)\.(?:dist-info|egg-info|egg)$", re.I)
INTERPRETERS = (("Scripts", "python.exe"), ("bin", "python"), ("bin", "python3"))
LAYOUT_OWNERS = {
    "runtime candidate": ("unknown", "Runtime guess from executable name. Distribution layout or owner evidence is missing."),
    "manager storage candidate": ("unknown", "Manager storage guess from directory name. Storage layout or owner evidence is missing."),
    "managed tool candidate": ("unknown", "Manager identity record could not be verified."),
    "venv": ("unknown", "Venv ownership is unverified. Keep its current program or project binding."),
}
COMPONENT_REASONS = {
    "model": "Model reference requires a complete verified revision manifest.",
    "skill": "Skill manifest observed. Host and payload identity require verification.",
    "plugin": "Plugin evidence observed. Host and payload identity require verification.",
    "pack": "Pack evidence observed. Use its owner after signature and identity checks.",
    "service": "File descriptor alone does not establish host registration.",
    "launcher": "Launcher stays with its current owner. Target was not executed or resolved.",
    "Python startup file": "Python site directory marker. Contents were not evaluated.",
}


class Observation(NamedTuple):
    path: str
    label: str
    status: str
    optional: bool = False
    governs: bool = True
    owner: str | None = None

    def problem(self):
        if self.governs and self.status != "valid" and not (self.optional and self.status == "missing"):
            return f"{self.label} {self.status}."
        return None


def token(pattern, value):
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


def pip_version(value):
    value = re.sub(r"(?<=\d)-(\d+)(?=[+]|$)", r".post\1", value.lower().removeprefix("v"))
    public, plus, local = value.partition("+")
    public = re.sub(r"[-_]", ".", public)
    public = re.sub(r"\.?(alpha|beta|preview|pre|rc|rev|post|dev|a|b|c|r)\.?(\d*)",
                    lambda m: {"alpha": "a", "beta": "b", "preview": "rc", "pre": "rc", "c": "rc",
                               "rev": ".post", "r": ".post", "post": ".post", "dev": ".dev"}.get(m[1], m[1])
                    + str(int(m[2] or "0")), public)
    public = re.sub(r"(?<![a-z\d])0+(?=\d)", "", public)
    public = re.sub(r"^0!", "", public)
    public = re.sub(r"(\d)(?:\.0)+(?=[a-z]|\.[a-z]|$)", r"\1", public)
    segments = re.split(r"[-_.]", local)
    return public + plus + ".".join(str(int(part)) if part.isdecimal() else part for part in segments)


def receipt_record(path, name, kind, read):
    data = provisioner.read_install_receipt(path, read=read)
    return data, provisioner.install_receipt_status(data, name, kind=kind)


def npm_identity(data, location):
    name, version = token(PACKAGE, data.get("name")), token(VERSION, data.get("version"))
    if not name or not token(NPM_VERSION, version):
        return name, version, "malformed"
    return name, version, "valid" if path_key(name) == path_key(location) else "conflicting"


def pip_metadata(raw):
    name, record = apps_pip._metadata(raw)
    return token(PACKAGE, name), token(VERSION, record["version"])


def pip_identity(leaf, name, version):
    fallback = PIP_FALLBACK.fullmatch(leaf)
    guess = token(PACKAGE, fallback[1] if fallback else leaf.split(".egg", 1)[0])
    conflict = (name and guess and normalize_pip_name(name) != normalize_pip_name(guess)
                or fallback and version and pip_version(version) != pip_version(fallback[2]))
    identity = "conflicting" if conflict else "confirmed" if name and version else "inferred"
    return name or guess, version or (fallback[2] if fallback else None), identity


READ_ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError)


class Copy(NamedTuple):
    owner: str
    scope: str
    id: str
    kind: str
    installed: str | None = None
    reason: str | None = None
    state: str | None = None
    aliases: tuple[str, ...] = ()
    lookup: tuple[str, str, str | None] | None = None
    candidate: str | None = None


def copy_version(copy, read, *, absent=False):
    try:
        return copy._replace(installed=read())
    except FileNotFoundError:
        return copy._replace(reason="not installed" if absent else "metadata-missing")
    except READ_ERRORS as error:
        return copy._replace(reason="unreadable" if isinstance(error, OSError) else "malformed")


def npm_copies(root, emit):
    prefix = provisioner.npm_global_dir(root)
    npm = Copy("bundled-npm", "npm", "npm-root", "npm root", state="bundled", lookup=("npm", "npm", None))
    bundled = prefix.parent / "node_modules/npm"
    emit(copy_version(npm, lambda: npm_manifest(bundled, "npm"), absent=True))
    npm_packages(prefix, emit)


def npm_packages(prefix, emit):
    def packages(folder, namespace=""):
        for path in bounded_entries(folder):
            name = namespace + path.name
            if not namespace and re.fullmatch(r"@[a-z0-9_.-]{1,100}", name):
                try:
                    packages(path, name + "/")
                except READ_ERRORS:
                    emit(Copy("npm", "npm", "namespace", "inspection", reason="unreadable"))
            elif name == name.lower() and token(PACKAGE, name):
                emit(copy_version(Copy("npm", "npm", name, "npm package"), lambda: npm_manifest(path, name)))

    try:
        packages(prefix / "node_modules")
    except FileNotFoundError:
        pass


def npm_manifest(path, name):
    _, version, status = npm_identity(metadata_json(path / "package.json"), name)
    if status != "valid" or version is None:
        raise ValueError("Invalid npm package identity")
    return version


def pip_copies(prefix, scope, owner, state, emit, *, optional=False, pins=None):
    runtime = Copy(owner, scope, "python", "pip environment", state=state)
    folder = plain_absolute(prefix)
    if optional and not folder.exists():
        emit(runtime._replace(reason="not installed"))
        return

    def interpreter_version():
        config = bounded_metadata(folder / "pyvenv.cfg", 32_000).decode("utf-8-sig")
        version = apps_pip_runtime.venv_version(apps_pip_runtime.venv_settings(config.splitlines()))
        require_file(apps_pip_runtime._env_python(folder))
        if version is None or not token(VERSION, version[1]):
            raise ValueError("Invalid interpreter version")
        return version[1]

    observed = copy_version(runtime, interpreter_version)
    emit(observed)
    if observed.installed is None:
        return
    site = apps_pip_runtime._site(folder, observed.installed)
    try:
        for path in bounded_entries(site):
            layout = PIP_METADATA.get(path.suffix.lower())
            if not layout and path.suffix.lower() != ".egg-link":
                continue
            guess, _, _ = pip_identity(path.name.removesuffix(".egg-link"), None, None)
            package = Copy("pip-package:" + owner, scope, normalize_pip_name(guess) if guess else "distribution",
                           "pip package", state=state)
            if pins and package.id in pins:
                package = package._replace(candidate=pins[package.id].partition("==")[2])
            if layout:
                emit(copy_version(package, lambda: distribution_version(path, layout)))
            else:
                emit(package._replace(reason="editable-marker"))
    except READ_ERRORS:
        emit(Copy(owner, scope, "site-packages", "inspection", reason="unreadable"))


def normalize_pip_name(name):
    return re.sub(r"[-_.]+", "-", name.casefold())


def distribution_version(path, layout):
    clean = plain_absolute(path)
    if clean.is_dir():
        # Directory markers use their canonical spelling on case-sensitive filesystems.
        clean /= layout.upper()
    elif path.suffix.lower() != ".egg-info":
        raise ValueError("Distribution marker must be a directory")
    name, version = pip_metadata(bounded_metadata(clean, 256_000))
    _, _, identity = pip_identity(path.name, name, version)
    if identity != "confirmed" or version is None:
        raise ValueError("Invalid distribution identity")
    return version


def require_file(path):
    if not plain_absolute(path).is_file():
        raise FileNotFoundError(path)


def catalogue_entries(root, emit=None, *, include_live=False, overrides=None):
    for filename in ("runtimes.json", provisioner.TOOL_CATALOG_FILENAME):
        try:
            shipped = metadata_json(root / "defaults" / filename)
        except FileNotFoundError:
            if not include_live:
                raise
            shipped = {}
        try:
            live = overrides[filename] if overrides and filename in overrides else metadata_json(root / filename)
        except FileNotFoundError:
            live = shipped
        except READ_ERRORS:
            if emit is None:
                raise
            emit(Copy("catalogue", "shared", filename, "inspection", reason="malformed"))
            live = shipped
        if filename == "runtimes.json":
            for section, kind in (("runtimes", "runtime"), ("tools", "tool")):
                table = live.get(section) if not include_live else live.get(section, {})
                public = shipped.get(section, {}) if include_live else shipped[section]
                if not isinstance(table, dict):
                    if emit is not None:
                        emit(Copy("catalogue", "shared", section, "inspection", reason="malformed"))
                    table = public
                keys = public.keys() | table.keys() if include_live else public
                for key in keys:
                    row = table[key] if key in table else public[key]
                    yield key, kind, row, public.get(key, row)
        else:
            entries = live.get("tools", [] if include_live else None)
            valid = [row for row in entries if isinstance(row, dict)
                     and isinstance(row.get("tool_id"), str)] if isinstance(entries, list) else []
            by_id = {row["tool_id"]: row for row in valid}
            public = {row["tool_id"]: row for row in shipped.get("tools", [])}
            if include_live:
                for row in valid:
                    key = row["tool_id"]
                    yield key, "peer", row, public.get(key, row)
            for key, row in public.items():
                if not include_live or key not in by_id:
                    yield key, "peer", by_id.get(key, row), row
            invalid = len(entries) - len(valid if include_live else by_id) if isinstance(entries, list) else 1
            if emit is not None:
                for _ in range(invalid):
                    emit(Copy("catalogue", "shared", filename, "inspection", reason="malformed"))


def catalogue_tools(root, emit, lookup, *, policy=False):
    for key, kind, config, public in catalogue_entries(root, emit, include_live=policy):
        provisioned_copy(root, key, kind, config, public, emit, lookup, policy=policy)


def provision_locations(root, key, kind, config):
    """Find potential destinations without inspecting unrelated paths on disk."""
    install = config.get("install", {}) if kind == "peer" and isinstance(config, dict) else config
    if not isinstance(install, dict):
        install = {}
    if kind == "peer" and install.get("mechanism") == "npm_peer":
        source = config.get("source")
        package = source.get("discovery_id") if isinstance(source, dict) else None
        if token(PACKAGE, package):
            yield provisioner.npm_global_dir(root) / "node_modules" / package, None
        return
    relative = provisioner.native_install_dir(Path(), key, kind)
    folder = root / relative
    yield folder, relative
    if isinstance(relative := install.get("install_subdir"), str) and root / relative != folder:
        yield root / relative, relative


def provision_identity(key, kind, config, public):
    key = apps_catalog.valid_id(key)
    aliases = tuple(dict.fromkeys((*public.get("aliases", ()), *config.get("aliases", ()))))
    install = config.get("install", {}) if kind == "peer" else config
    if kind == "peer" and install.get("mechanism") == "npm_peer":
        package = provisioner.npm_peer_package(config)
        if not token(PACKAGE, package) or package != package.lower():
            raise ValueError("Invalid npm peer")
        return Copy("npm", "npm", package, "npm package", aliases=(key, *aliases))
    return Copy("provisioner", "shared", key, "catalogue", state="receipt", aliases=aliases)


def native_launcher(root, folder, key, kind, config, *, previous=None):
    for candidate in (previous, config):
        if not isinstance(candidate, dict) or kind == "peer" and candidate.get("mechanism") == "npm_peer":
            continue
        try:
            if kind == "runtime":
                base = root
                launchers = [path.relative_to(base) for path in provisioner.runtime_programs(root, key, candidate)]
            else:
                base = folder
                launchers = [candidate.get("bin") or f"{key}.exe"]
            for launcher in launchers:
                if Path(launcher).name != ".install_manifest.json" and owned_path(base, launcher).is_file():
                    return base / launcher
        except READ_ERRORS:
            continue
    return None


def shim_package(prefix, shim):
    raw = bounded_metadata(shim, 32_000).decode("utf-8-sig")
    paths = set(re.findall(r'^(?:@?ENDLOCAL & GOTO #_undefined_# 2>NUL \|\| TITLE %COMSPEC% & )?'
                           r'\s*"%_prog%"\s+"%dp0%[\\/]node_modules[\\/]([^"\r\n]+)"\s+%\*\s*$', raw, re.I | re.M))
    target, = (Path(value.replace("\\", "/")) for value in paths)
    if not target.parts:
        raise ValueError("Missing npm shim target")
    size = 2 if target.parts[0].startswith("@") else 1
    name = "/".join(target.parts[:size])
    package = owned_path(prefix, Path("node_modules") / name)
    manifest = metadata_json(package / "package.json")
    if not token(PACKAGE, name) or npm_identity(manifest, name)[2] != "valid":
        raise ValueError("Invalid npm shim owner")
    bins = manifest["bin"]
    entry = bins.get(shim.stem) if isinstance(bins, dict) else bins if shim.stem == name.split("/")[-1] else None
    if not entry or Path(entry) != Path(*target.parts[size:]):
        raise ValueError("Unrecognized npm shim target")
    require_file(owned_path(package, entry))
    return package


def populated_directory(path):
    try:
        with os.scandir(path) as entries:
            return next(entries, None) is not None
    except (FileNotFoundError, NotADirectoryError):
        return False


def write_targets(root, path, version, installed, *, overrides=None, app=None):
    """Identify the copies reached by an actual tree, package, launcher or app selection."""
    from core.consumers import ConflictingClaims, Target

    root = root.absolute()
    path = plain_absolute(path)
    if app is not None:
        if path != plain_absolute(root / apps_store.STATE):
            raise ValueError("Unrecognized app selection")
        copy = app_identity(*app)
        return {f"{copy.owner}:{copy.id}@{copy.scope}": Target(version, copy.aliases, installed)}
    prefix = provisioner.npm_global_dir(root)
    if path.parent == native(prefix) and path.suffix.lower() == ".cmd":
        path = shim_package(prefix, path)
    claims = []
    modules = native(prefix / "node_modules")

    for key, kind, config, public in catalogue_entries(root, include_live=True, overrides=overrides):
        for candidate, relative in provision_locations(root, key, kind, config):
            folder = native(os.path.abspath(candidate))
            contains_launcher = (kind == "peer" and relative is not None and path.suffix.lower() == ".exe"
                                 and path.is_relative_to(folder))
            if path == folder or contains_launcher:
                claims.append((key, kind, config, public, folder, relative))
                break
    if len(claims) > 1:
        first, second = sorted(claim[0] for claim in claims)[:2]
        raise ConflictingClaims(f"two entries claim {path.relative_to(native(root)).as_posix()}: {first} and {second}")

    if claims:
        key, kind, config, public, folder, relative = claims[0]
        if relative is not None:
            owned_path(root, relative)
        copy = provision_identity(key, kind, config, public)
        if copy.owner != "npm" and path.is_relative_to(modules):
            raise ValueError("Overlapping npm and native destinations")
        install = config.get("install", {}) if kind == "peer" else config
        if path != folder:
            launcher = config.get("update", {}).get("bin", install.get("bin", f"{key}.exe"))
            if path != owned_path(folder, launcher):
                raise ValueError("Unrecognized native launcher")
    elif path.is_relative_to(modules):
        name = path.relative_to(modules).as_posix()
        if not token(PACKAGE, name) or name != name.lower():
            raise ValueError("Invalid npm package")
        copy = Copy("npm", "npm", name, "npm package")
    else:
        raise ValueError("Unresolved tool binding")
    if installed is None:
        installed = populated_directory(folder if claims else path)
    targets = {f"{copy.owner}:{copy.id}@{copy.scope}": Target(version, copy.aliases, installed)}
    if path == native(prefix.parent):
        targets["bundled-npm:npm-root@npm"] = Target(None, installed=installed)
    return targets


def provisioned_copy(root, key, kind, config, public, emit, lookup, *, policy=False):
    package = provisioner.npm_peer_package(public) if kind == "peer" else None
    if not policy and package:
        try:
            installed_as = provisioner.npm_peer_package(config)
            if installed_as is None or not token(PACKAGE, installed_as) or installed_as != installed_as.lower():
                raise ValueError("Invalid npm peer")
            default = provisioner.native_install_dir(root, key, kind).relative_to(root)
            owned_path(root, config["install"].get("install_subdir", default))
        except READ_ERRORS:
            emit(Copy("catalogue", "npm", key, "inspection", reason="malformed"))
            installed_as = package
        emit(Copy("npm", "npm", installed_as, "npm package", reason="not installed",
                  aliases=(key, *public.get("aliases", ())), lookup=("npm", package, None) if package == installed_as else None))
        return
    if policy:
        try:
            copy = provision_identity(key, kind, config, public)
        except READ_ERRORS:
            emit(Copy("catalogue", "shared", key, "inspection", reason="malformed"))
            return
        if copy.owner == "npm":
            emit(copy._replace(reason="not installed", lookup=("npm", copy.id, None)))
            return
    else:
        key = apps_catalog.valid_id(key)
        copy = Copy("provisioner", "shared", key, "catalogue", state="receipt", aliases=tuple(public.get("aliases", ())))
    copy = copy._replace(lookup=lookup(public["source"] if kind == "peer" else public))
    present = False

    def version():
        nonlocal present
        install = config["install"] if kind == "peer" else config
        default = provisioner.native_install_dir(root, key, kind).relative_to(root)
        folder = owned_path(root, default if policy else install.get("install_subdir", default))
        folder.stat()
        if not folder.is_dir():
            raise ValueError("Invalid installation directory")
        if kind == "runtime":
            paths = provisioner.runtime_programs(root, key, config)
            if not any(owned_path(root, path.relative_to(root)).is_file() for path in paths):
                if owned_path(folder, ".install_manifest.json").exists() or any(
                    owned_path(root, path.relative_to(root)).exists() for path in paths
                ):
                    raise ValueError("Missing runtime program")
                raise FileNotFoundError
            present = True
        else:
            present = True
            binary = install.get("bin") or f"{key}.exe"
            require_file(owned_path(folder, binary))
            if not provisioner._required_paths_present(folder, install, locate=owned_path):
                raise ValueError("Missing companion paths")
        record, status = receipt_record(folder / ".install_manifest.json", key,
                                        "runtime" if kind == "runtime" else "tool", metadata_json)
        value = record.get("observed_version") or record["declared_version"]
        value = value.removeprefix(key + "-") if isinstance(value, str) else None
        if status != "valid" or not token(VERSION, value):
            raise ValueError("Invalid installation receipt")
        return value

    observed = copy_version(copy, version)
    emit(observed._replace(reason="not installed") if observed.reason == "metadata-missing" and not present else observed)


def app_identity(owner, key, variant):
    return Copy(owner, "shared", apps_catalog.valid_id(key), "catalogue", aliases=tuple(variant.get("aliases", ())),
                candidate=token(VERSION, variant.get("pin")))


def file_copies(root, emit):
    catalogue = apps_catalog.shipped_apps(root, read=metadata_json)
    known = apps_catalog.normalize(catalogue["records"])
    try:
        active = apps_store._state(root, read=metadata_json)
    except FileNotFoundError:
        active = {}
    except READ_ERRORS:
        emit(Copy("apps", "shared", "active.json", "inspection", reason="malformed"))
        active = {}
    editor = active.get(apps_store.EDITOR, {})
    addons = editor.get("addons", {}) if isinstance(editor, dict) else {}
    if not isinstance(addons, dict):
        emit(Copy("apps", "shared", "addons", "inspection", reason="malformed"))
        addons = {}
    for item in catalogue["items"]:
        key, owner = apps_catalog.valid_id(item["id"]), item["owner"]
        if owner not in {"file", "addon", "handoff", "guide"}:
            continue
        host = apps_store.EDITOR if owner == "addon" else key
        rows = addons if owner == "addon" else active
        variants = known[key]
        copy = app_identity(owner, key, variants[0])
        if key not in rows:
            emit(copy._replace(reason="not installed"))
            continue
        unresolved = False
        def version():
            nonlocal unresolved
            record = rows[key]
            folder = apps_store._directory(root, host, active[host], plain=owned_path)
            require_file(apps_store._entry(folder, record))
            pin = record.get("pin") if owner != "addon" else next(
                (variant["pin"] for variant in variants if apps_store.digest(variant) == record["ref"]), None)
            unresolved = owner == "addon" and pin is None
            if not token(VERSION, pin):
                raise ValueError("Unresolved app version")
            return pin
        observation = copy_version(copy, version)
        if unresolved:
            observation = observation._replace(reason="addon-ref-unresolved")
        emit(observation)


def pack_copies(root, emit):
    plain_absolute(root)
    catalog, _, _ = pack_update_catalog._read_shipped_catalog(root, now=datetime.now(UTC))
    raw = pack_installed._registry_bytes(root)
    owner, records = None, {}
    if raw is not None:
        owner = python_registry._installation(root, read=read_owned_bytes)
        records = pack_installed._registry_entries(owner, raw, catalog, reject=lambda: emit(
            Copy("pack", "shared", "package-registry.json", "inspection", reason="malformed")))
    targets = catalog.candidates.keys() | {(key, row["profile"]) for key, row in records.items()}
    counts = Counter(key for key, _ in targets)
    for key, profile in sorted(targets):
        scope = "shared" if counts[key] == 1 else profile
        copy = Copy("pack", scope, key, "pack")
        try:
            if reference := catalog.candidates.get((key, profile)):
                copy = copy._replace(candidate=pack_installed._release(root, reference).version)
            row = records.get(key)
            if row is None or row["profile"] != profile:
                emit(copy._replace(reason="not installed"))
                continue
            pack_installed._verify_owner(root, owner, row)
            if row["state"] != "INSTALLED":
                emit(copy._replace(state=row["state"].lower(),
                                   reason="not installed" if row["state"] == "DATA_RETAINED" else "pack-partial"))
                continue
            release = pack_installed._release(root, pack_installed._installed_reference(row, catalog))
            folder = owned_path(root, row["slot_rel"] + "/app/generations/" + row["active_generation"])
            complete = all(owned_path(folder, name).is_file() and owned_path(folder, name).stat().st_size == size
                           for name, (size, _) in release.members.items())
            emit(copy._replace(installed=release.version if complete else None, state="receipt",
                               reason=None if complete else "program-missing"))
        except READ_ERRORS:
            emit(copy._replace(reason="unreadable"))


def read_owned_bytes(root, relative, limit):
    return bounded_metadata(owned_path(root, relative), limit)


def python_copies(root, emit):
    executable = root / "env/apps-python/python.exe"
    if plain_absolute(executable).is_file() and executable.samefile(sys.executable):
        emit(Copy("running-python", "apps", "python", "runtime", ".".join(map(str, sys.version_info[:3])), state="running"))
    def reject():
        emit(Copy("python-registry", "shared", python_registry.FILENAME, "inspection", reason="malformed"))

    def reject_series(minor):
        identity = "py" + minor.replace(".", "") if minor else python_registry.FILENAME
        emit(Copy("python-registry", "shared", identity, "inspection", reason="invalid-series"))

    try:
        pins = {"py" + artifact.version.rsplit(".", 1)[0].replace(".", ""): artifact.version
                for artifact in python_install.parse_offline_artifacts(
                    bounded_metadata(root / "defaults/python-offline-artifacts.json", 256_000))
                if re.fullmatch(r"3\.[0-9]+\.[0-9]+", artifact.version)}
    except READ_ERRORS:
        pins = {}
        reject()
    builds, environments, valid_series = python_registry.physical_records(
        root, read=read_owned_bytes, plain=owned_path, children=bounded_entries, reject=reject,
        reject_series=reject_series)
    observed = set()
    for key, build in builds.items():
        minor = build["series"]
        identity = "py" + minor.replace(".", "")
        observed.add(identity)
        state = build["state"].lower() if minor in valid_series else "unknown"
        copy = Copy("python-registry", key, identity, "extra Python", state=state,
                    aliases=(identity + "@shared",) if state == "active" else (), candidate=pins.get(identity))
        def version():
            require_file(owned_path(root, build["executable_rel"]))
            return build["version"]
        emit(copy_version(copy, version))
    for identity in pins.keys() - observed:
        emit(Copy("python-registry", "shared", identity, "extra Python",
                  reason="not installed", candidate=pins[identity]))
    for scope, env in environments.items():
        pip_copies(owned_path(root, env["root_rel"]), scope, "python-registry", "active", emit)


class Survey(InventoryScan):
    def __init__(self, root):
        super().__init__(root)
        self.environments = defaultdict(dict)
        self.components = []
        self.owners = {}
        self.peers = {}
        self.manual_tools = {}
        self.package_paths = set()
        self.receipts = {}
        self.npm_receipts = set()
        self.records = defaultdict(list)
        self.app_records = []
        self.python_records = []
        self.packages = []

    def observe(self, records, path, label, read=None, *, optional=False):
        value, status = self.record(path, label, read, optional=optional)
        records.append(Observation(path, label, status, optional))
        return value, status

    def claim(self, key, owner, evidence):
        claim = Observation(evidence, "Owner claim", "valid", owner=owner)
        self.records[key].append(claim)
        self.owners[key] = claim

    def load_catalog(self):
        name = provisioner.TOOL_CATALOG_FILENAME
        evidence = (self.file(self.sys_name, name) or self.file(join(self.sys_name, "defaults"), name)
                    or join(self.sys_name, name))

        def declarations():
            catalog = provisioner._load_tool_catalog(self.sys_dir, read=self.read_json)
            entries = catalog.get("tools")
            if not isinstance(entries, list):
                raise ValueError("Expected tool declarations")
            peers, manual, tools = {}, {}, set()
            for entry in entries:
                if (not isinstance(entry, dict) or not isinstance(entry.get("install"), dict)
                        or not isinstance(entry.get("source"), dict)):
                    raise ValueError("Malformed tool declaration")
                tool = apps_catalog.valid_id(entry.get("tool_id"))
                if tool in tools or not isinstance(entry["install"].get("mechanism"), str):
                    raise ValueError("Invalid tool declaration")
                tools.add(tool)
                update = entry.get("update")
                if isinstance(update, dict) and update.get("mechanism") == "manual":
                    manual[tool] = update.get("bin")
                if entry["install"]["mechanism"] == "npm_peer":
                    package = token(PACKAGE, provisioner.npm_peer_package(entry))
                    if not package or package.casefold() in peers:
                        raise ValueError("Invalid npm peer declaration")
                    peers[package.casefold()] = tool
            return peers, manual

        data, status = self.observe(self.records[path_key(self.npm_prefix)], evidence, "Provisioner catalog",
                                    declarations, optional=self.folder(self.npm_prefix) not in self.files)
        if data is not None:
            self.peers, self.manual_tools = data
        self.catalog_status = status

    def load_owners(self):
        self.load_catalog()
        state = join(self.sys_name, apps_store.STATE)
        registry, _ = self.observe(self.app_records, state, "Active app owner record",
                                    lambda: apps_store._state(self.sys_dir, read=self.read_json), optional=True)
        for name, row in (registry or {}).items():
            folder, _ = self.observe(self.app_records, state, "Active app owner entry", lambda: apps_store._directory(
                self.sys_dir, name, row, plain=lambda root, path: root / path))
            if folder is not None:
                self.claim(path_key(folder.relative_to(self.base).as_posix()), "Engram apps", state)

        for folder in self.children.get(self.folder(self.tools_dir), []) + self.children.get(self.folder(self.env_dir), []):
            self.install_receipt(folder)

    def install_receipt(self, folder):
        key = path_key(folder)
        if key not in self.receipts:
            evidence = self.file(folder, ".install_manifest.json", expected=True)
            kind = "runtime" if parent(key) == path_key(self.env_dir) else "tool"
            result, status = self.record(evidence, "Provisioner receipt", lambda: receipt_record(
                self.base / evidence, Path(key).name, kind, lambda _: self.json_record(evidence)), optional=True)
            data = None
            if result is not None:
                data, status = result
                if status == "valid":
                    self.claim(key, "provisioner", evidence)
                else:
                    self.limit(evidence, f"Provisioner receipt {status}")
                url = data.get("url")
                if isinstance(url, str) and url.startswith("npm:"):
                    self.npm_receipts.add(url[4:].casefold())
            self.records[key].append(Observation(evidence, "Provisioner owner receipt", status, optional=True))
            self.receipts[key] = data, status, evidence
        return self.receipts[key]

    @cached_property
    def installation_owner(self):
        manifest = join(self.state_dir, "env.manifest.json")
        value, status = self.record(manifest, "Engram installation manifest",
                                    lambda: python_registry._installation(self.sys_dir, read=self.read_bytes))
        return value, Observation(manifest, "Python registry installation manifest", status)

    def signed_packs(self):
        evidence = join(self.state_dir, "package-registry.json")

        raw, _ = self.record(evidence, "Pack registry",
                             lambda: self.read_bytes(self.base, evidence, pack_installed._MAX_METADATA),
                             optional=True)
        if raw is None:
            return
        owner, _ = self.installation_owner
        if owner is None:
            return
        result, _ = self.record(evidence, "Pack registry", lambda: pack_installed._registry_entries(owner, raw))
        if result is None:
            return
        for package, row in result.items():
            path = join(self.sys_name, row["slot_rel"])
            marker = join(path, "state/ownership.json")
            _, status = self.record(marker, "Pack owner receipt", lambda: pack_installed._verify_owner(
                self.sys_dir, owner, row, read=self.read_bytes))
            if status == "valid":
                self.claim(path_key(path), "Engram packs", marker)
            valid = status == "valid"
            self.add("pack", path, [evidence, marker], name=package, owner="Engram packs" if valid else "unknown",
                     actions=["inspect", "existing owner"] if valid else None,
                     reason="Pack owner receipt matches the registry." if valid else f"Pack owner receipt {status}.")

    def environment(self, path, manager, role, evidence, package_root=None):
        row = self.environments[path_key(path)].setdefault(manager, {
            "path": path, "manager": manager, "role": role, "package_count": 0,
            "unconfirmed_package_count": 0, "package_roots": [], "evidence": [],
        })
        if evidence and evidence not in row["evidence"]:
            row["evidence"].append(evidence)
        if package_root and package_root not in row["package_roots"]:
            row["package_roots"].append(package_root)
        return row

    def environment_rows(self):
        return (row for rows in self.environments.values() for row in rows.values())

    def classify_environment(self, key, rows):
        row = next((row for row in rows if row["role"] in {"venv", "global prefix"}), rows[0])
        role, where, owned = row["role"], self.storage.get(key, "live"), self.owner_at(key)
        candidate, eligible = None, "held"
        first = (role == "venv" and key == path_key(self.user_venv)) or role == "global prefix"
        if where != "live":
            owner, reason = "Engram storage", f"{where.capitalize()} copy stays in its current storage role."
        elif owned and not (first and owned.owner == "provisioner"):
            owner, reason = owned.owner, "Environment stays with its recorded owner."
        elif first:
            candidate, owner = "first", "provisioner" if role == "venv" else "shared npm prefix"
            reason = "Provisioner user environment. Takeover requires preflight and approval."
        elif role == "venv" and parent(key) == path_key(self.env_dir) and row["package_roots"]:
            candidate, owner = "next", "standalone venv"
            reason = "Standalone venv layout in Engram's environment root. Confirm ownership at preflight."
        else:
            owner, reason = self.layout_owner(row)
        if candidate:
            if problems := " ".join(dict.fromkeys(filter(None, (record.problem() for record in self.records[key])))):
                owner, reason = "unknown", problems
            else:
                eligible = candidate
        for item in rows:
            item.update(placement=where, owner=owner, reason=reason, candidate=candidate if item is row else None,
                        eligibility=eligible if item is row else "held", actions=["inspect"])
            if owned and owner == owned.owner and owned.path not in item["evidence"]:
                item["evidence"].append(owned.path)
            if owner != "unknown":
                item["actions"].append("future takeover" if item["eligibility"] != "held" else "existing owner")

    @staticmethod
    def layout_owner(row):
        role, manager = row["role"], row["manager"]
        if role in {"runtime", "bundled Node prefix", "bundled project"}:
            return "parent runtime or program", "Bundled packages stay with their parent."
        if role in {"manager storage", "manager launchers"} or manager not in {"pip", "npm"} and not role.endswith("candidate"):
            return manager, "Native manager retains this environment or storage."
        if role in {"global prefix", "project prefix"}:
            return "parent project or program", "Project or program packages stay with their parent."
        return LAYOUT_OWNERS[role]

    def owner_at(self, path):
        path = path_key(path)
        while True:
            if path in self.owners or path == ".":
                return self.owners.get(path)
            path = parent(path)

    def add(self, role, path, evidence, *, name=None, version=None, environment=None,
            owner="unknown", reason=None, actions=None, relationship=None, identity=None):
        key = path_key(path)
        where = self.storage.get(parent(key), self.storage.get(key, "live"))
        if where != "live":
            owner = "copy storage"
            reason = reason or f"{where.capitalize()} copy stays in its current storage role."
            actions = None
        self.components.append({
            "role": role, "path": path, "name": name or path.rsplit("/", 1)[-1],
            "version": version, "environment": environment, "owner": owner, "placement": where,
            "actions": actions or ["inspect"], "reason": reason or "Ownership or identity requires evidence.",
            "evidence": evidence, "relationship": relationship, "identity": identity,
        })

    def python_environments(self):
        sites = []
        evidence = join(self.state_dir, python_registry.FILENAME)

        def read_registry():
            raw = self.read_bytes(self.base, evidence, python_registry._MAX_BYTES)
            data = python_registry._parse(raw)
            python_registry._shape(data, python_registry._FIELDS)
            owner, record = self.installation_owner
            self.python_records.append(record)
            if owner is not None:
                python_registry._validate(self.sys_dir, data, installation=lambda _: owner,
                    plain=lambda root, rel: plain_absolute(root / rel),
                    children=lambda _: (self.base / child for child in self.children.get(self.sys_name, ())))
                return data

        data, _ = self.observe(self.python_records, evidence, "Python registry", read_registry, optional=True)
        for build in (data or {}).get("builds", {}).values():
            folder = self.folder(parent(join(self.sys_name, build["executable_rel"])))
            self.claim(path_key(folder), "Engram Python registry", evidence)
            if folder in self.files:
                self.environment(folder, "pip", "runtime", evidence)
        for env in (data or {}).get("environments", {}).values():
            self.claim(path_key(join(self.sys_name, env["root_rel"])), "Engram Python registry", evidence)
        legacy_exe = path_key(provisioner.portable_python_exe(self.sys_dir).relative_to(self.base).as_posix())
        denied_configs = {parent(path): path for path in self.unavailable.values()
                          if path.rsplit("/", 1)[-1].casefold() == "pyvenv.cfg"}
        for folder, files in self.files.items():
            leaf = folder.rsplit("/", 1)[-1].casefold()
            venv = files.get("pyvenv.cfg") or denied_configs.get(folder)
            binary = next((path for name, path in files.items()
                           if name.startswith("python") and PYTHON.fullmatch(name)), None)
            prefix = parent(folder) if binary or leaf in {"site-packages", "dist-packages"} else None
            if venv:
                self.environment(folder, "pip", "venv", venv)["role"] = "venv"
            elif binary:
                if leaf in {"scripts", "bin"}:
                    if self.file(prefix, "pyvenv.cfg"):
                        continue
                    if any(p.rsplit("/", 1)[-1].casefold() in {"lib", "lib64"} for p in self.children[prefix]):
                        folder = prefix
                role = "runtime" if path_key(binary) == legacy_exe else "runtime candidate"
                self.environment(folder, "pip", role, binary)
            if leaf in {"site-packages", "dist-packages"}:
                container = prefix.rsplit("/", 1)[-1].casefold()
                if re.fullmatch(r"python\d+\.\d+", container):
                    prefix = parent(parent(prefix))
                elif container in {"lib", "lib64"}:
                    prefix = parent(prefix)
                sites.append((folder, prefix))
        for site, prefix in sites:
            row = self.environment(prefix, "pip", "runtime", site, site)
            if row["role"] == "runtime candidate":
                row["role"] = "runtime"
        for row in self.environment_rows():
            if row["manager"] == "pip":
                self.records[path_key(row["path"])].extend(self.python_records)
            if row["role"] == "venv":
                self.venv_records(row)
        return sites

    def venv_records(self, row):
        path = row["path"]
        records = self.records[path_key(path)]
        cfg = self.file(path, "pyvenv.cfg", expected=True)
        self.observe(records, cfg, "Venv configuration", lambda: self.read_venv_config(cfg))
        interpreter = next((exe for directory, binary in INTERPRETERS
                            if (exe := self.file(join(path, directory), binary))), None)
        if interpreter is None:
            options = [self.file(join(path, directory), binary, expected=True)
                       for directory, binary in INTERPRETERS]
            interpreter = next((option for option in options if
                                path_key(option) in self.unavailable or parent(path_key(option)) in self.unavailable),
                               options[0] if os.name == "nt" else options[1])
        _, status = self.observe(records, interpreter, "Venv interpreter record",
                                 lambda: self.read_interpreter(interpreter))
        if status == "valid":
            row["evidence"].append(interpreter)
        if not row["package_roots"]:
            site = self.folder(join(path, "Lib/site-packages"))
            self.observe(records, site, "Venv package root")

    def pip_metadata(self, evidence):
        return pip_metadata(self.read_bytes(self.base, evidence, 256_000))

    def pip_packages(self, sites):
        for site, prefix in sites:
            records = self.records[path_key(prefix)]
            self.observe(records, site, "Python package root")
            for child in dict.fromkeys(self.children[site] + self.unavailable_children.get(path_key(site), [])):
                suffix = "." + child.rsplit(".", 1)[-1].casefold()
                if suffix not in PIP_METADATA:
                    continue
                markers = {layout: self.file(parent(join(child, layout)), layout.rsplit("/", 1)[-1], expected=True)
                           for layout in PIP_METADATA.values()}
                evidence = next((marker for marker in markers.values()
                                 if marker in self.metadata_sizes or path_key(marker) in self.unavailable),
                                markers[PIP_METADATA[suffix]])
                self.pip_distribution(prefix, child, evidence)
            for name, path in self.files[site].items():
                if name.endswith((".egg-info", ".egg")):
                    self.pip_distribution(prefix, path, path if name.endswith(".egg-info") else None)
                elif name.endswith(".egg-link"):
                    self.package(prefix, "pip", path, token(PACKAGE, name[:-9]), None, [path],
                                 identity="inferred",
                                 reason="Legacy editable marker. Linked source was not inspected.")

    def pip_distribution(self, prefix, path, evidence):
        name, version = None, None
        if evidence:
            data, status = self.record(evidence, "Python package metadata", lambda: self.pip_metadata(evidence))
            name, version = data or (None, None)
            if status == "valid" and not (name and version):
                status = "malformed"
                self.limit(evidence, "Python package metadata malformed")
            self.records[path_key(prefix)].append(Observation(evidence, "Python package metadata", status))
        name, version, identity = pip_identity(path.rsplit("/", 1)[-1], name, version)
        reason = {"conflicting": "Distribution metadata conflicts with the directory identity.",
                  "inferred": "Distribution metadata is incomplete. Filename or directory identity is a guess."}.get(identity)
        markers = [evidence or path]
        requested = self.file(path, "requested")
        if requested:
            markers.append(requested)
        direct_url = self.file(path, "direct_url.json")
        if direct_url:
            markers.append(direct_url)
        self.package(prefix, "pip", path, name, version, markers,
                     relationship="requested" if requested else "unknown", identity=identity, reason=reason)

    def node_environments(self):
        module_roots = {}
        for folder, files in self.files.items():
            if folder.rsplit("/", 1)[-1].casefold() == "node_modules":
                if "node_modules" not in parent(folder).casefold().split("/"):
                    module_roots[parent(folder)] = folder
            if "node.exe" in files or "node" in files:
                module_roots.setdefault(folder, None)
        npm_prefix = self.folder(self.npm_prefix)
        if npm_prefix in self.files or path_key(npm_prefix) in self.unavailable:
            module_roots.setdefault(npm_prefix, None)
        prefixes = {}
        for prefix, modules in module_roots.items():
            files = self.files.get(prefix, {})
            lock = next((name for name in NODE_LOCKS if name in files), None)
            binary = files.get("node.exe") or files.get("node")
            bundled = (path_key(prefix) == parent(path_key(npm_prefix)) and binary) or (
                modules and self.file(join(modules, "npm/bin"), "npm-cli.js"))
            if path_key(prefix) == path_key(npm_prefix):
                role = "global prefix"
                records = self.records[path_key(prefix)]
                self.observe(records, prefix, "npm prefix")
                modules_path = modules or self.folder(join(prefix, "node_modules"))
                self.observe(records, modules_path, "npm package root", optional=True)
            elif bundled:
                role = "bundled Node prefix"
            elif binary:
                role = "runtime candidate"
            elif self.owner_at(prefix) and lock is None:
                role = "bundled project"
            else:
                role = "project prefix"
            manager = NODE_LOCKS.get(lock, "npm") if lock is not None else "npm"
            self.environment(prefix, manager, role, binary or modules or prefix, modules)
            if lock and modules:
                self.environment(prefix, manager, role, files[lock])
            prefixes[prefix] = (manager, modules)
        return prefixes

    def node_packages(self, prefixes):
        for prefix, (manager, root) in prefixes.items():
            if root is None:
                continue
            pending = [root]
            shared = path_key(prefix) == path_key(self.npm_prefix)
            for store_entry in self.children.get(self.folder(join(root, ".pnpm")), []):
                modules = self.folder(join(store_entry, "node_modules"))
                if modules in self.files:
                    pending.append(modules)
            while pending:
                modules = pending.pop()
                top = modules == root
                for entry in self.children[modules]:
                    leaf = entry.rsplit("/", 1)[-1]
                    if leaf.startswith("."):
                        continue
                    paths = self.children[entry] if leaf.startswith("@") else [entry]
                    for path in paths:
                        self.node_package(prefix, manager, path, path[len(modules) + 1:], top)
                        nested = self.folder(join(path, "node_modules"))
                        if nested in self.files:
                            pending.append(nested)
            if shared:
                for name in self.peers.keys() | self.npm_receipts:
                    package = join(root, name)
                    for path in (package, parent(package)):
                        if (blocked := self.unavailable.get(path_key(path))) and path != root:
                            self.observe(self.records[path_key(prefix)], blocked, "npm peer package directory")

    def node_package(self, prefix, manager, path, location, top):
        manifest = self.file(path, "package.json", expected=True)
        data, status = self.record(manifest, "npm package manifest", lambda: self.json_record(manifest), optional=True)
        name, version, identity_status = npm_identity(data or {}, location)
        identity, reason = "confirmed", None
        if identity_status == "malformed":
            status = "malformed" if status == "valid" else status
            identity, reason = "inferred", f"npm package manifest {status}. Path identity is a guess."
        elif identity_status == "conflicting":
            status, identity = "conflicting", "conflicting"
            reason = "npm manifest and package location differ. Alias or conflicting identity needs review."
        shared = path_key(prefix) == path_key(self.npm_prefix)
        owner = "unknown" if shared else None
        relationship = ("top-level" if shared else "unknown") if top else "nested dependency"
        evidence = [path if status == "missing" else manifest]
        location_key, name_key = location.casefold(), (name or location).casefold()
        tool = self.peers.get(location_key) or self.peers.get(name_key)
        claim = bool(tool or location_key in self.npm_receipts or name_key in self.npm_receipts)
        records = self.records[path_key(prefix)]
        records.append(Observation(manifest, "Top-level npm peer package manifest", status,
                                   optional=not claim, governs=shared and top and claim))
        if shared and top:
            if identity != "confirmed":
                if not claim and reason:
                    reason += " Excluded from future takeover."
            elif tool:
                data, status, receipt = self.install_receipt(self.folder(join(self.tools_dir, tool)))
                if status == "valid":
                    status = provisioner.install_receipt_status(data, tool, package=name)
                evidence.append(receipt)
                records.append(Observation(receipt, "Provisioner npm peer receipt", status))
                if status == "valid":
                    owner, reason = f"provisioner:{tool}", "Peer stays on the provisioner's install route."
                    if data["declared_version"] != version:
                        reason += " Installed version changed since the receipt."
                    self.add("peer CLI", path, evidence, name=name, version=version, owner=owner,
                             actions=["inspect", "existing owner"], reason=reason)
                else:
                    reason = f"Provisioner npm peer receipt {status}."
                    self.limit(receipt, reason.rstrip("."))
            elif self.catalog_status != "valid":
                reason = f"Provisioner catalog {self.catalog_status}."
            elif claim:
                reason = "Provisioner receipt has no matching npm peer declaration."
                records.append(Observation(manifest, "Provisioner receipt and npm peer declaration", "conflicting"))
            else:
                owner, reason = "user npm", "Top-level package outside the provisioner peer declarations."
        elif shared and reason is None:
            reason = "Nested package in a shared prefix. Ownership follows its top-level package."
        self.package(prefix, manager, path, name or token(PACKAGE, location), version, evidence,
                     owner=owner, relationship=relationship, identity=identity, reason=reason)

    def package(self, prefix, manager, path, name, version, evidence, *, identity, owner=None, reason=None,
                relationship=None):
        if path in self.package_paths:
            return
        self.package_paths.add(path)
        row = self.environments[path_key(prefix)][manager]
        row["package_count" if identity == "confirmed" else "unconfirmed_package_count"] += 1
        self.packages.append((row, path, evidence, name, version, owner, reason, relationship, identity))

    def native_managers(self):
        receipts = {"pipx_metadata.json": "pipx", "uv-receipt.toml": "uv"}
        denied = {(parent(path), name): path for path in self.unavailable.values()
                  if (name := path.rsplit("/", 1)[-1].casefold()) in receipts}
        for path, files in self.files.items():
            parts = path.casefold().split("/")
            leaf = parts[-1]
            if PACKAGE_DIRS.intersection(parts) and leaf != ".pnpm":
                continue
            if leaf in MANAGERS:
                known = path_key(path) == path_key(join(self.sys_name, "data/temp/WinGet")) or (
                    leaf == ".pnpm" and Path(parent(path)).name.casefold() == "node_modules"
                    and any(self.folder(join(child, "node_modules")) in self.files for child in self.children[path])
                )
                self.environment(path, MANAGERS[leaf], "manager storage" if known else "manager storage candidate", path)
            for name, manager in receipts.items():
                if (evidence := files.get(name) or denied.get((path, name))):
                    key = path_key(path)
                    _, status = self.observe(self.records[key], evidence, f"{manager} identity record",
                                             lambda: self.manager_identity(evidence, manager))
                    if status == "valid":
                        self.claim(key, manager, evidence)
                    role = "managed tool environment" if status == "valid" else "managed tool candidate"
                    self.environment(path, manager, role, evidence)
            for program, manager in MANAGER_PROGRAMS.items():
                if program in files:
                    self.environment(path, manager, "manager launchers", files[program])

    def manager_identity(self, evidence, manager):
        raw = self.read_bytes(self.base, evidence, 256_000).decode("utf-8-sig")
        data = apps_catalog.decode(raw) if manager == "pipx" else tomllib.loads(raw)
        if manager == "pipx":
            main = data.get("main_package") if isinstance(data, dict) else None
            if isinstance(main, dict) and token(PACKAGE, main.get("package")) and token(VERSION, main.get("package_version")):
                return
        else:
            tool = data.get("tool")
            requirements = tool.get("requirements") if isinstance(tool, dict) else None
            if isinstance(requirements, list) and requirements and all(
                isinstance(item, dict) and token(PACKAGE, item.get("name")) for item in requirements
            ):
                return
        raise ValueError("Manager identity is missing or invalid")

    def inventory_roles(self):
        for row in self.environment_rows():
            if row["role"] in {"runtime", "runtime candidate", "bundled Node prefix", "manager launchers",
                               "manager storage", "manager storage candidate", "managed tool environment",
                               "managed tool candidate"}:
                role = "runtime" if "runtime" in row["role"] or row["role"] == "bundled Node prefix" else "manager"
                self.add(role, row["path"], row["evidence"], owner=row["owner"], reason=row["reason"])
        core_file = path_key(join(self.sys_name, "core/version.json"))
        for folder, files in self.files.items():
            if not files:
                continue
            parts = set(folder.casefold().split("/"))
            owned = self.owner_at(folder)
            owner, evidence = (owned.owner, owned.path) if owned else ("unknown", None)
            for name, path in files.items():
                suffix = "." + name.rsplit(".", 1)[-1]
                markers = [path, evidence] if evidence else [path]
                if path in self.package_paths:
                    continue
                if name == "version.json" and path_key(path) == core_file:
                    data, _ = self.record(path, "Core version", lambda: self.json_record(path))
                    self.add("core", path, markers, name="Engram", owner="Engram",
                             version=token(VERSION, (data or {}).get("version")),
                             actions=["inspect", "existing owner"], reason="Engram core uses its release lifecycle.")
                    continue
                if suffix == ".pth" and folder.rsplit("/", 1)[-1].casefold() in {"site-packages", "dist-packages"}:
                    role = "Python startup file"
                elif suffix in MODELS:
                    role = "model"
                elif name == "skill.md":
                    role = "skill"
                elif name in {"plugin.json", "extension.vsixmanifest"} or (
                    parts & {"plugins", "extensions"} and suffix in {".dll", ".so", ".dylib"}
                ):
                    role = "plugin"
                elif name == "pack.json" or suffix in {".vsix", ".nupkg"} or ("packs" in parts and suffix == ".zip"):
                    role = "pack"
                elif suffix in SERVICES or (suffix in {".xml", ".plist"} and parts & {"tasks", "services", "scheduled-tasks"}):
                    role = "service"
                elif suffix in {".cmd", ".bat", ".ps1"} and not parts & {"node_modules", "site-packages"}:
                    role = "launcher"
                elif suffix in {".exe", ".appimage"} and name not in MANAGER_PROGRAMS and name != "node.exe" and not PYTHON.fullmatch(name):
                    manual = parent(path_key(folder)) == path_key(self.tools_dir) and (
                        self.manual_tools.get(Path(path_key(folder)).name) == Path(path_key(path)).name)
                    role = "peer CLI" if manual else "portable" if owned else "unknown"
                    self.add(role, path, markers, owner=owner,
                             actions=["inspect", "existing owner"] if owned else None,
                             reason="Existing install receipt identifies the lifecycle owner." if owned else None)
                    continue
                else:
                    continue
                self.add(role, path, markers, name=folder.rsplit("/", 1)[-1] if role == "skill" else None,
                         owner="unknown" if role == "service" else owner, reason=COMPONENT_REASONS[role])

    def read_venv_config(self, evidence):
        raw = self.read_bytes(self.base, evidence, 32_000).decode("utf-8-sig")
        if not any(key.strip().lower() == "home" and value.strip()
                   for key, _, value in (line.partition("=") for line in raw.splitlines())):
            raise ValueError("Venv home is missing")

    def read_interpreter(self, evidence):
        self.directory(parent(evidence))
        with self.metadata(evidence).open("rb") as stream:
            stream.read(1)

    def run(self):
        self.scan()
        self.load_owners()
        self.signed_packs()
        sites = self.python_environments()
        prefixes = self.node_environments()
        self.native_managers()
        self.pip_packages(sites)
        self.node_packages(prefixes)
        for key, rows in self.environments.items():
            self.records[key].extend(self.app_records)
            self.classify_environment(key, list(rows.values()))
        for row, path, evidence, name, version, owner, reason, relationship, identity in self.packages:
            self.add("package", path, evidence, name=name, version=version,
                     environment={"path": row["path"], "manager": row["manager"]}, owner=owner or row["owner"],
                     reason=reason or row["reason"], relationship=relationship, identity=identity)
        self.inventory_roles()


def environment_table(environments):
    priority = {"first": 0, "next": 1, None: 2}
    return sorted(environments, key=lambda row: (
        row["eligibility"] == "held", priority[row["candidate"]], row["path"].casefold(), row["manager"]
    ))


def inspect_environments(root):
    start = perf_counter()
    root = Path(os.path.abspath(root))
    scan = Survey(root)
    scan.run()
    environments = environment_table(scan.environment_rows())
    grouped = {row["path"] for row in environments if row["placement"] in {"cache", "staged"}}
    size = 0
    for row in environments:
        path = row["path"]
        if path in grouped:
            row["size_bytes"] = scan.sizes.get(path, 0)
    for path in grouped:
        if not any(p.as_posix() in grouped for p in PurePosixPath(path).parents):
            size += scan.sizes.get(path, 0)
    return {
        "installation": root.name, "root": str(root),
        "folders_scanned": len(scan.files),
        "counts": dict(Counter(row["role"] for row in scan.components)),
        "environments": environments,
        "temporary_storage": {"environment_count": sum("size_bytes" in row for row in environments),
                              "size_bytes": size},
        "components": sorted(scan.components, key=lambda row: (row["path"].casefold(), row["role"])),
        "limits": sorted(scan.limits, key=lambda row: (row["path"].casefold(), row["reason"])),
        "seconds": round(perf_counter() - start, 3),
    }
