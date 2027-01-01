"""Read-only inventory of Engram's fixed npm global prefix."""

import json
import ntpath
import os
import posixpath
import re
import stat
import sys
from collections import defaultdict, deque

from core import manual_update, provisioner
from core.apps_environments import PACKAGE, READ_ERRORS, npm_identity, token
from core.apps_inventory_scan import join, linked, metadata_json, path_key, plain_absolute

SCOPE = re.compile(r"@[\w.-]+", re.ASCII)
STANDALONE_SUFFIXES = {".exe", ".com", ".bat"}
LAUNCHER_NOTE = "The preview checks launcher and target file presence. Whether they work is untested."


def _leaf(value):
    return (isinstance(value, str) and value not in {"", ".", ".."}
            and ntpath.basename(value) == value and not ntpath.isreserved(value))


def _bins(data):
    bins = data.get("bin")
    if isinstance(bins, str):
        bins = {data["name"]: bins} if isinstance(data.get("name"), str) else {}
    elif isinstance(bins, list):
        bins = {ntpath.basename(entry.rstrip("/\\")): entry for entry in bins}
    if not isinstance(bins, dict):
        return {}
    commands = {}
    for command, entry in bins.items():
        leaf = posixpath.basename(command.replace("\\", "/").replace(":", "/").rstrip("/"))
        if isinstance(entry, str) and leaf not in {"", ".", ".."}:
            target = posixpath.normpath("/" + entry.replace("\\", "/").lstrip("/")).lstrip("/")
            if target:
                commands[leaf] = target
    return commands


def _target(directory, relative):
    if not relative or relative.startswith(("/", "\\")):
        return None
    parts = relative.replace("\\", "/").split("/")
    if any(ntpath.isreserved(part) for part in parts if part not in {".", ".."}):
        return None
    path = posixpath.normpath(join(directory, "/".join(parts)))
    return path if path not in {".", ".."} and not path.startswith("../") else None


class PrefixPreview:
    def __init__(self, prefix):
        self.prefix = prefix
        self.files = {}
        self.children = defaultdict(list)
        self.leftovers = []
        self.obstructions = []
        self.packages = {}
        self.owners = defaultdict(dict)

    def scan(self):
        try:
            root = plain_absolute(self.prefix)
            if not stat.S_ISDIR(root.lstat().st_mode):
                raise NotADirectoryError
        except FileNotFoundError:
            return "missing"
        except OSError:
            self.obstructions.append({"path": ".", "reason": "Prefix is unreadable or unsafe"})
            return "unavailable"
        pending = [(".", root)]
        while pending:
            folder, directory = pending.pop()
            try:
                with os.scandir(directory) as entries:
                    scanned_entries = sorted(entries, key=lambda item: item.name)
                    children = self.children[path_key(folder)]
                    for entry in scanned_entries:
                        path = join(folder, entry.name)
                        key = path_key(path)
                        children.append(path)
                        try:
                            info = entry.stat(follow_symlinks=False)
                            if ntpath.isreserved(entry.name) or key in self.files:
                                raise ValueError("Unsupported or colliding path name")
                            if linked(info):
                                kind = "link"
                                self.obstructions.append({"path": path, "reason": "Link or reparse point skipped"})
                            elif stat.S_ISDIR(info.st_mode):
                                kind = "directory"
                                pending.append((path, directory / entry.name))
                            elif stat.S_ISREG(info.st_mode):
                                kind = "file"
                            else:
                                raise ValueError("Unsupported filesystem entry")
                        except (OSError, ValueError) as error:
                            self.obstructions.append({"path": path, "reason": str(error) if isinstance(error, ValueError)
                                                      else "Cannot inspect path"})
                            continue
                        self.files[key] = (path, kind)
            except OSError:
                self.obstructions.append({"path": folder, "reason": "Cannot enumerate directory"})
        return "present"

    def kind(self, path):
        return self.files.get(path_key(path), (path, None))[1]

    def spelling(self, path):
        return self.files.get(path_key(path), (path, None))[0]

    def directory_bins(self, path, data):
        bins = data.get("bin")
        directories = data.get("directories")
        relative = directories.get("bin") if isinstance(directories, dict) else None
        if bins or isinstance(bins, (dict, list)) or not isinstance(relative, str) or not relative:
            return {}
        relative = posixpath.normpath("/" + relative.replace("\\", "/").replace(":", "/").lstrip("/")).lstrip("/")
        directory = _target(path, relative or ".")
        if not directory or self.kind(directory) != "directory":
            return {}

        # npm expands ** from directories.bin and uses the last match for each basename.
        commands = {}
        pending = deque([directory])
        while pending:
            for entry in reversed(self.children.get(path_key(pending.popleft()), ())):
                name = posixpath.basename(entry)
                scanned = self.files.get(path_key(entry))
                if name.startswith(".") or not scanned or scanned[0] != entry:
                    continue
                commands[name] = entry.removeprefix(path + "/")
                if scanned[1] == "directory":
                    pending.append(entry)
        return commands

    def packages_in(self, modules):
        for path in self.children[path_key(modules)]:
            name = posixpath.basename(path)
            if self.kind(path) == "directory" and SCOPE.fullmatch(name):
                children = self.children.get(path_key(path))
                if children == []:
                    self.leftovers.append({"path": path, "reason": "Unowned package directory entry"})
                yield from ((child, join(name, posixpath.basename(child))) for child in children or ())
            else:
                yield path, name

    def read_packages(self, declarations):
        pending = [("node_modules", (), None)]
        while pending:
            modules, ancestors, root = pending.pop()
            modules = self.spelling(modules)
            if self.kind(modules) not in {None, "directory"}:
                self.obstructions.append({"path": modules, "reason": "Expected a package directory"})
            chain = (modules, *ancestors)
            nested_bin = self.spelling(join(modules, ".bin"))
            if self.kind(nested_bin) == "directory":
                self.owners[nested_bin]
            for path, location in self.packages_in(modules):
                if path == nested_bin and self.kind(path) == "directory":
                    continue
                if not token(PACKAGE, location) or self.kind(path) != "directory":
                    self.leftovers.append({"path": path, "reason": "Unowned package directory entry"})
                    if location.startswith(".") or self.kind(path) == "link":
                        continue
                    self.obstructions.append({"path": path, "reason": "Unexpected package path"})
                    continue
                manifest = self.spelling(join(path, "package.json"))
                try:
                    data = metadata_json(self.prefix / manifest)
                except READ_ERRORS as error:
                    reason = "Missing package manifest" if isinstance(error, FileNotFoundError) else "Cannot read package manifest"
                    self.obstructions.append({"path": manifest, "reason": reason})
                    self.leftovers.append({"path": path, "reason": reason})
                    data, name, version, status = {}, None, None, "unreadable"
                else:
                    name, version, status = npm_identity(data, location)
                    if status == "malformed":
                        self.obstructions.append({"path": manifest, "reason": f"Package identity is {status}"})
                self.packages[path_key(path)] = ({"path": path, "name": name, "version": version, "identity": status,
                    "root": root or path, "catalog": declarations.get(path_key(location)) if root is None else None},
                    data, chain)
                pending.append((join(path, "node_modules"), chain, root or path))
                try:
                    bins = _bins(data) or self.directory_bins(path, data)
                except (TypeError, AttributeError):
                    self.obstructions.append({"path": manifest, "reason": "Malformed package bin declaration"})
                    continue
                for command, entry in bins.items():
                    target = _target(path, entry)
                    if not target or not _leaf(command):
                        self.obstructions.append({"path": manifest, "reason": "Unsafe package bin declaration"})
                        continue
                    target = self.spelling(target)
                    folder = "." if root is None else nested_bin
                    for suffix in ("", ".cmd", ".ps1"):
                        leaf = command + suffix
                        self.owners[folder].setdefault(path_key(leaf), []).append((leaf, target, path))

    def bindings(self):
        aliases = set()
        for package, data, chain in self.packages.values():
            optional = data.get("optionalDependencies")
            peer_meta = data.get("peerDependenciesMeta")
            for field, kind in (("dependencies", "required"), ("optionalDependencies", "optional"),
                                ("peerDependencies", "peer")):
                values = data.get(field)
                for name, requirement in values.items() if isinstance(values, dict) else ():
                    if kind == "required" and isinstance(optional, dict) and name in optional:
                        continue
                    if not token(PACKAGE, name) or not isinstance(requirement, str):
                        self.obstructions.append({"path": package["path"], "reason": f"Malformed {field} entry"})
                        continue
                    search = chain if kind == "peer" else (join(package["path"], "node_modules"), *chain)
                    target = next((join(folder, name) for folder in search if self.kind(join(folder, name))), None)
                    found = self.packages.get(path_key(target)) if target else None
                    installed = found[0] if found else None
                    valid = installed is not None and installed["identity"] == "valid"
                    if installed and requirement.startswith("npm:"):
                        spec = requirement[4:]
                        actual, _, version_range = spec.rpartition("@")
                        if token(PACKAGE, spec):
                            actual, version_range = spec, "*"
                        valid = bool(version_range.strip() and token(PACKAGE, actual)
                                     and installed["identity"] in {"valid", "conflicting"}
                                     and path_key(installed["name"]) == path_key(actual))
                        if valid and installed["identity"] == "conflicting":
                            aliases.add(installed["path"])
                    meta = peer_meta.get(name) if kind == "peer" and isinstance(peer_meta, dict) else None
                    yield {"source": package["path"], "name": name, "requirement": requirement,
                           "kind": "optional peer" if isinstance(meta, dict) and meta.get("optional") is True else kind,
                           "target": self.spelling(target) if target else None,
                           "cross_root": installed["root"] != package["root"] if installed else None,
                           "identity": installed["name"] if installed and valid else "unknown" if target else None,
                           "version": installed["version"] if installed and valid else None}
        for package, _, _ in self.packages.values():
            if package["identity"] == "conflicting":
                if package["path"] in aliases:
                    package["identity"] = "alias"
                else:
                    manifest = self.spelling(join(package["path"], "package.json"))
                    self.obstructions.append({"path": manifest, "reason": "Package identity is conflicting"})

    def launchers(self, declarations):
        catalog = {path_key(row["launcher"]): row["launcher"] for row in declarations.values()}
        bin_dir = self.spelling("bin")
        for folder in sorted({".", bin_dir, *self.owners}):
            owners = self.owners[folder]
            names = dict(catalog) if folder == "." else {}
            names.update({name: names.get(name, claims[0][0]) for name, claims in owners.items()})
            for path in self.children[path_key(folder)]:
                name = path_key(posixpath.basename(path))
                if name in owners or (folder == "." and self.kind(path) == "directory"
                                      and name in {"bin", "node_modules"}):
                    continue
                suffix = posixpath.splitext(path)[1].lower()
                reason = ("Standalone program without a package claim"
                          if self.kind(path) == "file" and suffix in STANDALONE_SUFFIXES
                          else "Unowned prefix entry")
                self.leftovers.append({"path": path, "reason": reason})
            for name, leaf in names.items():
                path = self.spelling(join(folder, leaf))
                kind = self.kind(path)
                declared = folder == "." and name in catalog
                claims = owners.get(name, [])
                targets = {target: self.presence(target) for _, target, _ in claims}
                packages = list(dict.fromkeys(package for _, _, package in claims))
                if len(claims) > 1:
                    self.obstructions.append({"path": path, "reason": "Package launcher collision",
                                              "targets": list(targets)})
                reason = "Launcher path is occupied by a non-file entry" if kind not in {None, "file"} else None
                if reason:
                    self.obstructions.append({"path": path, "reason": reason})
                yield {"path": path, "targets": targets, "catalog_declared": declared,
                       "packages": packages, "status": self.presence(path), "reason": reason}

    def presence(self, path):
        return "present" if self.kind(path) == "file" else "missing"


def run(root, as_json):
    prefix = provisioner.npm_global_dir(root)
    preview = PrefixPreview(prefix)
    status = preview.scan()
    declarations = {}
    try:
        catalog = provisioner._load_tool_catalog(root, read=metadata_json)
        for index, entry in enumerate(catalog["tools"]):
            try:
                if entry["install"].get("mechanism") != "npm_peer":
                    continue
                name, tool = provisioner.npm_peer_package(entry), entry["tool_id"]
                launcher = entry["install"].get("bin", f"{tool}.cmd")
                if not token(PACKAGE, name) or not _leaf(tool) or not _leaf(launcher) or path_key(name) in declarations:
                    raise ValueError
                declarations[path_key(name)] = {"name": name, "tool": tool, "pin": entry.get("version"), "launcher": launcher}
            except READ_ERRORS:
                label = entry.get("tool_id", index) if isinstance(entry, dict) else index
                preview.obstructions.append({"path": provisioner.TOOL_CATALOG_FILENAME,
                                             "reason": f"Malformed npm declaration: {label!r}"})
    except FileNotFoundError:
        preview.obstructions.append({"path": provisioner.TOOL_CATALOG_FILENAME, "reason": "Catalog is missing"})
    except READ_ERRORS:
        preview.obstructions.append({"path": provisioner.TOOL_CATALOG_FILENAME, "reason": "Cannot read npm declarations"})
    preview.read_packages(declarations)
    launchers = list(preview.launchers(declarations))
    bindings = list(preview.bindings())
    guidance = ["Updating npm packages through an Engram environment plan is not available yet."]
    for row in declarations.values():
        tool = row["tool"]
        if tool in manual_update.TOOLS and manual_update.PACKAGES.get(tool) == row["name"]:
            guidance.append(f"{tool}: engram update --manual --only {tool}.")
        else:
            guidance.append(f"{tool}: No supported catalog updater for {row['name']}.")
    guidance.append('For packages outside the catalog, use npm update --global --prefix "PREFIX" PACKAGE. Without a name npm updates every package there, also those of the catalog.')
    report = {"prefix": str(prefix), "status": status, "update_available": False, "update_guidance": " ".join(guidance),
              "declarations": list(declarations.values()), "packages": [row[0] for row in preview.packages.values()],
              "launchers": launchers, "bindings": bindings, "leftovers": preview.leftovers,
              "obstructions": preview.obstructions}
    if as_json:
        print(json.dumps(report))
        return 0
    encoding = sys.stdout.encoding or "utf-8"
    print(f"npm global prefix: {prefix} ({status})".encode(encoding, "backslashreplace").decode(encoding))
    print(LAUNCHER_NOTE)
    print(report["update_guidance"].encode(encoding, "backslashreplace").decode(encoding))
    for field, columns in (("declarations", ("name", "tool", "pin", "launcher")),
                           ("packages", ("name", "version", "identity", "path", "root", "catalog")),
                           ("launchers", ("path", "status", "targets", "packages", "catalog_declared", "reason")),
                           ("bindings", ("source", "kind", "name", "requirement", "target",
                                         "identity", "version", "cross_root")),
                           ("leftovers", ("path", "reason")), ("obstructions", ("path", "reason", "targets"))):
        print(f"{field.capitalize()}:" if report[field] else f"{field.capitalize()}: none")
        if report[field]:
            print("  " + " | ".join(column.replace("_", " ") for column in columns))
        for row in report[field]:
            values = (str(row[column]) if row.get(column) is not None else "-" for column in columns)
            line = " | ".join(value if value.isprintable() else repr(value) for value in values)
            print("  " + line.encode(encoding, "backslashreplace").decode(encoding))
    return 0
