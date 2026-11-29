"""A single offline update preview for reviewed TEST_ONLY packages."""
from dataclasses import dataclass
from hashlib import sha256
import json

from core import env_lock, env_ops, python_registry
from optional_pack_catalog import Descriptor
from optional_pack_group import _check_journal, _current, _fixture_root, _guard_idle
from optional_pack_release import AdmittedRelease, _admitted, _dig, _fresh, _need, _verified_paths, install_signed


@dataclass(frozen=True)
class UpdateSource:
    descriptor: Descriptor
    installed: AdmittedRelease | None
    candidate: AdmittedRelease | None
    workspace_schema: int | None


def _compatible(source):
    current, candidate = source.installed, source.candidate
    old, new = current.policy, candidate.policy
    schema = source.workspace_schema
    return (type(schema) is int and all(item.schema_bounds[0] <= schema <= item.schema_bounds[1]
                                        for item in (current, candidate))
            and candidate.version[:2] == current.version[:2] and candidate.version > current.version
            and candidate.profile == current.profile
            and (old.key_id, old.public_pem, old.runtime_lock_sha256, old.license_ref)
            == (new.key_id, new.public_pem, new.runtime_lock_sha256, new.license_ref))


def _row(root, source, now, active, images):
    descriptor, installed, candidate = source.descriptor, source.installed, source.candidate
    row = {"package": descriptor.package_id, "status": "DATA_RETAINED" if images else "ABSENT"}
    if active is None:
        return row
    if installed is None or active[2] != installed.manifest_sha256.encode("ascii"):
        return row | {"status": "UNVERIFIED"}
    try:
        location = _admitted(root, descriptor, installed, installed.policy, now)
        _verified_paths(installed, location)
        if candidate is None:
            return row | {"status": "UNAVAILABLE"}
        _fresh(candidate.policy, now)
        _need(candidate.package == descriptor.package_id, "candidate is from a different package")
    except (OSError, ValueError) as exc:
        return row | {"status": "BLOCKED", "reason": str(exc)}
    if installed.manifest_sha256 == candidate.manifest_sha256:
        return row | {"status": "CURRENT"}
    if not _compatible(source):
        return row | {"status": "BLOCKED", "reason": "separate approval or migration is required"}
    try:
        _guard_idle(root, descriptor.package_id)
        binding_digest = None
        if json.loads(images[0]).get("registered"):
            registry = python_registry.inventory(root)["registry"]
            binding = registry["bindings"][descriptor.package_id]
            identity = (binding, registry["environments"][binding["env_id"]], registry["builds"][active[1]])
            binding_digest = sha256(json.dumps(identity, sort_keys=True).encode("ascii")).hexdigest()
    except (OSError, ValueError) as exc:
        return row | {"status": "BLOCKED", "reason": str(exc)}
    plan = row | {"status": "READY", "root": sha256(str(root.resolve()).encode()).hexdigest(),
                  "revision": active[0], "runtime": active[1], "from": installed.manifest_sha256,
                  "to": candidate.manifest_sha256, "workspace_schema": source.workspace_schema,
                  "runtime_binding_sha256": binding_digest}
    wire = json.dumps(plan, sort_keys=True, separators=(",", ":")).encode("ascii")
    return plan | {"plan_sha256": sha256(b"EPP-FIXTURE-UPDATE-1\0" + wire).hexdigest()}


def preview_updates(root, sources, *, now):
    """Observe all supplied descriptors under the existing lifecycle gate."""
    sources = sorted(sources, key=lambda source: source.descriptor.package_id)
    _need(len({s.descriptor.package_id for s in sources}) == len(sources), "duplicate update descriptor")
    _fixture_root(root)
    with env_lock.guard(root, "fixture-inspect"):
        _check_journal(root)
        _need(not env_ops.journal_blocks(root), "fixture group recovery required")
        rows = []
        for source in sources:
            try:
                active, images = _current(root, source.descriptor.package_id)
            except (OSError, ValueError) as exc:
                rows.append({"package": source.descriptor.package_id, "status": "BLOCKED", "reason": str(exc)})
            else:
                rows.append(_row(root, source, now, active, images))
    return rows


def apply_update(root, source, plan, *, approved_sha256, now):
    """Apply the exact approved patch for one package in the existing journal."""
    _need(type(plan) is dict and plan.get("status") == "READY" and source.candidate is not None
          and _dig(approved_sha256) and plan.get("plan_sha256") == approved_sha256,
          "exact fixture update approval is required")

    def check(active, images):
        _need(_row(root, source, now, active, images) == plan, "fixture update plan is stale or altered")

    return install_signed(root, source.descriptor, plan.get("revision"), plan.get("runtime"), source.candidate,
                          policy=source.candidate.policy, now=now, _check_current=check)


def apply_updates(root, sources, approvals, *, now):
    """Apply an exact approved fixture batch, with one transaction per compatible patch."""
    sources = tuple(sources)
    by_package = {source.descriptor.package_id: source for source in sources}
    ready = [row for row in preview_updates(root, sources, now=now) if row["status"] == "READY"]
    _need(type(approvals) is dict and approvals == {row["package"]: row["plan_sha256"] for row in ready},
          "exact batch approval is required")
    results = []
    for index, row in enumerate(ready):
        package = row["package"]
        try:
            receipt = apply_update(root, by_package[package], row, approved_sha256=approvals[package], now=now)
        except (OSError, ValueError, env_lock.EnvLockBusy, env_ops.JournalError) as exc:
            results.append({"package": package, "status": "FAILED", "reason": str(exc)})
        else:
            results.append({"package": package, "status": receipt["phase"]})
            if receipt["phase"] == "COMMITTED":
                continue
        results.extend({"package": pending["package"], "status": "NOT_ATTEMPTED"} for pending in ready[index + 1:])
        break
    return results
