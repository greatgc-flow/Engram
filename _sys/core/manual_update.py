"""Explicit maintenance of portable tools excluded from routine discovery."""
from copy import deepcopy
import json
import re
from urllib.request import urlopen

from checks.check_tool_updates import _atomic_write_json as write
from core import apps_plan, consumers, env_lock, env_ops, provisioner
from core.registrar import _atomic_write_bytes

PACKAGES = {"claude": "@anthropic-ai/claude-code", "codex": "@openai/codex"}
TOOLS = ("exiftool", *PACKAGES, "agy")
AGY = "https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/windows_amd64.json"
EXIF = "https://exiftool.org/checksums.txt"


def fetch(url):
    with urlopen(url, timeout=12) as response:
        return response.read(2_000_000).decode("utf-8")


def version(name, value):
    pattern = r"\d+\.\d+" if name == "exiftool" else r"\d+\.\d+\.\d+"
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError(f"Invalid stable version for {name}")
    return value


def latest(name):
    if name == "exiftool":
        versions = re.findall(r"exiftool-(\d+\.\d+)_64\.zip", fetch(EXIF), re.I)
        if not versions:
            raise ValueError("No ExifTool Windows archive found")
        return max(versions, key=lambda v: tuple(map(int, v.split("."))))
    url = AGY if name == "agy" else f"https://registry.npmjs.org/{PACKAGES[name]}/latest"
    return version(name, json.loads(fetch(url))["version"])


def installed(root, name):
    folder = provisioner.npm_global_dir(root) if name in PACKAGES else root / "tools" / name
    binary = name + (".cmd" if name in PACKAGES else ".exe")
    if not (folder / binary).is_file():
        return None
    argv = [binary, "-ver" if name == "exiftool" else "--version"]
    ok, output = provisioner._run_canary(folder, {"argv": argv, "timeout_sec": 25})
    match = re.search(r"\b\d+\.\d+(?:\.\d+)?\b", output)
    if not ok or not match:
        raise ValueError(f"Cannot verify installed {name}")
    return version(name, match[0])


def entry(data, name):
    if name == "exiftool":
        return data["tools"][name]
    return provisioner._resolve_tool_from_catalog(data, name) or {}


def pin(row, name, target):
    if name in PACKAGES:
        pkg = PACKAGES[name]
        if row["source"]["discovery_id"] != pkg:
            raise ValueError("Unexpected npm package")
        row["version"] = target
        row["source"]["url"] = f"https://registry.npmjs.org/{pkg}/-/{pkg.split('/')[-1]}-{target}.tgz"
    elif row["version"] != target:
        raise ValueError(f"{name} {target} requires a reviewed archive pin and checksum")
    if name != "exiftool":
        row["source"]["discovery_provider"] = "manual"
        row.pop("update", None)


def _candidate(root, name, row, before, target, undo, history):
    if undo:
        saved = json.loads(history.read_text(encoding="utf-8"))
        if saved["after"] != before or saved["previous"]["version"] != target:
            raise ValueError("Rollback record no longer matches")
        candidate = saved["previous"]
    elif name in PACKAGES:
        candidate = deepcopy(row)
    else:
        filename = "runtimes.json" if name == "exiftool" else provisioner.TOOL_CATALOG_FILENAME
        candidate = entry(json.loads((root / "defaults" / filename).read_text(encoding="utf-8")), name)
    pin(candidate, name, target)
    return candidate


def _read_declaration(root, filename):
    try:
        original = (root / filename).read_bytes()
    except FileNotFoundError:
        original = None
    return original, json.loads(original if original is not None else (root / "defaults" / filename).read_bytes())


def _restore_file(path, original):
    if original is None:
        path.unlink(missing_ok=True)
    else:
        _atomic_write_bytes(path, original)


def apply(root, name, before, target, undo, history, *, approved=None, preview=False):
    filename = "runtimes.json" if name == "exiftool" else provisioner.TOOL_CATALOG_FILENAME
    path = root / filename
    original, data = _read_declaration(root, filename)
    row = entry(data, name)
    candidate = _candidate(root, name, row, before, target, undo, history)
    package = PACKAGES.get(name)
    key = f"npm:{package}@npm" if package else f"provisioner:{name}@shared"
    location = lambda: _copies(root, key, name, "peer" if package else "tool", candidate, before, target)
    if preview:
        review, _ = consumers.guarded(root, location, observe_only=True)
        return review
    old = deepcopy(row)
    pin(old, name, before)
    ensure = provisioner.ensure_tool if name == "exiftool" else provisioner.ensure_peer_cli
    previous_record = history.read_bytes() if history.exists() else None

    def publish():
        history.parent.mkdir(parents=True, exist_ok=True)
        write(history, {"after": target, "previous": old})
        row.clear()
        row.update(candidate)
        write(path, data)
        return ensure(name, sys_dir=root, isolated=True)

    def verify(result):
        if result["status"] not in {"success", "already_current"} or installed(root, name) != target:
            raise ValueError(result.get("detail") or f"{name} installation could not be verified")
        return result

    def restore():
        _restore_file(path, original)
        if installed(root, name) == before:
            _restore_file(history, previous_record)
        consumers.notice("Previous pin restored.")

    request = {"exact": {key: target}, "operation": "rollback" if undo else "update"}
    consumers.guarded(root, location, publish, approved=approved, verify=verify, restore=restore,
                      retry=lambda copy, overrides, _: _scoped_retry(request, copy, overrides))
    print(f"{name} {before} -> {target} verified")


def _copies(root, key, name, adapter, config, before, after):
    targets = {key: (before, after)}
    folder, names = provisioner.declaration_location(root, adapter, name, config)
    direct = ((key,), (folder,), names)
    package = key.split(":", 1)[1].rsplit("@", 1)[0] if key.startswith("npm:") else None
    if not package and name != "nodejs":
        return targets, [direct]
    targets.update(provisioner._npm_write_set(root, exclude=package, include_bundled=name == "nodejs"))
    groups = provisioner._npm_groups(root, targets, key, names)
    return targets, groups if package and groups else [*groups, direct]


def _scoped_retry(request, key, overrides, flags=(), output=None):
    if key not in request["exact"]:
        return None
    allowed = [arg for copy in sorted(set(request.get("allow_in_use", ())) | set(overrides))
               for arg in ("--allow-in-use", copy)]
    return apps_plan.retry_command(request["operation"],
                                   ["--add", f"{key}={request['exact'][key]}", *flags, *allowed],
                                   output=output)


def scoped_plan(root, request, *, report=None, retry_flags=(), retry_output=None):
    from core import apps_check, apps_store
    from checks import check_tool_updates

    if report is None:
        report = apps_check.inspect(root, offline=True)
    if report["changes_blocked"]:
        raise ValueError("Finish environment recovery first")
    exact = request.get("exact", {})
    if (request["operation"] not in {"update", "rollback"} or len(exact) != 1
            or request["requested"] or request["features"] or request["choices"]):
        raise ValueError("Choose one exact provisioner copy")
    scope, requested = next(iter(exact.items()))
    matches = apps_check.resolve_consumer_targets(report["rows"], (scope,))[scope]
    if len(matches) != 1 or matches[0]["owner"] not in {"npm", "provisioner"}:
        raise ValueError(f"No verified provisioner copy for {scope}")
    row = matches[0]
    key, before = row["key"], row["installed"]
    request = request | {"exact": {key: requested}}
    peers = provisioner._load_tool_catalog(root)
    npm = row["owner"] == "npm"
    name = next((entry["tool_id"] for entry in peers.get("tools", ())
                 if npm and provisioner.npm_peer_package(entry) == row["id"]), row["id"])
    peer = provisioner._resolve_tool_from_catalog(peers, name)
    declared = json.loads(provisioner.resolve_declared_config(root, "runtimes.json").read_text(encoding="utf-8"))
    section = "tools" if name in declared.get("tools", {}) else "runtimes"
    adapter = "peer" if peer else "tool" if section == "tools" else "runtime"
    config = peer or declared.get(section, {}).get(name)
    if not config or name == "python" or (npm and not peer):
        raise ValueError(f"No exact installer for {scope}")
    undo = request["operation"] == "rollback"
    manual = name in TOOLS
    if request["offline"]:
        raise ValueError("This exact install requires its release source")
    if manual:
        history = root / "data" / "state" / f"manual-{name}.json"
        candidate = _candidate(root, name, config, before, version(name, requested), undo, history)
    elif undo:
        raise ValueError(f"No approved rollback adapter for {scope}")
    else:
        candidate = config
        if config.get("version") != requested:
            _, _, proposed, _, proposed_catalog = check_tool_updates.discover_updates(only=[name], root=root)
            candidate = (provisioner._resolve_tool_from_catalog(proposed_catalog, name) if peer else
                         proposed.get(section, {}).get(name))
        if not candidate or candidate.get("version") != requested:
            raise ValueError(f"No verified online install recipe for {scope}={requested}")
    review, allowed = consumers.guarded(
        root, lambda: _copies(root, key, name, adapter, candidate, before, requested),
        exact={key: requested}, overrides=request.get("allow_in_use", ()),
        retry=lambda copy, overrides, _: _scoped_retry(request, copy, overrides, retry_flags, retry_output),
    )
    if allowed:
        request = request | {"allow_in_use": allowed}
    return {"kind": "scoped-provisioner", "status": "READY", "intent": request, "root": apps_store._root_id(root),
            "key": key, "name": name, "adapter": adapter, "manual": manual, "before": before, "after": requested,
            "writer_review": review,
            "recipe": apps_plan.digest(config), "candidate": candidate,
            "source": (f"npm install -g {row['id']}@{requested}" if npm else
                       candidate.get("url") or candidate.get("source", {}).get("url"))}


def apply_scoped_plan(root, body, digest):
    with consumers.writer(root, env_ops.new_op_id("scoped-provisioner")):
        if env_ops.journal_blocks(root):
            raise ValueError("Finish environment recovery first")
        fresh = scoped_plan(root, body["intent"])
        if apps_plan.digest(fresh) != digest:
            raise ValueError("Stale plan. Review again.")
        name, key, before, after = (fresh[field] for field in ("name", "key", "before", "after"))
        with consumers.approval(root, {key: after}, body["intent"].get("allow_in_use", ()),
                                fresh["writer_review"]):
            if fresh["manual"]:
                if installed(root, name) != before:
                    raise ValueError("Installed version changed during selection")
                apply(root, name, before, after, body["intent"]["operation"] == "rollback",
                      root / "data" / "state" / f"manual-{name}.json")
                return {"status": "success"}
            ensure = {"peer": provisioner.ensure_peer_cli, "tool": provisioner.ensure_tool,
                      "runtime": provisioner.ensure_runtime}[fresh["adapter"]]
            result = _apply_declared(root, fresh, ensure)
            if result["status"] not in ("success", "already_current"):
                raise ValueError(result["detail"])
            return result


def _apply_declared(root, plan, ensure):
    adapter, name, candidate = (plan[field] for field in ("adapter", "name", "candidate"))
    filename = provisioner.TOOL_CATALOG_FILENAME if adapter == "peer" else "runtimes.json"
    path = root / filename
    original, data = _read_declaration(root, filename)
    row = entry(data, name) if adapter == "peer" else data[adapter + "s"][name]
    if row == candidate:
        return ensure(name, sys_dir=root, force=True, isolated=True)
    def publish():
        row.clear()
        row.update(candidate)
        write(path, data)
        return ensure(name, sys_dir=root, isolated=True)

    def verify(result):
        if result["status"] not in {"success", "already_current"}:
            raise ValueError(result["detail"])
        return result

    def restore():
        _restore_file(path, original)

    return consumers.guarded(
        root, lambda: _copies(root, plan["key"], name, adapter, candidate, plan["before"], plan["after"]),
        publish, verify=verify, restore=restore,
        retry=lambda key, overrides, _: _scoped_retry(plan["intent"], key, overrides),
    )


def _sync_observation(root, name, args):
    """Record only what the portable binary reports. Never attest a new install."""
    path = root / "tools" / name / ".install_manifest.json"
    if not path.is_file():
        raise ValueError(f"No installation record for {name}")
    raw = path.read_bytes()
    receipt = json.loads(raw)
    if not isinstance(receipt, dict) or receipt.get("tool", name) != name:
        raise ValueError("Unexpected installation record")
    current = installed(root, name)
    if not current:
        raise ValueError(f"Portable {name} is missing")
    previous = receipt.get("observed_version") or receipt.get("declared_version")
    print(f"{name}: installed {current}, recorded {previous or 'unknown'}")
    if current == previous or args.dry_run or args.check:
        return {"status": "success", "detail": "No record changed"}
    if not args.yes and input("Record this observation only? [y/N] ").strip().lower() != "y":
        return {"status": "success", "detail": "Cancelled"}
    with env_lock.guard(root, env_ops.new_op_id("update")):
        if env_ops.journal_blocks(root) or path.read_bytes() != raw or installed(root, name) != current:
            raise ValueError("Environment busy or changed. Check again.")
        receipt["observed_version"] = current
        write(path, receipt)
    print(f"{name}: recorded {current}. Installation pin and checksums unchanged.")
    return {"status": "success", "detail": "Observation recorded"}


def run(root, args, only):
    undo = args.rollback
    names = only or TOOLS
    try:
        if (not set(names) <= set(TOOLS) or (undo and (args.manual or args.to_version))
                or ((undo or args.to_version is not None) and (not only or len(only) != 1))
                or (args.offline and not args.sync) or args.force or args.all_packages or args.without_pack
                or args.without_python_versions or args.allow_major_runtime_upgrade):
            raise ValueError("Choose a manual tool and one online operation")
        if args.sync:
            return _sync_observation(root, names[0], args)
        plans = {}
        failed = False
        for name in names:
            history = root / "data" / "state" / f"manual-{name}.json"
            try:
                current = installed(root, name)
                if undo:
                    record = json.loads(history.read_text(encoding="utf-8"))
                    target = version(name, record["previous"]["version"])
                    if current != record["after"]:
                        raise ValueError("Installed version differs from rollback record")
                elif args.to_version is not None:
                    target = version(name, args.to_version)
                else:
                    target = latest(name)
                print(f"{name}: installed {current or 'missing'}, target {target}")
                if current and current != target:
                    plans[name] = current, target, history
                if not current and only:
                    raise ValueError("Install the portable component first")
            except (OSError, ValueError, KeyError) as exc:
                print(f"{name}: NOT_RUN ({exc})")
                failed = True
        if plans and not (args.check or args.dry_run):
            name = next(iter(plans)) if only and len(only) == 1 else input(
                "Choose one tool (" + ", ".join(plans) + ") or Enter to cancel: ").strip()
            if name:
                before, target, history = plans[name]
                review = apply(root, name, before, target, undo, history, preview=True)
                consumers.print_review(review)
                if not args.yes and input(f"Install {name} {before} -> {target}? [y/N] ").strip().lower() != "y":
                    return {"status": "success", "detail": "Cancelled"}
                with consumers.writer(root, env_ops.new_op_id("update")):
                    if env_ops.journal_blocks(root):
                        raise ValueError("Environment recovery pending or tool in use")
                    if installed(root, name) != before:
                        raise ValueError("Installed version changed during selection")
                    apply(root, name, before, target, undo, history, approved=review)
        return {"status": "failed" if failed else "success", "detail": "Manual check completed"}
    except (OSError, ValueError, KeyError, EOFError, env_lock.EnvLockBusy, env_ops.JournalError) as exc:
        return {"status": "failed", "detail": str(exc)}
