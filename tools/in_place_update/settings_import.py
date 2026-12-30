"""Review a three-way import of local edits in a private external run directory."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, cast

from _sys.core.env_overrides import (
    EffectiveEnv,
    OverrideAction,
    OverrideDelta,
    PathValue,
    SettingsError,
    decode_object,
    parse_defaults,
    parse_delta,
    parse_path,
    parse_path_entries,
    parse_scalar,
    read_bytes,
)

SettingValue = str | PathValue
ReviewStatus = Literal["ready", "review_required", "refused"]
_COUNTS = ("add", "replace", "delete", "path_replacement", "dormant")


@dataclass(frozen=True)
class ImportResult:
    status: ReviewStatus
    actions: OverrideDelta | None
    counts: dict[str, int]
    review_digest: str | None
    unresolved_codes: tuple[str, ...]


@dataclass(frozen=True)
class _Setting:
    map_name: str
    key: str = field(compare=False)
    value: SettingValue


@dataclass(frozen=True)
class _Saved:
    map_name: str
    key: str
    action: OverrideAction

    def matches(self, setting: _Setting | None) -> bool:
        if setting is None:
            return self.action["op"] == "delete"
        return self.map_name == setting.map_name and self.action.get("value") == setting.value


@dataclass(frozen=True)
class _Comparison:
    identity: str
    baseline: _Setting | None
    live: _Setting | None
    candidate: _Setting | None
    saved: _Saved | None

    @property
    def representative(self) -> _Setting:
        setting = self.candidate or self.live or self.baseline
        if setting is None:
            raise SettingsError("INVALID_SCHEMA")
        return setting

    def needs_review(self) -> bool:
        edited = self.live != self.baseline
        if edited and (self.live != self.candidate or (self.saved and not self.saved.matches(self.live))):
            return True
        maps = {item.map_name for item in (self.baseline, self.live, self.candidate) if item}
        if len(maps) > 1:
            return True
        if self.saved and self.baseline != self.candidate and self.candidate is not None:
            if self.baseline is None:
                return True
            if self.saved.map_name != self.candidate.map_name:
                return True
            return (
                self.saved.action["op"] == "add"
                and not self.saved.matches(self.candidate)
            )
        return False

    def row(self) -> dict[str, object]:
        representative = self.representative
        row: dict[str, object] = {
            "map": representative.map_name,
            "key": self.identity,
            "baseline": self.baseline.value if self.baseline else None,
            "live": self.live.value if self.live else None,
            "candidate": self.candidate.value if self.candidate else None,
            "saved": self.saved.action if self.saved else None,
            "proposal": None,
            "decision": None,
        }
        maps = {
            source: item.map_name
            for source, item in (
                ("baseline", self.baseline), ("live", self.live),
                ("candidate", self.candidate), ("saved", self.saved),
            )
            if item is not None
        }
        if len(set(maps.values())) > 1:
            row["maps"] = maps
        elif self.live != self.baseline and self.candidate == self.baseline:
            if self.saved is None or self.saved.matches(self.live):
                row["proposal"] = {"take": "live"}
        return row

    def resolve(self, decision: object) -> tuple[bool, _Saved | None]:
        if decision is None:
            return False, None
        take, value = _decision(decision)
        if take == "candidate" and value is None:
            return True, None
        if take == "saved" and value is None and self.saved is not None:
            if (self.baseline and self.candidate is None and self.live != self.baseline
                    and self.saved.action["op"] != "delete"):
                return False, None
            return True, self.saved

        key = self.representative
        if take == "delete" and value is None:
            if self.saved and self.saved.matches(None):
                return True, self.saved
            return True, _Saved(key.map_name, key.key, {"op": "delete"})
        if take == "live" and value is None:
            if self.live is None:
                if self.saved and self.saved.matches(None):
                    return True, self.saved
                source = self.baseline or key
                return True, _Saved(source.map_name, source.key, {"op": "delete"})
            selected = self.live
        elif take in ("add", "value"):
            source = (self.live or self.saved or key) if take == "add" else key
            if value is None:
                if take != "add" or self.live is None:
                    raise SettingsError("INVALID_SCHEMA")
                selected = self.live
            else:
                setting: SettingValue
                if source.map_name == "env_vars":
                    setting = parse_scalar(value)
                else:
                    setting = parse_path(value).as_json()
                selected = _Setting(source.map_name, source.key, setting)
        else:
            raise SettingsError("INVALID_SCHEMA")

        if self.baseline and self.candidate is None and take != "add":
            return False, None
        same_map = self.candidate is not None and self.candidate.map_name == selected.map_name
        if take == "add" and same_map:
            raise SettingsError("INVALID_SCHEMA")
        if self.saved and self.saved.matches(selected):
            if self.saved.action["op"] == "add" or (same_map and take != "add"):
                return True, self.saved
        if selected == self.candidate:
            return True, None
        action: OverrideAction = {"op": "replace" if same_map else "add", "value": selected.value}
        return True, _Saved(selected.map_name, selected.key, action)


@dataclass(frozen=True)
class _PathComparison:
    baseline: list[PathValue]
    live: list[PathValue]
    candidate: list[PathValue]
    saved: list[PathValue] | None

    def needs_review(self) -> bool:
        edited = self.live != self.baseline
        if edited and (self.live != self.candidate or (self.saved is not None and self.saved != self.live)):
            return True
        return self.candidate != self.baseline and self.saved is not None and self.saved != self.candidate

    def row(self) -> dict[str, object]:
        return {
            "map": "path_entries", "key": None, "baseline": self.baseline,
            "live": self.live, "candidate": self.candidate, "saved": self.saved,
            "proposal": {"take": "live"} if (
                self.live != self.baseline and self.candidate == self.baseline
                and (self.saved is None or self.saved == self.live)
            ) else None,
            "decision": None,
        }

    def resolve(self, decision: object, root: Path, sys_dir: Path) -> tuple[bool, list[PathValue] | None]:
        if decision is None:
            return False, None
        take, value = _decision(decision)
        if take == "value":
            reviewed = parse_path_entries(value, root, sys_dir)
            selected = [spec.as_json() for spec in reviewed]
            return True, None if selected == self.candidate else selected
        if value is not None:
            raise SettingsError("INVALID_SCHEMA")
        if take == "candidate":
            return True, None
        if take == "saved" and self.saved is not None:
            selected = self.saved
        elif take == "live":
            selected = self.live
        else:
            raise SettingsError("INVALID_SCHEMA")
        if self.candidate != self.baseline and selected != self.candidate:
            # Bind a deliberate full ordering when candidate defaults would be hidden.
            return False, None
        return True, None if selected == self.candidate else selected


def _decision(value: object) -> tuple[str, object]:
    if (not isinstance(value, dict) or value.keys() not in ({"take"}, {"take", "value"})
            or not isinstance(value["take"], str) or ("value" in value and value["value"] is None)):
        raise SettingsError("INVALID_SCHEMA")
    return value["take"], value.get("value")


def _flat(settings: EffectiveEnv) -> dict[str, _Setting]:
    result = {key.upper(): _Setting("env_vars", key, value) for key, value in settings.env_vars.items()}
    result.update({
        key.upper(): _Setting("tool_env_vars", key, spec.as_json())
        for key, spec in settings.tool_env_vars.items()
    })
    return result


def _saved_actions(delta: OverrideDelta) -> dict[str, _Saved]:
    return {
        key.upper(): _Saved(map_name, key, action)
        for map_name, actions in (("env_vars", delta.get("env_vars", {})),
                                  ("tool_env_vars", delta.get("tool_env_vars", {})))
        for key, action in actions.items()
    }


def _import_delta(saved: dict[str, _Saved], paths: list[PathValue] | None) -> OverrideDelta:
    result: OverrideDelta = {"schema": 1}
    if paths is not None:
        result["path_entries"] = paths
    for item in saved.values():
        if item.map_name == "env_vars":
            result.setdefault("env_vars", {})[item.key] = item.action
        else:
            result.setdefault("tool_env_vars", {})[item.key] = item.action
    return result


def _counts(saved: dict[str, _Saved], paths: list[PathValue] | None,
            candidate: dict[str, _Setting]) -> dict[str, int]:
    counts = dict.fromkeys(_COUNTS, 0)
    counts["path_replacement"] = int(paths is not None)
    for identity, item in saved.items():
        op = item.action["op"]
        counts[op] += 1
        setting = candidate.get(identity)
        if op == "replace" and (setting is None or setting.map_name != item.map_name):
            counts["dormant"] += 1
    return counts


def _digest(raw: bytes | None) -> str | None:
    return hashlib.sha256(raw).hexdigest() if raw is not None else None


def _load_review(
    review_path: Path, inputs: dict[str, str | None], rows: list[dict[str, object]],
) -> tuple[str | None, list[object]]:
    raw = read_bytes(review_path, optional=True)
    if raw is None and not rows:
        return None, []
    if raw is None:
        record = {"schema": 1, "inputs": inputs, "rows": rows}
        raw = (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        try:
            with review_path.open("xb") as stream:
                stream.write(raw)
        except OSError:
            raise SettingsError("REVIEW_WRITE_FAILED") from None
        return _digest(raw), [None] * len(rows)

    record = decode_object(raw)
    if record.keys() != {"schema", "inputs", "rows"} or type(record["schema"]) is not int or record["schema"] != 1:
        raise SettingsError("INVALID_SCHEMA")
    if record["inputs"] != inputs:
        raise SettingsError("STALE_REVIEW")
    saved_rows = record["rows"]
    if not isinstance(saved_rows, list) or len(saved_rows) != len(rows):
        raise SettingsError("STALE_REVIEW")
    decisions: list[object] = []
    for expected, actual in zip(rows, saved_rows, strict=True):
        if not isinstance(actual, dict) or "decision" not in actual:
            raise SettingsError("INVALID_SCHEMA")
        # JSON encoding distinguishes booleans and numbers from typed values.
        comparisons = {**actual, "decision": None}
        if json.dumps(comparisons, sort_keys=True) != json.dumps(expected, sort_keys=True):
            raise SettingsError("STALE_REVIEW")
        decisions.append(actual["decision"])
    return _digest(raw), decisions


def review_import(
    baseline: Path, live_path: Path, candidate: Path, existing_override_path: Path, review_path: Path,
) -> ImportResult:
    """Plan a settings-only import from caller-verified release defaults.

    Review rows use a case-insensitive map/key identity and null for absence.
    A proposal is advisory. The operator must supply a decision for every row.
    Decisions take live, candidate, saved, delete, add, or an explicit value.
    PATH uses one row, with an explicit ordered value when it would hide new defaults.
    The caller supplies a private review path outside the installation.
    """
    digest: str | None = None
    try:
        try:
            baseline_bytes = cast(bytes, read_bytes(baseline))
        except SettingsError:
            raise SettingsError("UNTRUSTED_BASELINE") from None
        live_bytes = cast(bytes, read_bytes(live_path))
        candidate_bytes = cast(bytes, read_bytes(candidate))
        saved_bytes = read_bytes(existing_override_path, optional=True)
        inputs = {
            "baseline": _digest(baseline_bytes), "live": _digest(live_bytes),
            "candidate": _digest(candidate_bytes), "override": _digest(saved_bytes),
        }

        sys_dir = live_path.parent
        root = sys_dir.parent
        old_doc, live_doc, new_doc = (decode_object(raw) for raw in (baseline_bytes, live_bytes, candidate_bytes))
        old, live, new = (parse_defaults(doc, root, sys_dir) for doc in (old_doc, live_doc, new_doc))
        if live_doc.get("_comment") not in (old_doc.get("_comment"), new_doc.get("_comment")):
            raise SettingsError("UNSAFE_SETTING")
        saved_delta: OverrideDelta = {"schema": 1}
        if saved_bytes is not None:
            saved_delta = parse_delta(decode_object(saved_bytes), root, sys_dir)
        saved = _saved_actions(saved_delta)
        saved_paths = saved_delta.get("path_entries")
        old_keys, live_keys, new_keys = (_flat(config) for config in (old, live, new))
        comparisons = [
            _Comparison(key, old_keys.get(key), live_keys.get(key), new_keys.get(key), saved.get(key))
            for key in sorted(old_keys.keys() | live_keys.keys() | new_keys.keys())
        ]
        reviewed_keys = [item for item in comparisons if item.needs_review()]
        old_paths, live_paths, new_paths = (
            [spec.as_json() for spec in config.path_entries] for config in (old, live, new)
        )
        paths = _PathComparison(old_paths, live_paths, new_paths, saved_paths)
        path_review = paths.needs_review()
        rows = [item.row() for item in reviewed_keys]
        if path_review:
            rows.append(paths.row())

        try:
            review_target = review_path.resolve()
            inputs_paths = (baseline, live_path, candidate, existing_override_path)
            if (review_target.is_relative_to(root.resolve()) or review_path.is_symlink()
                    or any(review_target == path.resolve() for path in inputs_paths)):
                raise SettingsError("REVIEW_WRITE_FAILED")
        except (OSError, RuntimeError):
            raise SettingsError("REVIEW_WRITE_FAILED") from None
        digest, decisions = _load_review(review_path, inputs, rows)

        merged = saved.copy()
        resolved = True
        for item, decision in zip(reviewed_keys, decisions):
            approved, action = item.resolve(decision)
            if approved:
                if action is None:
                    merged.pop(item.identity, None)
                else:
                    merged[item.identity] = action
            resolved = resolved and approved
        result_paths = saved_paths
        if path_review:
            approved, result_paths = paths.resolve(decisions[-1], root, sys_dir)
            resolved = resolved and approved
        delta = _import_delta(merged, result_paths)
        parse_delta(dict(delta), root, sys_dir)
        if not resolved:
            return ImportResult(
                "review_required", None, _counts(saved, saved_paths, new_keys), digest, ("REVIEW_REQUIRED",),
            )

        changed = merged != saved or result_paths != saved_paths
        return ImportResult(
            "ready", delta if changed else None, _counts(merged, result_paths, new_keys), digest, (),
        )
    except SettingsError as exc:
        return ImportResult("refused", None, dict.fromkeys(_COUNTS, 0), digest, (str(exc),))
