"""Read-only inventory and sealing for a private core update."""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
import hashlib
import importlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import sys
import tempfile
from typing import IO
import zipfile
import zlib

FREE_SPACE_MARGIN_BYTES = 256 * 1024**2
MAX_FILES = 20_000
MAX_MEMBER_BYTES = 512 * 1024**2
MAX_EXPANSION_BYTES = 2 * 1024**3
MAX_RECORD_BYTES = 16 * 1024**2
# The released helper uses Windows PowerShell file APIs and ordinary paths.
MAX_WINDOWS_PATH_UNITS = 247
MANIFEST = "_sys/core/release-manifest.json"
VERSION = "_sys/core/version.json"
DEFAULTS = "_sys/env.json"
PLAN = "plan.json"
EVIDENCE = "preflight-evidence.json"
REVIEW = "settings-review.json"
OVERRIDE = "approved-env-overrides.json"
DEFAULT_FILES = ("baseline-env.json", "candidate-env.json")
_SETTINGS_COUNTS = {"add", "replace", "delete", "path_replacement", "dormant"}
_SETTINGS_FIELDS = {"counts", "review_sha256", "override_sha256", "override_artifact"}

_ROOT_FILES = frozenset({"Engram.exe", "engram.cmd", "LICENSE", "README.md"})
_CORE_ANCHORS = frozenset({
    "Engram.exe", "engram.cmd", "_sys/core/dispatch.bat", "_sys/core/updater.py",
    "_sys/core/layout_migration.py", "_sys/core/core_update_helper.ps1",
    "_sys/dispatch.json", VERSION, DEFAULTS,
})
_PROTECTED_SYS = frozenset({
    "ai", "contentflow", "packages", "data", "env", "tools",
    "runtimes.json", "tool-catalog.v1.json",
})
_EVIDENCE_FIELDS = {
    "schema", "root_identity", "baseline_manifest_sha256", "candidate_zip_sha256",
    "quiescent", "write_paths", "probe_paths", "sentinels", "runtime_inputs",
    "historical_manifests", "gaps", "target_bytes", "external_bytes",
}
_RETIREMENT_PROTECTED = ("_sys/data/", "_sys/env/", "_sys/tools/", ".engram/", "workspace/")
_IMPORT_PATH = "_sys/data/state/env-overrides.json"
_LOCK = "_sys/data/state/env-op.lock"
_ENV_JOURNAL = "_sys/data/state/env-op.journal.jsonl"
_CORE_STAGE = "_sys/data/temp/core-update"
_OLD_LAUNCHER = "Engram.exe.old"
_STAGE_ANCHORS = {_LOCK, _CORE_STAGE, "_sys/data/temp/env-op", _OLD_LAUNCHER}
_HANDOFF_FILES = ("update.zip", "plan.json", "journal.json", "core_update_helper.ps1")
_VERSION_SELECTOR = "_sys/data/state/version.json"
_LAYOUT_SELECTOR = "_sys/data/state/layout.json"
_HEX = re.compile(r"[0-9a-fA-F]{64}\Z")
_TRIPLE = re.compile(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}\Z")
_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³])\Z", re.I)
_INVALID_COMPONENT = re.compile(r'[<>:"\\|?*\[\]`\x00-\x1f\x7f]')
_REDIRECT_PREFIXES = ("ENGRAM_", "PYTHON", "VIRTUAL_ENV", "CONDA_", "UV_", "PIP_", "PSMODULEPATH")
_APPROVED_ENV_KEYS = ("COMSPEC", "PATH", "SYSTEMROOT", "TEMP", "TMP", "WINDIR")


class _Refusal(ValueError):
    pass


@dataclass(frozen=True)
class PlanResult:
    exit_code: int
    plan_path: Path | None
    plan_id: str | None
    reason_codes: tuple[str, ...]


@dataclass(frozen=True)
class RecheckResult:
    exit_code: int
    reason_codes: tuple[str, ...]


@dataclass(frozen=True)
class _Payload:
    version: str
    files: dict[str, str]
    sizes: dict[str, int]
    defaults: bytes
    manifest_sha256: str
    zip_sha256: str
    zip_size: int


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _stream_hash(stream) -> str:
    return hashlib.file_digest(stream, "sha256").hexdigest()


def _file_hash(path: Path) -> str:
    with path.open("rb") as stream:
        return _stream_hash(stream)


def _canonical(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=True, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("ascii")


def _pairs(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _invalid_constant(value: str) -> None:
    raise ValueError("invalid JSON constant")


def _json(data: bytes) -> dict:
    result = json.loads(data.decode("utf-8"), object_pairs_hook=_pairs,
                        parse_constant=_invalid_constant)
    if not isinstance(result, dict):
        raise ValueError("expected JSON object")
    return result


def _read(path: Path) -> bytes:
    with path.open("rb") as stream:
        data = stream.read(MAX_RECORD_BYTES + 1)
    if len(data) > MAX_RECORD_BYTES:
        raise ValueError("record exceeds bound")
    return data


def _atomic(path: Path, data: bytes) -> None:
    _ordinary(path, file=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".wp3-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _version(value: object, code: str) -> tuple[int, int, int]:
    if not isinstance(value, str) or not _TRIPLE.fullmatch(value):
        raise _Refusal(code)
    major, minor, patch = value.split(".")
    return int(major), int(minor), int(patch)


def _parts(name: str) -> tuple[str, ...]:
    parts = tuple(name.split("/"))
    for part in parts:
        if (not part or part in {".", ".."} or part.endswith((".", " "))
                or _INVALID_COMPONENT.search(part)
                or _DEVICE.fullmatch(part.split(".", 1)[0].rstrip(" "))
                or len(part.encode("utf-16-le", errors="surrogatepass")) > 510):
            raise _Refusal("UNSAFE_PATH")
    return parts


def _register_path(name: str, seen: dict[str, tuple[str, bool]]) -> None:
    parts = _parts(name)
    for length in range(1, len(parts) + 1):
        prefix = "/".join(parts[:length])
        key = prefix.casefold()
        leaf = length == len(parts)
        previous = seen.get(key)
        if previous is not None and (leaf or previous != (prefix, False)):
            raise _Refusal("UNSAFE_PATH")
        seen[key] = (prefix, leaf)


def _shipped_name(name: str, *, candidate: bool) -> None:
    parts = _parts(name)
    if len(parts) == 1:
        if name not in _ROOT_FILES:
            raise _Refusal("UNSAFE_PATH")
    elif parts[0] != "_sys":
        raise _Refusal("UNSAFE_PATH")
    elif candidate and tuple(part.casefold() for part in parts[1:3]) == ("core", "release-manifests"):
        # The portable builder excludes this tree. Adding it could give the
        # next maintenance invocation unreviewed retirement instructions.
        raise _Refusal("UNSAFE_PATH")
    elif parts[1].casefold() in _PROTECTED_SYS:
        # A trusted older portable release may have shipped named tool files.
        # They remain protected, and can never enter the candidate or retirement.
        if candidate or parts[1] != "tools" or len(parts) < 3:
            raise _Refusal("UNSAFE_PATH")


def _manifest(data: bytes, *, candidate: bool, code: str, historical: bool = False) -> tuple[str, dict[str, str]]:
    try:
        value = _json(data)
        if set(value) != {"version", "files"} or not isinstance(value["files"], dict):
            raise ValueError
        version = value["version"]
        _version(version, code)
    except (ValueError, RecursionError) as exc:
        raise _Refusal(code) from exc
    files = {}
    seen: dict[str, tuple[str, bool]] = {}
    _register_path(MANIFEST, seen)
    for name, digest in value["files"].items():
        _register_path(name, seen)

        if not historical or not name.startswith(_RETIREMENT_PROTECTED):
            _shipped_name(name, candidate=candidate)
        if not isinstance(digest, str) or not _HEX.fullmatch(digest):
            raise _Refusal(code)
        files[name] = digest if historical else digest.lower()
    return version, files


def _archive_chunks(stream: IO[bytes], size: int, code: str) -> Iterator[bytes]:
    remaining = size
    while chunk := stream.read(min(1024 * 1024, remaining + 1)):
        remaining -= len(chunk)
        if remaining < 0:
            raise _Refusal("COVERAGE_UNKNOWN")
        yield chunk
    if remaining:
        raise _Refusal(code)


def _archive(path: Path, *, candidate: bool, expected_digest: str | None = None) -> _Payload:
    code = "BAD_DIGEST" if candidate else "UNTRUSTED_BASELINE"
    try:
        with path.open("rb") as stream:
            size = os.fstat(stream.fileno()).st_size
            if size > MAX_EXPANSION_BYTES:
                raise _Refusal("COVERAGE_UNKNOWN")
            zip_hash = _stream_hash(stream)
            if expected_digest is not None and zip_hash != expected_digest:
                raise _Refusal(code)
            stream.seek(0)
            with zipfile.ZipFile(stream) as archive:
                members = archive.infolist()
                if len(members) > MAX_FILES or sum(i.file_size for i in members) > MAX_EXPANSION_BYTES:
                    raise _Refusal("COVERAGE_UNKNOWN")
                seen: dict[str, tuple[str, bool]] = {}
                for member in members:
                    name = member.orig_filename
                    _register_path(name, seen)
                    _shipped_name(name, candidate=candidate)
                    mode = (member.external_attr >> 16) & 0xFFFF
                    windows_attrs = member.external_attr & 0xFFFF
                    if (member.filename != name or stat.S_IFMT(mode) not in {0, stat.S_IFREG}
                            or windows_attrs & (stat.FILE_ATTRIBUTE_DIRECTORY | stat.FILE_ATTRIBUTE_REPARSE_POINT)
                            or member.flag_bits & 1):
                        raise _Refusal("UNSAFE_PATH")
                    if member.file_size > MAX_MEMBER_BYTES:
                        raise _Refusal("COVERAGE_UNKNOWN")
                sizes = {item.filename: item.file_size for item in members}
                if not _CORE_ANCHORS | {MANIFEST} <= sizes.keys():
                    raise _Refusal(code)
                if any(sizes[name] > MAX_RECORD_BYTES for name in (MANIFEST, VERSION, DEFAULTS)):
                    raise _Refusal("COVERAGE_UNKNOWN")
                # Header sizes can rule out archives early. Verify each size against
                # the stream before using the member bytes or accounting for expansion.
                with archive.open(MANIFEST) as member_stream:
                    manifest_data = b"".join(_archive_chunks(member_stream, sizes[MANIFEST], code))
                version, files = _manifest(manifest_data, candidate=candidate, code=code)
                if set(sizes) != {MANIFEST, *files}:
                    raise _Refusal(code)
                records: dict[str, bytes] = {}
                for name, digest in files.items():
                    with archive.open(name) as member_stream:
                        chunks = _archive_chunks(member_stream, sizes[name], code)
                        if name in (VERSION, DEFAULTS):
                            records[name] = b"".join(chunks)
                            actual_digest = _sha(records[name])
                        else:
                            hasher = hashlib.sha256()
                            for chunk in chunks:
                                hasher.update(chunk)
                            actual_digest = hasher.hexdigest()
                    if actual_digest != digest:
                        raise _Refusal(code)
                if _json(records[VERSION]).get("version") != version:
                    raise _Refusal("INELIGIBLE_VERSION" if candidate else code)
                defaults = records[DEFAULTS]
                _json(defaults)
    except _Refusal:
        raise
    except (OSError, ValueError, zipfile.BadZipFile, RuntimeError, NotImplementedError,
            zlib.error, EOFError, RecursionError) as exc:
        raise _Refusal(code) from exc
    return _Payload(version, {**files, MANIFEST: _sha(manifest_data)}, sizes,
                    defaults, _sha(manifest_data), zip_hash, size)


def _lstat(path: Path) -> os.stat_result | None:
    try:
        return path.lstat()
    except FileNotFoundError:
        return None
    except NotADirectoryError as exc:
        raise _Refusal("UNSAFE_PATH") from exc


def _ordinary(path: Path, *, file: bool | None = None) -> os.stat_result | None:
    """Check ancestors without following links. Permit absence for write planning."""
    info = None
    for current in (*reversed(path.parents), path):
        info = _lstat(current)
        if info is None:
            return None
        is_file = stat.S_ISREG(info.st_mode)
        is_dir = stat.S_ISDIR(info.st_mode)
        if (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or not (is_file or is_dir) or (is_file and info.st_nlink != 1)):
            raise _Refusal("UNSAFE_PATH")
        if current != path and not is_dir:
            raise _Refusal("UNSAFE_PATH")
        if current == path and ((file is True and not is_file) or (file is False and not is_dir)):
            raise _Refusal("UNSAFE_PATH")
    return info


def _absolute(path: Path, *, file: bool, required: bool = True) -> Path:
    if not isinstance(path, Path):
        raise _Refusal("INVALID_INPUT")
    path = path.absolute()
    if path.drive.startswith(("\\", "//")):
        raise _Refusal("UNSAFE_PATH")
    if len(path.parts) > 1:
        _parts("/".join(path.parts[1:]))
    info = _ordinary(path, file=file)
    if required and info is None:
        raise _Refusal("INVALID_INPUT")
    canonical = path.resolve()
    # resolve() corrects the spelling of aliases on Windows.
    if str(canonical).casefold() != str(path).casefold():
        raise _Refusal("UNSAFE_PATH")
    return canonical


def _under(path: Path, roots: tuple[Path, ...]) -> bool:
    # Windows containment semantics also apply to fixtures on other hosts.
    windows = PureWindowsPath(path)
    return any(windows.is_relative_to(PureWindowsPath(root)) for root in roots)


def _identity(path: Path, *, file: bool = False) -> list[int]:
    info = _ordinary(path, file=file)
    if info is None or not info.st_ino:
        raise _Refusal("COVERAGE_UNKNOWN")
    return [info.st_dev, info.st_ino]


def _private(path: Path, forbidden: tuple[Path, ...]) -> None:
    if _under(path, forbidden):
        raise _Refusal("UNSAFE_PATH")


def _mapped(name: str, sys_dir: Path) -> str:
    if name.startswith("_sys/"):
        return sys_dir.name + name[len("_sys"):]
    return name


def _length(path: Path) -> None:
    if len(str(path).encode("utf-16-le", errors="surrogatepass")) // 2 > MAX_WINDOWS_PATH_UNITS:
        raise _Refusal("UNSAFE_PATH")


def _record_path(root: Path, name: str) -> Path:
    path = root.joinpath(*_parts(name))
    _length(path)
    return path


def _sys_alias(root: Path) -> Path:
    if any(_lstat(root / name) is not None for name in (".git", ".ais", ".ai", "_archive")):
        raise _Refusal("UNTRUSTED_BASELINE")
    choices = []
    for child in root.iterdir():
        info = _lstat(child)
        if info is None:
            raise _Refusal("TARGET_DRIFT")
        is_dir = stat.S_ISDIR(info.st_mode)
        reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        if child.name.casefold() in {"_sys", "workspace", ".engram"} or is_dir or reparse:
            # Do not follow a linked potential selector or look into protected roots.
            _ordinary(child)
        if is_dir and child.name.casefold() not in {"workspace", ".engram"}:
            anchor = child / "core" / "dispatch.bat"
            if _ordinary(anchor, file=True) is not None:
                choices.append(child)
    if len(choices) > 1:
        raise _Refusal("UNSAFE_PATH")
    if not choices:
        raise _Refusal("UNTRUSTED_BASELINE")
    alias = choices[0]
    # Released retirement evaluates the protected prefix against the literal
    # manifest path. Only the canonical directory maps to that boundary.
    if alias.name != "_sys":
        raise _Refusal("UNSAFE_PATH")
    return alias


def _hash_or_absence(path: Path) -> str | None:
    if _ordinary(path, file=True) is None:
        return None
    return _file_hash(path)


def _baseline(args: _Inputs) -> tuple[_Payload, dict]:
    path = args.baseline_path
    binding = {"path": str(path), "identity": _identity(path, file=True)}
    if zipfile.is_zipfile(path):
        payload = _archive(path, candidate=False)
        binding["zip_sha256"] = payload.zip_sha256
    else:
        code = "UNTRUSTED_BASELINE"
        try:
            raw = _read(path)
            receipt = _json(raw)
            if (set(receipt) != {"schema", "manifest", "defaults"}
                    or type(receipt["schema"]) is not int or receipt["schema"] != 1):
                raise ValueError
            parts = {}
            artifacts = {}
            for key in ("manifest", "defaults"):
                entry = receipt[key]
                if not isinstance(entry, dict) or set(entry) != {"path", "sha256"}:
                    raise ValueError
                source = path.parent.joinpath(*_parts(entry["path"]))
                _private(source, (args.root, args.run_dir))
                source = _absolute(source, file=True)
                raw_part = _read(source)
                digest = _sha(raw_part)
                if digest != entry["sha256"]:
                    raise ValueError
                parts[key] = raw_part
                artifacts[key] = {"path": str(source), "sha256": digest,
                                  "identity": _identity(source, file=True)}
            version, files = _manifest(parts["manifest"], candidate=False, code=code)
            defaults = parts["defaults"]
            _json(defaults)
            if not _CORE_ANCHORS <= files.keys() or files[DEFAULTS] != _sha(defaults):
                raise ValueError
            manifest_digest = _sha(parts["manifest"])
            payload = _Payload(version, {**files, MANIFEST: manifest_digest}, {},
                               defaults, manifest_digest, "", 0)
            binding.update({"receipt_sha256": _sha(raw), "artifacts": artifacts})
        except _Refusal as exc:
            if str(exc) == "UNSAFE_PATH":
                raise
            raise _Refusal(code) from exc
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
            raise _Refusal(code) from exc
    binding.update({"version": payload.version, "manifest_sha256": payload.manifest_sha256})
    return payload, binding


def _selectors(
    root: Path, sys_dir: Path, baseline: _Payload,
) -> tuple[dict[str, str | None], dict[str, str], dict[str, set[str]]]:
    inputs = {}
    references = {}
    for name in (_VERSION_SELECTOR, _LAYOUT_SELECTOR):
        mapped = _mapped(name, sys_dir)
        path = _record_path(root, mapped)
        inputs[mapped] = None
        if _ordinary(path, file=True) is None:
            continue
        try:
            data = _read(path)
            info = _json(data)
            # The layout selector reads scalar versions. Its report may name
            # paths, but those values are bound by hash and never used as paths here.
            if name == _VERSION_SELECTOR:
                if info.get("version") != baseline.version:
                    raise _Refusal("UNTRUSTED_BASELINE")
            elif (type(info.get("layout_version")) is not int or info["layout_version"] < 2
                  or _version(info.get("engram_version"), "UNSAFE_PATH")
                  > _version(baseline.version, "UNTRUSTED_BASELINE")):
                raise _Refusal("UNTRUSTED_BASELINE")
            inputs[mapped] = _sha(data)
        except _Refusal:
            raise
        except (OSError, ValueError, RecursionError) as exc:
            raise _Refusal("UNTRUSTED_BASELINE") from exc

    history = f"{sys_dir.name}/core/release-manifests"
    directory = _record_path(root, history)
    retirement: dict[str, set[str]] = {}
    if _ordinary(directory, file=False) is not None:
        for index, path in enumerate(directory.iterdir()):
            if index >= MAX_FILES:
                raise _Refusal("COVERAGE_UNKNOWN")
            if path.suffix != ".json":
                if _ordinary(path, file=False) is None:
                    raise _Refusal("UNTRUSTED_BASELINE")
                continue
            name = f"{history}/{path.name}"
            _record_path(root, name)
            if _ordinary(path, file=True) is None:
                raise _Refusal("TARGET_DRIFT")
            try:
                data = _read(path)
                version, files = _manifest(data, candidate=False, code="UNTRUSTED_BASELINE",
                                           historical=True)
                if path.stem != version:
                    raise _Refusal("UNTRUSTED_BASELINE")
                references[name] = inputs[name] = _sha(data)
                for shipped, digest in files.items():
                    if not shipped.startswith(_RETIREMENT_PROTECTED):
                        retirement.setdefault(shipped, set()).add(digest)
                        if len(retirement) > MAX_FILES:
                            raise _Refusal("COVERAGE_UNKNOWN")
            except _Refusal:
                raise
            except (OSError, ValueError, RecursionError) as exc:
                raise _Refusal("UNTRUSTED_BASELINE") from exc
    return inputs, references, retirement


def _inventories(root: Path, sys_dir: Path, baseline: _Payload, candidate: _Payload,
                 history: dict[str, set[str]]) -> dict:
    inputs = {}
    status: dict[str, list[str]] = {"same": [], "modified": [], "missing": []}
    additions = []
    retired = []
    retained = []
    overlay = sorted(_mapped(name, sys_dir) for name in candidate.files)
    seen: dict[str, tuple[str, bool]] = {}
    for name in sorted(baseline.files.keys() | candidate.files.keys()):
        _register_path(name, seen)
        mapped = _mapped(name, sys_dir)
        actual = _hash_or_absence(_record_path(root, mapped))
        inputs[mapped] = actual
        if name not in baseline.files:
            if actual is not None:
                raise _Refusal("TARGET_DRIFT")
            additions.append(mapped)
            continue
        expected = baseline.files[name]
        if actual is None:
            status["missing"].append(mapped)
        elif actual == expected:
            status["same"].append(mapped)
        else:
            status["modified"].append(mapped)
        if name not in candidate.files:
            protected = name.startswith("_sys/tools/")
            if actual is not None and (protected or actual != expected):
                retained.append(mapped)
            elif actual is not None:
                # The shipped retirement code joins manifest names to the
                # portable root without remapping an aliased system directory.
                if sys_dir.name != "_sys" and name.startswith("_sys/"):
                    raise _Refusal("UNSAFE_PATH")
                retired.append(mapped)
        elif actual != expected and (name != DEFAULTS or actual is None):
            raise _Refusal("TARGET_DRIFT")
    for name in sorted(history.keys() - baseline.files.keys() - candidate.files.keys()):
        _register_path(name, seen)
        actual = _hash_or_absence(_record_path(root, name))
        inputs[name] = actual
        if actual is not None:
            (retired if actual.upper() in history[name] else retained).append(name)
    if inputs[_mapped(MANIFEST, sys_dir)] != baseline.manifest_sha256:
        raise _Refusal("UNTRUSTED_BASELINE")
    return {
        "target_inputs": inputs, "shipped_status": status,
        "overlay": {"paths": overlay, "additions": additions},
        "retirement": {"paths": retired, "retained": retained},
    }


def _surface(root: Path, overlay: list[str], retired: list[str]) -> tuple[list[str], list[str], dict]:
    names = overlay + retired
    parents = {
        parent.as_posix() for name in names for parent in Path(name).parents
    }
    install_only = set()
    directories = {}
    entries = {}
    expected: dict[str, dict[str, str]] = {parent: {} for parent in parents}
    # Only immediate names on the write surface matter. Never descend into extras.
    for name in {*names, *parents} - {"."}:
        relative = Path(name)
        expected[relative.parent.as_posix()][relative.name.casefold()] = relative.name
    for parent in sorted(parents):
        directory = root if parent == "." else _record_path(root, parent)
        exists = _ordinary(directory, file=False) is not None
        directories[parent] = _identity(directory) if exists else None
        current = set()
        if exists:
            for child in directory.iterdir():
                leaf = child.name
                if len(current) >= MAX_FILES:
                    raise _Refusal("COVERAGE_UNKNOWN")
                known = expected[parent].get(leaf.casefold())
                if known is not None and known != leaf:
                    raise _Refusal("UNSAFE_PATH")
                current.add(leaf)
                if known is None:
                    install_only.add(leaf if parent == "." else f"{parent}/{leaf}")
        entries[parent] = current

    overlay_parents = {parent.as_posix() for name in overlay for parent in Path(name).parents}
    removed = set(retired)
    emptied = []
    for parent in sorted(parents - {"."}, key=lambda name: (-name.count("/"), name)):
        directory = Path(parent)
        top = directory.parts[0].casefold()
        if top != "_sys" or len(directory.parts) < 2 or directory.parts[1].casefold() in _PROTECTED_SYS:
            continue
        children = {f"{parent}/{name}" for name in entries[parent]}
        if children and children <= removed and parent not in overlay_parents:
            emptied.append(parent)
            removed.add(parent)
    return sorted(install_only), emptied, directories


class _FilesystemProbes:
    """The host boundary. Missing provenance or operator evidence fails closed."""

    def external(self, forbidden: tuple[Path, ...]) -> dict:
        dependencies = [Path(__file__), Path.cwd(), Path(sys.executable)]
        for argument in sys.path:
            if argument:
                dependency = Path(argument).absolute()
                _private(dependency, forbidden)
        for key, value in os.environ.items():
            upper = key.upper()
            if upper.startswith(_REDIRECT_PREFIXES) and upper != "PYTHONDONTWRITEBYTECODE" and value:
                # Do not use inherited redirects to authorize an update.
                raise _Refusal("INVALID_INPUT")
            if upper in {"PATH", "PSMODULEPATH"}:
                for item in value.split(os.pathsep):
                    if not item or not Path(item).is_absolute():
                        raise _Refusal("INVALID_INPUT")
                    _private(Path(item).resolve(), forbidden)
        # tempfile.gettempdir() can create a probe file before it returns.
        # Check inherited temp locations directly and never fall back to cwd.
        temporary = [Path(os.environ[key]) for key in ("TEMP", "TMP", "TMPDIR") if os.environ.get(key)]
        for path in temporary:
            if not path.is_absolute():
                raise _Refusal("INVALID_INPUT")
            _private(path, forbidden)
        if os.name != "nt":
            raise _Refusal("RUNTIME_UNREADY")
        if not temporary:
            raise _Refusal("INVALID_INPUT")
        dependencies.extend(temporary)
        system = os.environ.get("SystemRoot")
        if not system or not Path(system).is_absolute():
            raise _Refusal("INVALID_INPUT")
        system32 = Path(system) / "System32"
        cmd = system32 / "cmd.exe"
        shell = system32 / "WindowsPowerShell/v1.0/powershell.exe"
        for key, expected in (("COMSPEC", cmd), ("WINDIR", Path(system))):
            value = os.environ.get(key)
            if value and Path(value) != expected:
                raise _Refusal("INVALID_INPUT")
        dependencies.extend((cmd, shell))
        prefixes = sorted(_REDIRECT_PREFIXES)
        keys = sorted(_APPROVED_ENV_KEYS)
        identities = {}
        for path in dependencies:
            _private(path.absolute(), forbidden)
            file = path.is_file()
            absolute = _absolute(path, file=file)
            _private(absolute, forbidden)
            identities[str(absolute)] = _file_hash(absolute) if file else _identity(absolute)
        return {
            "revision": _file_hash(Path(__file__)),
            "environment_allowlist_sha256": _sha(_canonical({"clear": prefixes, "keys": keys})),
            "dependencies": identities,
        }

    def runtime(self, root: Path, sys_dir: Path) -> tuple[Path, ...] | None:
        python = sys_dir / "env/python"
        venv = sys_dir / "env/venv"
        paths = (python / "python.exe", venv / "Scripts/python.exe", venv / "pyvenv.cfg")
        if any(_ordinary(path, file=True) is None for path in paths):
            return None
        try:
            config = {}
            for line in _read(venv / "pyvenv.cfg").decode("utf-8").splitlines():
                key, separator, value = line.partition("=")
                key = key.strip().casefold()
                if not separator or not key or key in config:
                    return None
                config[key] = value.strip()
            if (not Path(config.get("home", "")).is_absolute()
                    or Path(config["home"]).resolve() != python
                    or config.get("include-system-site-packages", "").casefold() != "false"):
                return None
        except (OSError, ValueError, UnicodeError):
            return None
        return paths

    def coverage(self, root: Path, sys_dir: Path, run_dir: Path,
                 baseline: _Payload, candidate: _Payload) -> dict:
        # This private receipt carries the guest-reviewed footprint and owner
        # attestations. WP4 supplies it and holds exclusivity during recheck.
        path = run_dir / EVIDENCE
        try:
            if _ordinary(path, file=True) is None:
                raise ValueError
            raw = _read(path)
            receipt = _json(raw)
            if (set(receipt) != _EVIDENCE_FIELDS or type(receipt["schema"]) is not int
                    or receipt["schema"] != 1 or receipt["root_identity"] != _identity(root)
                    or receipt["baseline_manifest_sha256"] != baseline.manifest_sha256
                    or receipt["candidate_zip_sha256"] != candidate.zip_sha256
                    or type(receipt["quiescent"]) is not bool):
                raise ValueError
            for key in ("write_paths", "probe_paths", "gaps"):
                rows = receipt[key]
                if (not isinstance(rows, list) or len(rows) > MAX_FILES
                        or any(not isinstance(row, str) or not row for row in rows)
                        or len(rows) != len(set(rows))):
                    raise ValueError
            if any(not re.fullmatch(r"[a-z0-9-]{1,64}", gap) for gap in receipt["gaps"]):
                raise ValueError
            for key in ("sentinels", "runtime_inputs", "historical_manifests"):
                rows = receipt[key]
                if (not isinstance(rows, dict) or len(rows) > MAX_FILES
                        or any(not isinstance(value, str) or not _HEX.fullmatch(value)
                               for value in rows.values())):
                    raise ValueError
                for name in rows:
                    _record_path(root, name)
            if not receipt["sentinels"] or not receipt["runtime_inputs"]:
                raise ValueError
            for name in receipt["runtime_inputs"]:
                if _hash_or_absence(_record_path(root, name)) != receipt["runtime_inputs"][name].lower():
                    raise _Refusal("RUNTIME_UNREADY")
            for name in receipt["historical_manifests"]:
                parts = _parts(name)
                if len(parts) != 4 or parts[:3] != (sys_dir.name, "core", "release-manifests"):
                    raise _Refusal("UNSAFE_PATH")
            return {**receipt, "evidence_sha256": _sha(raw)}
        except (OSError, ValueError, TypeError, RecursionError) as exc:
            if isinstance(exc, _Refusal):
                raise
            raise _Refusal("COVERAGE_UNKNOWN") from exc

    def quiescent(self, root: Path, run_dir: Path) -> bool:
        path = run_dir / EVIDENCE
        try:
            return _ordinary(path, file=True) is not None and _json(_read(path)).get("quiescent") is True
        except (OSError, ValueError, RecursionError):
            return False

    def shareable(self, path: Path) -> bool:
        if os.name != "nt":
            return False
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel.CreateFileW
        create.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
        ]
        create.restype = wintypes.HANDLE
        close = kernel.CloseHandle
        close.argtypes = [wintypes.HANDLE]
        close.restype = wintypes.BOOL
        info = _ordinary(path)
        if info is None:
            return False
        # Open existing entries only. Request write/delete access on a file
        # and child-creation access on a directory without modifying either.
        directory = stat.S_ISDIR(info.st_mode)
        access = 0x0006 if directory else 0x00010003
        flags = 0x00200000 | (0x02000000 if directory else 0)
        handle = create(str(path), access, 0x00000007, None, 3, flags, None)
        if handle == ctypes.c_void_p(-1).value:
            return False
        return bool(close(handle))

    def volume_space(self, path: Path) -> tuple[int, int]:
        return path.stat().st_dev, shutil.disk_usage(path).free


_PROBES = _FilesystemProbes()


def _review_import(baseline: Path, live: Path, candidate: Path, override: Path, review: Path):
    try:
        if __package__:
            module = importlib.import_module(".settings_import", __package__)
        else:
            module = importlib.import_module("settings_import")
        return module.review_import(baseline, live, candidate, override, review)
    except ImportError as exc:
        raise _Refusal("SETTINGS_REFUSED") from exc


@dataclass(frozen=True)
class _Inputs:
    root: Path
    zip_path: Path
    sha256: str
    baseline_path: Path
    run_dir: Path


@dataclass(frozen=True)
class _Inspection:
    sys_dir: Path
    candidate: _Payload
    baseline: _Payload
    bindings: dict
    coverage: dict


@dataclass(frozen=True)
class _Footprint:
    share_paths: tuple[Path, ...]
    target_space: int
    external_space: int


def _inputs(root: Path, zip_path: Path, sha256: str, baseline_path: Path, run_dir: Path) -> _Inputs:
    if not isinstance(sha256, str) or not _HEX.fullmatch(sha256):
        raise _Refusal("INVALID_INPUT")
    root = _absolute(root, file=False)
    _length(root)
    forbidden = (root,)
    locations = []
    for path, is_file in ((zip_path, True), (baseline_path, True), (run_dir, False)):
        if not isinstance(path, Path):
            raise _Refusal("INVALID_INPUT")
        _private(path.absolute(), forbidden)
        absolute = _absolute(path, file=is_file, required=is_file)
        _private(absolute, forbidden)
        _length(absolute)
        locations.append(absolute)
    candidate, baseline, run = locations
    if (candidate == baseline or _under(candidate, (run,)) or _under(baseline, (run,))
            or any(_under(path, (run,)) for path in forbidden)):
        raise _Refusal("UNSAFE_PATH")
    if _ordinary(run.parent, file=False) is None:
        raise _Refusal("INVALID_INPUT")
    return _Inputs(root, candidate, sha256.lower(), baseline, run)


def _terminal_env_journal(data: bytes) -> bool:
    # Match the installed journal wire format without importing installed code.
    if not data.endswith(b"\n"):
        return False
    phase = None
    operation = None
    planned_posts: set[str] = set()
    post_states = {}
    try:
        for line in data.splitlines():
            row = _json(line)
            crc = row.pop("crc", None)
            raw = _canonical(row)
            if crc != f"{zlib.crc32(raw):08x}":
                return False
            event = row.get("event")
            if event == "PHASE":
                phase = row["name"]
                if "op_id" in row:
                    if operation is not None and operation != row["op_id"]:
                        return False
                    operation = row["op_id"]
            elif event == "POSTS":
                names = row["names"]
                if not isinstance(names, list) or any(not isinstance(name, str) for name in names):
                    return False
                planned_posts = set(names)
            elif event == "POST":
                post_states[row["name"]] = row["state"]
            elif event not in {"DATA", "PATHS", "STEP"}:
                return False
    except (ValueError, KeyError, TypeError, RecursionError):
        return False
    return bool(isinstance(operation, str) and operation) and (
        phase == "ROLLED_BACK"
        or phase == "COMMITTED" and all(post_states.get(name) == "done" for name in planned_posts)
    )


def _readiness(root: Path, sys_dir: Path) -> dict[str, str | None]:
    paths: dict[str, str | None] = {}
    for name in sorted(_STAGE_ANCHORS):
        mapped = _mapped(name, sys_dir)
        if _ordinary(_record_path(root, mapped)) is not None:
            raise _Refusal("TARGET_BUSY")
        paths[mapped] = None
    mapped = _mapped(_ENV_JOURNAL, sys_dir)
    path = _record_path(root, mapped)
    paths[mapped] = None
    if _ordinary(path, file=True) is not None:
        try:
            data = _read(path)
        except (OSError, ValueError) as exc:
            raise _Refusal("TARGET_BUSY") from exc
        if not _terminal_env_journal(data):
            raise _Refusal("TARGET_BUSY")
        paths[mapped] = _sha(data)
    return paths


def _inspect(args: _Inputs) -> _Inspection:
    root = args.root
    recovery = args.run_dir
    sys_dir = _sys_alias(root)
    appdata = os.environ.get("LOCALAPPDATA")
    if appdata and _under(root, (Path(appdata) / "Microsoft/WinGet/Packages",)):
        raise _Refusal("UNTRUSTED_BASELINE")
    controller = _PROBES.external((root,))
    baseline, baseline_binding = _baseline(args)
    selectors, references, history = _selectors(root, sys_dir, baseline)
    # Validate installed provenance before consulting the candidate.
    for name in _CORE_ANCHORS - {DEFAULTS} | {MANIFEST}:
        live = _record_path(root, _mapped(name, sys_dir))
        if _hash_or_absence(live) != baseline.files[name]:
            raise _Refusal("UNTRUSTED_BASELINE")
    candidate = _archive(args.zip_path, candidate=True, expected_digest=args.sha256)
    if _version(candidate.version, "INELIGIBLE_VERSION") <= _version(baseline.version, "UNTRUSTED_BASELINE"):
        raise _Refusal("INELIGIBLE_VERSION")
    coverage = _PROBES.coverage(root, sys_dir, recovery, baseline, candidate)
    if coverage is None:
        raise _Refusal("COVERAGE_UNKNOWN")
    trusted_history = coverage.get("historical_manifests", {})
    if (not trusted_history.keys() <= references.keys()
            or any(digest != baseline.files.get(name, trusted_history.get(name))
                   for name, digest in references.items())):
        raise _Refusal("UNTRUSTED_BASELINE")
    result = _inventories(root, sys_dir, baseline, candidate, history)
    overlay = result["overlay"]["paths"]
    retired = result["retirement"]["paths"]
    install_only, emptied, dirs = _surface(root, overlay, retired)
    target_inputs = result["target_inputs"]
    target_inputs.update(selectors)
    override = _mapped(_IMPORT_PATH, sys_dir)
    target_inputs[override] = _hash_or_absence(_record_path(root, override))
    target_inputs.update(_readiness(root, sys_dir))

    runtime = _PROBES.runtime(root, sys_dir)
    if not runtime:
        raise _Refusal("RUNTIME_UNREADY")
    for path in runtime:
        if not _under(path, (sys_dir,)):
            raise _Refusal("RUNTIME_UNREADY")
        name = path.relative_to(root).as_posix()
        target_inputs[name] = _hash_or_absence(_record_path(root, name))
        if target_inputs[name] is None:
            raise _Refusal("RUNTIME_UNREADY")
    sentinels = {}
    expected = coverage["sentinels"]
    for name in sorted(expected):
        sentinels[name] = _hash_or_absence(_record_path(root, name))
        if (sentinels[name] is None
                or isinstance(expected, dict) and sentinels[name] != expected[name].lower()):
            raise _Refusal("COVERAGE_UNKNOWN")
    result["retirement"]["empty_parents"] = emptied
    result.update({
        "root": str(root), "sys": str(sys_dir), "recovery": str(recovery),
        "root_identity": _identity(root), "sys_identity": _identity(sys_dir),
        "recovery_parent_identity": _identity(_existing_parent(recovery.parent)),
        "controller": controller,
        "candidate_files": candidate.files,
        "evidence_sha256": coverage.get("evidence_sha256"),
        "candidate": {
            "path": str(args.zip_path), "version": candidate.version, "zip_sha256": candidate.zip_sha256,
            "manifest_sha256": candidate.manifest_sha256,
            "identity": _identity(args.zip_path, file=True),
        },
        "baseline": baseline_binding,
        "install_only": install_only, "directories": dirs,
        "protected": {"sentinels": sentinels, "gaps": sorted(coverage["gaps"])},
        "backups": {
            "external": str(recovery / "backup"),
            "helper": str(sys_dir / "data/temp/core-update" / candidate.version / "backup"),
        },
    })
    return _Inspection(sys_dir, candidate, baseline, result, coverage)


def _existing_parent(path: Path) -> Path:
    for parent in (path, *path.parents):
        if _ordinary(parent, file=False) is not None:
            return parent
    raise _Refusal("UNSAFE_PATH")


def _write_footprint(args: _Inputs, inspection: _Inspection, settings: dict) -> _Footprint:
    root = args.root
    sys_dir = inspection.sys_dir
    candidate = inspection.candidate
    coverage = inspection.coverage
    target_extra = coverage["target_bytes"]
    external_extra = coverage["external_bytes"]
    if any(type(value) is not int or not 0 <= value <= MAX_EXPANSION_BYTES
           for value in (target_extra, external_extra)):
        raise _Refusal("COVERAGE_UNKNOWN")
    bindings = inspection.bindings
    overlay = set(bindings["overlay"]["paths"])
    retired = set(bindings["retirement"]["paths"])
    emptied = bindings["retirement"]["empty_parents"]
    target_inputs = bindings["target_inputs"]
    probes = set(coverage["probe_paths"])
    extras = set(coverage["write_paths"]) | probes
    protected = {name.casefold() for name in (
        _IMPORT_PATH, *coverage["sentinels"], *coverage.get("runtime_inputs", {}),
    )}
    for name in extras:
        parts = _parts(name)
        if (len(parts) < 3 or parts[0] != sys_dir.name or parts[1] != "data"
                or parts[2] not in {"state", "logs", "cache", "temp", "backups"}
                or name.casefold() in protected):
            raise _Refusal("UNSAFE_PATH")
    writes = overlay | retired | extras | {_LOCK, _OLD_LAUNCHER}
    if settings["override_sha256"] is not None:
        writes.add(_mapped(_IMPORT_PATH, sys_dir))
    paths = set()
    existing_bytes = 0
    overlay_bytes = 0
    helper_backup = Path(bindings["backups"]["helper"])
    staging = helper_backup.parent / "staged"
    backup = Path(bindings["backups"]["external"])
    seen: dict[str, tuple[str, bool]] = {}
    for name in writes:
        _register_path(name, seen)
        path = _record_path(root, name)
        if path in {root, sys_dir}:
            raise _Refusal("UNSAFE_PATH")
        info = _ordinary(path, file=True)
        if name not in target_inputs:
            target_inputs[name] = _hash_or_absence(path)
        if info is not None:
            existing_bytes += info.st_size
            if name in overlay:
                overlay_bytes += info.st_size
        _length(_record_path(backup, name))
        paths.add(path)
        paths.update(parent for parent in path.parents if _under(parent, (root,)))
    handoff = {helper_backup.parent / name for name in _HANDOFF_FILES}
    handoff.update(_record_path(staging, name) for name in candidate.files)
    handoff.update(_record_path(helper_backup, name) for name in overlay if target_inputs[name] is not None)
    handoff_names = {path.relative_to(root).as_posix() for path in handoff}
    for path in handoff:
        _length(path)
        if _ordinary(path) is not None:
            raise _Refusal("TARGET_BUSY")
        target_inputs[path.relative_to(root).as_posix()] = None
        paths.update(parent for parent in path.parents if _under(parent, (root,)))
    paths.update(_record_path(root, name) for name in emptied)
    write_dirs = {path.relative_to(root).as_posix(): _identity(path)
                  if _ordinary(path, file=False) is not None else None
                  for path in paths if path.relative_to(root).as_posix() not in writes}
    target_bytes = candidate.zip_size + sum(candidate.sizes.values()) + overlay_bytes + target_extra + existing_bytes
    external_bytes = candidate.zip_size + existing_bytes + external_extra
    bindings.update({
        "settings": settings, "write_paths": sorted(writes), "probe_paths": sorted(probes),
        "helper_write_paths": sorted(handoff_names),
        "directories": {**bindings["directories"], **write_dirs},
        "rules": {
            "idle": "quiescent-and-no-lifecycle-artifacts",
            "sharing": "write-paths-and-parents",
            "space": {"target_bytes": target_bytes, "external_bytes": external_bytes,
                      "margin_bytes": FREE_SPACE_MARGIN_BYTES},
        },
    })
    return _Footprint(tuple(sorted(paths)), target_bytes, external_bytes)

def _dynamic(args: _Inputs, inspection: _Footprint) -> None:
    if not _PROBES.quiescent(args.root, args.run_dir):
        raise _Refusal("TARGET_BUSY")
    if any(not _PROBES.shareable(path) for path in inspection.share_paths
           if _ordinary(path) is not None):
        raise _Refusal("TARGET_BUSY")
    try:
        dest, dest_free = _PROBES.volume_space(args.root)
        external, external_free = _PROBES.volume_space(_existing_parent(args.run_dir))
    except OSError as exc:
        raise _Refusal("SPACE_UNAVAILABLE") from exc
    margin = FREE_SPACE_MARGIN_BYTES
    if dest == external:
        required = inspection.target_space + inspection.external_space + margin
        enough = min(dest_free, external_free) >= required
    else:
        enough = (dest_free >= inspection.target_space + margin
                  and external_free >= inspection.external_space + margin)
    if not enough:
        raise _Refusal("SPACE_UNAVAILABLE")


def _validate_counts(counts: dict) -> None:
    if set(counts) != _SETTINGS_COUNTS or any(type(value) is not int or value < 0 for value in counts.values()):
        raise ValueError


def _settings(args: _Inputs, inspection: _Inspection) -> dict:
    run = args.run_dir
    sys_dir = inspection.sys_dir
    review = run / REVIEW
    artifact = run / OVERRIDE
    _ordinary(review, file=True)
    _ordinary(artifact, file=True)
    with tempfile.TemporaryDirectory(dir=run, prefix=".wp3-defaults-") as directory:
        baseline, candidate = (Path(directory) / name for name in DEFAULT_FILES)
        baseline.write_bytes(inspection.baseline.defaults)
        candidate.write_bytes(inspection.candidate.defaults)
        imported = _review_import(baseline, sys_dir / "env.json", candidate,
                                  args.root / _mapped(_IMPORT_PATH, sys_dir), review)
    if imported.status != "ready" or imported.unresolved_codes:
        raise _Refusal("SETTINGS_REFUSED")
    digest = _hash_or_absence(review)
    if digest != imported.review_digest:
        raise _Refusal("SETTINGS_REFUSED")
    try:
        counts = dict(imported.counts)
        _validate_counts(counts)
        override_hash = None
        if imported.actions is not None:
            if type(imported.actions.get("schema")) is not int or imported.actions["schema"] != 1:
                raise ValueError
            override_data = _canonical(imported.actions)
            _atomic(artifact, override_data)
            override_hash = _sha(override_data)
        else:
            artifact.unlink(missing_ok=True)
    except (TypeError, ValueError, AttributeError) as exc:
        raise _Refusal("SETTINGS_REFUSED") from exc
    return {"counts": counts, "review_sha256": digest, "override_sha256": override_hash,
            "override_artifact": OVERRIDE if override_hash else None}


def _prepare_recovery(run: Path) -> None:
    if _ordinary(run, file=False) is None:
        run.mkdir()
        return
    allowed = {PLAN, REVIEW, OVERRIDE, EVIDENCE}
    for entry in run.iterdir():
        if entry.name not in allowed:
            raise _Refusal("TARGET_BUSY")
        _ordinary(entry, file=True)


def make_plan(root: Path, zip_path: Path, sha256: str, baseline_path: Path,
              run_dir: Path) -> PlanResult:
    """Seal an external approval record without executing or writing target code."""
    try:
        args = _inputs(root, zip_path, sha256, baseline_path, run_dir)
        inspection = _inspect(args)
        if not _PROBES.quiescent(args.root, args.run_dir):
            raise _Refusal("TARGET_BUSY")
        _prepare_recovery(args.run_dir)
        settings = _settings(args, inspection)
        footprint = _write_footprint(args, inspection, settings)
        _dynamic(args, footprint)
        inspection.bindings["recovery_identity"] = _identity(args.run_dir)
        body = {"schema": 1, "bindings": inspection.bindings}
        plan_id = _sha(_canonical(body))
        plan_path = args.run_dir / PLAN
        _atomic(plan_path, _canonical({**body, "plan_id": plan_id}) + b"\n")
        return PlanResult(0, plan_path, plan_id, ())
    except _Refusal as exc:
        return PlanResult(3, None, None, (str(exc),))
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return PlanResult(3, None, None, ("RECORD_IO",))


def recheck_plan(plan_path: Path, approved_id: str) -> RecheckResult:
    """Revalidate the sealed bindings and current sharing, idle and free space."""
    try:
        path = _absolute(plan_path, file=True)
        if path.name != PLAN or not isinstance(approved_id, str) or not _HEX.fullmatch(approved_id):
            raise ValueError
        record = _json(_read(path))
        if (set(record) != {"schema", "bindings", "plan_id"}
                or type(record["schema"]) is not int or record["schema"] != 1
                or record.pop("plan_id") != approved_id or _sha(_canonical(record)) != approved_id):
            raise ValueError
        bindings = record["bindings"]
        args = _inputs(Path(bindings["root"]), Path(bindings["candidate"]["path"]),
                       bindings["candidate"]["zip_sha256"], Path(bindings["baseline"]["path"]),
                       path.parent)
        # The caller's ID authorizes bytes, not locations outside the checked run.
        if bindings["recovery"] != str(args.run_dir):
            raise ValueError
        inspection = _inspect(args)
        settings = bindings["settings"]
        if set(settings) != _SETTINGS_FIELDS or not isinstance(settings["counts"], dict):
            raise ValueError
        _validate_counts(settings["counts"])
        if _hash_or_absence(args.run_dir / REVIEW) != settings["review_sha256"]:
            raise ValueError
        artifact = settings["override_artifact"]
        if artifact is None:
            if (settings["override_sha256"] is not None
                    or _ordinary(args.run_dir / OVERRIDE, file=True) is not None):
                raise ValueError
        elif artifact != OVERRIDE or _hash_or_absence(args.run_dir / OVERRIDE) != settings["override_sha256"]:
            raise ValueError
        footprint = _write_footprint(args, inspection, settings)
        inspection.bindings["recovery_identity"] = _identity(args.run_dir)
        if inspection.bindings != bindings:
            raise ValueError
        _dynamic(args, footprint)
    except _Refusal as exc:
        if str(exc) in {"UNSAFE_PATH", "TARGET_BUSY", "SPACE_UNAVAILABLE", "RUNTIME_UNREADY", "COVERAGE_UNKNOWN"}:
            return RecheckResult(3, (str(exc),))
        return RecheckResult(3, ("PLAN_MISMATCH",))
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return RecheckResult(3, ("PLAN_MISMATCH",))
    return RecheckResult(0, ())
