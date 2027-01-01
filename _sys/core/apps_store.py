"""One atomic active-set pointer for new file-owned apps, using Engram's journal."""

import json
import os
import platform
import re
import secrets
import shutil
import tempfile
from datetime import UTC
from pathlib import Path

from core import apps_artifact as artifact
from core import apps_catalog, apps_plan, env_ops, python_registry
from core.apps_plan import digest
from core.python_registry import _plain

KIND = "apps-files"
STATE = "data/state/apps/active.json"


class Stale(ValueError):
    exit_code = 5


def _root_id(root):
    info = root.stat()
    return digest([str(root.resolve()), info.st_dev, info.st_ino])


def _matches(root, intent):
    # Preserve recovery of pre-identity journals.
    return intent["binding"] == digest([str(root.resolve()), platform.node()]) and (
        "root_id" not in intent or intent["root_id"] == _root_id(root)
    )


def _state(root, *, read=None, state_path=STATE):
    if read is None:
        path = _plain(root, state_path)
        return apps_catalog.read(path) if path.exists() else {}
    state = read(root / state_path)
    if not isinstance(state, dict):
        raise ValueError("Malformed active app state")
    return state


def _folder(root, key, ref, *, plain=_plain):
    if not isinstance(ref, str) or not re.fullmatch("[0-9a-f]{64}", ref):
        raise ValueError("Malformed generation")
    return plain(root, "data/apps/programs/" + apps_catalog.valid_id(key) + "/" + ref)


EDITOR = "notepad++"
SETTINGS = {
    EDITOR: {
        "config.xml", "session.xml", "shortcuts.xml",
        "langs.xml", "stylers.xml", "userDefineLang.xml", "contextMenu.xml",
        "plugins/Config/ComparePlus.ini", "plugins/Config/JsonTools/JsonTools.ini",
    },
    "winmerge": {"WinMerge.ini"},
    "everything": {"Everything.ini", "Bookmarks.csv", "Filters.csv"},
}
EXTRAS = {EDITOR: "plugins/", "winmerge": "mergeplugins/"}


def _directory(root, key, row, *, plain=_plain):
    if not isinstance(row, dict):
        raise ValueError("Malformed active app record")
    return _folder(root, key, row.get("generation", row.get("ref")), plain=plain)


def _settings(folder, key=None, names=None):
    result = {}
    allowed = SETTINGS[key or folder.parent.name]
    if names and not set(names) <= allowed:
        raise ValueError("Unsupported setting. Use the names from the settings preview.")
    for name in sorted(set(names) if names else allowed):
        path = _plain(folder, name)
        if path.exists():
            if not path.is_file():
                raise ValueError("Unexpected settings directory")
            result[name] = artifact.hashed(path)
    return result


def _carry(source, target, expected, key=None, names=None):
    if _settings(source, key, names) != expected:
        raise Stale("Settings changed during review")
    for name, checksum in expected.items():
        dest = _plain(target, name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(_plain(source, name), dest)
        if artifact.hashed(dest) != checksum:
            raise Stale("Settings changed during copy")


def _entry(folder, record):
    parts = artifact.parts(record["entry"])
    return _plain(folder, "/".join(parts))


def _verify(folder, record):
    if not folder.is_dir():
        raise ValueError("Missing generation")
    for name, expected in record["members"].items():
        if name in SETTINGS.get(folder.parent.name, ()):
            continue
        target = _entry(folder, {"entry": name})
        if not target.is_file() or artifact.hashed(target) != expected:
            raise ValueError("Installed files changed. Review before switching.")
    if record["entry"] not in record["members"]:
        raise ValueError("Invalid entry point")
    return _entry(folder, record)


def location(root, key):
    if ":" in key:
        from core import apps_environment_ops

        return apps_environment_ops.resolve_entry_point(root, *key.split(":", 1), launcher_only=True)[0]
    if env_ops.active_journal(root):
        raise ValueError("Repair pending")
    if key in apps_plan.PLUGINS:
        host = _state(root).get(EDITOR)
        if host and key in host.get("addons", {}):
            folder = _directory(root, EDITOR, host)
            _verify(folder, host)
            return _entry(folder, host["addons"][key])
        raise ValueError("No active plugin")
    package = "7zip" if key == "7z" else key
    row = _state(root).get(package)
    if not row:
        raise ValueError("No active file-owned installation")
    folder = _directory(root, package, row)
    primary = _verify(folder, row)
    if key == "7z":
        if "7z.exe" not in row["members"]:
            raise ValueError("Missing managed 7-Zip CLI")
        return _entry(folder, {"entry": "7z.exe"})
    return primary


def managed_rows(root):
    """Registry hints for the picker. Planning still verifies active files."""
    rows = _state(root)
    return {**rows, **rows.get(EDITOR, {}).get("addons", {})}


def observe(root, c=None, *, inventory_roots=None):
    if inventory_roots is not None:
        from core import apps_environments

        return {
            "schema_version": 1,
            "installations": [
                apps_environments.inspect_environments(path) for path in inventory_roots
            ],
        }
    registry = _state(root)
    installed, cached, prior = {}, [], {}
    for key, row in registry.items():
        _verify(_directory(root, key, row), row)
        installed[key] = row["ref"]
        if key == EDITOR and row["ref"] == digest(c["items"][EDITOR]["variants"][0]):
            for plugin, addon in row.get("addons", {}).items():
                installed[plugin] = addon["ref"]
        if row.get("previous"):
            prior[key] = row["previous"]["ref"]
    runtimes = {}
    doc = python_registry.inventory(root)["registry"]
    if doc:
        for series, binding in doc["series"].items():
            key = "py" + series.replace(".", "")
            build = doc["builds"][binding["active_build"]]
            if (
                key in c["supplement"]
                and _plain(root, build["executable_rel"]).is_file()
            ):
                runtimes[key] = {
                    "version": build["version"],
                    "ref": digest(build),
                    "consumers": sorted(
                        {
                            env["owner"]
                            for env in doc.get("environments", {}).values()
                            if doc["builds"][env["build_id"]]["series"] == series
                        }
                    ),
                }
    from core import apps_handoff

    installers = []
    staged = []
    for item in c["items"].values():
        v = item["variants"][0]
        if item["owner"] == "handoff" and apps_catalog.installer_pin(v):
            target = apps_handoff._installer_path(root, item["id"], v)
            if target.is_file() and target.stat().st_size == v["exact_bytes"]:
                staged.append(digest(v))
            path = artifact.cached_path(root, v)
            if path.is_file() and path.stat().st_size == v["exact_bytes"]:
                installers.append(digest(v))
        if item["owner"] in ("file", "addon") and v["integrity"].startswith("sha256:"):
            path = artifact.cached_path(root, v)
            if path.exists():
                artifact.verify(path, v)
                cached.append(digest(v))
    editor = registry.get(EDITOR, {})
    return {
        "active_plugins": sorted(editor.get("addons", {})),
        "previous_plugins": sorted(editor.get("previous", {}).get("addons", {})),
        "previous_pins": {
            key: row["previous"]["pin"] for key, row in registry.items() if row.get("previous")
        },
        "app_settings": {
            key: _settings(_directory(root, key, row))
            for key, row in registry.items()
            if key in SETTINGS
        },
        "root": _root_id(root),
        "host": digest(platform.node()),
        "installed": installed,
        "prior": prior,
        "cached": sorted(cached),
        "installers": sorted(installers),
        "staged_installers": sorted(staged),
        "registry": digest(registry),
        "runtimes": runtimes,
    }


def _untracked(folder, row):
    for path in folder.rglob("*"):
        relative = path.relative_to(folder).as_posix()
        if _plain(folder, relative).is_file() and relative not in row["members"]:
            key = folder.parent.name
            if relative in SETTINGS.get(key, ()) or (
                key in EXTRAS and relative.casefold().startswith(EXTRAS[key])
            ):
                continue
            raise ValueError("Review untracked user files before changing generations")


def _copy_generation(root, row, current, settings, plugin=None, overlay=None):
    app = current.parent.name
    source = _directory(root, app, row)
    _verify(source, row)
    target = _folder(root, app, secrets.token_hex(32))
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        new = Path(tmp) / "new"
        new.mkdir()
        members = dict(row["members"])
        addons = dict(row.get("addons", {}))
        if plugin:
            key, v, offline = plugin
            dll = apps_plan.PLUGINS[key]
            prefix = "plugins/" + dll[:-4] + "/"
            if key in addons:
                members = {k: h for k, h in members.items() if not k.startswith(prefix)}
            if any(k.casefold().startswith(prefix.casefold()) for k in members):
                raise ValueError("Vendor plugin collision")
            payload = artifact.acquire(root, v, offline)
            dest = new / prefix
            dest.mkdir(parents=True)
            artifact.extract(payload, dest, dict(v, format="zip"))
            artifact.verify_plugin(dest / dll)
            addons[key] = {"ref": digest(v), "entry": prefix + dll}
        for member in members:
            if member not in SETTINGS[app]:
                dest = _plain(new, member)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(_plain(source, member), dest)
        if plugin:
            members.update(
                {
                    p.relative_to(new).as_posix(): artifact.hashed(p)
                    for p in (new / prefix).rglob("*")
                    if p.is_file()
                }
            )
        _carry(current, new, settings)
        if overlay:
            folder, incoming, names = overlay
            _carry(folder, new, incoming, app, names)
        new.rename(target)
    restored = dict(row, generation=target.name, members=members, addons=addons)
    _verify(target, restored)
    return restored


def _stage(root, key, v, offline, after, catalog, settings):
    ref = digest(v)
    target = _folder(root, key, secrets.token_hex(32) if key in SETTINGS else ref)
    payload = artifact.acquire(root, v, offline)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        folder = Path(tmp) / "new"
        folder.mkdir()
        if v["format"] == "sfx7z":
            prereq = after["7zr"]
            exe = _verify(_folder(root, "7zr", prereq["ref"]), prereq)
            artifact.unpack_7zip(
                payload, folder, v, exe, catalog["items"]["7zr"]["variants"][0]
            )
        else:
            artifact.extract(payload, folder, v)
            if key == "winmerge" and (folder / "WinMerge").is_dir():
                if len(list(folder.iterdir())) != 1:
                    raise ValueError("Review changed WinMerge wrapper")
                folder = folder / "WinMerge"
        members = {
            p.relative_to(folder).as_posix(): artifact.hashed(p)
            for p in folder.rglob("*")
            if p.is_file()
        }
        bins = []
        for name in v["bins"]:
            hits = [
                k
                for k in members
                if k.casefold() == name.casefold()
                or k.casefold().endswith("/" + name.casefold())
            ]
            if len(hits) != 1:
                raise ValueError("Missing or ambiguous program file " + name)
            bins.append(hits[0])
        row = {"ref": ref, "pin": v["pin"], "entry": bins[0], "members": members}
        if key in SETTINGS:
            if (
                "/" in row["entry"]
                or set(v.get("preserveOnUpdate", ())) != SETTINGS[key]
            ):
                raise ValueError("Review changed settings layout")
            if key == "winmerge" and (
                len(v.get("bundled", ())) != 4
                or any("MergePlugins/" + name not in members for name in v["bundled"])
            ):
                raise ValueError("Missing bundled WinMerge script")
            row["generation"] = target.name
            if key in after:
                _carry(_directory(root, key, after[key]), folder, settings)
        if not target.exists():
            folder.rename(target)
        _verify(target, row)
        _untracked(target, row)
    return row


def _publish(root, old, new, *, state_path=STATE):
    path = _plain(root, state_path)
    current = _state(root, state_path=state_path)
    if current == new:
        return
    if current != old:
        raise Stale("Concurrent app registry change")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        stage = Path(tmp) / "active"
        with stage.open("x", encoding="utf-8") as f:
            json.dump(new, f, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(stage, path)


def _steps(root, preflight=True, guard=None):
    def check(ctx):
        if not _matches(root, ctx.intent):
            raise Stale("Review the original host and root before recovery")
        probe(ctx)

    def switch(ctx):
        if preflight:
            check(ctx)
            if _state(root) == ctx.intent["before"]:
                expected = ctx.intent.get("app_settings", {})
                if "settings" in ctx.intent:
                    expected = {EDITOR: ctx.intent["settings"]}
                for key, hashes in expected.items():
                    row = ctx.intent["before"][key]
                    if _settings(_directory(root, key, row)) != hashes:
                        raise Stale(
                            "Settings changed. Close the application and review again."
                        )
        publish = lambda: _publish(root, ctx.intent["before"], ctx.intent["after"])
        if guard is None:
            publish()
        else:
            def verify(_):
                if _state(root) != ctx.intent["after"]:
                    raise Stale("Could not verify the active app selection")
                probe(ctx)

            guard(publish, verify)

    def undo(ctx):
        _publish(root, ctx.intent["after"], ctx.intent["before"])

    def probe(ctx):
        for key, row in ctx.intent["after"].items():
            _verify(_directory(root, key, row), row)

    checks = [env_ops.Step("apps-preflight", check)] if preflight else []
    return checks + [
        env_ops.Step("apps-switch", switch, undo=undo),
        env_ops.Step("apps-verify", probe),
    ]


def recovery_steps(root, active):
    if active["kind"] == env_ops.ENVIRONMENT_KIND:
        from core import apps_environment_ops

        return apps_environment_ops.recovery_steps(root, active)
    if active["kind"] != KIND:
        raise env_ops.JournalError("Not an app transaction")
    intent = active["intent"]
    if "binding" in intent and not _matches(root, intent):
        raise env_ops.JournalError("Restore the original host and root before recovery")
    return _steps(root, "binding" in intent)


def _writer_copies(root, catalog, body):
    before = _state(root)
    targets, hosts = {}, {}
    def addon_version(name, record):
        return next((v["pin"] for v in catalog["items"][name]["variants"]
                     if digest(v) == record.get("ref")), None)

    for action in body["actions"]:
        name, owner, operation = (action[key] for key in ("id", "owner", "operation"))
        if owner not in {"file", "addon"} or operation == "retain":
            continue
        variant = catalog["items"][name]["variants"][0]
        host = EDITOR if owner == "addon" else name
        row = before.get(host, {})
        key = f"{owner}:{name}@shared"
        after = (row.get("pin") if operation == "settings" else
                 row.get("previous", {}).get("pin") if operation == "rollback"
                 else None if operation == "remove" else variant["pin"])
        installed = row.get("pin") if owner == "file" else addon_version(name, row.get("addons", {}).get(name, {}))
        targets[key] = (installed, after)
        if row:
            hosts.setdefault(host, []).append(key)
        if owner == "addon":
            host_key = f"file:{host}@shared"
            targets.setdefault(host_key, (row.get("pin"), row.get("pin")))
            if row:
                hosts[host].append(host_key)
        if host == EDITOR:
            old_plugins = row.get("addons", {})
            new_plugins = (row.get("previous", {}).get("addons", {}) if operation == "rollback" else
                           old_plugins if owner == "addon" or operation == "settings" else {})
            for plugin in old_plugins.keys() | new_plugins.keys():
                plugin_key = f"addon:{plugin}@shared"
                targets.setdefault(plugin_key, (addon_version(plugin, old_plugins.get(plugin, {})),
                                                addon_version(plugin, new_plugins.get(plugin, {}))))
                if row:
                    hosts[host].append(plugin_key)
    groups = []
    for host, keys in hosts.items():
        row = before[host]
        folder = _directory(root, host, row)
        groups.append((tuple(dict.fromkeys(keys)), (folder,), (_entry(folder, row).name,)))
    return targets, groups


def _plan_retry(body, key, overrides, targets, flags, output):
    request = body["intent"]
    operation = request["operation"]
    if operation not in {"update", "rollback"}:
        return None
    exact = dict(request.get("exact", {}))
    if key and key not in exact:
        action = next((a for a in body["actions"] if a["id"] == key.split(":", 1)[1].rsplit("@", 1)[0]), None)
        version = targets.get(key, (None, None))[1]
        if not action or not version:
            return None
        exact[key] = version
    flags = list(flags)
    if request["offline"]:
        flags.append("--offline")
    if request["portable_only"]:
        flags.append("--portable-only")
    selected = {scope.rsplit("@", 1)[0].rsplit(":", 1)[-1] for scope in exact}
    for flag, values in (
        ("--add", [*(name for name in request["requested"] if name not in selected),
                   *(f"{k}={v}" for k, v in exact.items())]),
        ("--feature", request["features"]),
        ("--choose", [f'{c["group"]}={c["selected"]}' for c in request["choices"]]),
        ("--allow-in-use", sorted(set(overrides) | set(request.get("allow_in_use", ())))),
    ):
        flags.extend(arg for value in values for arg in (flag, value))
    return apps_plan.retry_command(operation, flags, output=output)


def _file_gate(root, catalog, body, action=None, *, retry_flags=(), retry_output=None, **kwargs):
    from core import consumers

    request = body["intent"]
    return consumers.guarded(root, lambda: _writer_copies(root, catalog, body), action,
                             exact=request.get("exact"), overrides=request.get("allow_in_use", ()),
                             retry=lambda key, overrides, targets: _plan_retry(
                                 body, key, overrides, targets, retry_flags, retry_output),
                             **kwargs)


def review_consumers(root, catalog, body, *, bind=True, **retry_options):
    review, allowed = _file_gate(root, catalog, body, **retry_options)
    if allowed:
        body["intent"] = body["intent"] | {"allow_in_use": allowed}
    if bind or review["consumers"] or body["intent"].get("exact") or allowed:
        body["writer_review"] = review
    return review


def apply(root, envelope, approval, *, crash_after=None, plan_path=None):
    if type(envelope) is not dict or set(envelope) != {"body", "digest"}:
        raise ValueError("Invalid plan envelope")
    body = envelope["body"]
    if digest(body) != approval or envelope["digest"] != approval:
        if body.get("kind") == env_ops.ENVIRONMENT_KIND:
            raise Stale("Invalid approval digest. Use the apply command printed by a fresh preview.")
        raise Stale("Invalid approval digest")
    if body.get("kind") == "scoped-provisioner":
        from core import manual_update

        return manual_update.apply_scoped_plan(root, body, approval)
    if body.get("kind") == env_ops.ENVIRONMENT_KIND:
        from core import apps_environment_ops

        if body["status"] != "READY":
            raise ValueError("Preview blocked. " + " ".join(body["notes"]) + " "
                             + apps_environment_ops.preview_advice(body["operation"]))
        expanded = apps_environment_ops.read_plan_evidence(plan_path, body)
        return apps_environment_ops.apply_environment(root, expanded, crash_after=crash_after)
    if body["status"] != "READY":
        raise ValueError("Resolve pending actions first")

    request = body["intent"]
    if (
        type(request["portable_only"]) is not bool
        or type(request["offline"]) is not bool
        or not isinstance(request["choices"], list)
        or not isinstance(request["requested"], list)
        or not isinstance(request["features"], list)
    ):
        raise ValueError("Invalid plan input type")
    canonical = apps_plan.intent(
        request["requested"],
        features=request["features"],
        choices={item["group"]: item["selected"] for item in request["choices"]},
        offline=request["offline"],
        portable_only=request["portable_only"],
        operation=request["operation"],
        exact=request.get("exact"),
        allow_in_use=request.get("allow_in_use", ()),
    )
    if canonical != request:
        raise ValueError("Review a canonical plan before applying")

    approved_review = None

    def prepare():
        nonlocal approved_review
        c = apps_catalog.load(root)
        try:
            facts = observe(root, c)
        except (OSError, ValueError) as exc:
            raise Stale("Local files changed. Review again.") from exc
        fresh = apps_plan.resolve(c, body["intent"], facts)
        approved_review = review_consumers(root, c, fresh, bind="writer_review" in body)
        if digest(fresh) != approval:
            raise Stale("Stale plan. Review again.")
        shortfall = (
            sum(a["space_floor"] for a in fresh["actions"])
            - shutil.disk_usage(root).free
        )
        if shortfall > 0:
            raise ValueError(
                f"Insufficient space for staged files. Need {shortfall} bytes more."
            )
        before = _state(root)
        after = dict(before)
        for action in fresh["actions"]:
            key, op = action["id"], action["operation"]
            if op == "retain":
                continue
            if action["owner"] == "addon" and op in ("install", "update"):
                host = after[EDITOR]
                folder = _directory(root, EDITOR, host)
                _untracked(folder, host)
                v = c["items"][key]["variants"][0]
                row = _copy_generation(
                    root, host, folder, _settings(folder), (key, v, request["offline"])
                )
                if EDITOR in before:
                    row["previous"] = {
                        k: v for k, v in before[EDITOR].items() if k != "previous"
                    }
                after[EDITOR] = row
                continue
            if action["owner"] != "file":
                raise ValueError("Action owned by another adapter")
            if key in before:
                _untracked(_directory(root, key, before[key]), before[key])
            if op == "remove":
                after.pop(key)
                continue
            if op == "rollback":
                row = dict(before[key]["previous"])
                if key in SETTINGS:
                    row = _copy_generation(
                        root,
                        row,
                        _directory(root, key, before[key]),
                        facts["app_settings"].get(key, {}),
                    )
                else:
                    _verify(_directory(root, key, row), row)
                    _untracked(_directory(root, key, row), row)
            elif op in ("install", "update"):
                v = c["items"][key]["variants"][0]
                row = _stage(
                    root,
                    key,
                    v,
                    body["intent"]["offline"],
                    after,
                    c,
                    facts["app_settings"].get(key, {}),
                )
            else:
                raise ValueError("Unsupported file action")
            if key in before:
                row["previous"] = {
                    k: v for k, v in before[key].items() if k != "previous"
                }
            after[key] = row
        intent = {
            "before": before,
            "after": after,
            "binding": digest([str(root.resolve()), platform.node()]),
            "root_id": facts["root"],
        }
        intent["app_settings"] = {
            key: hashes
            for key, hashes in facts["app_settings"].items()
            if before[key] != after.get(key)
        }
        return intent

    if env_ops.active_journal(root):
        raise Stale("Pending operation. Run engram repair before applying.")
    if not any(x["operation"] != "retain" for x in body["actions"]):
        if env_ops.active_journal(root) or prepare()["before"] != _state(root):
            raise Stale("State changed")
        return {"status": "unchanged"}
    def guard(action, verify):
        catalog = apps_catalog.load(root)
        return _file_gate(root, catalog, body, action, approved=approved_review, verify=verify)

    return _commit(root, prepare, crash_after, guard=guard)


def _commit(root, prepare, crash_after=None, *, guard=None):
    _plain(root, "data/state/env-op.journal.jsonl")
    refusal = None

    def publish(*args):
        from core import consumers

        nonlocal refusal
        if guard is not None:
            try:
                guard(*args)
            except consumers.Refused as exc:
                refusal = exc
                raise

    report = env_ops.execute(
        root,
        KIND,
        _steps(root, guard=publish if guard else None),
        prepare_once=prepare,
        crash_after=crash_after,
        journal_limit=8 << 20,
    )
    if report.get("phase") == "ROLLED_BACK":
        if refusal is not None:
            raise refusal
        raise ValueError(
            f"{report['failed_step']} failed. Previous selection restored. Close open apps, review the plan and retry."
        )
    if report["status"] != "success":
        raise ValueError(report["detail"])
    return report


def pack_findings(root, offline):
    """Ask the signed owner only on explicit checks and update reviews."""
    from datetime import datetime

    from core import pack_installed, pack_update_catalog

    if not _plain(root, "data/state/package-registry.json").is_file():
        return {}
    catalog = pack_update_catalog.verify_shipped_catalog(root, now=datetime.now(UTC))
    rows, _, _ = pack_installed.inspect_installed(
        root, catalog, allow_download=not offline
    )
    return {
        row.package: {
            "state": row.state,
            "installed": row.installed,
            "candidate": row.candidate,
        }
        for row in rows
    }


def import_settings(root, key, source, approval, names=None):
    """Overlay only named settings on a verified copy of the active generation."""
    from core import consumers
    from core.apps_environment_ops import format_command

    preview = {"actions": [{"id": key, "owner": "file", "operation": "settings"}], "intent": {}}
    flags = [arg for name in names or () for arg in ("--setting", name)]
    continuation = "Run " + format_command("engram", "apps", "import-settings", key, "--from", str(source), *flags)

    def gate(action=None, **kwargs):
        try:
            return consumers.guarded(root, lambda: _writer_copies(root, apps_catalog.load(root), preview),
                                     action, **kwargs)
        except consumers.StaleReview as exc:
            raise consumers.StaleReview(f"Review the settings again. {continuation}") from exc

    def review():
        before = _state(root)
        if key not in SETTINGS or key not in before:
            raise ValueError("Select an installed app with supported settings")
        folder = _directory(root, key, before[key])
        _verify(folder, before[key])
        _untracked(folder, before[key])
        current = _settings(folder)
        incoming = _settings(source, key, names)
        if names and set(names) != incoming.keys():
            raise ValueError("A selected setting is missing from the source")
        if not incoming:
            raise ValueError("No supported settings in the selected folder")
        observed, _ = gate()
        token = digest([key, _root_id(root), platform.node(), before, current, incoming, observed])
        return before, folder, current, incoming, token, observed

    if approval is None:
        _, _, current, incoming, token, observed = review()
        return {
            "id": key, "digest": token,
            "replace": sorted(incoming.keys() & current.keys()),
            "add": sorted(incoming.keys() - current.keys()),
            "keep": sorted(current.keys() - incoming.keys()),
            "consumers": observed["consumers"],
        }

    approved_review = None

    def prepare():
        nonlocal approved_review
        before, folder, current, incoming, token, approved_review = review()
        if token != approval:
            raise Stale(f"Review the settings again. {continuation}")
        row = _copy_generation(root, before[key], folder, current, overlay=(source, incoming, names))
        return {
            "before": before, "after": before | {key: row},
            "binding": digest([str(root.resolve()), platform.node()]),
            "root_id": _root_id(root), "app_settings": {key: current},
        }

    return _commit(root, prepare, guard=lambda action, verify: gate(action, approved=approved_review, verify=verify))


def enable_packs(root):
    """Give a fresh apps installation a pinned launcher and a registry identity, offline."""
    import hashlib
    import io
    import subprocess
    import zipfile

    from core import env_lock, env_manifest

    target = _plain(root, "env/python")
    state = _plain(root, "data/state")
    with env_lock.guard(root, env_ops.new_op_id("enable-packs")):
        if env_ops.active_journal(root):
            raise ValueError("Finish the interrupted operation first")
        if _plain(root, "env/python/.packs-only").is_file() and (target / "python.exe").is_file():
            python_registry._installation(root)
            return
        if (not _plain(root, "env/apps-python/python.exe").is_file()
                or any(_plain(root, path).exists() for path in (
                    "env/python", "env/venv", "data/last_base_dir.txt", "data/state/install.state.json",
                    "data/state/" + env_manifest.MANIFEST_FILENAME, "data/state/" + python_registry.FILENAME,
                    "data/state/package-registry.json"))):
            raise ValueError("Use a fresh folder with engram apps init --offline")
        pin = apps_catalog.read(root / "defaults/runtimes.json")["runtimes"]["python"]
        version = pin["version"]
        if not re.fullmatch(r"3[.]\d+[.]\d+", version):
            raise ValueError("Invalid pinned Python version")
        archive = _plain(root, f"data/setup-files/python-{version}-embed-amd64.zip")
        payload = archive.read_bytes()
        if hashlib.sha256(payload).hexdigest() != pin["sha256"]:
            raise ValueError(f"Python archive checksum mismatch. Kept {archive}")
        with tempfile.TemporaryDirectory(dir=target.parent) as folder:
            stage = Path(folder) / "launcher"
            with zipfile.ZipFile(io.BytesIO(payload)) as bundle:
                bundle.extractall(stage)
            probe = subprocess.run([stage / "python.exe", "-I", "-S", "--version"],
                                   capture_output=True, encoding="utf-8", errors="replace", timeout=20)
            if probe.returncode or probe.stdout.strip() != "Python " + version:
                raise ValueError("Unexpected pack launcher version")
            (stage / ".packs-only").touch()
            stage.rename(target)
            try:
                result = env_manifest.commit_install(
                    {"sys_dir": root, "base_dir": root.parent, "paths": {"state": state}},
                    python_version_probe=lambda _: version,
                )
                if result.get("skipped"):
                    raise ValueError("Existing installation identity. Use a fresh folder")
            except Exception:
                target.rename(stage)
                raise
