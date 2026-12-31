"""Read-only filesystem census and bounded record access for apps inventory."""

import errno
import os
import re
import stat
from collections import defaultdict
from pathlib import Path

from core import apps_catalog, provisioner

PRIVATE = {
    ".git", ".ssh", ".aws", "credentials", "secrets", "tokens", "private",
    "chats", "chat", "conversations", "history", "histories", "sessions",
    "session", "logs", "globalstorage", "workspacestorage",
}
PRIVATE_HOMES = {".claude", ".codex", ".gemini", ".engram/claude", ".engram/codex", ".engram/gh",
                 "appdata", "appdata/roaming", "appdata/local"}
PACKAGE_DIRS = {"site-packages", "dist-packages", "node_modules"}
NODE_LOCKS = {
    "pnpm-lock.yaml": "pnpm", "yarn.lock": "yarn", "bun.lock": "bun",
    "bun.lockb": "bun", "npm-shrinkwrap.json": "npm", "package-lock.json": "npm",
}
MODELS = {".gguf", ".onnx", ".safetensors", ".tflite", ".ggml", ".mlmodel", ".pt", ".pth"}
SERVICES = {".service", ".timer", ".task", ".job"}
SUFFIXES = MODELS | SERVICES | {
    ".exe", ".appimage", ".dll", ".so", ".dylib", ".cmd", ".bat", ".ps1",
    ".zip", ".vsix", ".nupkg", ".egg", ".egg-info", ".egg-link", ".plist", ".xml",
}
KEPT_EXTENSIONS = {suffix[1:] for suffix in SUFFIXES}
MARKERS = set(NODE_LOCKS) | {
    "node", "npm-cli.js", "package.json", "metadata", "pkg-info", "requested", "direct_url.json", "pyvenv.cfg",
    "skill.md", "plugin.json", "extension.vsixmanifest", ".install_manifest.json",
    "pack.json", "pipx_metadata.json", "uv-receipt.toml", "tool-catalog.v1.json",
    "python-registry.json", "package-registry.json", "ownership.json", "version.json", "active.json",
}
PYTHON = re.compile(r"python(?:\d+(?:\.\d+)?)?(?:\.exe)?$", re.I)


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


def owned_path(root, relative):
    path = Path(relative)
    if path.anchor or ":" in str(path) or any(part.rstrip(" .") != part for part in path.parts if part != "."):
        raise ValueError("Expected an owner-relative path")
    return plain_absolute(root / path)


def bounded_metadata(path, limit):
    path = plain_absolute(path)
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("Expected ordinary metadata file")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Metadata exceeds size limit")
    return raw


def metadata_json(path, limit=1_048_576):
    value = apps_catalog.decode(bounded_metadata(path, limit).decode("utf-8-sig"))
    pending = [(value, 0)]
    while pending:
        item, depth = pending.pop()
        if depth > 32:
            raise ValueError("Metadata exceeds depth limit")
        if isinstance(item, (dict, list)):
            pending.extend((child, depth + 1) for child in (item.values() if isinstance(item, dict) else item))
    if not isinstance(value, dict):
        raise ValueError("Expected a metadata object")
    return value


def bounded_entries(path):
    for index, child in enumerate(plain_absolute(path).iterdir()):
        if index == 4096:
            raise ValueError("Directory exceeds entry limit")
        yield child


def join(parent, name):
    return f"{parent}/{name}" if parent != "." else name


def parent(path):
    return path.rpartition("/")[0] or "."


def path_key(path):
    return os.path.normcase(path).replace("\\", "/") if os.name == "nt" else path


class InventoryScan:
    def __init__(self, root):
        self.root = root
        self.base = native(root)
        self.files = {}
        self.spelling = {}
        self.metadata_sizes = {}
        self.children = {}
        self.limits = []
        self.unavailable = {}
        self.unavailable_children = defaultdict(list)
        self.storage = {}
        self.sizes = {}

    def locate_system(self, name):
        self.sys_name = name
        self.sys_dir = self.base / self.sys_name
        self.env_dir = join(self.sys_name, "env")
        self.tools_dir = join(self.sys_name, "tools")
        self.state_dir = join(self.sys_name, "data/state")
        self.npm_prefix = provisioner.npm_global_dir(self.sys_dir).relative_to(self.base).as_posix()
        self.user_venv = provisioner.venv_python_exe(self.sys_dir).parents[1].relative_to(self.base).as_posix()
        self.storage_roots = {path_key(path): role for path, role in {
            "tmp": "staged",
            join(name, "data/temp"): "staged",
            join(name, "data/backups"): "backup",
            join(name, "data/cache"): "cache",
            join(name, "env/python/pip-cache"): "cache",
            join(name, "env/nodejs/npm-cache"): "cache",
        }.items()}
        self.private_roots = PRIVATE_HOMES | {".", path_key(join(name, "data"))}

    def limit(self, path, reason, error=None):
        row = {"path": path, "reason": reason}
        if error is not None:
            row.update(errno=error.errno, winerror=getattr(error, "winerror", None))
        self.limits.append(row)

    def scan(self):
        self.locate_system("_sys")
        try:
            self.base = plain_absolute(self.root)
        except OSError as error:
            self.limit(".", "root inaccessible or linked", error)
            return
        pending = [(".", "live", False)]
        base, windows = os.fspath(self.base), os.name == "nt"
        prefix = base.rstrip(os.sep) + os.sep
        while pending:
            path, where, packages = pending.pop()
            key = path_key(path)
            where = self.storage_roots.get(key, where)
            if key != path:
                self.spelling[key] = path
            measure = where in {"cache", "staged"}
            files = self.files[path] = {}
            children = self.children[path] = []
            try:
                with os.scandir(base if path == "." else prefix + path.replace("/", os.sep)) as entries:
                    for entry in entries:
                        name = entry.name.casefold()
                        keep = name in MARKERS or name.rpartition(".")[2] in KEPT_EXTENSIONS or (
                            name.startswith("python") and PYTHON.fullmatch(name))
                        try:
                            if not (measure or keep or entry.is_dir(follow_symlinks=False) or entry.is_symlink()
                                    or (windows and entry.is_junction())):
                                continue
                            child = join(path, entry.name)
                            info = entry.stat(follow_symlinks=False)
                            if linked(info):
                                self.scan_gap(child, "link or reparse point skipped")
                            elif stat.S_ISDIR(info.st_mode):
                                if not packages and (
                                    name in {".git", ".ssh", ".aws"} or name.startswith(".scratch-")
                                    or (name in PRIVATE and key in self.private_roots)
                                    or (name in {"globalstorage", "workspacestorage"}
                                        and key.casefold().endswith("/user-data/user"))
                                ):
                                    self.limit(child, "private directory excluded")
                                else:
                                    children.append(child)
                                    pending.append((child, where, packages or name in PACKAGE_DIRS))
                            elif stat.S_ISREG(info.st_mode):
                                if keep:
                                    files[name] = child
                                    if name in MARKERS or name.endswith(".egg-info"):
                                        self.metadata_sizes[child] = info.st_size
                                if measure:
                                    self.sizes[path] = self.sizes.get(path, 0) + info.st_size
                        except OSError as error:
                            self.scan_gap(join(path, entry.name), "entry unavailable", error)
            except OSError as error:
                self.scan_gap(path, "directory unavailable", error)
            if where != "live":
                self.storage[key] = where
            if path == "." and not any(path_key(child) == path_key(self.sys_name) for child in children):
                candidates = []
                for child in children:
                    try:
                        self.metadata(join(child, "core/dispatch.bat"))
                    except OSError:
                        continue
                    candidates.append(child)
                if len(candidates) == 1:
                    self.locate_system(candidates[0])
        for key in reversed(self.storage):
            path, enclosing = self.spelling.get(key, key), parent(key)
            if path in self.sizes and enclosing in self.storage:
                folder = self.spelling.get(enclosing, enclosing)
                self.sizes[folder] = self.sizes.get(folder, 0) + self.sizes[path]

    def scan_gap(self, path, reason, error=None):
        key = path_key(path)
        if key not in self.unavailable:
            self.unavailable[key] = path
            self.unavailable_children[parent(key)].append(path)
        self.limit(path, reason, error)

    def directory(self, path):
        path = self.folder(path)
        if path_key(path) in self.unavailable:
            raise OSError(errno.EACCES, "Directory could not be examined")
        if path not in self.files:
            raise FileNotFoundError(path)

    def folder(self, path):
        key = path_key(path)
        return self.spelling.get(key, key)

    def file(self, folder, name, *, expected=False):
        files = self.files.get(folder)
        if files is None:
            folder = self.folder(folder)
            files = self.files.get(folder, {})
        found = files.get(name)
        if found or not expected:
            return found
        path = join(folder, name)
        return self.unavailable.get(path_key(path), path)

    def metadata(self, evidence):
        if evidence in self.metadata_sizes:
            return self.base / evidence
        key = path_key(evidence)
        if key in self.unavailable or parent(key) in self.unavailable:
            raise OSError(errno.EACCES, "Metadata could not be examined")
        path = self.base / evidence if self.folder(parent(evidence)) in self.files else plain_absolute(self.root / evidence)
        info = path.lstat()
        if linked(info) or not stat.S_ISREG(info.st_mode):
            raise OSError(errno.ELOOP, "Metadata unavailable or linked")
        return path

    def read_bytes(self, root, relative, limit):
        evidence = relative if root == self.base else (root / relative).relative_to(self.base).as_posix()
        size = self.metadata_sizes.get(evidence, limit)
        if size > limit:
            raise OSError(errno.EFBIG, "Metadata exceeds inventory limit")
        with self.metadata(evidence).open("rb") as stream:
            raw = stream.read(size + 1)
        if len(raw) > limit:
            raise OSError(errno.EFBIG, "Metadata exceeds inventory limit")
        return raw

    def read_json(self, path):
        return self.json_record(path.relative_to(self.base).as_posix())

    def json_record(self, evidence):
        data = apps_catalog.decode(self.read_bytes(self.base, evidence, 3_000_000).decode("utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError("Expected a metadata object")
        return data

    def record(self, path, label, read=None, *, optional=False):
        try:
            return (read() if read is not None else self.directory(path)), "valid"
        except FileNotFoundError:
            if not optional:
                self.limit(path, f"{label} missing")
            return None, "missing"
        except OSError as error:
            self.limit(path, f"{label} unreadable", error)
            return None, "unreadable"
        except (ValueError, RecursionError):
            self.limit(path, f"{label} malformed")
            return None, "malformed"
