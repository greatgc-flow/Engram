"""Review and guard the first live change of an app owner."""

import sys
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from core import env_lock, env_ops

ProcessGroup = tuple[tuple[str, ...], tuple[Path, ...], tuple[str, ...]]
_writer: ContextVar[tuple[Path, set[str]] | None] = ContextVar("consumer_writer", default=None)
_approval: ContextVar[tuple | None] = ContextVar("consumer_approval", default=None)
NO_RETRY = "No equivalent retry command is available."
LOCK_ERRORS = (env_lock.EnvLockBusy, env_ops.JournalError, OSError, ValueError)


class Refused(ValueError):
    def __init__(self, message, key=None):
        super().__init__(message)
        self.key = key


class InUse(Refused):
    pass


class StaleReview(Refused):
    pass


@contextmanager
def writer(root, operation):
    path = env_lock.lock_path(root.resolve())
    active = _writer.get()
    if active and active[0] == path:
        yield
        return
    with env_lock.guard(root, operation):
        token = _writer.set((path, set()))
        try:
            yield
        finally:
            _writer.reset(token)


@contextmanager
def approval(root, exact, overrides, review):
    token = _approval.set((root, exact, overrides, review))
    try:
        yield
    finally:
        _approval.reset(token)


def notice(line):
    active = _writer.get()
    if active is not None:
        seen = active[1]
        if line in seen:
            return
        seen.add(line)
    print(line, file=sys.stderr)


def exact_version(root, key):
    active = _approval.get()
    return active[1].get(key) if active and active[0] == root else None


def print_review(review):
    import json

    for key, (before, after) in review.get("targets", {}).items():
        print(f"  {key}: {before or 'unknown'} -> {after or 'unknown'}")
    for key, project, policy in review["consumers"]:
        print(f"  {key}: {project} {json.dumps(policy, ensure_ascii=False)}")


def guarded(root, copies, action=None, *, approved=None, exact=None, overrides=(), retry=None,
            verify=None, restore=None, observe_only=False):
    """Use the same observations for preview, pre-staging and publication.

    Copies returns target versions and process groups (keys, paths, names).
    Verify reads the live owner state after action and returns the result.
    Restore uses the owner's existing recovery path on failure.
    """
    from core import apps_check, provisioner

    def refusal(message, key=None, keys=(), error=Refused):
        continuation = None
        if retry and key and all(targets[copy][0] not in (None, "unknown") for copy in keys):
            continuation = retry(key, keys, targets)
        raise error(f"{message} {continuation or NO_RETRY}", key)

    try:
        targets, groups = copies()
    except Refused:
        raise
    except apps_check.READ_ERRORS as exc:
        raise Refused(f"Cannot read the write set. {NO_RETRY}") from exc
    try:
        records = []
        if targets:
            apps_check.consumer_records(root, records.append)
    except apps_check.READ_ERRORS as exc:
        raise Refused(f"Repair data/state/tool-consumers.json before retrying. {NO_RETRY}") from exc
    if any(isinstance(record, apps_check.Copy) for record in records):
        refusal("Repair data/state/tool-consumers.json before retrying.")

    inherited = _approval.get()
    if inherited and inherited[0] == root:
        _, exact, overrides, inherited_review = inherited
        if approved is None:
            approved = inherited_review
    exact = exact or {}
    wanted = set(overrides) | {target for target, _, _ in records}
    rows = {}
    if wanted:
        report = apps_check.inspect(root, offline=True, show_all=True)
        if any(row["reason"] == "deadline" or row["owner"] == "catalogue" and row["reason"] in {"malformed", "unreadable"}
               for row in report["rows"]):
            refusal("Cannot resolve all affected copies.")
        hints = {}
        for row in report["rows"]:
            if "aliases" not in row:
                continue
            key = f'{row["owner"]}:{row["id"]}@{row["scope"]}'
            if row["aliases"]:
                hints[key] = row["aliases"]
            if row["reason"] in {None, "duplicate-copy"} and row["installed"] != "unknown":
                rows.setdefault(key, []).append(dict(row, reason=None))
        for key, (before, _) in targets.items():
            if key not in rows:
                owner, _, scoped = key.rpartition(":")
                name, _, scope = scoped.rpartition("@")
                rows[key] = [dict(owner=owner, id=name, scope=scope, reason=None,
                                  installed=before or True, aliases=hints.get(key, ()), key=None)]
    matches = apps_check.resolve_consumer_targets(
        [row for group in rows.values() for row in group], wanted)
    allowed = set()
    for name in overrides:
        matched = matches[name]
        if len(matched) != 1 or matched[0]["key"] not in targets or matched[0]["installed"] is True:
            raise Refused(f"Each --allow-in-use must name a copy changed by this plan. "
                          f"Use its full key if {name} is ambiguous. {NO_RETRY}")
        allowed.add(matched[0]["key"])

    observations = []
    for target, project, policy in sorted(records, key=lambda record: record[:2]):
        matched = matches[target]
        for row in matched:
            key = row["key"]
            if key not in targets:
                continue
            after = targets[key][1]
            for kind in ("pin", "hold"):
                if not observe_only and kind in policy and (after is None or exact.get(key) != after
                                       or len(matched) != 1):
                    raise Refused(f"{key}: {project} {kind} ({policy[kind]}). {NO_RETRY}", key)
            observations.append([key, project, policy])
    review = {"targets": {key: list(versions) for key, versions in targets.items()},
              "consumers": observations}
    if approved is not None and review != approved:
        refusal("Stale approval. The write set or consumer declarations changed.", error=StaleReview)
    if observe_only:
        return review, sorted(allowed)
    blocked = set()
    first_blocked = None
    for keys, paths, names in groups:
        uncovered = set(keys) - allowed
        if uncovered and provisioner._is_component_in_use(root, keys[0].split(":", 1)[1].rsplit("@", 1)[0],
                                                           paths=paths, names=names):
            first_blocked = first_blocked or keys[0]
            blocked.update(uncovered)
            if retry is None:
                break
    if first_blocked is not None:
        refusal(f"{', '.join(sorted(blocked))} in use or process visibility is incomplete.",
                first_blocked, sorted(allowed | blocked), InUse)
    if action is None:
        return review, sorted(allowed)
    for key, project, policy in observations:
        if policy.get("tell_first"):
            notice(f"{key}: {project} asks to tell first.")
    try:
        result = action()
        return verify(result) if verify is not None else result
    except Exception:
        if restore is not None:
            restore()
        raise
