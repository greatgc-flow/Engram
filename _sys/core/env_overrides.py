"""Read and validate the portable environment settings before applying them."""
from __future__ import annotations

import json
import ntpath
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, NotRequired, TypedDict, cast

MAP_NAMES = ("env_vars", "tool_env_vars")
OVERRIDE_FILE = Path("data/state/env-overrides.json")
LAUNCHER_CONTROLS = frozenset({"ENGRAM_CALLER_CWD", "ENGRAM_STARTUP", "ENGRAM_HIDDEN_LAUNCH"})
_RESERVED_KEYS = frozenset({
    "BASE_DIR", "SYS_DIR", "SYS_PATH", "ENGRAM_SYS_DIR", "ENGRAM_SYS_DIR_NAME",
    "PATH", "TEMP", "TMP", "GIT_CONFIG_GLOBAL", "VIRTUAL_ENV", "PYTHONHOME",
})
_DEVICE = re.compile(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³]", re.IGNORECASE)
_BASES = frozenset({"sys", "env", "tools", "engram", "root"})


class SettingsError(ValueError):
    """A settings refusal with a value-free reason code."""


class PathValue(TypedDict):
    base: str
    sub: str


class OverrideAction(TypedDict):
    op: Literal["add", "replace", "delete"]
    value: NotRequired[str | PathValue]


class OverrideDelta(TypedDict):
    schema: Literal[1]
    env_vars: NotRequired[dict[str, OverrideAction]]
    tool_env_vars: NotRequired[dict[str, OverrideAction]]
    path_entries: NotRequired[list[PathValue]]


@dataclass(frozen=True)
class PathSpec:
    base: str
    sub: str

    def as_json(self) -> PathValue:
        return {"base": self.base, "sub": self.sub}


@dataclass(frozen=True)
class EffectiveEnv:
    env_vars: dict[str, str]
    tool_env_vars: dict[str, PathSpec]
    path_entries: tuple[PathSpec, ...]


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise SettingsError("INVALID_SCHEMA")
        result[key] = value
    return result


def decode_object(raw: bytes) -> dict[str, object]:
    try:
        value = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        raise SettingsError("INVALID_SCHEMA") from None
    if not isinstance(value, dict):
        raise SettingsError("INVALID_SCHEMA")
    return value


def read_bytes(path: Path, *, optional: bool = False) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        if optional and not path.is_symlink():
            return None
    except (OSError, ValueError):
        pass
    raise SettingsError("INPUT_UNREADABLE") from None


def _has_control(value: str) -> bool:
    return any(unicodedata.category(char) in {"Cc", "Cf", "Cs"} for char in value)


def parse_scalar(value: object) -> str:
    if not isinstance(value, str):
        raise SettingsError("INVALID_SCHEMA")
    if _has_control(value):
        raise SettingsError("UNSAFE_SETTING")
    return value


def _segments(sub: str) -> list[str]:
    return sub.replace("\\", "/").split("/")


def parse_path(value: object) -> PathSpec:
    if not isinstance(value, dict) or value.keys() != {"base", "sub"}:
        raise SettingsError("INVALID_SCHEMA")
    base, sub = value["base"], value["sub"]
    if not isinstance(base, str) or not isinstance(sub, str):
        raise SettingsError("INVALID_SCHEMA")
    if base not in _BASES or _has_control(sub) or any(char in sub for char in '<>:"|?*;'):
        raise SettingsError("UNSAFE_SETTING")
    for segment in _segments(sub):
        if (not segment or segment.endswith((".", " "))
                or _DEVICE.fullmatch(segment.partition(".")[0].rstrip(" "))):
            raise SettingsError("UNSAFE_SETTING")
    return PathSpec(base, sub)


def _path_anchor(spec: PathSpec, root: Path, sys_dir: Path) -> Path:
    return {
        "sys": sys_dir,
        "env": sys_dir / "env",
        "tools": sys_dir / "tools",
        "engram": root / ".engram",
        "root": root,
    }[spec.base]


def path_target(spec: PathSpec, root: Path, sys_dir: Path) -> Path:
    return _path_anchor(spec, root, sys_dir).joinpath(*_segments(spec.sub))


def _windows_path_key(path: str) -> str:
    if len(path) > 1 and path[0] == path[-1] == '"':
        path = path[1:-1]
    return ntpath.normcase(ntpath.normpath(path)).casefold()


def _checked_target(spec: PathSpec, root: Path, sys_dir: Path) -> Path:
    anchor = _path_anchor(spec, root, sys_dir)
    owning_root = root if spec.base in {"engram", "root"} else sys_dir
    path = path_target(spec, root, sys_dir)
    try:
        resolved = path.resolve()
        resolved_anchor = anchor.resolve()
        if (not resolved.is_relative_to(resolved_anchor)
                or not resolved_anchor.is_relative_to(owning_root.resolve())):
            raise SettingsError("UNSAFE_SETTING")
    except (OSError, RuntimeError):
        raise SettingsError("UNSAFE_SETTING") from None
    for target in (path, resolved):
        if ";" in str(target) or _has_control(str(target)):
            raise SettingsError("UNSAFE_SETTING")
    return resolved


def parse_path_entries(value: object, root: Path, sys_dir: Path) -> tuple[PathSpec, ...]:
    if not isinstance(value, list):
        raise SettingsError("INVALID_SCHEMA")
    entries = tuple(parse_path(item) for item in value)
    seen: set[str] = set()
    for spec in entries:
        target = _windows_path_key(str(_checked_target(spec, root, sys_dir)))
        if target in seen:
            raise SettingsError("UNSAFE_SETTING")
        seen.add(target)
    return entries


def _settings_map(value: object, seen: set[str]) -> dict[str, object]:
    if not isinstance(value, dict):
        raise SettingsError("INVALID_SCHEMA")
    for key in value:
        folded = key.upper()
        if not key or "=" in key or _has_control(key) or folded in _RESERVED_KEYS or folded in seen:
            raise SettingsError("UNSAFE_SETTING")
        seen.add(folded)
    return value


def parse_defaults(document: dict[str, object], root: Path, sys_dir: Path) -> EffectiveEnv:
    if document.keys() - {"_comment", *MAP_NAMES, "path_entries"}:
        raise SettingsError("INVALID_SCHEMA")
    if "_comment" in document:
        parse_scalar(document["_comment"])
    seen: set[str] = set()
    scalars = _settings_map(document.get("env_vars", {}), seen)
    tools = _settings_map(document.get("tool_env_vars", {}), seen)
    tool_specs = {key: parse_path(value) for key, value in tools.items()}
    for spec in tool_specs.values():
        _checked_target(spec, root, sys_dir)
    return EffectiveEnv(
        {key: parse_scalar(value) for key, value in scalars.items()},
        tool_specs,
        parse_path_entries(document.get("path_entries", []), root, sys_dir),
    )


def parse_delta(document: dict[str, object], root: Path, sys_dir: Path) -> OverrideDelta:
    if (document.keys() - {"schema", *MAP_NAMES, "path_entries"}
            or type(document.get("schema")) is not int or document["schema"] != 1):
        raise SettingsError("INVALID_SCHEMA")
    seen: set[str] = set()
    for name in MAP_NAMES:
        for action in _settings_map(document.get(name, {}), seen).values():
            if not isinstance(action, dict):
                raise SettingsError("INVALID_SCHEMA")
            op = action.get("op")
            if op not in ("add", "replace", "delete"):
                raise SettingsError("INVALID_SCHEMA")
            if op == "delete":
                if action.keys() != {"op"}:
                    raise SettingsError("INVALID_SCHEMA")
                continue
            if action.keys() != {"op", "value"}:
                raise SettingsError("INVALID_SCHEMA")
            if name == "env_vars":
                parse_scalar(action["value"])
            else:
                _checked_target(parse_path(action["value"]), root, sys_dir)
    if "path_entries" in document:
        parse_path_entries(document["path_entries"], root, sys_dir)
    return cast(OverrideDelta, document)


def _merge(defaults: EffectiveEnv, delta: OverrideDelta) -> EffectiveEnv:
    scalars = defaults.env_vars.copy()
    tools = defaults.tool_env_vars.copy()
    scalar_names = {key.upper(): key for key in scalars}
    tool_names = {key.upper(): key for key in tools}
    for scalar, actions in ((True, delta.get("env_vars", {})), (False, delta.get("tool_env_vars", {}))):
        for key, action in actions.items():
            identity = key.upper()
            op = action["op"]
            scalar_key = scalar_names.get(identity)
            tool_key = tool_names.get(identity)
            shipped_key = scalar_key if scalar else tool_key
            if op == "replace" and shipped_key is None:
                continue
            if op == "delete":
                if shipped_key is not None:
                    (scalars if scalar else tools).pop(shipped_key, None)
                continue
            if scalar_key is not None:
                del scalars[scalar_key]
            if tool_key is not None:
                del tools[tool_key]
            name = shipped_key if shipped_key is not None else key
            value = action.get("value")
            if scalar:
                scalars[name] = cast(str, value)
            else:
                tools[name] = parse_path(value)
    paths = defaults.path_entries
    if "path_entries" in delta:
        paths = tuple(parse_path(item) for item in delta["path_entries"])
    return EffectiveEnv(scalars, tools, paths)


def load_override(root: Path, sys_dir: Path) -> EffectiveEnv | None:
    """Read and validate merged settings if the installation has an override."""
    delta_bytes = read_bytes(sys_dir / OVERRIDE_FILE, optional=True)
    if delta_bytes is None:
        return None
    defaults_bytes = read_bytes(sys_dir / "env.json")
    assert defaults_bytes is not None
    defaults = parse_defaults(decode_object(defaults_bytes), root, sys_dir)
    return _merge(defaults, parse_delta(decode_object(delta_bytes), root, sys_dir))


def read_legacy_defaults(sys_dir: Path) -> dict:
    """Read standalone shipped settings with the launcher's original JSON fallback."""
    try:
        parsed = json.loads((sys_dir / "env.json").read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def legacy_path_target(spec: PathSpec, root: Path, sys_dir: Path) -> Path:
    anchor = _path_anchor(spec, root, sys_dir) if spec.base in _BASES else sys_dir
    return anchor / spec.sub


def _legacy_path_specs(document: dict) -> tuple[PathSpec, ...]:
    return tuple(PathSpec(entry.get("base", "sys"), entry.get("sub", ""))
                 for entry in document.get("path_entries", []))


def legacy_path_entries(document: dict, root: Path, sys_dir: Path) -> list[str]:
    entries = []
    for spec in _legacy_path_specs(document):
        target = legacy_path_target(spec, root, sys_dir)
        if (spec.base, spec.sub) == ("root", "bin") or target.exists():
            entries.append(str(target))
    return entries


def load_effective(root: Path) -> EffectiveEnv:
    """Read the portable root's managed settings without mutating the environment."""
    sys_dir = root / "_sys"
    try:
        aliases = [
            child for child in root.iterdir()
            if child.is_dir() and (child / "core/dispatch.bat").is_file()
        ]
        if len(aliases) > 1:
            raise SettingsError("UNSAFE_SETTING")
        if aliases:
            sys_dir = aliases[0]
    except OSError:
        raise SettingsError("INPUT_UNREADABLE") from None
    effective = load_override(root, sys_dir)
    if effective is not None:
        return effective
    document = read_legacy_defaults(sys_dir)
    try:
        return EffectiveEnv(
            {key: str(value) for key, value in document.get("env_vars", {}).items()},
            {key: PathSpec(spec["base"], spec["sub"])
             for key, spec in document.get("tool_env_vars", {}).items()},
            _legacy_path_specs(document),
        )
    except (AttributeError, KeyError, TypeError):
        raise SettingsError("INVALID_SCHEMA") from None


def prepend_path(
    entries: tuple[PathSpec, ...], inherited: str, root: Path, sys_dir: Path, separator: str,
) -> str:
    """Compose managed and inherited PATH using Windows path identity."""
    managed = []
    for spec in entries:
        target = path_target(spec, root, sys_dir)
        # An open shell should find pack shims created after launch.
        if (spec.base == "root" and _windows_path_key(spec.sub) == "bin") or target.exists():
            managed.append(str(target))

    combined: list[str] = []
    seen: set[str] = set()
    for entry in (*managed, *(inherited.split(separator) if inherited else ())):
        key = _windows_path_key(entry) if entry else ""
        if key not in seen:
            combined.append(entry)
            seen.add(key)
    return separator.join(combined)
