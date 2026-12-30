"""Static component and installed package inventory for portable installations."""

import errno
import os
import re
import stat
from collections import Counter
from pathlib import Path, PurePosixPath
from time import perf_counter

from core import apps_catalog, pack_installed, provisioner

PRIVATE = {
    ".git", ".ssh", ".aws", "credentials", "secrets", "tokens", "private",
    "chats", "chat", "conversations", "history", "histories", "sessions",
    "session", "logs", "globalstorage", "workspacestorage",
}
RECOVERY = {"backup", "backups", "archive", "rollback", "recovery"}
CACHE = {"cache", ".cache", "cacheddata", "pip-cache", "npm-cache", "uv-cache"}
STAGING = {"temp", "tmp", ".tmp", "staging", ".staging"}
NODE_LOCKS = {
    "pnpm-lock.yaml": "pnpm", "yarn.lock": "yarn", "bun.lock": "bun",
    "bun.lockb": "bun", "npm-shrinkwrap.json": "npm", "package-lock.json": "npm",
}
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
MODELS = {".gguf", ".onnx", ".safetensors", ".tflite", ".ggml", ".mlmodel", ".pt", ".pth"}
SERVICES = {".service", ".timer", ".task", ".job"}
SUFFIXES = MODELS | SERVICES | {
    ".exe", ".appimage", ".dll", ".so", ".dylib", ".cmd", ".bat", ".ps1",
    ".zip", ".vsix", ".nupkg", ".egg-info", ".egg-link", ".plist", ".xml",
}
MARKERS = set(NODE_LOCKS) | {
    "package.json", "metadata", "pkg-info", "requested", "direct_url.json", "pyvenv.cfg",
    "skill.md", "plugin.json", "extension.vsixmanifest", ".install_manifest.json",
    "pack.json", "pipx_metadata.json", "uv-receipt.toml", "tool-catalog.v1.json",
    "python-registry.json", "package-registry.json", "ownership.json", "version.json", "active.json",
}
PYTHON = re.compile(r"python(?:\d+(?:\.\d+)?)?(?:\.exe)?$", re.I)
PACKAGE = re.compile(r"(?:@[\w.-]+/)?[\w][\w.+-]{0,149}", re.ASCII)
VERSION = re.compile(r"[vV]?[0-9][0-9A-Za-z.+!_~-]{0,89}")
PIP_SUFFIXES = (".dist-info", ".egg-info", ".egg")
PIP_FALLBACK = re.compile(r"(.+?)-([0-9][0-9A-Za-z.+!_~-]*)\.(?:dist-info|egg-info|egg)$", re.I)
TEXT_CONTROLS = {code: f"\\x{code:02x}" for code in (*range(32), *range(127, 160))}


def native(path):
    """Use the Windows long-path namespace without resolving a target."""
    path = os.fspath(path)
    if os.name != "nt" or path.startswith("\\\\?\\"):
        return Path(path)
    if path.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + path[2:])
    return Path("\\\\?\\" + path)


def linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def plain_absolute(path):
    path = Path(os.path.abspath(path))
    for part in (*reversed(path.parents), path):
        try:
            info = native(part).lstat()
        except FileNotFoundError:
            continue
        if linked(info):
            raise OSError(errno.ELOOP, "Path traverses a link or reparse point")
    return native(path)


def join(parent, name):
    return f"{parent}/{name}" if parent != "." else name


def parent(path):
    return path.rpartition("/")[0] or "."


def placement(parts):
    words = set(parts)
    if words & RECOVERY or any(word.startswith("rollback_") for word in parts):
        return "backup"
    if words & CACHE:
        return "cache"
    if words & STAGING or any(word.startswith((".tmp_", ".new.", ".update_test")) for word in parts):
        return "staged"
    return "live"


def token(pattern, value):
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


class Survey:
    def __init__(self, root):
        self.root = root
        self.base = native(root)
        self.files = {}
        self.children = {}
        self.limits = []
        self.environments = {}
        self.components = []
        self.owners = {}
        self.peers = {}
        self.manual_tools = {}
        self.package_paths = set()

    def locate_system(self):
        candidates = [path for path in self.children.get(".", []) if self.file(join(path, "core"), "dispatch.bat")]
        self.sys_name = "_sys"
        if "_sys" not in self.files and len(candidates) == 1:
            self.sys_name = candidates[0]
        self.sys_dir = self.base / self.sys_name
        self.env_dir = join(self.sys_name, "env")
        self.tools_dir = join(self.sys_name, "tools")
        self.state_dir = join(self.sys_name, "data/state")
        self.npm_prefix = provisioner.npm_global_dir(self.sys_dir).relative_to(self.base).as_posix()
        self.user_venv = provisioner.venv_python_exe(self.sys_dir).parents[1].relative_to(self.base).as_posix()

    def limit(self, path, reason, error=None):
        row = {"path": path, "reason": reason}
        if error is not None:
            row.update(errno=error.errno, winerror=getattr(error, "winerror", None))
        self.limits.append(row)

    def scan(self):
        try:
            self.base = plain_absolute(self.root)
        except OSError as error:
            self.limit(".", "root inaccessible or linked", error)
            return
        pending = ["."]
        while pending:
            path = pending.pop()
            files = self.files[path] = {}
            children = self.children[path] = []
            try:
                with os.scandir(self.base / path) as entries:
                    for entry in entries:
                        name = entry.name.casefold()
                        child = join(path, entry.name)
                        keep = name in MARKERS or "." + name.rsplit(".", 1)[-1] in SUFFIXES or PYTHON.fullmatch(name)
                        try:
                            if not (keep or entry.is_dir(follow_symlinks=False) or entry.is_symlink()
                                    or (os.name == "nt" and entry.is_junction())):
                                continue
                            info = entry.stat(follow_symlinks=False)
                            if linked(info):
                                self.limit(child, "link or reparse point skipped")
                            elif stat.S_ISDIR(info.st_mode):
                                if name in PRIVATE or name.startswith(".scratch-"):
                                    self.limit(child, "private directory excluded")
                                else:
                                    children.append(child)
                                    pending.append(child)
                            elif keep and stat.S_ISREG(info.st_mode):
                                files[name] = child
                        except OSError as error:
                            self.limit(child, "entry unavailable", error)
            except OSError as error:
                self.limit(path, "directory unavailable", error)

    def file(self, folder, name):
        return self.files.get(folder, {}).get(name)

    def metadata(self, evidence):
        # A metadata read must still be a small regular file after discovery.
        path = plain_absolute(self.root / evidence)
        info = path.lstat()
        if linked(info) or not stat.S_ISREG(info.st_mode):
            raise OSError(errno.ELOOP, "Metadata unavailable or linked")
        if info.st_size > 3_000_000:
            raise OSError(errno.EFBIG, "Metadata exceeds inventory limit")
        return path

    def json(self, evidence):
        if evidence:
            try:
                data = apps_catalog.read(self.metadata(evidence))
                if not isinstance(data, dict):
                    raise ValueError("Expected object")
                return data
            except OSError as error:
                self.limit(evidence, "metadata unavailable", error)
            except (ValueError, RecursionError):
                self.limit(evidence, "invalid metadata")
        return {}

    def load_owners(self, active_state):
        candidates = (self.sys_name, join(self.sys_name, "defaults"))
        catalog_name = provisioner.TOOL_CATALOG_FILENAME
        # The provisioner chooses the live declaration before its defaults.
        # Refuse the reader if either of those locations leads through a link.
        if any(self.file(folder, catalog_name) for folder in candidates):
            try:
                for folder in candidates:
                    path = plain_absolute(self.root / folder / catalog_name)
                    if path.exists():
                        self.metadata(join(folder, catalog_name))
                catalog = provisioner._load_tool_catalog(self.sys_dir)
            except OSError as error:
                self.limit(join(self.sys_name, catalog_name), "owner catalog unavailable", error)
            else:
                entries = catalog.get("tools", []) if isinstance(catalog, dict) else []
                for item in entries if isinstance(entries, list) else []:
                    if not isinstance(item, dict):
                        continue
                    install, source = item.get("install"), item.get("source")
                    if not isinstance(install, dict) or not isinstance(source, dict):
                        continue
                    tool = token(PACKAGE, item.get("tool_id"))
                    if not tool or "/" in tool:
                        continue
                    update = item.get("update")
                    if isinstance(update, dict) and update.get("mechanism") == "manual":
                        self.manual_tools[tool] = update.get("bin")
                    name = token(PACKAGE, source.get("discovery_id"))
                    if name and install.get("mechanism") == "npm_peer":
                        key = name.casefold()
                        self.peers[key] = tool if key not in self.peers else None

        state = join(self.sys_name, active_state)
        registry = self.json(self.file(parent(state), "active.json"))
        for name, row in registry.items():
            if not isinstance(row, dict) or not token(PACKAGE, name) or "/" in name:
                continue
            generation = row.get("generation", row.get("ref"))
            if isinstance(generation, str) and re.fullmatch("[0-9a-f]{64}", generation):
                folder = join(self.sys_name, f"data/apps/programs/{name}/{generation}")
                self.owners[folder] = ("Engram apps", state)

        for folder, files in self.files.items():
            evidence = files.get(".install_manifest.json")
            if not evidence or placement(folder.casefold().split("/")) != "live":
                continue
            if not folder.casefold().startswith((self.tools_dir.casefold() + "/", self.env_dir.casefold() + "/")):
                continue
            receipt = self.json(evidence)
            if receipt.get("tool") == folder.rsplit("/", 1)[-1] or receipt.get("declared_version"):
                self.owners[folder] = ("provisioner", evidence)

    def signed_packs(self):
        evidence = self.file(self.state_dir, "package-registry.json")
        if not evidence:
            return
        try:
            raw = pack_installed._registry_bytes(self.sys_dir)
            if raw is None:
                raise ValueError("Missing package registry")
            owner, entries = pack_installed._registry(self.sys_dir, None, raw)
        except (OSError, ValueError, RecursionError):
            self.limit(evidence, "pack registry unavailable or invalid")
            return
        for package, row in entries.items():
            slot = row["slot_rel"]
            path = join(self.sys_name, slot)
            marker = self.file(join(path, "state"), "ownership.json")
            try:
                pack_installed._verify_owner(self.sys_dir, owner, row)
            except (OSError, ValueError, RecursionError):
                self.add("pack", path, [evidence], name=package,
                         reason="Pack registry lists this slot. Its local owner receipt needs review.")
            else:
                self.add("pack", path, [evidence, marker or join(path, "state/ownership.json")],
                         name=package, owner="Engram packs", actions=["inspect", "existing owner"],
                         reason="Pack owner receipt matches the registry. Manage through the signed pack lifecycle.")

    def environment(self, path, manager, role, evidence, package_root=None):
        row = self.environments.setdefault((path, manager), {
            "path": path, "manager": manager, "role": role, "package_count": 0,
            "package_roots": [], "evidence": [],
        })
        if evidence and evidence not in row["evidence"]:
            row["evidence"].append(evidence)
        if package_root and package_root not in row["package_roots"]:
            row["package_roots"].append(package_root)
        return row

    def classify_environment(self, row):
        path = row["path"].casefold()
        parts = path.split("/")
        role = row["role"]
        where = placement(parts)
        row.update(placement=where, eligibility="held", actions=["inspect"], owner="unknown")
        if where != "live":
            row["reason"] = f"{where.capitalize()} copy stays in its current storage role."
        elif (path, role) in {(self.user_venv.casefold(), "venv"), (self.npm_prefix.casefold(), "global prefix")}:
            row.update(eligibility="first", owner="provisioner",
                       reason="Provisioner user environment. Whole-environment takeover requires preflight and approval.")
        elif role in {"runtime", "bundled Node prefix", "bundled project"}:
            row.update(owner="parent runtime or program", reason="Bundled packages stay with their parent.")
        elif role in {"manager storage", "manager launchers", "managed tool environment"} or row["manager"] not in {"pip", "npm"}:
            row.update(owner=row["manager"], reason="Native manager retains this environment or storage.")
        elif role == "venv" and parent(path) == self.env_dir.casefold():
            row["reason"] = "Other venv. Confirm independent ownership before considering takeover."
        elif role == "venv":
            row["reason"] = "Venv ownership is unverified. Keep its current program or project binding."
        else:
            row.update(owner="parent project or program", reason="Project or program packages stay with their parent.")

    def add(self, role, path, evidence, *, name=None, version=None, environment=None,
            owner="unknown", reason=None, actions=None, relationship=None):
        where = placement(path.casefold().split("/"))
        if where != "live":
            owner = "copy storage"
            reason = f"{where.capitalize()} copy stays in its current storage role."
            actions = None
        self.components.append({
            "role": role, "path": path, "name": name or path.rsplit("/", 1)[-1],
            "version": version, "environment": environment, "owner": owner, "placement": where,
            "actions": actions or ["inspect"], "reason": reason or "Ownership or identity requires evidence.",
            "evidence": evidence, "relationship": relationship,
        })

    def python_environments(self):
        sites = []
        evidence = self.file(self.state_dir, "python-registry.json")
        registry = self.json(evidence)
        builds = registry.get("builds", {})
        for row in builds.values() if isinstance(builds, dict) else []:
            executable = row.get("executable_rel") if isinstance(row, dict) else None
            if not isinstance(executable, str):
                continue
            folder = join(self.sys_name, executable.replace("\\", "/").rpartition("/")[0])
            if folder in self.files:
                self.environment(folder, "pip", "runtime", evidence)
        for folder, files in self.files.items():
            prefix = parent(folder)
            leaf = folder.rsplit("/", 1)[-1].casefold()
            venv = files.get("pyvenv.cfg")
            binary = next((path for name, path in files.items() if PYTHON.fullmatch(name)), None)
            if venv:
                self.environment(folder, "pip", "venv", venv)["role"] = "venv"
            elif binary:
                if leaf in {"scripts", "bin"}:
                    if self.file(prefix, "pyvenv.cfg"):
                        continue
                    if any(p.rsplit("/", 1)[-1].casefold() in {"lib", "lib64"} for p in self.children[prefix]):
                        folder = prefix
                self.environment(folder, "pip", "runtime", binary)
            if leaf in {"site-packages", "dist-packages"}:
                container = prefix.rsplit("/", 1)[-1].casefold()
                if re.fullmatch(r"python\d+\.\d+", container):
                    prefix = parent(parent(prefix))
                elif container in {"lib", "lib64"}:
                    prefix = parent(prefix)
                sites.append((folder, prefix))
        for site, prefix in sites:
            self.environment(prefix, "pip", "runtime", site, site)
        return sites

    def pip_metadata(self, evidence):
        values = {}
        if evidence:
            try:
                with self.metadata(evidence).open("rb") as stream:
                    remaining = 256_000
                    while remaining > 0:
                        line = stream.readline(min(remaining, 8192))
                        remaining -= len(line)
                        if not line.strip():
                            break
                        name, _, value = line.partition(b":")
                        if name.lower() in {b"name", b"version"}:
                            values[name.lower()] = value.strip().decode("utf-8", "replace")
                        if len(values) == 2:
                            break
            except OSError as error:
                self.limit(evidence, "distribution metadata unavailable", error)
        return token(PACKAGE, values.get(b"name")), token(VERSION, values.get(b"version"))

    def pip_packages(self, sites):
        for site, prefix in sites:
            for child in self.children[site]:
                if child.casefold().endswith(PIP_SUFFIXES):
                    evidence = self.file(child, "metadata") or self.file(child, "pkg-info")
                    evidence = evidence or self.file(child + "/EGG-INFO", "pkg-info")
                    self.pip_distribution(prefix, child, evidence)
            for name, path in self.files[site].items():
                if name.endswith(".egg-info"):
                    self.pip_distribution(prefix, path, path)
                elif name.endswith(".egg-link"):
                    self.package(prefix, "pip", path, token(PACKAGE, name[:-9]), None, [path],
                                 reason="Legacy editable marker. Linked source was not inspected.")

    def pip_distribution(self, prefix, path, evidence):
        name, version = self.pip_metadata(evidence)
        leaf = path.rsplit("/", 1)[-1]
        fallback = PIP_FALLBACK.fullmatch(leaf)
        name = name or token(PACKAGE, fallback[1] if fallback else leaf.split(".egg", 1)[0])
        version = version or (fallback[2] if fallback else None)
        markers = [evidence or path]
        requested = self.file(path, "requested")
        if requested:
            markers.append(requested)
        direct_url = self.file(path, "direct_url.json")
        if direct_url:
            markers.append(direct_url)
        self.package(prefix, "pip", path, name, version, markers,
                     relationship="requested" if requested else "unknown",
                     reason=None if evidence and name and version else "Distribution identity needs complete metadata.")

    def node_environments(self):
        module_roots = {}
        for folder in self.files:
            parts = folder.casefold().split("/")
            if parts[-1] == "node_modules" and parts.count("node_modules") == 1:
                module_roots[parent(folder)] = folder
        if self.npm_prefix in self.files:
            module_roots.setdefault(self.npm_prefix, None)
        prefixes = {}
        for prefix, modules in module_roots.items():
            files = self.files.get(prefix, {})
            lock = next((name for name in NODE_LOCKS if name in files), None)
            bundled = "node.exe" in files or "node" in files or (
                prefix.rsplit("/", 1)[-1].casefold().startswith("npm-")
                and modules is not None and join(modules, "npm") in self.files
            )
            if prefix.casefold() == self.npm_prefix.casefold():
                role = "global prefix"
            elif bundled:
                role = "bundled Node prefix"
            elif prefix.casefold().startswith((self.env_dir.casefold() + "/", self.tools_dir.casefold() + "/")):
                role = "bundled project" if lock is None else "project prefix"
            else:
                role = "project prefix"
            manager = NODE_LOCKS.get(lock, "npm") if lock is not None else "npm"
            self.environment(prefix, manager, role, modules or files.get(lock or "") or prefix, modules)
            if lock and modules:
                self.environment(prefix, manager, role, files[lock])
            prefixes[prefix] = (manager, modules)
        return prefixes

    def node_packages(self, prefixes):
        for prefix, (manager, root) in prefixes.items():
            if root is None:
                continue
            pending = [(root, True)]
            for store_entry in self.children.get(join(root, ".pnpm"), []):
                modules = join(store_entry, "node_modules")
                if modules in self.files:
                    pending.append((modules, False))
            while pending:
                modules, top = pending.pop()
                for entry in self.children[modules]:
                    leaf = entry.rsplit("/", 1)[-1]
                    if leaf.startswith("."):
                        continue
                    paths = self.children[entry] if leaf.startswith("@") else [entry]
                    for path in paths:
                        manifest = self.file(path, "package.json")
                        data = self.json(manifest)
                        name = token(PACKAGE, data.get("name")) or token(PACKAGE, path[len(modules) + 1:])
                        version = token(VERSION, data.get("version"))
                        self.node_package(prefix, manager, path, name, version, manifest, top)
                        nested = join(path, "node_modules")
                        if nested in self.files:
                            pending.append((nested, False))

    def node_package(self, prefix, manager, path, name, version, manifest, top):
        evidence = [manifest or path]
        if prefix.casefold() == self.npm_prefix.casefold() and top and name:
            key = name.casefold()
            if key in self.peers:
                tool = self.peers[key]
                receipt = self.file(join(self.tools_dir, tool), ".install_manifest.json") if tool else None
                data = self.json(receipt)
                declared = token(VERSION, data.get("declared_version"))
                if (receipt and data.get("tool") == tool and data.get("url") == f"npm:{name}"
                        and version and declared in (None, version)):
                    evidence.append(receipt)
                    self.package(prefix, manager, path, name, version, evidence,
                                 owner=f"provisioner:{tool}", relationship="top-level",
                                 reason="Peer remains on the provisioner's install route.")
                    self.add("peer CLI", path, evidence, name=name, version=version,
                             owner=f"provisioner:{tool}", actions=["inspect", "existing owner"],
                             reason="Provisioner peer uses its current manual install and update route.")
                else:
                    self.package(prefix, manager, path, name, version, evidence, owner="unknown",
                                 reason="Catalog matches a provisioner peer, but its owner receipt or identity is unconfirmed.")
                return
            if manifest and version:
                self.package(prefix, manager, path, name, version, evidence,
                             owner="user npm", relationship="top-level")
                return
        if prefix.casefold() == self.npm_prefix.casefold():
            self.package(prefix, manager, path, name, version, evidence, owner="unknown",
                         reason="Shared prefix dependency or incomplete identity. Confirm which roots own it.")
            return
        self.package(prefix, manager, path, name, version, evidence,
                     relationship="unknown" if top else "nested dependency",
                     reason=None if manifest and name and version else "Installed package metadata is incomplete.")

    def package(self, prefix, manager, path, name, version, evidence, *, owner=None, reason=None,
                relationship=None):
        if path in self.package_paths:
            return
        self.package_paths.add(path)
        row = self.environments[prefix, manager]
        row["package_count"] += 1
        self.add("package", path, evidence, name=name, version=version,
                 environment={"path": prefix, "manager": manager}, owner=owner or row["owner"],
                 reason=reason or row["reason"], relationship=relationship)

    def native_managers(self):
        for path, files in self.files.items():
            parts = path.casefold().split("/")
            leaf = parts[-1]
            if "site-packages" in parts or ("node_modules" in parts and leaf != ".pnpm"):
                continue
            if leaf in MANAGERS:
                self.environment(path, MANAGERS[leaf], "manager storage", path)
            for name, manager in (("pipx_metadata.json", "pipx"), ("uv-receipt.toml", "uv")):
                if name in files:
                    self.environment(path, manager, "managed tool environment", files[name])
            for program, manager in MANAGER_PROGRAMS.items():
                if program in files:
                    self.environment(path, manager, "manager launchers", files[program])

    def inventory_roles(self):
        folder_owners = {}
        for (path, _), row in self.environments.items():
            if row["role"] in {"runtime", "bundled Node prefix", "manager launchers",
                               "manager storage", "managed tool environment"}:
                role = "runtime" if row["role"] in {"runtime", "bundled Node prefix"} else "manager"
                owned = self.owners.get(path)
                self.add(role, path, row["evidence"] + ([owned[1]] if owned else []),
                         owner=owned[0] if owned else row["owner"], reason=row["reason"])
        for folder, files in self.files.items():
            parts = set(folder.casefold().split("/"))
            owned = self.owners.get(folder)
            prefix = folder
            while prefix not in folder_owners and prefix != "." and not owned:
                prefix = parent(prefix)
                owned = self.owners.get(prefix)
            owned = owned or folder_owners.get(prefix)
            folder_owners[folder] = owned
            for name, path in files.items():
                suffix = "." + name.rsplit(".", 1)[-1]
                owner, evidence = owned if owned else ("unknown", None)
                markers = [path, evidence] if evidence else [path]
                if path in self.package_paths:
                    continue
                if path.casefold() == join(self.sys_name.casefold(), "core/version.json"):
                    self.add("core", path, markers, name="Engram", owner="Engram",
                             version=token(VERSION, self.json(path).get("version")),
                             actions=["inspect", "existing owner"], reason="Engram core uses its release lifecycle.")
                elif suffix in MODELS:
                    self.add("model", path, markers, owner=owner,
                             reason="Model reference requires a complete verified revision manifest.")
                elif name == "skill.md":
                    self.add("skill", path, markers, name=Path(folder).name, owner=owner,
                             reason="Skill manifest observed. Host and payload identity require verification.")
                elif name in {"plugin.json", "extension.vsixmanifest"} or (
                    parts & {"plugins", "extensions"} and suffix in {".dll", ".so", ".dylib"}
                ):
                    self.add("plugin", path, markers, owner=owner,
                             reason="Plugin evidence observed. Host and payload identity require verification.")
                elif name == "pack.json" or suffix in {".vsix", ".nupkg"} or ("packs" in parts and suffix == ".zip"):
                    self.add("pack", path, markers, owner=owner,
                             reason="Pack evidence observed. Use its owner after signature and identity checks.")
                elif suffix in SERVICES or (suffix in {".xml", ".plist"} and parts & {"tasks", "services", "scheduled-tasks"}):
                    self.add("service", path, markers, reason="File descriptor alone does not establish host registration.")
                elif suffix in {".cmd", ".bat", ".ps1"} and not parts & {"node_modules", "site-packages"}:
                    self.add("launcher", path, markers, owner=owner,
                             reason="Launcher stays with its current owner. Target was not executed or resolved.")
                elif name in MANAGER_PROGRAMS or PYTHON.fullmatch(name) or name == "node.exe":
                    continue
                elif suffix in {".exe", ".appimage"}:
                    manual = parent(folder) == self.tools_dir and self.manual_tools.get(Path(folder).name) == Path(path).name
                    role = "peer CLI" if manual else "portable" if owned else "unknown"
                    self.add(role, path, markers, owner=owner,
                             actions=["inspect", "existing owner"] if owned else None,
                             reason="Existing install receipt identifies the lifecycle owner." if owned else None)

    def run(self, active_state):
        self.scan()
        self.locate_system()
        self.load_owners(active_state)
        self.signed_packs()
        sites = self.python_environments()
        prefixes = self.node_environments()
        self.native_managers()
        for row in self.environments.values():
            self.classify_environment(row)
        self.pip_packages(sites)
        self.node_packages(prefixes)
        self.inventory_roles()
        affected = set()
        limited = {row["path"].casefold() for row in self.limits}
        for path in limited:
            affected.add(path)
            while path != ".":
                path = parent(path)
                affected.add(path)
        for row in self.environments.values():
            if row["eligibility"] != "first":
                continue
            scope = row["path"].casefold()
            if scope in affected or any(p.as_posix() in limited for p in PurePosixPath(scope).parents):
                row.update(eligibility="held", reason="Unexamined entries overlap the user environment. Review coverage limits before takeover.")


def environment_table(environments):
    priority = {"first": 0, "held": 1}
    return sorted(environments, key=lambda row: (
        priority[row["eligibility"]], row["path"].casefold(), row["manager"]
    ))


def inspect_environments(root, active_state):
    start = perf_counter()
    root = Path(os.path.abspath(root))
    scan = Survey(root)
    scan.run(active_state)
    return {
        "installation": root.name, "root": str(root),
        "folders_scanned": len(scan.files),
        "counts": dict(Counter(row["role"] for row in scan.components)),
        "environments": environment_table(scan.environments.values()),
        "components": sorted(scan.components, key=lambda row: (row["path"].casefold(), row["role"])),
        "limits": sorted(scan.limits, key=lambda row: (row["path"].casefold(), row["reason"])),
        "seconds": round(perf_counter() - start, 3),
    }


def _text_lines(report):
    for install in report["installations"]:
        yield f"{install['root']}  ({install['folders_scanned']} folders, {install['seconds']:.3f}s)"
        yield "Environments"
        for row in install["environments"]:
            yield (f"  {row['path']}  {row['manager']}  {row['package_count']} packages  "
                   f"{row['eligibility']}  {row['owner']}  {row['reason']}  "
                   f"[{', '.join(row['evidence'])}]")
        yield "Components"
        for row in install["components"]:
            version = f" {row['version']}" if row["version"] else ""
            yield (f"  {row['path']}  {row['role']}  {row['name']}{version}  {row['owner']}  "
                   f"{', '.join(row['actions'])}  {row['reason']}  [{', '.join(row['evidence'])}]")
        yield "Coverage limits"
        for row in install["limits"]:
            yield f"  {row['path']}  {row['reason']}"


def text_lines(report):
    for line in _text_lines(report):
        yield line.translate(TEXT_CONTROLS)
