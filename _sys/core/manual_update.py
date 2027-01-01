"""Explicit maintenance of portable tools excluded from routine discovery."""
from copy import deepcopy
import json
import re
from urllib.request import urlopen

from checks.check_tool_updates import _atomic_write_json as write
from core import env_lock, env_ops, provisioner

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


def check_consumers(root, name, target, exact, undo, *, preview=False):
    path = provisioner.npm_global_dir(root) / "node_modules" / PACKAGES[name] if name in PACKAGES else root / "tools" / name
    operation = ("--rollback",) if undo else ("--manual", "--to", target)
    command = (str(root.absolute() / "core/dispatch.bat"), "update", *operation, "--only", name)
    if blocked := provisioner._check_write(root, path, target, lambda: True, exact=exact, preview=preview, command=command):
        raise ValueError(blocked["detail"])


def apply(root, name, before, target, undo, history, *, exact=()):
    filename = "runtimes.json" if name == "exiftool" else provisioner.TOOL_CATALOG_FILENAME
    path = root / filename
    data = json.loads(provisioner.resolve_declared_config(root, filename).read_text(encoding="utf-8"))
    row = entry(data, name)
    old = deepcopy(row)
    pin(old, name, before)
    if undo:
        saved = json.loads(history.read_text(encoding="utf-8"))
        if saved["after"] != before or saved["previous"]["version"] != target:
            raise ValueError("Rollback record no longer matches")
        candidate = saved["previous"]
    elif name not in PACKAGES:
        candidate = entry(json.loads((root / "defaults" / filename).read_text(encoding="utf-8")), name)
    else:
        candidate = deepcopy(row)
    pin(candidate, name, target)
    ensure = provisioner.ensure_tool if name == "exiftool" else provisioner.ensure_peer_cli
    check_consumers(root, name, target, exact, undo)
    history.parent.mkdir(parents=True, exist_ok=True)
    previous_record = history.read_bytes() if history.exists() else None
    write(history, {"after": target, "previous": old})
    row.clear()
    row.update(candidate)
    try:
        write(path, data)
        result = ensure(name, sys_dir=root, isolated=True, exact=exact, automatic=False)
        if result["status"] not in ("success", "already_current") or installed(root, name) != target:
            raise ValueError(f"{name} installation could not be verified")
    except Exception:
        row.clear()
        row.update(old)
        write(path, data)
        if installed(root, name) == before:
            if previous_record is None:
                history.unlink(missing_ok=True)
            else:
                history.write_bytes(previous_record)
        print("Previous pin restored. Verify the actual binary before retrying.")
        raise
    print(f"{name} {before} -> {target} verified")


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
                    check_consumers(root, name, target, args.exact, undo, preview=True)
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
                if not args.yes and input(f"Install {name} {before} -> {target}? [y/N] ").strip().lower() != "y":
                    return {"status": "success", "detail": "Cancelled"}
                with env_lock.guard(root, env_ops.new_op_id("update")):
                    if env_ops.journal_blocks(root) or provisioner._is_component_in_use(root, name):
                        raise ValueError("Environment recovery pending or tool in use")
                    if installed(root, name) != before:
                        raise ValueError("Installed version changed during selection")
                    apply(root, name, before, target, undo, history, exact=args.exact)
        return {"status": "failed" if failed else "success", "detail": "Manual check completed"}
    except (OSError, ValueError, KeyError, EOFError, env_lock.EnvLockBusy, env_ops.JournalError) as exc:
        return {"status": "failed", "detail": str(exc)}
