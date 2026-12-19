"""Install and use optional tools in ContentFlow-owned directories."""
from contextlib import contextmanager
import errno
from http.client import HTTPException
import json
import ntpath
import os
from pathlib import Path, PureWindowsPath
import re
import signal
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile
from time import monotonic, time_ns
from zipfile import BadZipFile, ZipFile

from . import media_io, tool_catalog

RECEIPT = ".contentflow-tool.json"
MAX_RECEIPT_BYTES = 16 * 1024 * 1024
MAX_ZIP_MEMBERS = 100_000
LOADABLE_SUFFIXES = (".dll", ".exe", ".com", ".manifest", ".local")
CANARY_CLEANUP_TIMEOUT = 10
WINDOWS_RESERVED = getattr(ntpath, "isreserved", lambda name: PureWindowsPath(name).is_reserved())
TOOL_ERRORS = (OSError, ValueError, HTTPException, BadZipFile, RuntimeError, subprocess.CalledProcessError)


def register(parser):
    actions = parser.add_subparsers(dest="tool_action", required=True, metavar="ACTION")
    listing = actions.add_parser("list", help="list the tool catalog and installed state")
    listing.add_argument("--json", action="store_true", help="print all catalog fields and installed state")
    install = actions.add_parser("install", help="install a pinned tool or show manual instructions")
    install.add_argument("--from", dest="source", type=Path, metavar="FILE", help="use a local ZIP or file")
    update = actions.add_parser("update", help="update installed tools to their catalog versions")
    for action in (install, update):
        selection = action.add_mutually_exclusive_group(required=action is install)
        selection.add_argument("id", nargs="?", metavar="ID")
        selection.add_argument("--all", action="store_true", help="select all catalog entries")
        selection.add_argument("--group", action="append", choices=tool_catalog.GROUPS,
                               metavar="G", help="select a tool group (repeatable)")
    check = actions.add_parser("check", help="run canaries for installed tools")
    check.add_argument("id", nargs="?", metavar="ID")
    path = actions.add_parser("path", help="print the absolute path and SHA-256 of a tool file")
    path.add_argument("bin", nargs="?", metavar="BIN")
    remove = actions.add_parser("remove", help="retire locally managed versions of a tool")
    remove.add_argument("--version", metavar="V", help="retire only this version")
    for action in (path, remove):
        action.add_argument("id", metavar="ID")
    for action in (listing, install, update, check, path, remove):
        action.add_argument("--tools-dir", type=Path, metavar="DIR", help="override the tool storage directory")


def tools_directory(override):
    configured = override or os.environ.get("CONTENTFLOW_TOOLS_DIR")
    if configured:
        return media_io.local_path(configured).resolve()
    pack_sys = os.environ.get("PACK_SYS")
    if pack_sys:
        slot = Path(pack_sys).resolve() / "ContentFlow"
        prefix = Path(sys.prefix).resolve()
        if prefix.parent == slot / "app/venvs" and re.fullmatch(r"gen-[a-f0-9]{64}", prefix.name):
            return media_io.local_path(slot / "tools")
    base = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local"
    return media_io.local_path(Path(base) / "ContentFlow/tools").resolve()


def safe_parts(name):
    parts = name.split("/")
    if any(not part or part in {".", ".."} or part.endswith((".", " "))
           or re.search(r'[\\:<>"|?*\x00-\x1f]', part) or WINDOWS_RESERVED(part)
           for part in parts):
        raise ValueError(f"unsafe tool file path: {name!r}")
    return parts


def extract_zip(artifact, destination, max_bytes):
    inventory = {}
    with ZipFile(artifact) as archive:
        members = archive.infolist()
        if len(members) > min(MAX_ZIP_MEMBERS, max_bytes // 30):
            raise ValueError("ZIP exceeds member count limit")
        if sum(member.file_size for member in members) > 8 * max_bytes:
            raise ValueError("ZIP exceeds uncompressed size limit")
        seen = set()
        for member in members:
            name = member.orig_filename
            directory = name.endswith("/")
            parts = safe_parts(name.removesuffix("/"))
            key = tuple(part.casefold() for part in parts)
            mode = stat.S_IFMT(member.external_attr >> 16)
            if (key[0] == RECEIPT or key in seen
                    or member.external_attr & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    or mode not in (0, stat.S_IFDIR if directory else stat.S_IFREG)):
                raise ValueError(f"unsafe or duplicate ZIP member: {name!r}")
            seen.add(key)
            target = destination.joinpath(*parts)
            if directory:
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as source, target.open("xb") as output:
                    inventory[name], _ = tool_catalog.copy_artifact(source, member.file_size, output)
    return inventory


def bin_path(entry, directory, selector=None):
    if not entry["bins"]:
        raise ValueError(f"{entry['id']} has no CLI executable")
    if selector is None:
        name = next(iter(entry["bins"]))
    else:
        matches = [name for name in entry["bins"] if selector.casefold() in {
            name.casefold(), Path(name).name.casefold(), Path(name).stem.casefold()}]
        if len(matches) != 1:
            raise ValueError(f"unknown or ambiguous bin {selector!r} for {entry['id']}")
        name = matches[0]
    parts = safe_parts(name)
    if entry.get("kind") == "link":
        for folder in os.get_exec_path():
            if folder and (candidate := Path(folder.strip('"')) / name).is_file():
                return media_io.local_file(candidate)
        raise ValueError(f"{name} was not found on PATH")
    return media_io.local_file(directory.joinpath(*parts))


def read_receipt(directory, tool_id, *, version=None):
    version = directory.name if version is None else version
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", version) or version.endswith("."):
        return None
    try:
        path = media_io.local_file(directory / RECEIPT)
        receipt = json.loads(media_io.read(path, MAX_RECEIPT_BYTES))
        if (not isinstance(receipt, dict) or receipt.get("id") != tool_id
                or receipt.get("version") != version):
            return None
        return receipt
    except (OSError, ValueError, RecursionError):
        return None


def is_digest(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def versions(target, tool_id):
    if target.is_dir():
        for directory in target.iterdir():
            if (receipt := read_receipt(directory, tool_id)) is not None:
                yield receipt, directory


def installed_version(entry, target):
    current = target / entry["version"]
    if (receipt := read_receipt(current, entry["id"])) is not None:
        return receipt, current
    candidates = list(versions(target, entry["id"]))
    if candidates and all(re.fullmatch(r"\d+(?:[.-]\d+)*", path.name) for _, path in candidates):
        return max(candidates, key=lambda row: tuple(map(int, re.split(r"[.-]", row[1].name))))
    return max(candidates, default=None, key=lambda row: ((row[1] / RECEIPT).stat().st_mtime_ns, row[1].name))


def link_on_path(entry, directory):
    try:
        for name in entry["bins"]:
            bin_path(entry, directory, name)
    except (OSError, ValueError):
        return False
    return bool(entry["bins"])


def file_state(path):
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def verify_payload(entry, receipt, directory):
    if receipt is None or not is_digest(receipt.get("sha256")):
        raise ValueError("invalid tool receipt")
    bins, inventory = receipt.get("bins"), receipt.get("files")
    if not isinstance(bins, dict) or not bins or not isinstance(inventory, dict):
        raise ValueError("tool receipt has no complete inventory")
    if any(not is_digest(digest) or inventory.get(name) != digest for name, digest in bins.items()):
        raise ValueError("tool receipt inventory does not match its bins")
    if receipt["version"] == entry["version"]:
        if receipt["sha256"] != entry["sha256"] or bins.keys() != set(entry["bins"]):
            raise ValueError("tool receipt does not match the current catalog")
    if entry["kind"] == "file" and (inventory != bins or list(bins.values()) != [receipt["sha256"]]):
        raise ValueError("tool file receipt does not match its artifact")

    states = {media_io.local_path(directory): file_state(directory)}
    paths = set()
    names = set()
    for name, digest in inventory.items():
        parts = safe_parts(name)
        key = name.casefold()
        if key in names or parts[0].casefold() == RECEIPT or not is_digest(digest):
            raise ValueError(f"invalid tool inventory entry: {name}")
        names.add(key)
        path = directory.joinpath(*parts)
        if not path.is_file():
            raise ValueError(f"missing {name}")
        path = media_io.local_file(path)
        states[path] = file_state(path)
        paths.add(path)
        if media_io.file_sha256(path) != digest:
            kind = "bin" if name in bins else "payload"
            raise ValueError(f"tool {kind} hash mismatch for {path}")

    for folder in {directory.joinpath(*safe_parts(name)).parent for name in bins}:
        states.setdefault(folder, file_state(folder))
        for path in folder.iterdir():
            if path.name.lower().endswith(LOADABLE_SUFFIXES) and path not in paths:
                raise ValueError(f"unexpected loadable file: {path}")
    if any(file_state(path) != state for path, state in states.items()):
        raise ValueError("tool payload changed during verification")


def verified_selection(entry, target):
    selected = installed_version(entry, target)
    if selected is not None:
        receipt, directory = selected
        marker = directory / RECEIPT
        state = file_state(marker)
        if read_receipt(directory, entry["id"]) != receipt:
            raise ValueError("tool receipt changed during verification")
        verify_payload(entry, receipt, directory)
        if file_state(marker) != state:
            raise ValueError("tool receipt changed during verification")
    return selected


def install_hint(tool_id):
    return f"Run `contentflow tools install {tool_id}`."


def tool_directory(root, tool_id):
    target = root / tool_id
    if target.resolve().parent != root:
        raise ValueError("tool directory is outside tools-dir")
    return media_io.local_path(target)


@contextmanager
def tool_lock(root, tool_id):
    locks = media_io.local_path(root / ".locks")
    locks.mkdir(parents=True, exist_ok=True)
    lock = media_io.local_path(locks / f"{tool_id}.lock")
    # Keep the lock file in place so all callers lock the same file.
    with lock.open("a+b") as stream:
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                raise
            raise ValueError(f"another tools command is using {tool_id}") from exc
        yield


def show_link(entry, with_version=False):
    label = f"{entry['title']} {entry['version']}" if with_version else entry["title"]
    print(f"{label}: {entry['homepage']}\n{entry['notes']}")


def install_tool(entry, root, directory, source=None, *, update=False):
    tool_id = entry["id"]
    if entry["kind"] == "link":
        if source is not None:
            raise ValueError("--from requires a ZIP or file tool")
        show_link(entry)
        return
    target = tool_directory(root, tool_id)
    with tool_lock(root, tool_id):
        previous = installed_version(entry, target)
        same_version = previous is not None and previous[1] == directory
        if same_version:
            try:
                verify_payload(entry, *previous)
            except (OSError, ValueError) as exc:
                print(f"{tool_id} {entry['version']} broken ({exc})")
            else:
                if source is not None:
                    with media_io.local_file(source).open("rb") as stream:
                        verify_artifact(entry, tool_catalog.copy_artifact(stream, entry["max_bytes"]))
                return "current"
        if update and previous is None:
            return "not installed"
        if os.path.lexists(directory) and not same_version:
            raise ValueError(f"unrecognized tool directory at {directory}. Move it aside. {install_hint(tool_id)}")
        media_io.local_path(directory)
        install_version(entry, directory, source, repair=same_version)
        print(f"{tool_id} {entry['version']}: {directory}")
        if previous and not same_version:
            version = previous[0]["version"]
            print(f"older version {version} kept; run `contentflow tools remove {tool_id} --version {version}` to retire it")
    return "updated" if update else "installed"


def verify_artifact(entry, result):
    digest, size = result
    if digest != entry["sha256"] or size != entry.get("size", size):
        raise ValueError(f"artifact hash or size mismatch for {entry['id']}")


def install_version(entry, directory, source, *, repair=False):
    if not is_digest(entry["sha256"]):
        raise ValueError(f"{entry['id']} requires a verified catalog SHA-256 (current: {entry['sha256']})")
    directory.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".staging-", dir=directory.parent) as scratch:
        work = Path(scratch)
        partial = work / "artifact.partial"
        with partial.open("xb") as target:
            if source is None:
                result = tool_catalog.download(entry["url"], entry["max_bytes"], target)
            else:
                with media_io.local_file(source).open("rb") as stream:
                    result = tool_catalog.copy_artifact(stream, entry["max_bytes"], target)
        verify_artifact(entry, result)

        staged = work / "staged"
        staged.mkdir()
        if entry["kind"] == "zip":
            inventory = extract_zip(partial, staged, entry["max_bytes"])
        else:
            name, = entry["bins"]
            path = staged.joinpath(*safe_parts(name))
            path.parent.mkdir(parents=True, exist_ok=True)
            partial.rename(path)
            inventory = {name: entry["sha256"]}
        receipt = {key: entry[key] for key in ("id", "version", "sha256")}
        receipt["files"] = inventory
        receipt["bins"] = {name: inventory[name] for name in entry["bins"] if name in inventory}
        verify_payload(entry, receipt, staged)
        if not check_tool(entry, staged):
            raise ValueError(f"canary failed for {entry['id']} {entry['version']}")
        pending = work / RECEIPT
        pending.write_text(json.dumps(receipt), encoding="utf-8")
        pending.rename(staged / RECEIPT)
        staged_receipt = read_receipt(staged, entry["id"], version=entry["version"])
        if staged_receipt != receipt:
            raise ValueError("invalid staged tool receipt")
        verify_payload(entry, staged_receipt, staged)
        try:
            retired = retire_version(directory) if repair else None
        except OSError as exc:
            raise ValueError(f"could not retire {directory}: {exc}. {install_hint(entry['id'])}") from exc
        try:
            rename_to_absent(staged, directory)
        except KeyboardInterrupt:
            if retired is not None:
                print(f"Previous files kept at {retired}. {install_hint(entry['id'])}", file=sys.stderr)
            raise
        except OSError as exc:
            recovery = ""
            if retired is not None:
                try:
                    rename_to_absent(retired, directory)
                except OSError as rollback:
                    recovery = f" Previous files kept at {retired}. Could not restore them: {rollback}."
                    if os.path.lexists(directory):
                        recovery += " Move the unrecognized destination aside."
                else:
                    recovery = f" Previous files restored at {directory}."
            elif os.path.lexists(directory):
                recovery = " Move the unrecognized destination aside."
            raise ValueError(f"could not publish {directory}: {exc}.{recovery} {install_hint(entry['id'])}") from exc
        if retired is not None:
            print(f"Previous files kept at {retired}. You may delete them.")


def run_canary(path, arguments, timeout):
    with TemporaryFile(mode="w+b") as output:
        # Popen's context manager waits without a deadline on exit.
        process = subprocess.Popen([path, *arguments], cwd=path.parent, stdin=subprocess.DEVNULL,
                                   stdout=output, stderr=subprocess.STDOUT, shell=False,
                                   start_new_session=os.name != "nt")
        timeout_detail = ""
        try:
            returncode = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timeout_detail = f"timed out after {timeout}s"
            deadline = monotonic() + CANARY_CLEANUP_TIMEOUT
            if os.name == "nt":
                taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/taskkill.exe"
                try:
                    subprocess.run([taskkill, "/F", "/T", "/PID", str(process.pid)], check=True,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   timeout=CANARY_CLEANUP_TIMEOUT)
                except (OSError, subprocess.SubprocessError):
                    process.kill()
                    timeout_detail += ", taskkill could not stop the process tree"
            else:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            try:
                process.wait(timeout=max(0, deadline - monotonic()))
            except subprocess.TimeoutExpired:
                timeout_detail += ", process cleanup timed out"
            returncode = 1
        output.seek(0)
        return returncode, output.read(64 * 1024).decode("utf-8", errors="replace").splitlines(), timeout_detail


def canary_command(entry, directory):
    executable, *arguments = entry["canary"]["argv"]
    path = bin_path(entry, directory, executable)
    if path.suffix.lower() in {".bat", ".cmd"}:
        raise ValueError("canary requires a native executable")
    if any("{bin_dir}" in arg for arg in arguments):
        bin_dir = bin_path(entry, directory).parent
        arguments = [arg.replace("{bin_dir}", str(bin_dir)) for arg in arguments]
    return path, arguments


def check_link(entry, directory):
    label = f"{entry['id']} (not managed)"
    if not entry["bins"]:
        print(f"{label} manual; not checked")
        return
    try:
        path = bin_path(entry, directory)
    except (OSError, ValueError):
        print(f"{label} not found")
        return
    status, detail = "found", "version unavailable"
    canary = entry["canary"]
    if canary:
        try:
            executable, arguments = canary_command(entry, directory)
            _, lines, _ = run_canary(executable, arguments, canary["timeout_sec"])
        except (OSError, ValueError, subprocess.SubprocessError):
            lines = []
        for line in lines:
            line = line.strip()
            if re.search(canary["expect_regex"], line):
                detail = line
                version = re.search(r"\d+(?:\.\d+)*(?:[-+]\w[\w.-]*)?", line)
                if version and not (version[0] == entry["version"] or version[0].startswith(entry["version"] + ".")):
                    status = f"found (catalog {entry['version']})"
                break
    print(f"{label} {status}\t{path}\t{detail}")


def check_tool(entry, directory):
    path = "-"
    label = entry["id"]
    try:
        canary = entry["canary"]
        if entry["kind"] == "file":
            path = bin_path(entry, directory)
            with path.open("rb") as stream:
                digest, size = tool_catalog.copy_artifact(stream, entry["max_bytes"])
            if digest != entry["sha256"] or size != entry.get("size", size):
                raise ValueError("file hash or size mismatch")
            print(f"{label} OK\t{path}\t{entry['version']}")
            return True
        path, arguments = canary_command(entry, directory)
        timeout = canary["timeout_sec"]
        returncode, lines, timeout_detail = run_canary(path, arguments, timeout)
        match = next((line.strip() for line in lines if re.search(canary["expect_regex"], line)), "")
        ok = not timeout_detail and returncode == 0 and bool(match)
        detail = match or next((line.strip() for line in lines if line.strip()), "no version output")
        if timeout_detail:
            detail += f" ({timeout_detail})"
        elif not ok:
            detail += f" (exit {returncode}, expected {canary['expect_regex']})"
        print(f"{label} {'OK' if ok else 'FAIL'}\t{path}\t{detail}")
        return ok
    except (OSError, ValueError) as exc:
        print(f"{label} FAIL\t{path}\t{exc}")
        return False


def check_installed(entry, receipt, directory):
    if receipt["version"] == entry["version"] and entry["kind"] != "file":
        return check_tool(entry, directory)
    print(f"{entry['id']} OK\t{bin_path(receipt, directory)}\t{receipt['version']}")
    return True


def retire_version(directory):
    retired = media_io.local_path(directory.parents[1] / ".retired")
    retired.mkdir(exist_ok=True)
    destination = retired / f"{directory.parent.name}-{directory.name}-{time_ns()}"
    return rename_to_absent(directory, destination)


def rename_to_absent(source, destination):
    if os.path.lexists(destination):
        raise FileExistsError(f"destination already exists at {destination}")
    return source.rename(destination)


def remove_tool(root, entry, version=None):
    tool_id = entry["id"]
    if entry["kind"] == "link":
        show_link(entry)
        return
    target = tool_directory(root, tool_id)
    with tool_lock(root, tool_id):
        selected = [path for receipt, path in versions(target, tool_id)
                    if version is None or receipt["version"] == version]
        if not selected:
            label = f"{tool_id} {version}" if version else tool_id
            raise ValueError(f"{label} already absent at {target}")
        for directory in selected:
            try:
                destination = retire_version(directory)
            except OSError as exc:
                command = f"contentflow tools remove {tool_id}"
                if version is not None:
                    command += f" --version {version}"
                raise ValueError(f"could not retire {directory}: {exc}. Retry with `{command}`.") from exc
            print(f"Retired {tool_id} {directory.name} to {destination}. You may delete it.")


def run_batch(action, rows, root):
    counts = dict.fromkeys(("installed", "current", "skipped-link", "failed") if action == "install"
                           else ("updated", "current", "not installed", "skipped-link", "failed"), 0)
    links = []
    for entry, directory in rows:
        if entry["kind"] == "link":
            links.append(entry)
            continue
        try:
            result = install_tool(entry, root, directory, update=action == "update")
            counts[result] += 1
        except TOOL_ERRORS as exc:
            print(f"tools: {entry['id']}: {exc}", file=sys.stderr)
            counts["failed"] += 1
    for entry in links:
        show_link(entry, with_version=action == "update")
    counts["skipped-link"] = len(links)
    print(", ".join(f"{status}={count}" for status, count in counts.items()))
    return 2 if counts["failed"] else 0


def list_status(entry, target):
    if entry["kind"] == "link":
        return entry | {"installed": link_on_path(entry, target), "installed_version": None, "status": "link"}
    selected = installed_version(entry, target)
    version = selected[0]["version"] if selected else None
    if version is None:
        status = "not installed"
    elif version == entry["version"]:
        status = "current"
    else:
        status = f"update available (installed {version} → catalog {entry['version']})"
    return entry | {"installed": selected is not None, "installed_version": version, "status": status}


def run(args):
    try:
        catalog = tool_catalog.catalog()
        action = args.tool_action
        tool_id = getattr(args, "id", None)
        if tool_id is not None and tool_id not in catalog:
            raise ValueError(f"unknown tool ID: {tool_id}")
        if action in {"path", "remove"} and catalog[tool_id]["kind"] == "link":
            show_link(catalog[tool_id])
            return 0
        root = tools_directory(args.tools_dir)
        entries = [catalog[tool_id]] if tool_id is not None else catalog.values()
        groups = getattr(args, "group", None)
        rows = [(entry, root / entry["id"] / entry["version"]) for entry in entries
                if not groups or entry["group"] in groups]
        writes = action == "remove" or action in {"install", "update"} and any(
            entry["kind"] != "link" for entry, _ in rows)
        if writes and root.is_relative_to(Path(sys.prefix).resolve()):
            raise ValueError("choose a tools directory outside the ContentFlow Python environment")
        if action == "list":
            state = [list_status(entry, directory.parent) for entry, directory in rows]
            if args.json:
                print(json.dumps(state))
            else:
                for row in state:
                    print(f"{row['id']}\t{row['version']}\t{row['kind']}\t{row['status']}\t{row['title']}")
        elif action == "check":
            results = []
            for entry, directory in rows:
                if entry["kind"] == "link":
                    check_link(entry, directory)
                    continue
                try:
                    selected = verified_selection(entry, directory.parent)
                    if selected:
                        results.append(check_installed(entry, *selected))
                    elif tool_id is not None:
                        raise ValueError("no receipted version is installed")
                except (OSError, ValueError) as exc:
                    print(f"{entry['id']} FAIL\t-\t{exc}. {install_hint(entry['id'])}")
                    results.append(False)
            return 0 if all(results) else 1
        elif action == "update" or action == "install" and tool_id is None:
            if action == "install" and args.source is not None:
                raise ValueError("--from requires a tool ID")
            return run_batch(action, rows, root)
        else:
            (entry, directory), = rows
            if action == "install":
                install_tool(entry, root, directory, args.source)
            elif action == "path":
                try:
                    selected = verified_selection(entry, directory.parent)
                    if selected is None:
                        raise ValueError(f"no receipted version of {tool_id} is installed")
                    receipt, directory = selected
                    path = bin_path(receipt, directory, args.bin)
                    digest = receipt["bins"][path.relative_to(directory).as_posix()]
                except (OSError, ValueError) as exc:
                    raise ValueError(f"{exc}. {install_hint(tool_id)}") from exc
                print(f"{path}\t{digest}")
            else:
                remove_tool(root, entry, args.version)
    except TOOL_ERRORS as exc:
        print(f"tools: {exc}", file=sys.stderr)
        return 2
    return 0
