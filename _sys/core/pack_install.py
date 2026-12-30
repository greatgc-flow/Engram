"""Install an approved Lite pack from a verified release archive."""
from datetime import datetime, timezone
from errno import ENOTEMPTY
from hashlib import sha256
import os
import re
import subprocess

from core import env_manifest, env_ops, pack_apply, pack_launch, python_cli, python_install, python_registry
from core.pack_artifact import ensure_artifact, validate_artifact_source
from core.pack_installed import (ARTIFACT_CACHE, _archive_members, _compatible_patch, _idle,
                                 _installed_reference, _migration_finding, _ordinary_directory,
                                 _registry_bytes, _registry_entries, _release, _verify_owner, cached_artifact)
from core.pack_update_catalog import _SHA256, _matches, _ordinary, _require, decode_metadata
from core.pack_update_catalog import read_metadata, verify_shipped_catalog
from core.python_artifact import verify_cached
from core.python_registry import _plain

KIND = pack_apply.INSTALL_KIND
BUILD = pack_apply.BUILD
RECEIPT = "write-pack-ownership"
_OP_ID = re.compile(r"[0-9]{8}T[0-9]{6}Z-" + KIND + r"-[0-9a-f]{8}")
_RUNTIME_CACHE = "data/setup-files/python-archives"
_EMPTY_SHA = sha256(b"").hexdigest()


def _wheel_name(package, release):
    return f"{pack_launch.PACKS[package].wheel_dist}-{release.version}-py3-none-any.whl"


def build_venv(root, package, release, interpreter, slot):
    """Build and smoke-test a venv in its final location outside the signed PROGRAM tree."""
    generation = f"gen-{release.manifest_sha256}"
    venv = _plain(root, pack_launch.venv_relative(slot, generation))
    name = _wheel_name(package, release)
    _require(name in release.members and release.compatibility[1] == _EMPTY_SHA,
             "unsupported Lite pack wheel or runtime lock")
    wheel = _plain(root, f"{slot}/app/generations/{generation}/{name}")
    python = venv / "Scripts/python.exe"
    env = python_cli._child_environment(root, interpreter)
    env["PIP_CONFIG_FILE"] = os.devnull

    def checked(executable, args, label):
        result = subprocess.run([executable, "-I", "-B", *args], env=env, cwd=root,
                                capture_output=True, timeout=180)
        _require(result.returncode == 0,
                 f"{label} failed (exit {result.returncode}): {result.stderr[-2000:].decode('utf-8', 'replace').strip()}")

    checked(interpreter, ["-m", "venv", "--copies", venv], "Pack venv creation")
    checked(python, ["-m", "pip", "--isolated", "--disable-pip-version-check", "--no-cache-dir", "install", "--no-index",
                     "--no-deps", "--no-compile", wheel], "Pack wheel install")
    checked(python, ["-m", pack_launch.PACKS[package].module, "--help"], "Pack smoke test")


def _managed_python(root, package):
    doc = python_registry.inventory(root)["registry"]
    if doc:
        for series in pack_launch.PACKS[package].python_series:
            if series in doc["series"]:
                build = doc["builds"][doc["series"][series]["active_build"]]
                exe = _plain(root, build["executable_rel"])
                if exe.is_file() and _ordinary(exe):
                    return exe
    return None


def _python_required(series, cache, row, detail):
    asset = row.get("asset", "Python archive")
    return ValueError(f"Managed Python {series} is required ({detail}). "
                      f"Place the pinned {asset} in {cache}, or run engram python install {series}.")


def _python_prerequisite(root, package):
    interpreter = _managed_python(root, package)
    if interpreter is not None:
        return f"managed Python {interpreter}"
    series = pack_launch.PACKS[package].python_series[0]
    cache = _plain(root, _RUNTIME_CACHE)
    plan = python_install.plan(root, [series], all_supported=False, offline=True, cache=cache)
    row = plan.rows[0]
    if not plan.staged:
        raise _python_required(series, cache, row, row["status"])
    _, artifact, source = plan.staged[0]
    try:
        verify_cached(source, artifact, artifact.identity())
    except (OSError, ValueError) as exc:
        raise _python_required(series, cache, row, str(exc)) from exc
    return f"pinned Python {artifact.version} archive {source}"


def _provision_python(root, package):
    if _managed_python(root, package) is not None:
        return
    series = pack_launch.PACKS[package].python_series[0]
    cache = _plain(root, _RUNTIME_CACHE)
    result = python_install.run(root, [series], all_supported=False, offline=True,
                                cache=cache, preview=False, yes=True)
    if result["exit_code"]:
        row = result["plan"][0]
        detail = result.get("detail") or row["status"]
        raise _python_required(series, cache, row, detail)


def _read_archive(source, package, release):
    with source.open("rb") as stream:
        raw = stream.read(release.artifact[1] + 1)
    members = _archive_members(raw, release)
    _require(members.keys() == {_wheel_name(package, release), "runtime.lock"} and not members["runtime.lock"]
             and release.compatibility[1] == _EMPTY_SHA, "unsupported Lite pack archive or runtime.lock")
    return members


def _layout(package, manifest, op_id):
    paths = pack_apply._layout(package, "install", manifest, op_id)
    return paths | {"venv_rel": pack_launch.venv_relative(paths["slot_rel"], f"gen-{manifest}"),
                    "receipt_rel": paths["slot_rel"] + "/state/ownership.json"}


def _receipt(owner, data):
    return pack_apply._wire({"installation_id": owner, "package_id": data["package"], "slot_rel": data["slot_rel"]})


def _transition(owner, data):
    before = data["before"]
    row = None
    if before is None:
        after = {"fixture_only": False, "schema_version": "1.0", "installation_id": owner,
                 "revision": 0, "entries": []}
    else:
        raw = before.encode("utf-8")
        row = _registry_entries(owner, raw).get(data["package"])
        _require(row is None or (row["state"] == "DATA_RETAINED" and row["profile"] == data["profile"]),
                 "package already has a registry entry")
        after = decode_metadata(raw)
    _require(data.get("retained", False) is (row is not None), "pack install retention differs from the registry")
    digest = data["manifest_sha256"]
    installed = {"state": "INSTALLED", "active_generation": f"gen-{digest}", "release_manifest_sha256": digest}
    if row is None:
        after["entries"].append({"package_id": data["package"], "profile": "lite", "slot_rel": data["slot_rel"],
                                 "previous_generation": None, "runtime_binding_ids": [],
                                 "ownership_receipt_sha256": sha256(_receipt(owner, data).encode("ascii")).hexdigest(),
                                 **installed})
    else:
        next(entry for entry in after["entries"] if entry["package_id"] == data["package"]).update(installed)
    after["revision"] += 1
    wire = pack_apply._wire(after)
    _registry_entries(owner, wire.encode("ascii"))
    return wire


def _unlink_exact(path, text):
    if pack_apply._exists(path):
        raw = text.encode("ascii")
        _require(_ordinary(path) and path.stat().st_size == len(raw) and path.read_bytes() == raw,
                 f"pack file changed during installation: {path}")
        path.unlink()


def _steps(root, owner, prepared=None):
    def stage(ctx):
        release = prepared["release"]
        pack_apply._stage_generation(root, ctx.data, release, prepared["members"])

    def unstage(ctx):
        # Older install journals could leave a cache temporary file during staging.
        _plain(root, f"{ARTIFACT_CACHE}/.{ctx.op_id}.tmp").unlink(missing_ok=True)
        pack_apply._unstage_generation(root, ctx.data)
        if ctx.data["new_slot"]:
            slot = ctx.data["slot_rel"]
            for relative in ("app/staging", "app/generations", "app/venvs", "app", "state", ""):
                try:
                    _plain(root, f"{slot}/{relative}").rmdir()
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    if exc.errno != ENOTEMPTY:
                        raise

    def build(ctx):
        build_venv(root, ctx.data["package"], prepared["release"], prepared["interpreter"], ctx.data["slot_rel"])

    def unbuild(ctx):
        pack_apply._remove_tree(root, ctx.data["venv_rel"])

    def receipt(ctx):
        package = ctx.data["package"]
        if not ctx.data.get("retained"):
            env_manifest._atomic_write_text(_plain(root, ctx.data["receipt_rel"]), _receipt(owner, ctx.data))
        if ctx.data["new_shim"]:
            env_manifest._atomic_write_text(_plain(root.parent, pack_launch.shim_path(package)),
                                            pack_launch.shim_text(package))

    def unreceipt(ctx):
        package = ctx.data["package"]
        if ctx.data["new_shim"]:
            _unlink_exact(_plain(root.parent, pack_launch.shim_path(package)), pack_launch.shim_text(package))
        if not ctx.data.get("retained"):
            _unlink_exact(_plain(root, ctx.data["receipt_rel"]), _receipt(owner, ctx.data))

    def publish(ctx):
        pack_apply._reconcile(root, ctx.data["before"], ctx.data["after"])

    def unpublish(ctx):
        pack_apply._reconcile(root, ctx.data["before"], ctx.data["after"], undo=True)

    return [env_ops.Step(pack_apply.STAGE, stage, undo=unstage), env_ops.Step(BUILD, build, undo=unbuild),
            env_ops.Step(RECEIPT, receipt, undo=unreceipt), env_ops.Step(pack_apply.PUBLISH, publish, undo=unpublish)]


def recovery_steps(root, active):
    data = active["data"]
    package, manifest, op_id = data.get("package"), data.get("manifest_sha256"), active["op_id"]
    _require(package in pack_launch.PACKS and _matches(_SHA256, manifest) and _matches(_OP_ID, op_id)
             and data.get("action") == "install" and data.get("profile") == "lite",
             "invalid pack install recovery identity")
    _require(all(data.get(key) == value for key, value in _layout(package, manifest, op_id).items())
             and data["reuse"] is False and type(data["new_slot"]) is bool and type(data["new_shim"]) is bool
             and (data["before"] is None or type(data["before"]) is str), "invalid pack install recovery paths")
    owner = python_registry._installation(root)
    _require(data["after"] == _transition(owner, data), "pack install registry images differ")
    if data.get("retained"):
        _require(not data["new_slot"], "retained pack install claims a new slot")
        _verify_owner(root, owner, _registry_entries(owner, data["before"].encode("utf-8"))[package])
    return _steps(root, owner)


def _destination(root, package, release, op_id, *, retained):
    data = _layout(package, release.manifest_sha256, op_id)
    slot = _plain(root, data["slot_rel"])
    new_slot = not pack_apply._exists(slot)
    _require(new_slot or _ordinary_directory(slot), "pack slot is occupied by a non-directory")
    vacant = ("staging_rel", "generation_rel", "venv_rel")
    for key in vacant if retained else (*vacant, "receipt_rel"):
        _require(not pack_apply._exists(_plain(root, data[key])), f"pack destination exists: {data[key]}")
    pack_apply._check_space(root, data, release)
    shim_rel = pack_launch.shim_path(package)
    shim = _plain(root.parent, shim_rel)
    new_shim = not pack_apply._exists(shim)
    text = pack_launch.shim_text(package).encode("ascii")
    _require(new_shim or read_metadata(root.parent, shim_rel, len(text)) == text, f"pack shim exists: {shim_rel}")
    return data | {"new_slot": new_slot, "new_shim": new_shim}


def install(root, package, source=None, *, dry_run, yes, confirm, verify_only=False, offline=False, crash_after=None):
    source = validate_artifact_source(root, source)
    journal = _idle(root)
    catalog = verify_shipped_catalog(root, now=datetime.now(timezone.utc))
    reference = catalog.candidates.get((package, "lite"))
    _require(reference is not None, f"no approved Lite release for {package}")
    release = _release(root, reference)
    label = f"{package} {release.version}"
    if verify_only:
        _require(source is not None, "--verify-only requires --from PATH")
        _read_archive(source, package, release)
        return {"exit_code": 0, "detail": f"Verified {label} from {source}"}
    before = _registry_bytes(root)
    owner = python_registry._installation(root)
    row = _registry_entries(owner, before, catalog).get(package) if before is not None else None
    if row:
        _verify_owner(root, owner, row)
        _require(row["state"] in ("INSTALLED", "DATA_RETAINED") and row["profile"] == "lite",
                 f"{package} has existing pack state ({row['profile']}, {row['state']})")
        if row["state"] == "INSTALLED":
            if row["release_manifest_sha256"] != release.manifest_sha256:
                installed = _release(root, _installed_reference(row, catalog))
                if _compatible_patch(installed, release):
                    raise ValueError(f"{package} is already installed. Run engram update to apply the compatible patch.")
                raise ValueError(_migration_finding(package, row["profile"], installed, release).display())
            _require(journal == _idle(root) and before == _registry_bytes(root), "pack state changed during inspection")
            return {"exit_code": 0, "detail": f"{label} is already installed."}

    python = _python_prerequisite(root, package)
    retained = row is not None
    op_id = env_ops.new_op_id(KIND)
    _destination(root, package, release, op_id, retained=retained)
    try:
        cached, _ = cached_artifact(root, release)
    except (OSError, ValueError) as exc:
        if source is not None:
            _read_archive(source, package, release)
            detail = f"{label} from {source}"
        else:
            _require(not offline, f"{exc} (offline mode, use --from PATH to supply the approved ZIP).")
            _require(release.source_url is not None, f"{exc} (use --from PATH to supply the approved ZIP).")
            detail = f"{label} and download {release.artifact[1]} bytes from {release.source_url}"
    else:
        detail = f"{label} from {cached}"
    if dry_run:
        return {"exit_code": 0, "detail": f"Would install {detail} using {python}"}
    if not yes and not confirm(detail):
        return {"exit_code": 10, "detail": "Pack install declined. Use --yes for non-interactive installs."}
    archive = ensure_artifact(root, release, source=source, offline=offline)
    _provision_python(root, package)
    prepared = {}

    def prepare():
        _require(catalog == verify_shipped_catalog(root, now=datetime.now(timezone.utc)),
                 "shipped catalog changed; review a fresh install plan")
        _require(before == _registry_bytes(root) and owner == python_registry._installation(root),
                 "pack registry changed; review a fresh install plan")
        if retained:
            _verify_owner(root, owner, row)
        approved = _release(root, reference)
        members = _read_archive(_plain(root, archive.relative_to(root).as_posix()), package, approved)
        interpreter = _managed_python(root, package)
        _require(interpreter is not None, "compatible managed Python is missing")
        data = _destination(root, package, approved, op_id, retained=retained) | {
            "action": "install", "package": package, "profile": "lite", "manifest_sha256": approved.manifest_sha256,
            "before": before.decode("utf-8") if before is not None else None, "reuse": False, "retained": retained}
        data["after"] = _transition(owner, data)
        prepared.update(release=approved, members=members, interpreter=interpreter)
        return data

    result = env_ops.execute(root, KIND, _steps(root, owner, prepared), op_id=op_id,
                             prepare=prepare, crash_after=crash_after)
    if result["phase"] == "COMMITTED":
        result["detail"] = f"Installed {label}"
    elif result.get("failed_step"):
        result["detail"] = f"{result['failed_step']}: {result['detail']}"
    return result
