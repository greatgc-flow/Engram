import hashlib
import json
import ntpath
import os
import re
import shutil
import tempfile
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path
from typing import Callable

from core.baseline_packages import BASELINE_PACKAGES
from core.bootstrap_pip import GET_PIP_SHA256
from core import backups, env_manifest, env_ops, provisioner, venv_manager, venv_repair

Runner = Callable[[list[str], float], tuple[int, str]]
Downloader = Callable[[str, Path], None]


@contextmanager
def _verified_bootstrap(script: Path, offline: bool, downloader: Downloader):
    """Keep nonempty operator files intact and run only the reviewed PyPA script."""
    preserve = script.is_file() and script.stat().st_size > 0
    if preserve and provisioner._hash_file(script, "sha256") == GET_PIP_SHA256:
        yield script
        return
    if offline:
        if preserve:
            raise RuntimeError("Bootstrap checksum mismatch. Supply the reviewed get-pip.py before retrying offline.")
        raise RuntimeError("Offline bootstrap missing. Restore get-pip.py in data/setup-files.")
    with tempfile.TemporaryDirectory(dir=script.parent) as folder:
        candidate = Path(folder) / script.name
        try:
            downloader("https://bootstrap.pypa.io/get-pip.py", candidate)
            if provisioner._hash_file(candidate, "sha256") != GET_PIP_SHA256:
                raise RuntimeError("Bootstrap checksum mismatch. Review the PyPA get-pip.py release.")
            if not preserve:
                candidate.replace(script)
        except OSError as exc:
            raise RuntimeError("Bootstrap download failed. Check access to bootstrap.pypa.io.") from exc
        yield candidate if preserve else script


def failure_reason(value) -> str:
    text = venv_manager.sanitize_url(" ".join(str(value).split()))
    text = text.encode("ascii", "backslashreplace").decode()
    return text[:237] + "..." if len(text) > 240 else text


def _dependency_output(output: str) -> str:
    output = re.sub(r"\x1b\].*?(?:\x07|\x1b\\)", "", str(output), flags=re.DOTALL)
    output = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", output)
    return "".join(char for char in output if char.isprintable() or char in "\r\n\t")


def dependency_failure_kind(output: str) -> str:
    """Advisory only: require one explicit pip diagnostic category, never guess."""
    patterns = {
        "no_wheel_for_target": (
            r"^ERROR: (?:No matching distribution found for |"
            r"Could not find a version that satisfies the requirement )\S.*"),
        "requires_different_python": (
            r"^ERROR: Package .+ requires a different Python:.+|"
            r"^ERROR: Ignored the following versions that require a different python version:|"
            r"^ERROR: Packages require a different Python\."),
        "dependency_conflict": (
            r"^ERROR: Cannot install .+ because these package versions "
            r"have conflicting dependencies\.?$|^The conflict is caused by:$"),
        "network_or_index": (
            r"^(?:WARNING: Retrying .*(?:connection broken|ProxyError|SSLError)|"
            r"(?:ERROR: )?Could not fetch URL .+|"
            r"ERROR: (?:(?:ConnectionError|ProxyError|SSLError)(?:\(|:)|"
            r"[45]\d\d (?:Client|Server) Error\b))"),
        "resolver_failure": r"^ERROR: ResolutionTooDeep\b",
    }
    output = "\n".join(" ".join(line.split()) for line in _dependency_output(output).splitlines())
    kinds = [kind for kind, pattern in patterns.items()
             if re.search(pattern, output, re.IGNORECASE | re.MULTILINE)]
    return kinds[0] if len(kinds) == 1 else "unknown"


def dependency_failure_reason(output: str) -> str:
    """Keep the offending requirement without exposing a whole pip transcript."""
    reason = "no compatible dependency set"
    output = _dependency_output(output)
    lines = [" ".join(line.split()) for line in output.splitlines()]
    detail = ""
    for pattern in (
        r"No matching distribution found for .+",
        r"Could not find a version that satisfies the requirement .+",
        r"Package .+ requires a different Python:.+",
    ):
        match = next((match for line in lines
                      if (match := re.search(pattern, line, re.IGNORECASE))), None)
        if match:
            detail = re.split(r" \(from versions:", match.group(),
                              maxsplit=1, flags=re.IGNORECASE)[0]
            break
    if not detail:
        for index, line in enumerate(lines):
            if line.lower() == "the conflict is caused by:":
                causes = []
                for cause in lines[index + 1:]:
                    if not cause or cause.lower().startswith(("error:", "to fix")):
                        break
                    causes.append(cause)
                    if len(causes) == 3:
                        break
                detail = "; ".join(causes)
                break
    if not detail:
        match = re.search(r"Cannot install [^\n]+ because these package versions "
                          r"have conflicting dependencies\.?", output, re.IGNORECASE)
        detail = match.group() if match else ""
    if not detail:
        return reason
    # Sanitize each URL before truncation; query/fragment values are not useful
    # for diagnosing a requirement and may contain private index credentials.
    detail = re.sub(r"[a-zA-Z][a-zA-Z0-9+.-]*://[^\s<>'\"]+",
                    lambda match: venv_manager.sanitize_url(match.group()).split("?", 1)[0]
                    .split("#", 1)[0], detail)
    return failure_reason(f"{reason}: {detail}")


def _pip_sources(offline: bool, wheelhouse: Path | None) -> list[str]:
    if not offline:
        return []
    options = ["--no-index"]
    if wheelhouse is not None and wheelhouse.is_dir():
        options.extend(["--find-links", str(wheelhouse)])
    return options


_OFFLINE_BUILD_HINT = (
    "offline build dependencies unavailable. Check build-system.requires in pyproject.toml "
    "and the local wheelhouse"
)


def preflight_restore(executable: Path, snapshot: dict, *, runner: Runner,
                      offline=False, parent: Path | None = None, wheelhouse: Path | None = None) -> None:
    """Resolve on the target interpreter, with isolated editable metadata builds.

    A fresh disposable venv prevents the old environment's backends or installed
    dependencies from satisfying requirements accidentally. Pip discovers both
    declared and backend-provided build requirements using its normal isolation.
    """
    plan = venv_repair.restore_packages_step_data(snapshot)
    with tempfile.TemporaryDirectory(prefix="restore-preflight-", dir=parent) as work:
        work = Path(work)
        probe = work / "venv"
        create = [str(executable), "-m", "virtualenv"]
        if offline:
            create += ["--no-download", "--no-periodic-update"]
        rc, output = runner(create + [str(probe)], 60.0)
        if rc:
            raise RuntimeError("required artifacts unavailable offline" if offline
                               else "staged virtualenv unavailable: " + failure_reason(output))
        probe_python = probe / "Scripts" / "python.exe"
        if not probe_python.is_file():
            raise RuntimeError("required artifacts unavailable offline" if offline
                               else "staged virtualenv interpreter missing")
        constraints = work / "constraints.txt"
        constraints.write_text(plan["constraints_text"], encoding="utf-8")
        command = [str(probe_python), "-m", "pip", "install",
                   "--dry-run", "--ignore-installed", f"--constraint={constraints}"]
        command.extend(_pip_sources(offline, wheelhouse))
        command += baseline_install_specs(snapshot) + plan["t2"]
        for source in plan["t3"]:
            command += ["-e", source]
        rc, output = runner(command, 300.0)
        if rc:
            lower = output.lower()
            if offline:
                reason = "required artifacts unavailable offline"
                if "when installing build dependencies" in lower:
                    reason = _OFFLINE_BUILD_HINT
            elif any(token in lower for token in (
                    "backendunavailable", "cannot import", "build dependencies",
                    "get_requires_for_build_editable", "get_requires_for_build_wheel")):
                reason = "editable build backend unavailable"
            elif any(token in lower for token in (
                    "resolutionimpossible", "conflicting dependencies",
                    "no matching distribution", "different python")):
                reason = dependency_failure_reason(output)
            else:
                reason = "pip resolver failed: " + failure_reason(output or f"exit {rc}")
            raise RuntimeError(reason)


def baseline_install_specs(snapshot: dict) -> list[str]:
    """The T1 restore requirements, including pinned baseline and missing specs."""
    baseline = list(venv_repair.restore_packages_step_data(snapshot)["t1"])
    names = {re.split(r"[<>=!~\[]", spec, maxsplit=1)[0].lower() for spec in baseline}
    for spec, _ in sorted(BASELINE_PACKAGES):
        name = re.split(r"[<>=!~\[]", spec, maxsplit=1)[0].lower()
        if name not in names:
            baseline.append(spec)
    return baseline


def classify_change(installed: str | None, target: str) -> str:
    if not installed:
        return "fresh"
    if installed == target:
        return "same"
    iv = [int(x) for x in installed.split(".")]
    tv = [int(x) for x in target.split(".")]
    if tv < iv:
        return "downgrade"
    if tv[0] > iv[0]:
        return "major"
    if tv[1] > iv[1]:
        return "minor"
    return "patch"


def cache_paths(sys_dir: Path | str, version: str) -> tuple[Path, Path]:
    directory = Path(sys_dir) / "data" / "setup-files"
    archive = directory / f"python-{version}-embed-amd64.zip"
    return archive, Path(str(archive) + ".sha256")


def allocate_paths(
    sys_dir: Path | str, op_id: str, now: Callable[[], str]
) -> dict[str, Path]:
    root = backups.backups_root(Path(sys_dir))
    stamp = now().replace("-", "").replace(":", "")
    token = hashlib.sha256(str(op_id).encode("utf-8")).hexdigest()[:16]
    prefix = f"{stamp}-{token}"
    return {
        "python_backup": root / "python" / f"{prefix}-python-update",
        "venv_backup": root / "venv" / f"{prefix}-broken-venv",
        "freeze_backup": root / "venv-freeze" / f"{prefix}-venv-snapshot",
        "venv_failed_backup": root / "venv" / f"{prefix}-failed-rebuild",
        "venv_interp_backup": root / "venv-interp" / f"{prefix}-venv-refresh",
    }


def default_holders(
    paths: list[Path], runner: Runner = venv_manager.default_runner
) -> list[dict]:
    command = [
        "powershell",
        "-NoProfile",
        "-Command",
        "Get-CimInstance Win32_Process | "
        "Select-Object ProcessId,ExecutablePath | ConvertTo-Json -Compress",
    ]
    try:
        rc, output = runner(command, 10.0)
        if rc != 0 or not output.strip():
            return []
        processes = json.loads(output)
        if not isinstance(processes, list):
            processes = [processes]
        roots = [ntpath.normcase(str(path.resolve())) for path in paths]
        held = []
        for process in processes:
            executable = process.get("ExecutablePath")
            if not executable:
                continue
            normalized = ntpath.normcase(executable)
            for root in roots:
                prefix = root if root.endswith("\\") else root + "\\"
                if normalized == root or normalized.startswith(prefix):
                    held.append({
                        "pid": process.get("ProcessId"),
                        "exe": executable,
                    })
                    break
        return held
    except Exception:
        return []


def new_pin_text(
    runtimes_text: str, version: str, url: str, sha256: str | None
) -> str:
    in_python = False
    output = []
    for line in runtimes_text.splitlines(keepends=True):
        if re.search(r'"python"\s*:\s*\{', line):
            in_python = True
        elif in_python and (
            re.search(r"^\s*\},?\s*$", line)
            or re.search(r'"(nodejs|git|vscode|pwsh)"\s*:\s*\{', line)
        ):
            in_python = False

        if in_python:
            if re.search(r'"version"\s*:', line):
                line = re.sub(
                    r'("version"\s*:\s*)"[^"]*"',
                    lambda match: match.group(1) + json.dumps(version),
                    line,
                )
            elif re.search(r'"url"\s*:', line):
                line = re.sub(
                    r'("url"\s*:\s*)"[^"]*"',
                    lambda match: match.group(1) + json.dumps(url),
                    line,
                )
            elif re.search(r'"sha256"\s*:', line):
                if sha256:
                    line = re.sub(
                        r'("sha256"\s*:\s*)"[^"]*"',
                        lambda match: match.group(1) + json.dumps(sha256),
                        line,
                    )
                else:
                    line = re.sub(
                        r'\s*"sha256"\s*:\s*"[^"]*",?\r?\n?', "", line
                    )
                    if not line.strip():
                        # Removing a final property also removes its preceding comma.
                        if output:
                            output[-1] = re.sub(
                                r",([ \t]*\r?\n)$", r"\1", output[-1]
                            )
                        continue
        output.append(line)
    return "".join(output)


def plan_python_update(
    sys_dir: Path | str,
    target_version: str,
    *,
    url: str,
    sha256: str | None = None,
    allow_downgrade=False,
    allow_major=False,
    offline=False,
    force=False,
    downloader: Downloader = lambda u, d: provisioner._secure_download(u, d),
    runner: Runner = venv_manager.default_runner,
    free_space: Callable[[Path], int] = lambda p: shutil.disk_usage(p).free,
    holders: Callable[[list[Path]], list[dict]] = default_holders,
    rename: Callable[[str, str], None] = os.replace,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], str] = env_ops.utc_now,
    venv_policy: str = "auto",
    installed: str | None = None,
    had_venv: bool | None = None,
) -> list[env_ops.Step]:
    sys_dir = Path(sys_dir)
    wheelhouse = sys_dir / "data/cache/wheelhouse"
    env_dir = sys_dir / "env"
    py_dir = env_dir / "python"
    new_dir = env_dir / "python.new"
    venv_dir = env_dir / "venv"

    # A rebuilt plan must describe the original environment.
    active = env_ops.active_journal(sys_dir)
    saved = (active or {}).get("data", {}).get("python_update", {})
    if saved.get("target_version") != target_version:
        saved = {}

    if installed is None:
        if "installed" in saved:
            installed = saved["installed"]
        elif (py_dir / "python.exe").exists():
            rc, output = runner([str(py_dir / "python.exe"), "--version"], 10.0)
            match = re.search(r"(\d+\.\d+\.\d+)", output)
            if rc == 0 and match:
                installed = match.group(1)

    if had_venv is None:
        had_venv = saved.get("had_venv", venv_dir.exists())

    change = classify_change(installed, target_version)
    if change == "downgrade" and not allow_downgrade and not force:
        raise ValueError("downgrade blocked without flag")
    if change == "major" and not allow_major and not force:
        raise ValueError("major upgrade blocked without flag")
    if change == "same" and not force:
        return []

    rebuild = venv_policy != "keep" and (
        change in ("minor", "major") or venv_policy == "rebuild"
    )
    refresh = not rebuild and venv_policy != "keep" and change == "patch"
    venv_backup_key = "venv_backup" if rebuild else "venv_interp_backup"
    venv_backup_kind = "venv" if rebuild else "venv-interp"

    def robust_rename(source, destination):
        for attempt in range(5):
            try:
                rename(str(source), str(destination))
                return
            except OSError:
                if attempt == 4:
                    raise
                sleep(0.1 * (2 ** attempt))

    def workspace(ctx):
        token = hashlib.sha256(str(ctx.op_id).encode("utf-8")).hexdigest()
        return sys_dir / "data" / "temp" / "env-op" / token / "python-update"

    def destination(ctx, key):
        # Normal engine execution supplies journaled allocations. The fallback
        # also supports callers invoking an individual public Step directly.
        if key not in ctx.paths:
            allocated = allocate_paths(sys_dir, ctx.op_id, now)
            for name, path in allocated.items():
                ctx.paths.setdefault(name, path)
        return Path(ctx.paths[key])

    def write_text(path, text):
        env_manifest._atomic_write_text(
            path, text, replace=robust_rename, sleep=sleep
        )

    def absence_receipt(ctx, key):
        return workspace(ctx) / f"{key}.absent"

    def backup_ref(ctx, key, kind):
        dest = destination(ctx, key)
        meta = backups._read_meta(dest)
        if meta is None:
            if (dest / backups.MARKER).exists() or (dest / backups.PAYLOAD).exists():
                raise RuntimeError(f"unreadable backup ownership: {dest}")
            return None
        if meta.get("op_id") != ctx.op_id or meta.get("kind") != kind:
            raise RuntimeError(f"backup belongs to another operation: {dest}")
        return backups.BackupRef(kind, dest, meta)

    def preserve_dir(ctx, source, kind, label, *, dest=None):
        source = Path(source)
        if not source.exists():
            return None
        if not source.is_dir():
            raise RuntimeError(f"expected a directory to preserve: {source}")

        if dest is not None:
            base = Path(dest)
            dest = base
            suffix = 1
            while dest.exists():
                meta = backups._read_meta(dest)
                reusable = (
                    not (dest / backups.PAYLOAD).exists()
                    and (
                        (
                            meta is not None
                            and meta.get("op_id") == ctx.op_id
                            and meta.get("kind") == kind
                            and meta.get("state") == "pending"
                            and meta.get("source_path") == str(source)
                        )
                        or not any(dest.iterdir())
                    )
                )
                if reusable:
                    break
                suffix += 1
                dest = base.with_name(f"{base.name}-{suffix}")

        return backups.create(
            sys_dir,
            kind,
            source,
            reason=label.replace("-", " "),
            op_id=ctx.op_id,
            label=label,
            dest=dest,
            now=now(),
            rename=robust_rename,
            sleep=sleep,
        )

    def preserve_file(ctx, source):
        source = Path(source)
        if not source.exists():
            return
        box = workspace(ctx) / "preserved-file"
        if box.exists():
            preserve_dir(ctx, box, "state", "interrupted-file-preservation")
        box.mkdir(parents=True)
        robust_rename(source, box / source.name)
        preserve_dir(ctx, box, "state", "superseded-cache-file")

    def save_directory(ctx, source, key, kind, label):
        ref = backup_ref(ctx, key, kind)
        if ref is not None:
            if (ref.path / backups.PAYLOAD).is_dir():
                if backups.original_in_place(ref):
                    raise RuntimeError(f"backup move did not complete: {ref.path}")
                return
            if ref.meta.get("state") == "restored":
                raise RuntimeError(f"backup was already restored: {ref.path}")
        if absence_receipt(ctx, key).exists():
            return
        if not source.exists():
            write_text(absence_receipt(ctx, key), "absent\n")
            return
        backups.create(
            sys_dir,
            kind,
            source,
            reason=label.replace("-", " "),
            op_id=ctx.op_id,
            label=label,
            dest=destination(ctx, key),
            now=now(),
            rename=robust_rename,
            sleep=sleep,
        )

    def restore_directory(ctx, source, key, kind, *, failed_key=None):
        ref = backup_ref(ctx, key, kind)

        if ref is not None and backups.original_in_place(ref):
            return
        if ref is not None and (ref.path / backups.PAYLOAD).is_dir():
            if Path(ref.meta.get("source_path", "")) != source:
                raise RuntimeError(f"unexpected restore target in {ref.path}")
            if source.exists():
                if "source_identity" not in ref.meta:
                    raise RuntimeError(f"could not verify which directory is in place: {source}")
                preserve_dir(
                    ctx,
                    source,
                    "venv" if failed_key else kind,
                    "failed-rebuild" if failed_key else "failed-swap",
                    dest=destination(ctx, failed_key) if failed_key else None,
                )
            backups.restore(ref, rename=robust_rename, sleep=sleep)
            return

        if ref is not None and (ref.meta.get("state") != "restored" or not source.is_dir()):
            raise RuntimeError(f"original directory could not be verified: {source}")
        # No payload means either the forward move never happened, or an undo
        # already restored it. Neither case authorizes touching the live tree.
        # Only an explicit pre-mutation absence receipt permits removing a new
        # tree when there was no original to restore.
        if absence_receipt(ctx, key).exists() and source.exists():
            preserve_dir(
                ctx,
                source,
                "venv" if failed_key else kind,
                "failed-rebuild" if failed_key else "failed-swap",
                dest=destination(ctx, failed_key) if failed_key else None,
            )

    def check_version(executable, label):
        rc, output = runner([str(executable), "--version"], 10.0)
        if rc != 0:
            raise RuntimeError(f"{label} --version failed: {output}")
        match = re.search(r"(\d+\.\d+\.\d+)", output)
        if not match or match.group(1) != target_version:
            raise RuntimeError(
                f"{label} version mismatch: target={target_version}, got={output}"
            )

    def do_preflight(ctx):
        python_size = sum(
            path.stat().st_size for path in py_dir.rglob("*") if path.is_file()
        )
        venv_size = sum(
            path.stat().st_size for path in venv_dir.rglob("*") if path.is_file()
        )
        required = 2 * (python_size + venv_size) + (256 << 20)
        if free_space(sys_dir) < required:
            raise RuntimeError(f"Low disk space: need {required}")
        busy = holders([py_dir, venv_dir])
        if busy:
            pids = ", ".join(str(item["pid"]) for item in busy if str(item.get("pid", "")).isdigit())
            raise RuntimeError(f"Holders active: PID {pids or 'unknown'}. Close these processes and retry.")
        ctx.data["classification"] = change
        ctx.data["python_update"] = {
            "target_version": target_version,
            "installed": installed,
            "had_venv": bool(had_venv),
        }

    def do_download(ctx):
        archive, checksum = cache_paths(sys_dir, target_version)
        valid_cache = False
        if archive.is_file() and checksum.is_file():
            cached_hash = checksum.read_text().strip()
            valid_cache = (
                (not sha256 or cached_hash == sha256)
                and provisioner._hash_file(archive, "sha256") == cached_hash
            )
        if not sha256:
            print("[Warning] downloaded over HTTPS from python.org; no pinned SHA-256")
        if valid_cache:
            ctx.data["python_download_sha256"] = cached_hash
            print(f"[i] Python archive SHA-256: {cached_hash}")
            return
        if offline:
            raise RuntimeError("Offline mode but cache missing or invalid")

        archive.parent.mkdir(parents=True, exist_ok=True)
        partial = archive.with_suffix(".part")
        preserve_file(ctx, partial)
        try:
            downloader(url, partial)
            actual_hash = provisioner._hash_file(partial, "sha256")
            if sha256 and actual_hash != sha256:
                raise RuntimeError("Checksum mismatch")
        except Exception:
            preserve_file(ctx, partial)
            raise

        preserve_file(ctx, archive)
        preserve_file(ctx, checksum)
        robust_rename(partial, archive)
        write_text(checksum, actual_hash)
        ctx.data["python_download_sha256"] = actual_hash
        print(f"[i] Python archive SHA-256: {actual_hash}")

    def do_stage(ctx, *, prepare_only=False):
        work = workspace(ctx)
        owned = work / "stage-owned"
        ready = work / "stage-ready"
        staging = work / "stage"
        staged_python = staging / "python"

        if new_dir.exists():
            if owned.is_file() and ready.is_file():
                if ready.read_text().strip() == target_version:
                    return
            raise RuntimeError(f"unowned staging directory already exists: {new_dir}")

        if rebuild and not prepare_only and ctx.data.get("preflight_snapshot") is not None:
            check_version(staged_python / "python.exe", "Staged python")
            write_text(ready, f"{target_version}\n")
            env_dir.mkdir(parents=True, exist_ok=True)
            robust_rename(staged_python, new_dir)
            preserve_dir(ctx, staging, "state", "python-stage-residuals")
            return

        # Bootstrap in an isolated parent. Even runners that infer their package
        # prefix as executable.parent.parent cannot write into the live env.
        if staging.exists():
            preserve_dir(ctx, staging, "state", "interrupted-python-stage")
        write_text(owned, f"{target_version}\n")
        staged_python.mkdir(parents=True)

        archive, _ = cache_paths(sys_dir, target_version)
        with zipfile.ZipFile(archive, "r") as package:
            members = package.infolist()
            for member in members:
                name = member.filename.replace("\\", "/")
                if (
                    name.startswith("/")
                    or ":" in name
                    or ".." in name.split("/")
                ):
                    raise RuntimeError("zip-slip attempt")
            for member in members:
                package.extract(member, staged_python)

        for pth in staged_python.glob("python3*._pth"):
            text = pth.read_text()
            pth.write_text(text.replace("#import site", "import site"))

        executable = staged_python / "python.exe"
        pip_script = sys_dir / "data" / "setup-files" / "get-pip.py"
        if refresh or rebuild or pip_script.exists():
            with _verified_bootstrap(pip_script, offline, downloader) as verified:
                bootstrap = [str(executable), str(verified), "--no-warn-script-location"]
                bootstrap.extend(_pip_sources(offline, wheelhouse))
                rc, output = runner(bootstrap, 60.0)
            if rc != 0:
                raise RuntimeError(f"get-pip failed: {output}")
            command = [str(executable), "-m", "pip", "install"]
            command.extend(_pip_sources(offline, wheelhouse))
            rc, output = runner(command + ["virtualenv"], 60.0)
            if rc != 0:
                raise RuntimeError(f"virtualenv install failed: {output}")

        if refresh or rebuild:
            rc, _ = runner([str(executable), "-c", "import pip, virtualenv"], 30.0)
            if rc:
                raise RuntimeError("Staged Python cannot import pip or virtualenv. Check bootstrap files.")
        check_version(executable, "Staged python")
        if prepare_only:
            snapshot = venv_manager.build_snapshot(
                sys_dir, now=now(), python_version=installed
            )
            preflight_restore(executable, snapshot, runner=runner,
                              offline=offline, parent=work, wheelhouse=wheelhouse)
            ctx.data["preflight_snapshot"] = snapshot
            return
        write_text(ready, f"{target_version}\n")
        env_dir.mkdir(parents=True, exist_ok=True)
        robust_rename(staged_python, new_dir)
        preserve_dir(ctx, staging, "state", "python-stage-residuals")

    def do_restore_preflight(ctx):
        # --force waives planning readiness, never an actual restore failure.
        run_early_check(ctx, lambda c: do_stage(c, prepare_only=True))

    def run_early_check(ctx, action):
        try:
            action(ctx)
        except Exception as exc:
            reason = failure_reason(exc)
            if offline and reason != _OFFLINE_BUILD_HINT:
                reason = "required artifacts unavailable offline"
            message = (f"[Warning] Python minor update preflight failed: {reason}. "
                       "Managed Python and venv unchanged.")
            print(message)
            raise RuntimeError(message) from exc

    def do_early_download(ctx):
        run_early_check(ctx, do_download)

    def do_early_preflight(ctx):
        run_early_check(ctx, do_preflight)

    def undo_stage(ctx):
        if not (workspace(ctx) / "stage-owned").is_file():
            return
        preserve_dir(ctx, new_dir, "python", "staged-failed")
        preserve_dir(
            ctx, workspace(ctx) / "stage", "state", "interrupted-python-stage"
        )

    def read_snapshot(ctx):
        ref = backup_ref(ctx, "freeze_backup", "venv-freeze")
        if ref is None:
            raise RuntimeError("missing package snapshot for this operation")
        path = ref.path / backups.PAYLOAD / venv_manager.SNAPSHOT_FILENAME
        snapshot = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(snapshot, dict):
            raise RuntimeError(f"invalid package snapshot: {path}")
        return snapshot

    def do_snapshot(ctx):
        ref = backup_ref(ctx, "freeze_backup", "venv-freeze")
        if ref is not None and (ref.path / backups.PAYLOAD).exists():
            ctx.data["snapshot"] = read_snapshot(ctx)
            return

        scratch = workspace(ctx) / "freeze"
        if scratch.exists():
            preserve_dir(ctx, scratch, "state", "interrupted-package-snapshot")
        scratch.mkdir(parents=True)
        snapshot = venv_manager.build_snapshot(
            sys_dir, now=now(), python_version=installed
        )
        plan = venv_repair.restore_packages_step_data(snapshot)
        write_text(
            scratch / venv_manager.SNAPSHOT_FILENAME,
            json.dumps(snapshot, indent=2, ensure_ascii=False) + "\n",
        )
        write_text(scratch / "constraints.txt", plan["constraints_text"])
        backups.create(
            sys_dir,
            "venv-freeze",
            scratch,
            reason="python update package snapshot",
            op_id=ctx.op_id,
            label="venv-snapshot",
            dest=destination(ctx, "freeze_backup"),
            now=now(),
            rename=robust_rename,
            sleep=sleep,
        )
        ctx.data["snapshot"] = snapshot

    def undo_snapshot(ctx):
        preserve_dir(
            ctx,
            workspace(ctx) / "freeze",
            "state",
            "interrupted-package-snapshot",
        )

    def do_backup_venv(ctx):
        # Preserve the complete original even for a patch refresh. Virtualenv
        # may create files that an interpreter-only overlay cannot undo.
        save_directory(
            ctx,
            venv_dir,
            venv_backup_key,
            venv_backup_kind,
            "broken-venv" if rebuild else "pre-refresh",
        )
        if refresh:
            ref = backup_ref(ctx, venv_backup_key, venv_backup_kind)
            if ref is not None and (ref.path / backups.PAYLOAD).is_dir():
                payload = ref.path / backups.PAYLOAD
                ctx.data["old_interpreter_hashes"] = venv_manager.hash_files(
                    payload, venv_manager.interpreter_file_set(payload)
                )

    def undo_venv(ctx):
        restore_directory(
            ctx,
            venv_dir,
            venv_backup_key,
            venv_backup_kind,
            failed_key="venv_failed_backup",
        )

    def do_quarantine_python(ctx):
        save_directory(ctx, py_dir, "python_backup", "python", "old-python")

    def undo_quarantine_python(ctx):
        restore_directory(ctx, py_dir, "python_backup", "python")

    def do_swap(ctx):
        if not new_dir.exists():
            ref = backup_ref(ctx, "python_backup", "python")
            backed_up = ref is not None and (ref.path / backups.PAYLOAD).is_dir()
            originally_absent = absence_receipt(ctx, "python_backup").is_file()
            if py_dir.exists() and (backed_up or originally_absent):
                check_version(py_dir / "python.exe", "Swapped python")
                return
            raise RuntimeError("staged Python is missing")
        robust_rename(new_dir, py_dir)

    def undo_swap(ctx):
        if new_dir.exists() or not py_dir.exists():
            return
        ref = backup_ref(ctx, "python_backup", "python")
        backed_up = ref is not None and (ref.path / backups.PAYLOAD).is_dir()
        originally_absent = absence_receipt(ctx, "python_backup").is_file()
        if backed_up or originally_absent:
            robust_rename(py_dir, new_dir)

    def do_create_or_refresh(ctx):
        ref = backup_ref(ctx, venv_backup_key, venv_backup_kind)
        payload = ref.path / backups.PAYLOAD if ref is not None else None
        has_original = payload is not None and payload.is_dir()
        originally_absent = absence_receipt(ctx, venv_backup_key).is_file()

        if not has_original and not originally_absent:
            raise RuntimeError("venv backup has not completed")
        if refresh and originally_absent:
            return

        # A started-but-unrecorded creation may have left a partial tree.
        # Preserve it and retry from the immutable original.
        if venv_dir.exists():
            preserve_dir(
                ctx,
                venv_dir,
                "venv",
                "interrupted-venv-build",
                dest=destination(ctx, "venv_failed_backup"),
            )
        if refresh:
            shutil.copytree(payload, venv_dir)

        command = [str(py_dir / "python.exe"), "-m", "virtualenv"]
        if offline:
            command += ["--no-download", "--no-periodic-update"]
        if refresh:
            command.append("--no-seed")
        command.append(str(venv_dir))
        rc, output = runner(command, 60.0)
        if rc != 0:
            raise RuntimeError(f"venv creation failed: {output}")

    def do_restore_packages(ctx):
        snapshot = read_snapshot(ctx)
        plan = venv_repair.restore_packages_step_data(snapshot)
        executable = venv_dir / "Scripts" / "python.exe"
        if not executable.is_file():
            raise RuntimeError("package restore failed: venv interpreter missing")

        def install(arguments, timeout):
            command = [str(executable), "-m", "pip", "install"]
            constraints = destination(ctx, "freeze_backup") / backups.PAYLOAD / "constraints.txt"
            command.append(f"--constraint={constraints}")
            command.extend(_pip_sources(offline, wheelhouse))
            return runner(command + arguments, timeout)

        baseline = baseline_install_specs(snapshot)
        if baseline:
            rc, output = install(baseline, 120.0)
            if rc != 0:
                raise RuntimeError(f"T1 baseline install failed: {output}")

        if plan["t2"]:
            rc, output = install(plan["t2"], 300.0)
            if rc != 0:
                failures = []
                for package in plan["t2"]:
                    package_rc, package_output = install([package], 60.0)
                    if package_rc != 0:
                        failures.append(f"{package}: {package_output}")
                if failures:
                    raise RuntimeError(
                        "requested package restore failed: " + "; ".join(failures)
                    )

        for path in plan["t3"]:
            rc, output = install(
                [
                    "-e",
                    path,
                    "--force-reinstall",
                ],
                120.0,
            )
            if rc != 0:
                raise RuntimeError(f"editable package restore failed: {output}")
        ctx.data["skipped_editable"] = plan["skipped_editable"]
        if plan["skipped_editable"]:
            count = len(plan["skipped_editable"])
            print(f"[Warning] Skipped {count} editable install(s) with unavailable sources. "
                  "Restore the source folders and run python -m pip install -e . in each project.")

    def do_regenerate(ctx):
        result = venv_repair.regenerate_console_scripts(venv_dir, runner=runner)
        ctx.data["regenerated_scripts"] = result
        if result.get("error") or result.get("failed"):
            raise RuntimeError(f"console script regeneration failed: {result}")

    def do_record_hashes(ctx):
        ctx.data["new_interpreter_hashes"] = venv_manager.hash_files(
            venv_dir, venv_manager.interpreter_file_set(venv_dir)
        )

    def do_verify(ctx):
        check_version(py_dir / "python.exe", "Verify python")
        original = ctx.data.get("python_update", {})
        expected_venv = rebuild or original.get("had_venv", had_venv)
        if expected_venv and not venv_dir.is_dir():
            raise RuntimeError("Verify failed: venv missing")
        if not venv_dir.exists():
            return

        if rebuild or refresh:
            executable = venv_dir / "Scripts" / "python.exe"
            if not executable.is_file():
                raise RuntimeError("Verify failed: venv interpreter missing")
            check_version(executable, "Verify venv")

        if rebuild:
            venv_manager.verify_dependencies(executable, runner=runner)

        for finding in venv_manager.probe_venv(sys_dir, runner=runner):
            if finding.level == "error":
                raise RuntimeError(f"Venv verify failed: {finding.name}")
            if (
                rebuild
                and finding.name == "venv_imports"
                and finding.level != "ok"
            ):
                raise RuntimeError(
                    f"Venv verify failed: {finding.name}: {finding.detail}"
                )

    def do_write_pin(ctx):
        path = sys_dir / "runtimes.json"
        if path.exists():
            with open(path, "r", encoding="utf-8", newline="") as handle:
                text = handle.read()
            write_text(path, new_pin_text(text, target_version, url, sha256))

    def do_write_manifest(ctx):
        manifest = env_manifest.read_manifest(sys_dir).data or {}
        manifest["python"] = {"version": target_version}
        env_manifest.write_manifest(
            sys_dir, manifest, replace=robust_rename, sleep=sleep
        )

    def do_commit_snapshots(ctx):
        for ref in backups.scan(sys_dir).valid:
            if (
                ref.meta.get("op_id") == ctx.op_id
                and ref.meta.get("state") == "pending"
            ):
                backups.commit(ref, now=now())

    steps = [
        env_ops.Step("preflight", do_early_preflight if rebuild else do_preflight, group="A"),
        env_ops.Step("download-verify", do_early_download if rebuild else do_download, group="A"),
        env_ops.Step("stage", do_stage, undo=undo_stage, group="A"),
        env_ops.Step(
            "snapshot-packages", do_snapshot, undo=undo_snapshot, group="A"
        ),
    ]
    if rebuild:
        steps.insert(2, env_ops.Step("minor-restore-preflight", do_restore_preflight, group="A"))
    # Minor restore preflight must finish before any leftover is moved.
    # Persist candidates under the operation lock before the authoritative scan.
    if rebuild or refresh:
        index = next(i for i, step in enumerate(steps) if step.name == "snapshot-packages")
        steps[index:index] = venv_repair.plan_pip_leftover_quarantine(sys_dir)
    if rebuild or refresh:
        steps.append(env_ops.Step(
            "quarantine-venv" if rebuild else "backup-interpreter-files",
            do_backup_venv,
            undo=undo_venv,
            group="A",
        ))
    steps.extend([
        env_ops.Step(
            "quarantine-python",
            do_quarantine_python,
            undo=undo_quarantine_python,
            group="A",
        ),
        env_ops.Step("swap", do_swap, undo=undo_swap, group="A"),
    ])
    if rebuild:
        steps.extend([
            env_ops.Step(
                "create-venv", do_create_or_refresh, undo=undo_venv, group="A"
            ),
            env_ops.Step("restore-packages", do_restore_packages, group="A"),
            env_ops.Step("regenerate-console-scripts", do_regenerate, group="A"),
        ])
    elif refresh:
        steps.extend([
            env_ops.Step(
                "refresh-interpreter",
                do_create_or_refresh,
                undo=undo_venv,
                group="A",
            ),
            env_ops.Step("record-interpreter-hashes", do_record_hashes, group="A"),
        ])
    steps.extend([
        env_ops.Step("verify", do_verify, group="A"),
        env_ops.Step("write-pin", do_write_pin, group="B"),
        env_ops.Step("write-manifest", do_write_manifest, group="B"),
        env_ops.Step("record-snapshot-commit", do_commit_snapshots, group="B"),
    ])
    return steps


def handoff_path(sys_dir: Path | str) -> Path:
    """Dispatch handoff: runner Python, then whether the user confirmed."""
    return Path(sys_dir) / "data" / "state" / "env-op" / "handoff.txt"


def prepare_runner(
    sys_dir: Path | str,
    op_id: str,
    *,
    confirmed: bool,
    copytree=shutil.copytree,
) -> Path:
    """Copy the current interpreter outside both swap targets."""
    sys_dir = Path(sys_dir)
    source = sys_dir / "env" / "python"
    if not (source / "python.exe").is_file():
        raise FileNotFoundError(f"no interpreter to copy for the runner: {source}")

    runner_dir = sys_dir / "data" / "temp" / "env-op" / op_id / "runner"
    if runner_dir.exists():
        backups.create(
            sys_dir,
            "state",
            runner_dir,
            reason="preserve previous runner",
            op_id=op_id,
            label="previous-runner",
        )
    runner_dir.parent.mkdir(parents=True, exist_ok=True)
    copytree(source, runner_dir)

    executable = runner_dir / "python.exe"
    handoff = handoff_path(sys_dir)
    handoff.parent.mkdir(parents=True, exist_ok=True)
    # The path is stored RELATIVE to the sys dir (op ids are ASCII): dispatch.bat reads it with `set /p` under
    # whatever console code page is active, so an absolute path with non-ASCII characters (Korean install roots)
    # would be mis-decoded. Relative + ASCII has no encoding dependence at all.
    rel = executable.relative_to(sys_dir)
    if not str(rel).isascii():
        raise ValueError(f"runner path must be ASCII relative to the sys dir: {rel}")
    handoff.write_bytes((str(rel) + "\r\n" + ("1" if confirmed else "0") + "\r\n").encode("ascii"))
    return executable
