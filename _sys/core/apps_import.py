"""Read local receipts for selection. External files stay under their original owner."""

import re

from core import apps_artifact as artifact
from core import apps_catalog, apps_plan, apps_store
from core.python_registry import _plain


def _receipt(path):
    if not path.is_file() or path.stat().st_size > 16 << 20:
        raise ValueError("Missing or oversized receipt")
    return apps_catalog.read(path)


def _contentflow(folder, key, v):
    receipt = _receipt(_plain(folder, ".contentflow-tool.json"))
    if receipt["id"] != key or receipt["version"] != folder.name:
        raise ValueError("Receipt identity mismatch")
    if folder.name != v["pin"] or receipt["sha256"] != artifact.sha(v):
        return "REVIEW_VARIANT"
    files, bins = receipt["files"], receipt["bins"]
    if (
        not isinstance(files, dict)
        or not isinstance(bins, dict)
        or set(bins) != set(v["bins"])
    ):
        raise ValueError("Unexpected bin inventory")
    if any(files[name] != h for name, h in bins.items()):
        raise ValueError("Inconsistent receipt")
    if v["format"] == "file" and files != {v["bins"][0]: artifact.sha(v)}:
        raise ValueError("File pin mismatch")
    for name, expected in files.items():
        path = _plain(folder, "/".join(artifact.parts(name)))
        if not path.is_file() or artifact.hashed(path) != expected:
            raise ValueError("Changed ContentFlow file")
    return "MATCH"


def _scan_cf(source, c, only):
    for key, item in sorted(c["items"].items()):
        v = item["variants"][0]
        if (
            (only and key != only)
            or "ContentFlow" not in v["sources"]
            or v["format"] not in ("file", "zip")
        ):
            continue
        parent = _plain(source, key)
        if not parent.is_dir():
            continue
        for path in sorted(parent.iterdir()):
            folder = _plain(parent, path.name)
            if (
                not folder.is_dir()
                or not _plain(folder, ".contentflow-tool.json").exists()
            ):
                continue
            try:
                state = _contentflow(folder, key, v)
            except (ValueError, OSError, TypeError, KeyError):
                state = "UNVERIFIED"
            row = {
                "id": key,
                "state": state,
                "legacy": folder.name,
                "candidate": v["pin"],
            }
            if state == "MATCH":
                row["entry"] = str(_plain(folder, v["bins"][0]))
            yield row


def _plugin_paths():
    from core.apps_plan import PLUGINS

    return {f"plugins/{dll[:-4]}/{dll}": key for key, dll in PLUGINS.items()}


def _detected_plugins(folder, items, host):
    """Detect optional selections only. Never import or load legacy binaries."""
    marker = _plain(folder.parent, ".portakit-plugin-state.json")
    records = _receipt(marker) if marker.exists() else {}
    if not isinstance(records, dict):
        raise ValueError("Invalid plugin receipts")
    result = {}
    for relative, key in _plugin_paths().items():
        legacy_id = "jsontools-npp" if key == "jsontools" else key
        selector = f"{folder.name}:{legacy_id}"
        try:
            path = _plain(folder, relative)
            if not path.exists() and selector not in records:
                continue
            artifact.verify_plugin(path)
            if selector in records:
                pin = items[key]["variants"][0]
                expected = {
                    "hostSha256": artifact.sha(host),
                    "sha256": artifact.sha(pin),
                    "version": pin["pin"],
                    "dest": relative.rsplit("/", 1)[0],
                    "requiredFile": path.name,
                    "fileHashes": {n: artifact.hashed(p) for n, p in _source_files(path.parent)},
                }
                if records[selector] != expected:
                    raise ValueError("Plugin receipt mismatch")
        except (OSError, ValueError):
            result[key] = "REVIEW"
        else:
            result[key] = "DETECTED"
    return result


def _kit_row(c, key, pin, state):
    """A saved choice can propose an ID but never supply a payload or approval."""
    item = c["items"].get(key)
    row = {"id": key, "state": state, "legacy": "", "candidate": "",
           "owner": item["owner"] if item else "external", "selectable": False}
    if state != "LOCKED":
        return row
    if (not isinstance(pin, dict) or not isinstance(pin.get("version"), str)
            or not re.fullmatch(r"[A-Za-z0-9.+_-]{1,80}", pin["version"])
            or not isinstance(pin.get("sha256"), str)
            or not re.fullmatch("[a-fA-F0-9]{64}", pin["sha256"])):
        raise ValueError("Invalid kit lock")
    variant = item["variants"][0]
    same = (pin["version"] == variant["pin"]
            and "sha256:" + pin["sha256"].lower() == variant["integrity"])
    row.update(state="SAME_PIN" if same else "PIN_CHANGED", selectable=True,
               legacy=pin["version"], candidate=variant["pin"])
    return row


def personal_kit(root, source, catalog=None):
    """Read the frozen PortaKit selection without inspecting an installation."""
    data = _receipt(_plain(source.parent, source.name))
    if not isinstance(data, dict) or data.get("schemaVersion") not in (1, 2):
        raise ValueError("Expected PortaKit personal kit v1 or v2")
    tools, pending, builtin = (data.get(k) for k in ("tools", "researchOnly", "osBuiltins"))
    locks, plugins = data.get("lockedPins"), data.get("pluginSelections", [])
    if (not isinstance(locks, dict) or not isinstance(plugins, list)
            or bool(plugins) != (data["schemaVersion"] == 2) or not tools):
        raise ValueError("Invalid kit selections")
    for group in (tools, pending, builtin):
        if not isinstance(group, list) or not all(isinstance(k, str) for k in group):
            raise ValueError("Invalid kit group")
    if sorted(tools) != sorted([*locks, *pending, *builtin]) or len(set(tools)) != len(tools):
        raise ValueError("Overlapping or missing kit selections")
    c = catalog or apps_catalog.load(root)
    if set(locks) - set(c["profiles"]["pk.all-curated"]):
        raise ValueError("Unknown kit lock")
    rows = []
    for key in tools:
        apps_catalog.valid_id(key)
        state = "LOCKED"
        if key in pending:
            state = "RESEARCH_ONLY"
        elif key in builtin:
            state = "OS_BUILTIN"
        elif set(c["items"][key]["requires"]).intersection(pending + builtin):
            state = "PENDING_DEPENDENCY"
        elif not isinstance(locks[key], dict) or locks[key].get("dest") != key:
            raise ValueError("Invalid kit destination")
        rows.append(_kit_row(c, key, locks.get(key), state))
    seen = set()
    for plugin in plugins:
        if (not isinstance(plugin, dict) or not isinstance(plugin.get("host"), str)
                or plugin["host"] not in locks):
            raise ValueError("Missing kit plugin host")
        key = plugin.get("id")
        key = "jsontools" if key == "jsontools-npp" else key
        apps_catalog.valid_id(key)
        if key in seen:
            raise ValueError("Duplicate kit plugin")
        seen.add(key)
        status = plugin.get("status")
        if status == "PINNED_METADATA_ONLY" and plugin["host"] == "notepad++" and key in apps_plan.PLUGINS:
            status = "LOCKED"
        elif status != "RESEARCH_ONLY":
            raise ValueError("Unsupported kit plugin")
        row = _kit_row(c, key, plugin.get("lockedPin"), status)
        row["plugin"] = True
        rows.append(row)
    return rows


def inspect(root, source, only=None):
    c = apps_catalog.load(root)
    source = source.absolute()
    marker = _plain(source, ".portakit-state.json")
    if marker.exists():
        rows = apps_catalog.review_portakit(c, _receipt(marker))
        for row in rows:
            if row["state"] == "SAME_PIN":
                key = row["id"]
                v = c["items"][key]["variants"][0]
                name = key + ".exe" if v["format"] == "exe" else v["bins"][0]
                path = _plain(source, key + "/" + name)
                exists = path.is_file() or (
                    key == "everything"
                    and _plain(source, key + "/everything.exe").is_file()
                )
                row["state"] = "PIN_ONLY" if exists else "CHECK_LAYOUT"
                if exists and key == apps_store.EDITOR:
                    row["plugins"] = _detected_plugins(_plain(source, key), c["items"], v)
    else:
        rows = list(_scan_cf(source, c, only))
    if not rows:
        raise ValueError(
            "No matching receipts. Supply a PortaKit root or ContentFlow tools directory."
        )
    managed = apps_store._state(root)
    for row in rows:
        key = row["id"]
        item = c["items"].get(key, {})
        row["owner"] = "engram" if key in managed else "external"
        row["selectable"] = (
            row["state"] in ("MATCH", "PIN_ONLY")
            and item.get("owner") == "file"
            and (item["route"] in ("P", "D") or key in ("winmerge", "everything"))
        )
    return rows


def cache(root, key, source):
    """Import only original pinned archives or raw assets. Never stage an external tree."""
    from core import env_lock, env_ops

    item = apps_catalog.load(root)["items"].get(key)
    if not item or item["owner"] not in ("addon", "file"):
        raise ValueError("Use the package owner or stage-system for this item")
    v = item["variants"][0]
    artifact.verify(source, v)
    _plain(root, "data/state/env-op.lock")
    with env_lock.guard(root, env_ops.new_op_id("apps-cache")):
        if env_ops.active_journal(root):
            raise ValueError("Repair pending")
        return artifact.acquire(root, v, offline=True, source=source)


def reviewed_transition(c, source, key):
    """Allow only reviewed changes of owner. Never read or run legacy executables."""
    rows = apps_catalog.review_portakit(
        c, _receipt(_plain(source.absolute(), ".portakit-state.json"))
    )
    row = next((r for r in rows if r["id"] == key), None)
    if not row or row["state"] != "REVIEW_VARIANT" or key in c["overrides"]:
        raise ValueError("Expected a verified PortaKit variant and shipped destination")
    item = c["items"][key]
    old = next(v for v in item["variants"] if "portakit" in v["sources"])
    new = item["variants"][0]
    if (key, old["pin"], item["owner"], new["pin"]) != (
        "jq",
        "1.7.1",
        "core",
        "jq-1.8.2",
    ):
        raise ValueError(
            "No approved transition. Review the original owner and layout."
        )
    return {key: old["pin"]}


def _source_files(folder, prefix=""):
    """Walk only real directories. A link or unreadable subtree must stop review."""
    for child in sorted(_plain(folder, prefix).iterdir()):
        name = prefix + child.name
        path = _plain(folder, name)
        if path.is_dir():
            yield from _source_files(folder, name + "/")
        elif path.is_file():
            yield name, path
        else:
            raise ValueError("Unsupported entry in source tree")


def _compare_files(root, key, folder, managed, contentflow):
    target = apps_store._directory(root, key, managed)
    apps_store._verify(target, managed)
    settings = {n.casefold(): n for n in apps_store.SETTINGS.get(key, ())}
    addons = {}
    if key == apps_store.EDITOR:
        addons = {path.casefold(): name for path, name in _plugin_paths().items()}
    counts = dict(MATCH=0, CHANGED=0, MISSING=0, UNTRACKED=0)
    report = {"counts": counts, "settings": {}, "addons": {}}
    members = {name.casefold(): value for name, value in managed["members"].items()}
    for name, source in _source_files(folder):
        if contentflow and name == ".contentflow-tool.json":
            continue
        normalized = name.casefold()
        setting = settings.get(normalized)
        dest = _plain(target, setting or name)
        if not dest.is_file():
            state = "MISSING"
        elif setting:
            state = "MATCH" if artifact.hashed(source) == artifact.hashed(dest) else "CHANGED"
        elif normalized not in members:
            state = "UNTRACKED"
        else:
            state = "MATCH" if artifact.hashed(source) == members[normalized] else "CHANGED"
        counts[state] += 1
        if setting:
            report["settings"][setting] = state
        if normalized in addons:
            report["addons"][addons[normalized]] = state
    complete = counts["MATCH"] and counts["MATCH"] == sum(counts.values())
    return report | {"status": "MATCH" if complete else "REVIEW"}


def _compare_kit(root, source):
    """Check the active launch targets for saved choices, without running them."""
    catalog = apps_catalog.load(root)
    active = apps_store.managed_rows(root)
    result = []
    for row in personal_kit(root, source, catalog):
        key = row["id"]
        status = row["state"]
        if row["selectable"]:
            if row["owner"] != "file" and not row.get("plugin"):
                status = "EXTERNAL_OWNER"
            elif key not in active:
                status = "NOT_INSTALLED"
            else:
                apps_store.location(root, key)
                if key == "7zip":
                    apps_store.location(root, "7z")
                variant = catalog["items"][key]["variants"][0]
                status = "CURRENT" if active[key]["ref"] == apps_plan.digest(variant) else "OTHER_VERSION"
        result.append({"id": key, "selection": row["state"], "status": status})
    return result


def compare(root, source):
    """Compare source files to the verified active generation without adopting it."""
    from core import env_ops

    if env_ops.active_journal(root):
        raise ValueError("Repair pending")
    active = apps_store._state(root)
    if source.is_file():
        result = _compare_kit(root, source)
    else:
        result = _compare_directory(root, source, active)
    if env_ops.active_journal(root) or apps_store._state(root) != active:
        raise ValueError("Managed state changed during comparison. Retry.")
    return result


def _compare_directory(root, source, active):
    rows = inspect(root, source)
    result = []
    for row in rows:
        key = row["id"]
        report = {"id": key, "status": row["state"]}
        if row["selectable"]:
            if key not in active:
                report["status"] = "NOT_INSTALLED"
            else:
                contentflow = row["state"] == "MATCH"
                folder = _plain(source, key)
                if contentflow:
                    folder = _plain(folder, row["legacy"])
                report.update(_compare_files(root, key, folder, active[key], contentflow))
                for addon, state in row.get("plugins", {}).items():
                    if state == "REVIEW":
                        report["addons"][addon] = "REVIEW"
                        report["status"] = "REVIEW"
        elif row["state"] in ("MATCH", "PIN_ONLY"):
            report["status"] = "EXTERNAL_OWNER"
        result.append(report)
    return result
