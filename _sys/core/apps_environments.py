"""Static component and installed package inventory for portable installations."""

import os
import re
import tomllib
from collections import Counter, defaultdict
from functools import cached_property
from pathlib import Path, PurePosixPath
from time import perf_counter
from typing import NamedTuple

from core import apps_catalog, apps_store, pack_installed, provisioner, python_registry
from core.apps_inventory_scan import (
    MODELS, NODE_LOCKS, PACKAGE_DIRS, PYTHON, SERVICES, InventoryScan, join, parent, path_key, plain_absolute,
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
            data, status = self.record(evidence, "Provisioner receipt", lambda: provisioner.read_install_receipt(
                self.base / evidence, read=lambda _: self.json_record(evidence)), optional=True)
            if data is not None:
                kind = "runtime" if parent(key) == path_key(self.env_dir) else "tool"
                status = provisioner.install_receipt_status(data, Path(key).name, kind=kind)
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
        values = {}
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
        return token(PACKAGE, values.get(b"name")), token(VERSION, values.get(b"version"))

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
        leaf = path.rsplit("/", 1)[-1]
        fallback = PIP_FALLBACK.fullmatch(leaf)
        guessed_name = token(PACKAGE, fallback[1] if fallback else leaf.split(".egg", 1)[0])
        guessed_version = fallback[2] if fallback else None
        normalized = lambda value: re.sub(r"[-_.]+", "-", value.casefold())
        conflict = bool(fallback and ((name and normalized(name) != normalized(fallback[1]))
                                      or (version and pip_version(version) != pip_version(fallback[2]))))
        identity, reason = ("conflicting", "Distribution metadata conflicts with the directory identity.") if conflict else (
            ("confirmed", None) if name and version else
            ("inferred", "Distribution metadata is incomplete. Filename or directory identity is a guess.")
        )
        markers = [evidence or path]
        requested = self.file(path, "requested")
        if requested:
            markers.append(requested)
        direct_url = self.file(path, "direct_url.json")
        if direct_url:
            markers.append(direct_url)
        self.package(prefix, "pip", path, name or guessed_name, version or guessed_version, markers,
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
        name, version = token(PACKAGE, (data or {}).get("name")), token(VERSION, (data or {}).get("version"))
        identity, reason = "confirmed", None
        if not name or not version:
            status = "malformed" if status == "valid" else status
            identity, reason = "inferred", f"npm package manifest {status}. Path identity is a guess."
        elif path_key(name) != path_key(location):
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
                if not claim:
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
