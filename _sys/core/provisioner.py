"""
provisioner.py - Binary installation for Portable Dev Environment.
All versions/URLs sourced from runtimes.json. No hardcoding.
"""
import datetime
import hashlib
import os
import re
import sys
import json
import shutil
import subprocess
import tarfile
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

_CORE_DIR = Path(__file__).resolve().parent
if str(_CORE_DIR) not in sys.path:
    sys.path.insert(0, str(_CORE_DIR))

from root import bootstrap_root_package, find_root  # noqa: E402

try:  # Support both ``core.provisioner`` and ``_sys.core.provisioner`` imports.
    from .baseline_packages import BASELINE_PACKAGES, runtime_pins
    from .network_tls import install_urllib_platform_trust
except ImportError:  # pragma: no cover - exercised by the bootstrap import path
    from baseline_packages import BASELINE_PACKAGES, runtime_pins
    from network_tls import install_urllib_platform_trust

install_urllib_platform_trust()

TOOL_CATALOG_FILENAME = "tool-catalog.v1.json"


def portable_python_exe(sys_dir: Path) -> Path:
    """Path to the portable (non-venv) Python interpreter shipped under env/."""
    return sys_dir / "env" / "python" / "python.exe"


def venv_python_exe(sys_dir: Path) -> Path:
    """Path to the project-local virtualenv's Python interpreter."""
    return sys_dir / "env" / "venv" / "Scripts" / "python.exe"


def vscode_exe(sys_dir: Path) -> Path:
    """Path to the portable VS Code executable shipped under env/vscode/."""
    return sys_dir / "env" / "vscode" / "Code.exe"


def npm_global_dir(sys_dir: Path) -> Path:
    """Path to the shared npm global-install directory under env/nodejs/."""
    return sys_dir / "env" / "nodejs" / "npm-global"


def native_install_dir(sys_dir: Path, name: str, kind: str) -> Path:
    return sys_dir / ("env" if kind == "runtime" else "tools") / name


def load_json_with_fallback(
    path: Path,
    *,
    default: Any = None,
    exceptions: tuple[type[BaseException], ...] = (Exception,),
    warn_label: str | None = None,
) -> Any:
    """Load JSON from `path`, returning `default` (a fresh {} if not
    given) if the file is missing or fails to parse.

    Shared implementation for the near-identical "check exists, try to
    parse, tolerate failure" pattern independently reimplemented across
    dispatcher.py, launcher.py, doctor.py, this module's own
    _load_tool_catalog/_load_deferred, registrar.py's _load_context_menu,
    updater.py's version-info ImportError fallback, and check_encoding.py's
    _load_governance -- which varied only in which exception types they
    caught and whether they printed a warning on failure. version_resolver's
    _load_cache also uses this as its base load (via the `exceptions=`
    param to match its narrower OSError/JSONDecodeError catch), layering
    its own isinstance(dict) validation on top -- that extra check is NOT
    something this generic helper does, so callers needing it must still
    validate the return value themselves. One call site has genuinely
    different semantics and is deliberately NOT migrated: provisioner.
    _load_runtimes (fails loudly by design, runtimes.json is required,
    not optional).
    """

    if default is None:
        default = {}
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except exceptions as e:
        if warn_label:
            print(f"[Warning] Failed to load {warn_label}: {e}", file=sys.stderr)
        return default


def resolve_declared_config(sys_dir: Path, filename: str) -> Path:
    """Resolve a configuration file path, falling back to sys_dir/defaults if missing."""
    live = sys_dir / filename
    if live.exists():
        return live
    fallback = sys_dir / "defaults" / filename
    if fallback.exists():
        return fallback
    return live


def _load_runtimes(sys_dir: Path) -> tuple[dict, dict, dict]:
    path = resolve_declared_config(sys_dir, "runtimes.json")
    if not path.exists():
        raise FileNotFoundError(f"[Error] runtimes.json not found at {path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"[Error] runtimes.json is not valid JSON: {exc}") from exc
    data = raw.get("runtimes", {})
    V = {
        "Python": data.get("python", {}).get("version", ""),
        "NodeJS": data.get("nodejs", {}).get("version", ""),
        "Git":    data.get("git",    {}).get("version", ""),
        "VSCode": data.get("vscode", {}).get("version", ""),
        "Pwsh":   data.get("pwsh",   {}).get("version", ""),
    }
    URLS = {
        "NodeJS": data.get("nodejs",  {}).get("url", ""),
        "Git":    data.get("git",     {}).get("url", ""),
        "VSCode": data.get("vscode",  {}).get("url", ""),
        "Pwsh":   data.get("pwsh",    {}).get("url", ""),
    }
    return V, URLS, raw.get("tools", {})


def _archive_member_target(dest: Path, member_name: str) -> Path:
    normalized = member_name.replace("\\", "/")
    if (
        not normalized
        or normalized.startswith("/")
        or re.match(r"^[A-Za-z]:", normalized)
    ):
        raise ValueError(f"unsafe archive member path: {member_name!r}")
    target = (dest / normalized).resolve()
    root = dest.resolve()
    if target != root and root not in target.parents:
        raise ValueError(f"archive member escapes extraction root: {member_name!r}")
    return target


def _validate_archive_members(archive_path: Path, dest: Path) -> None:
    if zipfile.is_zipfile(archive_path):
        with zipfile.ZipFile(archive_path) as archive:
            for member in archive.infolist():
                _archive_member_target(dest, member.filename)
                unix_mode = (member.external_attr >> 16) & 0o170000
                if unix_mode == 0o120000:
                    raise ValueError(
                        f"archive symlink is not allowed: {member.filename!r}"
                    )
        return
    if tarfile.is_tarfile(archive_path):
        with tarfile.open(archive_path) as archive:
            for member in archive.getmembers():
                _archive_member_target(dest, member.name)
                if member.issym() or member.islnk():
                    raise ValueError(
                        f"archive link is not allowed: {member.name!r}"
                    )
        return
    raise ValueError(f"unsupported or invalid archive: {archive_path.name}")


def _extract(zip_path: Path, dest: Path) -> None:
    print(f"  [i] Extracting {zip_path.name}...")
    _validate_archive_members(zip_path, dest)
    if zipfile.is_zipfile(zip_path):
        shutil.unpack_archive(str(zip_path), str(dest), format="zip")
    elif tarfile.is_tarfile(zip_path):
        shutil.unpack_archive(str(zip_path), str(dest), format="gztar" if str(zip_path).endswith("gz") else "tar")
    else:
        shutil.unpack_archive(str(zip_path), str(dest))
    print(f"  [OK] Extracted to {dest.name}")


def _load_tool_catalog(sys_dir: Path, *, read=None) -> dict:
    if read is None:
        return load_json_with_fallback(resolve_declared_config(sys_dir, TOOL_CATALOG_FILENAME))
    live = sys_dir / TOOL_CATALOG_FILENAME
    try:
        return read(live)
    except FileNotFoundError:
        return read(sys_dir / "defaults" / live.name)


def npm_peer_package(entry: dict) -> str | None:
    if entry.get("install", {}).get("mechanism") == "npm_peer":
        return entry.get("source", {}).get("discovery_id")
    return None


def read_install_receipt(path: Path, *, read=None) -> dict:
    receipt = json.loads(path.read_text(encoding="utf-8")) if read is None else read(path)
    if not isinstance(receipt, dict):
        raise ValueError("Malformed install receipt")
    return receipt


def install_receipt_status(receipt: dict, name: str, *, kind="tool", package=None) -> str:
    identity = receipt.get(kind)
    declared = receipt.get("declared_version")
    if not isinstance(identity, str) or not identity or not isinstance(declared, str) or not declared.strip():
        return "malformed"
    if package is not None and (not isinstance(receipt.get("url"), str)
                                or not re.fullmatch(r"[vV]?[0-9][0-9A-Za-z.+!_~-]{0,89}", declared)):
        return "malformed"
    if identity != name or (package is not None and receipt["url"] != f"npm:{package}"):
        return "conflicting"
    return "valid"


def _check_python_version(V: dict) -> None:
    running  = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    expected = V.get("Python", "")
    if expected and running != expected:
        print(f"  [!] Python version mismatch: running={running}, expected={expected}")
    else:
        print(f"  [OK] Python {running}")


def _install_extra(tool_name: str, extra: dict, dest_dir: Path, setup_dir: Path) -> None:
    url       = extra.get("url", "")
    kind      = extra.get("type", "zip")
    subfolder = extra.get("dest", "extra")
    extra_dir = dest_dir / subfolder
    if not url:
        return
    if kind == "zip":
        zp = setup_dir / f"{tool_name}-extra-{subfolder}.zip"
        declared_algo = None
        declared_hash = None
        for algo in ("sha3_256", "sha512", "sha256"):
            if extra.get(algo):
                declared_algo = algo
                declared_hash = extra[algo]
                break
        if not declared_hash:
            raise ValueError(
                f"{tool_name}/{subfolder}: a declared digest is required"
            )

        setup_dir.mkdir(parents=True, exist_ok=True)
        part_path = setup_dir / f"{zp.name}.{uuid.uuid4().hex}.part"
        extract_stage = setup_dir / f"{zp.stem}.{uuid.uuid4().hex}.extracting"
        print(f"  [i] Downloading {tool_name}/{subfolder}...")
        try:
            metadata = _secure_download(url, part_path) or {}
            actual_length = part_path.stat().st_size
            expected_length = (
                extra.get("expected_length")
                if extra.get("expected_length") is not None
                else metadata.get("expected_length")
            )
            if expected_length is not None and actual_length != int(expected_length):
                raise ValueError(
                    f"{tool_name}/{subfolder}: length mismatch "
                    f"(expected {expected_length}, got {actual_length})"
                )
            downloaded_hash = _hash_file(part_path, declared_algo)
            if downloaded_hash != declared_hash:
                raise ValueError(
                    f"{tool_name}/{subfolder}: checksum mismatch "
                    f"(expected {declared_hash}, got {downloaded_hash})"
                )
            os.replace(part_path, zp)
            print(f"  [OK] {zp.name} ({zp.stat().st_size / 1024**2:.1f} MB)")
            extract_stage.mkdir(parents=True, exist_ok=False)
            _extract(zp, extract_stage)
            extra_dir.mkdir(parents=True, exist_ok=True)
            shutil.copytree(extract_stage, extra_dir, dirs_exist_ok=True)
        finally:
            part_path.unlink(missing_ok=True)
            zp.unlink(missing_ok=True)
            shutil.rmtree(extract_stage, ignore_errors=True)
        print(f"  [OK] {tool_name}/{subfolder} ready")


def _default_sys_dir() -> Path:
    return find_root(__file__)


# ── D10: on-demand ensure-tool / ensure-peer-cli (auto-install/auto-update) ──
#
# `ensure_tool`/`ensure_peer_cli` are the ONLY mutating entry points. They are
# never called from `real_binary()` (check_cli_reality.py) — that resolver
# must stay a pure, non-mutating path resolver (PRO-19 / T15 invariant).

_LAZY_DRAINING = False

# Consecutive failed lazy drains for the same (peer_key, declared_version)
# before an npm_peer install stops being auto-retried (npm_install_failed).
MAX_NPM_INSTALL_RETRIES = 3


def _get_deferred_path(sys_dir: Path) -> Path:
    import state_paths
    return state_paths.deferred_retries(sys_dir)


def _load_deferred(sys_dir: Path) -> dict:
    return load_json_with_fallback(
        _get_deferred_path(sys_dir), exceptions=(OSError, json.JSONDecodeError)
    )


def _save_deferred(sys_dir: Path, data: dict) -> None:
    p = _get_deferred_path(sys_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _add_deferred(sys_dir: Path, name: str, kind: str) -> None:
    data = _load_deferred(sys_dir)
    data[f"{kind}:{name}"] = {"kind": kind, "name": name}
    _save_deferred(sys_dir, data)


def _remove_deferred(sys_dir: Path, name: str, kind: str) -> None:
    data = _load_deferred(sys_dir)
    key = f"{kind}:{name}"
    if key in data:
        del data[key]
        _save_deferred(sys_dir, data)


_ACTIVE_ONLY_FILTER: set[str] | None = None


def _drain_deferred_lazy(orch: dict | None, sys_dir: Path, skip_kind: str | None = None, skip_name: str | None = None) -> None:
    """Opportunistically retry deferred (file-locked) installs. Primary
    mechanism is `ensure-tool --retry-deferred`; this is the lazy fallback
    that fires on any subsequent ensure_tool/ensure_peer_cli call. There is
    NO session-start hook in this codebase (verified: _sys/hooks/ has none) -
    do not assume one. `skip_kind`/`skip_name` exclude the entry the CALLER
    is about to process directly anyway - draining it here too would attempt
    the same install twice in one call and double-count retry attempts."""
    global _LAZY_DRAINING
    if _LAZY_DRAINING:
        return
    _LAZY_DRAINING = True
    try:
        data = _load_deferred(sys_dir)
        if not data:
            return
        remaining = {}
        to_process = []
        catalog = None
        for key, val in data.items():
            kind = val.get("kind")
            name = val.get("name")
            if kind == skip_kind and name == skip_name:
                remaining[key] = val
                continue
            if _ACTIVE_ONLY_FILTER is not None:
                matched = False
                if name and name.lower() in _ACTIVE_ONLY_FILTER:
                    matched = True
                else:
                    if catalog is None:
                        catalog = _load_tool_catalog(sys_dir)
                    for tool in catalog.get("tools", []):
                        if isinstance(tool, dict) and tool.get("tool_id") == name:
                            aliases = [a.lower() for a in tool.get("aliases", [])]
                            if any(a in _ACTIVE_ONLY_FILTER for a in aliases):
                                matched = True
                                break
                if not matched:
                    remaining[key] = val
                    continue
            to_process.append(val)
        _save_deferred(sys_dir, remaining)
        for val in to_process:
            kind = val.get("kind")
            name = val.get("name")
            if kind == "tool":
                ensure_tool(name, orch, sys_dir)
            elif kind == "peer":
                ensure_peer_cli(name, orch, sys_dir)
            elif kind == "runtime":
                ensure_runtime(name, orch, sys_dir)
    finally:
        _LAZY_DRAINING = False


def _hash_file(path: Path, algo: str) -> str:
    h = hashlib.new(algo)
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _canon_hash(obj: dict) -> str:
    s = json.dumps(obj, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(s.encode("utf-8")).hexdigest()



# GitHub release assets 302 to a time-limited signed URL on GitHub's own
# release-asset CDN - a different host, but still GitHub's, not a third
# party. Narrow allowlist (exact source -> exact known targets only, not
# "any redirect is fine now") so a genuinely compromised/wrong mirror is
# still rejected. Both CDN hostnames observed in practice (varies by
# region/rollout); confirmed 2026-07-21 via direct redirect trace on
# github.com/BurntSushi/ripgrep, github.com/cli/cli, and
# github.com/JanDeDobbeleer/oh-my-posh release URLs.
_RELEASE_CDN_ALLOWLIST: dict[str, frozenset[str]] = {
    "github.com": frozenset({
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }),
    "update.code.visualstudio.com": frozenset({
        "vscode.download.prss.microsoft.com",
        "az764295.vo.msecnd.net",
    }),
}


class _SameHostRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Rejects cross-host redirects so a compromised/misconfigured mirror
    can't silently substitute a different origin mid-download - except a
    narrow allowlist for verified CDNs (see _RELEASE_CDN_ALLOWLIST)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        source, target = urlparse(req.full_url), urlparse(newurl)
        orig_host, new_host = source.netloc, target.netloc
        if orig_host == "downloads.sourceforge.net" or orig_host.endswith(".dl.sourceforge.net"):
            if not (source.scheme == target.scheme == "https"
                    and re.fullmatch(r"/project/exiftool/exiftool-[0-9]+[.][0-9]+_64[.]zip", source.path)
                    and target.path == source.path and not target.params
                    and re.fullmatch(r"[a-zA-Z0-9-]+[.]dl[.]sourceforge[.]net", new_host)):
                raise urllib.error.URLError("Unexpected ExifTool mirror or asset.")
        elif orig_host != new_host and new_host not in _RELEASE_CDN_ALLOWLIST.get(orig_host, frozenset()):
            raise urllib.error.URLError("Cross-host redirect rejected by governance gate.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _secure_download(url: str, dest_path: Path) -> dict:
    candidate_zip = os.environ.get("ENGRAM_UPDATE_CANDIDATE_ZIP")
    if candidate_zip and candidate_zip.strip():
        cand_path = Path(candidate_zip.strip()).resolve()
        try:
            if Path(url).resolve() == cand_path:
                url = cand_path.as_uri()
        except Exception:
            pass

    parsed = urlparse(url)
    if parsed.scheme == "file":
        if not candidate_zip or not candidate_zip.strip():
            raise urllib.error.URLError("Local file URLs only permitted when ENGRAM_UPDATE_CANDIDATE_ZIP is configured.")
        candidate_sha = os.environ.get("ENGRAM_UPDATE_CANDIDATE_SHA256", "").strip()
        if len(candidate_sha) != 64 or any(c not in "0123456789abcdefABCDEF" for c in candidate_sha):
            raise urllib.error.URLError("Local candidates require ENGRAM_UPDATE_CANDIDATE_SHA256.")
        if parsed.netloc not in ("", "localhost") or parsed.query or parsed.fragment:
            raise urllib.error.URLError("Invalid local candidate URL.")
        cand_path = Path(candidate_zip.strip()).resolve()
        file_path = Path(urllib.request.url2pathname(parsed.path)).resolve()
        if file_path != cand_path:
            raise urllib.error.URLError(f"File URL does not match ENGRAM_UPDATE_CANDIDATE_ZIP: {file_path} vs {cand_path}")

    opener = urllib.request.build_opener(_SameHostRedirectHandler())
    headers = {} if parsed.netloc == "downloads.sourceforge.net" else {"User-Agent": "Mozilla/5.0"}
    try:
        stream = opener.open(urllib.request.Request(url, headers=headers))
    except urllib.error.URLError as exc:
        # Retry only before opening the destination. Restart at the declared origin.
        if parsed.scheme != "https":
            raise
        if isinstance(exc, urllib.error.HTTPError):
            if exc.code not in (502, 503, 504) or (exc.headers and "Retry-After" in exc.headers):
                raise
            exc.close()
        elif not isinstance(exc.reason, ConnectionResetError):
            raise
        time.sleep(2)
        stream = opener.open(urllib.request.Request(url, headers=headers))
    with stream as response, open(dest_path, "wb") as f:
        shutil.copyfileobj(response, f)
        f.flush()
        os.fsync(f.fileno())
        length_header = response.headers.get("Content-Length")
    if parsed.scheme == "file":
        actual_hash = _hash_file(dest_path, "sha256")
        if actual_hash.lower() != candidate_sha.lower():
            raise ValueError(f"Checksum mismatch: expected {candidate_sha}, got {actual_hash}")
    try:
        expected_length = int(length_header) if length_header is not None else None
    except (TypeError, ValueError):
        expected_length = None
    return {
        "bytes_written": dest_path.stat().st_size,
        "expected_length": expected_length,
    }


def _launch_detached_powershell_helper(
    helper_script: Path, plan_file: Path, cwd: Path
) -> subprocess.Popen:
    """Launch a PowerShell helper script as a detached background process
    and return immediately without waiting for it.

    Shared by updater.py (core_update_helper.ps1) and uninstaller.py
    (uninstall_helper.ps1) -- both used to independently build the exact
    same argv shape and creation flags for handing off to an external
    PowerShell helper that outlives this process (e.g. to replace files
    this process itself has open, or to finish cleanup after this process
    exits)."""

    flags = (subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP) if sys.platform == "win32" else 0
    ps_exe = "powershell.exe" if sys.platform == "win32" else (shutil.which("powershell") or shutil.which("pwsh") or "powershell")
    return subprocess.Popen(
        [
            ps_exe,
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(helper_script),
            "-PlanPath",
            str(plan_file),
        ],
        cwd=str(cwd),
        creationflags=flags,
        close_fds=True,
    )


def _flatten_zip_extract(extract_root: Path, active_root: Path) -> None:
    """Copy every *.exe found anywhere under extract_root up to the flat
    active_root layout (mirrors _install_tools' existing rglob-flatten so
    nested-folder release zips don't break canary/real_binary lookups)."""
    for exe in extract_root.rglob("*.exe"):
        shutil.copy2(str(exe), str(active_root / exe.name))


def _resolve_canary_direct_binary(
    target: Path,
    argv: list[str],
    nodejs_dir: Path | None = None,
    run_env_path: str = "",
    sys_dir: Path | None = None,
) -> list[str] | None:
    """Resolve npm-published .cmd wrappers to direct binary execution.

    On Windows, invoking .cmd/.bat wrappers runs cmd.exe, which splits
    command lines at bare '&' characters and fails if cwd or PATH contains
    an '&'-laden directory. Bypassing the .cmd wrapper and executing the
    real underlying binary directly avoids cmd.exe entirely.
    """
    if not argv or sys.platform != "win32":
        return None

    exe_name = Path(argv[0]).name.lower()

    catalog = _load_tool_catalog(sys_dir) if sys_dir else {}
    if not catalog:
        catalog = _load_tool_catalog(_default_sys_dir())

    tool_entry: dict | None = None
    for tool in catalog.get("tools", []):
        install_cfg = tool.get("install", {})
        if install_cfg.get("bin", "").lower() == exe_name:
            tool_entry = tool
            break

    if not tool_entry:
        return None

    source_cfg = tool_entry.get("source", {})
    discovery_id = source_cfg.get("discovery_id")
    if not discovery_id:
        return None

    install_cfg = tool_entry.get("install", {})
    npm_entry_path = install_cfg.get("npm_entry_path") or tool_entry.get("npm_entry_path")
    candidate_rel_entries: list[Path] = []
    if npm_entry_path:
        candidate_rel_entries.append(Path("node_modules") / Path(discovery_id) / Path(npm_entry_path))
    else:
        bin_stem = Path(install_cfg.get("bin", exe_name)).stem
        candidate_rel_entries.append(Path("node_modules") / Path(discovery_id) / "bin" / f"{bin_stem}.exe")
        candidate_rel_entries.append(Path("node_modules") / Path(discovery_id) / "bin" / f"{bin_stem}.js")

    cand_path: Path | None = None
    if target.is_file():
        cand_path = target
    elif Path(argv[0]).is_file():
        cand_path = Path(argv[0])
    else:
        for p in run_env_path.split(os.pathsep):
            if not p:
                continue
            cand = Path(p) / argv[0]
            try:
                if cand.is_file():
                    cand_path = cand
                    break
            except OSError:
                continue

    if cand_path is None:
        return None

    cmd_dir = cand_path.parent

    for rel_entry in candidate_rel_entries:
        entry_file = cmd_dir / rel_entry
        if not entry_file.exists():
            try:
                entry_file = cand_path.resolve().parent / rel_entry
            except Exception:
                pass

        if entry_file.suffix.lower() == ".exe" and entry_file.exists():
            return [str(entry_file)] + list(argv[1:])

        if entry_file.suffix.lower() == ".js":
            node_exe: Path | None = None
            if nodejs_dir and (nodejs_dir / "node.exe").is_file():
                node_exe = nodejs_dir / "node.exe"
            elif (cmd_dir.parent / "node.exe").is_file():
                node_exe = cmd_dir.parent / "node.exe"
            elif (cmd_dir / "node.exe").is_file():
                node_exe = cmd_dir / "node.exe"
            else:
                which_node = shutil.which("node.exe") or shutil.which("node")
                if which_node:
                    node_exe = Path(which_node)

            if entry_file.exists() and node_exe and node_exe.exists():
                return [str(node_exe), str(entry_file)] + list(argv[1:])

    npm_native_path = install_cfg.get("npm_native_exe_path") or tool_entry.get("npm_native_exe_path")
    if npm_native_path:
        rel_native = Path("node_modules") / Path(discovery_id) / Path(npm_native_path)
        native_exe = cmd_dir / rel_native
        if not native_exe.exists():
            try:
                native_exe = cand_path.resolve().parent / rel_native
            except Exception:
                pass
        if native_exe.exists():
            return [str(native_exe)] + list(argv[1:])

    return None


def _run_canary(tmp_dir: Path, canary: dict | None, env: dict | None = None) -> tuple[bool, str]:
    if not canary:
        return True, ""
    argv = canary.get("argv", [])
    if not argv:
        return True, ""
    timeout = canary.get("timeout_sec", 10)
    regex = canary.get("expect_regex")
    target = tmp_dir / argv[0]

    run_env = os.environ.copy()
    if env:
        run_env.update(env)
    sys_dir = find_root(tmp_dir)
    nodejs_dir = sys_dir / "env" / "nodejs"
    venv_scripts = sys_dir / "env" / "venv" / "Scripts"
    paths = [str(tmp_dir), str(nodejs_dir), str(venv_scripts), run_env.get("PATH", "")]
    run_env["PATH"] = os.pathsep.join(p for p in paths if p)

    direct_args = _resolve_canary_direct_binary(
        target, argv, nodejs_dir=nodejs_dir, run_env_path=run_env.get("PATH", ""), sys_dir=sys_dir
    )
    if direct_args is not None:
        run_args = direct_args
        use_shell = False
    elif target.suffix.lower() in (".cmd", ".bat"):
        run_args = [argv[0]] + list(argv[1:])
        use_shell = True
    else:
        run_args = [str(target)] + list(argv[1:])
        use_shell = False

    try:
        canary_cwd = str(tmp_dir) if use_shell else str(tmp_dir.parent)
        res = subprocess.run(
            run_args,
            cwd=canary_cwd,
            capture_output=True,
            timeout=timeout,
            env=run_env,
            shell=use_shell,
        )
        output = res.stdout.decode("utf-8", errors="replace") + res.stderr.decode("utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)
    if sys.platform == "win32" and (res.returncode & 0xFFFFFFFF) == 0xC0000135:
        return False, (
            "Windows could not load a required DLL (0xC0000135). "
            "Install the Microsoft Visual C++ v14 Redistributable (x64) and retry. "
            "Download: https://aka.ms/vc14/vc_redist.x64.exe"
        )
    if res.returncode != 0:
        return False, f"Canary exited with code {res.returncode}: {output!r}"
    if regex and not re.search(regex, output):
        return False, f"expect_regex {regex!r} not matched in canary output: {output!r}"
    return True, output


def _copy_preserve_tree(src_dir: Path, dest_dir: Path, strip_components: int = 0) -> None:
    """Extract a zip's already-unpacked contents into dest_dir, preserving
    the internal directory structure and stripping `strip_components`
    leading path segments (e.g. strip_components=1 removes a release zip's
    single top-level wrapper folder like node-vX.Y.Z-win-x64/)."""
    for root, _, files in os.walk(src_dir):
        root_path = Path(root)
        for fname in files:
            file_path = root_path / fname
            rel_parts = file_path.relative_to(src_dir).parts
            if len(rel_parts) <= strip_components:
                continue
            target_path = dest_dir / Path(*rel_parts[strip_components:])
            target_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(file_path), str(target_path))


def _retained_settings_error(name: str, cfg: dict, active_dir: Path, sys_dir: Path) -> dict | None:
    from core import backups

    preserve_paths = cfg.get("preserve_paths") or []
    if not preserve_paths:
        return None

    def move_instructions(source: Path, rel: str) -> str:
        dest = active_dir / rel
        if os.path.lexists(dest):
            return f"settings at {source / rel}; reconcile with {dest} before retrying"
        return f"create {dest.parent} if missing, then move {source / rel} to {dest}"

    retained = [move_instructions(stage, rel)
                for stage in sorted(active_dir.parent.glob(f"{name}_v*_tmp"))
                for rel in preserve_paths if os.path.lexists(stage / rel)]
    for ref in backups.scan(sys_dir).valid:
        source = ref.meta.get("source_path")
        if (ref.kind != "legacy-old" or ref.meta.get("op_id") != f"provision-{name}"
                or ref.meta.get("state") not in {"pending", "orphaned", "restored"}
                or not isinstance(source, str) or Path(source) != active_dir):
            continue
        payload = ref.path / backups.PAYLOAD
        settings = [rel for rel in preserve_paths if os.path.lexists(payload / rel)]
        if not settings:
            if ref.meta.get("pinned"):
                backups.unpin(ref)
        elif ref.meta.get("state") == "restored":
            continue
        elif not os.path.lexists(active_dir):
            locations = ", ".join(str(payload / rel) for rel in settings)
            retained.append(f"run `engram snapshots restore {ref.path.name} --apply` for {locations}")
        else:
            retained.extend(move_instructions(payload, rel) for rel in settings)
    if retained:
        actions = "\n".join(retained)
        return {"status": "error", "detail": f"{name}: recover retained settings before retrying.\n{actions}"}
    return None


def _safe_rename(src: Path, dst: Path, max_retries: int = 5, initial_delay: float = 0.1) -> None:
    """Robust directory/file rename on Windows with exponential backoff to handle
    transient file locks from antivirus (Defender), search indexers, or recently
    terminated child processes."""
    for attempt in range(max_retries):
        try:
            src.rename(dst)
            return
        except OSError:
            if attempt == max_retries - 1:
                raise
            time.sleep(initial_delay * (2 ** attempt))


def _check_write(root, path, version, installed=None, *, kept_launcher=None, exact=(), automatic=False,
                 preview=False, command=None, node_preserve_paths=None):
    from core.consumers import refuse

    def is_installed():
        from core.apps_environments import populated_directory

        return installed() if installed else populated_directory(path)

    def targets():
        from core.apps_environments import write_targets

        return write_targets(root, path, version, is_installed())

    automatic = automatic and not exact
    refusals = refuse(root, targets, exact=exact, preview=preview, command=command, automatic=automatic,
                      node_preserve_paths=node_preserve_paths)
    if refusals:
        detail = "\n".join(refusals)
        try:
            keep = automatic and is_installed()
        except OSError:
            keep = False
        if keep:
            selected, declared = kept_launcher() if kept_launcher else (None, None)
            if not selected and declared:
                detail = (f"The declared launcher {declared!r} is unavailable, so run the existing launcher "
                          f"directly or correct the declaration before retrying.\n{detail}")
            print(f"Keeping installed tool. {detail}", file=sys.stderr)
            result = {"status": "kept", "detail": detail}
            if selected:
                result["launcher"] = str(selected)
            return result
        return {"status": "error", "detail": detail}
    return None


def _ensure_command(root, action, name, force):
    return (sys.executable, str(root.absolute() / "core/provisioner.py"), action, name,
            *(("--force",) if force else ()))


def _install_atomic(name: str, cfg: dict, manifest_path: Path, target_root: Path, sys_dir: Path, force: bool = False,
                    *, exact=(), automatic=True, command=None, review=False, kind="tool") -> dict:
    from core import backups
    from core.consumers import CONSUMERS

    url = cfg.get("url")
    declared_version = cfg.get("version")
    if not url:
        return {"status": "error", "detail": f"{name}: no url declared in runtimes.json"}

    declared_algo = None
    declared_hash = None
    for algo in ("sha3_256", "sha512", "sha256"):
        if cfg.get(algo):
            declared_algo = algo
            declared_hash = cfg[algo]
            break

    active_dir = manifest_path.parent
    tmp_dir = target_root / f"{name}_v{declared_version}_tmp"
    preserve_paths = cfg.get("preserve_paths") or []
    node_preserve_paths = preserve_paths if (kind, name) == ("runtime", "nodejs") else None

    def kept_launcher():
        from core.apps_environments import READ_ERRORS, catalogue_entries, native_launcher

        declared = (" or ".join(path.name for path in runtime_programs(sys_dir, name, cfg)) if kind == "runtime"
                    else cfg.get("bin") or f"{name}.exe")
        try:
            shipped = next((public for key, entry_kind, _, public in catalogue_entries(sys_dir, include_live=True)
                            if (key, entry_kind) == (name, kind)), None)
            previous = shipped.get("install") if shipped and kind == "peer" else shipped
        except READ_ERRORS:
            previous = None
        return native_launcher(sys_dir, active_dir, name, kind, cfg, previous=previous), declared

    def check(preview=False):
        return _check_write(sys_dir, active_dir, declared_version, kept_launcher=kept_launcher, exact=exact,
                            automatic=automatic and not (force or review), preview=preview, command=command,
                            node_preserve_paths=node_preserve_paths)

    if blocked := check(preview=True):
        return blocked
    if review:
        return {"status": "pending"}
    if retained := _retained_settings_error(name, cfg, active_dir, sys_dir):
        return retained

    if active_dir.is_dir():
        try:
            backups.require_same_volume(active_dir, backups.backups_root(sys_dir) / "legacy-old" / "backup" / backups.PAYLOAD)
        except backups.CrossVolumeError as exc:
            return {"status": "error", "detail": str(exc)}
    old_dir = target_root / f"{name}_old"
    target_root.mkdir(parents=True, exist_ok=True)

    if tmp_dir.exists():
        shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)

    dl_name = url.split("/")[-1] or "downloaded_file"
    dl_path = tmp_dir / dl_name

    try:
        try:
            _secure_download(url, dl_path)
        except Exception as e:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            return {"status": "governance_required", "detail": f"Download rejected/failed: {e}"}

        hash_algo = declared_algo or "sha256"
        downloaded_hash = _hash_file(dl_path, hash_algo)
        checksum_source = "computed_tls_trust"
        checksum_verified = False

        if declared_hash:
            if downloaded_hash != declared_hash:
                shutil.rmtree(tmp_dir, ignore_errors=True)
                return {"status": "governance_required", "detail": f"Checksum mismatch: expected {declared_hash}, got {downloaded_hash}"}
            checksum_source = "declared"
            checksum_verified = True

        mechanism = cfg.get("install_mechanism", "zip_tool")
        if mechanism == "zip_tool":
            extract_tmp = tmp_dir / "_extract"
            extract_tmp.mkdir(parents=True, exist_ok=True)
            _extract(dl_path, extract_tmp)
            dl_path.unlink(missing_ok=True)

            layout = cfg.get("archive_layout", "flatten_exes")
            if layout == "flatten_exes":
                _flatten_zip_extract(extract_tmp, tmp_dir)
            elif layout == "preserve_tree":
                strip = int(cfg.get("strip_components", 0))
                _copy_preserve_tree(extract_tmp, tmp_dir, strip)
                if name == "exiftool" and (tmp_dir / "exiftool(-k).exe").is_file():
                    (tmp_dir / "exiftool(-k).exe").rename(tmp_dir / "ExifTool.exe")
            else:
                shutil.rmtree(tmp_dir, ignore_errors=True)
                return {"status": "error", "detail": f"Unknown archive_layout {layout!r}"}

            shutil.rmtree(extract_tmp, ignore_errors=True)
        elif mechanism == "exe_tool":
            bin_name = cfg.get("bin", f"{name}.exe")
            if dl_path.name != bin_name:
                dl_path.rename(tmp_dir / bin_name)
        elif mechanism == "sfx_exe":
            try:
                subprocess.run([str(dl_path), f"-o{tmp_dir}", "-y"], check=True)
            except Exception as e:
                shutil.rmtree(tmp_dir, ignore_errors=True)
                return {"status": "error", "detail": f"SFX extraction failed: {e}"}
            dl_path.unlink(missing_ok=True)
        else:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            return {"status": "error", "detail": f"_install_atomic does not support mechanism {mechanism!r}"}

        setup_dir = sys_dir / "data" / "setup-files"
        for extra in cfg.get("extras", []):
            try:
                _install_extra(name, extra, tmp_dir, setup_dir)
            except Exception as e:
                shutil.rmtree(tmp_dir, ignore_errors=True)
                return {"status": "error", "detail": f"Failed to install extra: {e}"}

        if not _required_paths_present(tmp_dir, cfg):
            shutil.rmtree(tmp_dir, ignore_errors=True)
            return {"status": "error", "detail": "Missing required payload directory"}

        canary = cfg.get("canary")
        ok, canary_output = _run_canary(tmp_dir, canary)
        if not ok:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            return {"status": "error", "detail": f"Canary failed: {canary_output}"}

        install_kind = "runtime" if target_root.name == "env" else "tool"
        old_ref = None
        prepared: list[backups.BackupRef] = []
        moved = False
        backup_warning = ""
        def prepare_backup(ref: backups.BackupRef) -> None:
            prepared.append(ref)
            if preserve_paths:
                backups.pin(ref)

        def move_to_backup(src: str, dst: str) -> None:
            nonlocal moved
            _safe_rename(Path(src), Path(dst))
            moved = True

        if blocked := check():
            shutil.rmtree(tmp_dir, ignore_errors=True)
            return blocked
        if node_preserve_paths and (sys_dir / CONSUMERS).exists():
            # A retained parent carries its children in the same move.
            paths = dict.fromkeys(map(Path, preserve_paths))
            preserve_paths = [path for path in paths if not any(parent in paths for parent in path.parents)]
        if active_dir.exists():
            try:
                # design section 8.2: the replaced dir moves into the backup registry (never deleted here);
                # a pre-existing legacy <name>_old is left for `tidy --adopt-legacy`.
                old_ref = backups.create(
                    sys_dir, "legacy-old", active_dir, reason=f"replaced by {name} {declared_version}",
                    op_id=f"provision-{name}", label=f"{name}-old",
                    rename=move_to_backup, on_prepared=prepare_backup)
                old_dir = old_ref.path / backups.PAYLOAD
            except (OSError, backups.BackupVerificationError) as e:
                detail = f"Backup failed: {e}"
                if not moved and prepared and preserve_paths:
                    backups.unpin(prepared[0])
                if moved and prepared:
                    ref = prepared[0]
                    old_dir = ref.path / backups.PAYLOAD
                    try:
                        # The rename succeeded. Put the tree back before any fallible
                        # identity read or marker write during restore finalization.
                        if os.path.lexists(active_dir):
                            raise FileExistsError(f"restore target already exists: {active_dir}")
                        _safe_rename(old_dir, active_dir)
                        backups.restore(ref)
                        if preserve_paths:
                            backups.unpin(ref)
                    except (OSError, backups.BackupVerificationError) as recovery:
                        detail += f"; backup recovery failed for {old_dir}: {recovery}"
                        if not os.path.lexists(active_dir):
                            old_ref = ref
                            backup_warning = detail
                if not moved and isinstance(e, backups.CrossVolumeError):
                    raise
                if old_ref is None:
                    shutil.rmtree(tmp_dir, ignore_errors=True)
                    _add_deferred(sys_dir, name, install_kind)
                    return {"status": "in_use_retry_at_session_boundary", "detail": detail}

        settings = [rel for rel in preserve_paths if old_ref is not None and os.path.lexists(old_dir / rel)]
        try:
            if old_ref is not None:
                for rel in settings:
                    shipped = tmp_dir / rel
                    if shipped.is_dir() and not shipped.is_symlink():
                        shutil.rmtree(shipped)
                    elif os.path.lexists(shipped):
                        shipped.unlink()
            _safe_rename(tmp_dir, active_dir)
        except OSError as e:
            detail = f"Swap to active locked: {e}"
            if old_ref is not None and old_dir.exists() and not active_dir.exists():
                try:
                    backups.restore(old_ref, rename=lambda s, d: _safe_rename(Path(s), Path(d)))
                    if preserve_paths:
                        backups.unpin(old_ref)
                except (OSError, ValueError, backups.BackupVerificationError) as recovery:
                    detail += f"; backup recovery failed for {old_dir}: {recovery}"
            shutil.rmtree(tmp_dir, ignore_errors=True)
            _add_deferred(sys_dir, name, install_kind)
            return {"status": "in_use_retry_at_session_boundary", "detail": detail}

        # Existing settings move straight from the pinned backup into the live
        # tree. A failed rename leaves the guarded backup as the source of truth.
        if old_ref is not None:
            for rel in settings:
                dest = active_dir / rel
                try:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    if os.path.lexists(dest):
                        raise FileExistsError(dest)
                    _safe_rename(old_dir / rel, dest)
                except OSError as e:
                    return {"status": "error", "detail": f"Settings restore from {old_dir / rel} to {dest} failed: {e}"}
            if preserve_paths:
                backups.unpin(old_ref)

        manifest = {
            install_kind: name,
            "declared_version": declared_version,
            "url": url,
            "checksum_algo": hash_algo,
            "checksum_value": downloaded_hash,
            "checksum_source": checksum_source,
            "checksum_verified": checksum_verified,
            "canary_command": canary.get("argv", []) if canary else [],
            "canary_output": canary_output,
            "installed_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "source_config_hash": _canon_hash(cfg),
        }
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        _remove_deferred(sys_dir, name, install_kind)
        if old_ref is not None:
            backups.commit(old_ref)

        return {"status": "success", "detail": f"Installed successfully. {backup_warning}" if backup_warning else "Installed successfully"}

    except Exception as e:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return {"status": "error", "detail": str(e)}


def _required_paths_present(root: Path, cfg: dict, *, locate=Path.joinpath) -> bool:
    """Declared companion payload directories must exist alongside the binary."""
    return all(locate(root, rel).is_dir() for rel in cfg.get("required_paths", []))


def _already_current(dest_dir: Path, manifest_path: Path, cfg: dict, declared_version, bin_name: str | None) -> bool:
    """Require matching version/config and the binary plus companion directories.

    Config hashes catch URL/checksum/canary changes without a version bump;
    physical checks catch missing payloads even when the manifest matches.
    """
    if not manifest_path.exists():
        return False
    try:
        manifest = read_install_receipt(manifest_path)
    except (OSError, ValueError):
        return False
    if manifest.get("declared_version") != declared_version:
        return False
    if manifest.get("source_config_hash") != _canon_hash(cfg):
        return False
    if not _required_paths_present(dest_dir, cfg):
        return False
    if bin_name and not (dest_dir / bin_name).exists():
        return False
    return True


def _confirmed_current(root, folder, name, kind, cfg):
    from core.consumers import CONSUMERS

    if not (root / CONSUMERS).exists():
        return True
    from core.apps_environments import native_launcher

    return native_launcher(root, folder, name, kind, cfg) is not None


def ensure_tool(name: str, orch: dict | None = None, sys_dir: Path | None = None, force: bool = False, *,
                isolated: bool = False, exact=(), automatic=True, review=False) -> dict:
    """Install `name` (a runtimes.json `tools` entry) if missing or stale.
    Read-only no-op if the manifest already matches the declared version."""
    sys_dir = sys_dir or _default_sys_dir()
    if not isolated and not review:
        _drain_deferred_lazy(orch, sys_dir, skip_kind="tool", skip_name=name)

    _, _, TOOLS = _load_runtimes(sys_dir)
    cfg = TOOLS.get(name)
    if not cfg:
        return {"status": "error", "detail": f"Tool {name!r} not found in runtimes.json tools"}

    dest_dir = native_install_dir(sys_dir, name, "tool")
    manifest_path = dest_dir / ".install_manifest.json"

    declared_version = cfg.get("version")
    bin_name = cfg.get("bin", f"{name}.exe")
    if (not force and _already_current(dest_dir, manifest_path, cfg, declared_version, bin_name)
            and _confirmed_current(sys_dir, dest_dir, name, "tool", cfg)):
        return (_retained_settings_error(name, cfg, dest_dir, sys_dir)
                or {"status": "already_current", "detail": "Version matches manifest"})

    mechanism = cfg.get("install_mechanism", "zip_tool")
    if mechanism in ("zip_tool", "exe_tool", "sfx_exe"):
        return _install_atomic(name, cfg, manifest_path, dest_dir.parent, sys_dir, force=force, exact=exact,
                               automatic=automatic, review=review,
                               command=_ensure_command(sys_dir, "ensure-tool", name, force))
    if mechanism == "npm_peer":
        return {"status": "error", "detail": f"{name!r} is install_mechanism=npm_peer; use ensure_peer_cli instead"}
    return {"status": "error", "detail": f"Unknown install_mechanism {mechanism!r}"}


def seed_vscode_default_settings(vscode_dir: Path, *, launch_root: Path | None = None) -> None:
    """Ensure portable VS Code has a safe built-in update setting.

    Engram's own updater is the manifest-tracked owner of this binary's
    version (see version_resolver.py's vscode_official discovery provider);
    VS Code's built-in self-updater checking (and occasionally succeeding
    at replacing itself) behind Engram's back would silently desync the
    on-disk binary from what release-manifests/*.json records as installed.
    Existing settings are preserved: ``update.mode`` is added only when it is
    absent, and an unreadable or non-object settings file is left untouched.
    """
    settings_path = vscode_dir / "data" / "user-data" / "User" / "settings.json"
    settings = {}
    exists = settings_path.exists()
    if exists:
        try:
            settings = json.loads(settings_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(
                f"[WARNING] Could not parse existing VS Code settings at "
                f"{settings_path}; leaving it unchanged: {exc}"
            )
            return
        if not isinstance(settings, dict):
            print(
                f"[WARNING] Existing VS Code settings at {settings_path} is "
                "not a JSON object; leaving it unchanged."
            )
            return
        if "update.mode" in settings:
            return
    if launch_root is not None and _check_write(launch_root, vscode_dir, None, lambda: True,
                                                automatic=True, preview=True):
        return
    settings["update.mode"] = "none"
    if not exists:
        settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(
        json.dumps(settings, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def ensure_runtime(name: str, orch: dict | None = None, sys_dir: Path | None = None, force: bool = False,
                   *, exact=(), automatic=True, review=False) -> dict:
    """Install or update a base runtime (nodejs/git/vscode/pwsh) from
    runtimes.json's `runtimes` dict. Python is a special bootstrap-only case:
    it cannot swap the interpreter it's currently running under."""
    sys_dir = sys_dir or _default_sys_dir()

    if not review and not force and _is_component_in_use(sys_dir, name):
        _add_deferred(sys_dir, name, "runtime")
        return {"status": "in_use_deferred", "detail": f"Runtime {name} is currently in use by an active process."}

    if not review:
        _drain_deferred_lazy(orch, sys_dir, skip_kind="runtime", skip_name=name)

    path = resolve_declared_config(sys_dir, "runtimes.json")
    if not path.exists():
        return {"status": "error", "detail": f"runtimes.json not found at {path}"}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        return {"status": "error", "detail": f"Failed to load runtimes.json: {e}"}

    runtimes = raw.get("runtimes", {})
    cfg = runtimes.get(name)
    if not cfg:
        return {"status": "error", "detail": f"Runtime {name!r} not found in runtimes.json runtimes"}

    dest_dir = native_install_dir(sys_dir, name, "runtime")
    manifest_path = dest_dir / ".install_manifest.json"
    declared_version = cfg.get("version")

    if name == "python":
        running_version = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
        if running_version == declared_version:
            manifest = {
                "runtime": "python",
                "declared_version": declared_version,
                "installed_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                "source_config_hash": _canon_hash(cfg),
                "detail": "Running interpreter matches declared version",
            }
            manifest_path.parent.mkdir(parents=True, exist_ok=True)
            manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            return {"status": "already_current", "detail": "Python version matches running interpreter"}
        return {
            "status": "error",
            "detail": f"Python version mismatch (running={running_version}, declared={declared_version}). "
                      f"Python must be updated via 'engram' or 'engram update' bootstrap mechanism, not ensure_runtime.",
        }

    cfg = dict(cfg)
    if name == "nodejs":
        cfg.setdefault("install_mechanism", "zip_tool")
        cfg.setdefault("archive_layout", "preserve_tree")
        cfg.setdefault("strip_components", 1)
        cfg.setdefault("preserve_paths", ["npm-global"])
        bin_name = "node.exe"
    elif name == "git":
        cfg.setdefault("install_mechanism", "sfx_exe")
        bin_name = None  # git.exe lives under cmd/ or bin/, checked below
    elif name == "vscode":
        cfg.setdefault("install_mechanism", "zip_tool")
        cfg.setdefault("archive_layout", "preserve_tree")
        cfg.setdefault("strip_components", 0)
        cfg.setdefault("preserve_paths", ["data"])
        bin_name = "Code.exe"
    elif name == "pwsh":
        cfg.setdefault("install_mechanism", "zip_tool")
        cfg.setdefault("archive_layout", "preserve_tree")
        cfg.setdefault("strip_components", 0)
        bin_name = "pwsh.exe"
    else:
        bin_name = cfg.get("bin")

    if (not force and _already_current(dest_dir, manifest_path, cfg, declared_version, bin_name)
            and _confirmed_current(sys_dir, dest_dir, name, "runtime", cfg)):
        return (_retained_settings_error(name, cfg, dest_dir, sys_dir)
                or {"status": "already_current", "detail": "Version matches manifest"})
    if not force and name == "git" and manifest_path.exists():
        # git.exe's exact subpath varies (cmd/ vs bin/); fall back to a
        # path-agnostic existence check for the already-current fast path.
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if (manifest.get("declared_version") == declared_version
                    and manifest.get("source_config_hash") == _canon_hash(cfg)
                    and ((dest_dir / "cmd" / "git.exe").exists() or (dest_dir / "bin" / "git.exe").exists())
                    and _confirmed_current(sys_dir, dest_dir, name, "runtime", cfg)):
                return {"status": "already_current", "detail": "Version matches manifest"}
        except (OSError, json.JSONDecodeError):
            pass

    mechanism = cfg.get("install_mechanism", "zip_tool")
    if mechanism in ("zip_tool", "exe_tool", "sfx_exe"):
        res = _install_atomic(name, cfg, manifest_path, dest_dir.parent, sys_dir, force=force, exact=exact,
                              automatic=automatic, review=review, kind="runtime",
                              command=_ensure_command(sys_dir, "ensure-runtime", name, force))
        if name == "vscode" and res.get("status") == "success":
            (dest_dir / "data").mkdir(parents=True, exist_ok=True)
            seed_vscode_default_settings(dest_dir)
        if name == "nodejs" and res.get("status") == "success":
            catalog = _load_tool_catalog(sys_dir)
            for peer in ("claude", "codex"):
                peer_entry = _resolve_tool_from_catalog(catalog, peer)
                peer_manifest = sys_dir / "tools" / peer / ".install_manifest.json"
                if peer_entry and peer_manifest.exists():
                    canary = peer_entry.get("canary")
                    if canary:
                        ok, out = _run_canary(npm_global_dir(sys_dir), canary)
                        if not ok:
                            print(f"  [!] Warning: Node.js update broke {peer} canary: {out}")
                            print(f"      Run 'engram update --only {peer}' to reinstall.")
        return res
    return {"status": "error", "detail": f"Unknown install_mechanism {mechanism!r} for runtime {name!r}"}


def _is_component_in_use(sys_dir: Path, peer_or_tool: str) -> bool:
    """True if the peer/tool's executable currently has a running process.

    Replacing a binary that is still executing is unsafe (on Windows the
    image is locked outright), so installs/updates check real process
    ownership before touching one. "nodejs" is treated as in use if ANY
    npm-based peer CLI is running, since they all live inside nodejs's own
    npm-global directory.

    This deliberately observes the OS rather than any coordinator's
    bookkeeping: session/lease state belongs to the separately-installed
    peerhub package, and Engram must not read another product's storage.
    Fails open (returns False) when process inspection is unavailable,
    matching the previous behaviour when no lease file existed.
    """
    process_names = {
        "nodejs": ("node.exe", "claude.exe", "codex.exe"),
        "claude": ("claude.exe",),
        "cc": ("claude.exe",),
        "codex": ("codex.exe", "node.exe"),
        "cx": ("codex.exe", "node.exe"),
        "antigravity": ("agy.exe",),
        "ag": ("agy.exe",),
        "agy": ("agy.exe",),
        "git": ("git.exe", "git-remote-https.exe", "sh.exe", "bash.exe"),
        "pwsh": ("pwsh.exe", "powershell.exe"),
        "vscode": ("code.exe",),
        "python": ("python.exe", "pythonw.exe"),
    }.get(peer_or_tool)
    if not process_names:
        return False

    try:
        import psutil
    except ImportError:
        return False

    root = str(sys_dir.resolve()).lower().rstrip("\\/") + os.sep
    try:
        for proc in psutil.process_iter(["name", "exe"]):
            try:
                name = (proc.info.get("name") or "").lower()
                if name not in process_names:
                    continue
                exe = proc.info.get("exe")
                if exe:
                    exe_str = str(Path(exe).resolve()).lower()
                    if exe_str.startswith(root):
                        return True
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
    except Exception:
        return False
    return False


_is_peer_leased = _is_component_in_use


def _resolve_tool_from_catalog(catalog: dict, tool_or_alias: str) -> dict | None:
    """Resolve a tool entry from tool-catalog.v1.json by tool_id or aliases."""
    for tool in catalog.get("tools", []):
        if tool.get("tool_id") == tool_or_alias:
            return tool
        if tool_or_alias in (tool.get("aliases") or []):
            return tool
    return None


def ensure_peer_cli(peer: str, orch: dict | None = None, sys_dir: Path | None = None, force: bool = False, *,
                    isolated: bool = False, exact=(), automatic=True, review=False) -> dict:
    """Install a peer CLI if missing, or update it if tool-catalog.v1.json's pinned
    version changed. `peer` may be a tool_id (claude/codex/agy) or an alias (cc/cx/ag/...)."""
    sys_dir = sys_dir or _default_sys_dir()

    catalog = _load_tool_catalog(sys_dir)
    tool_entry = _resolve_tool_from_catalog(catalog, peer)
    if not tool_entry:
        return {"status": "error", "detail": f"Peer {peer!r} not found in tool-catalog.v1.json"}

    tool_id = tool_entry.get("tool_id", peer)
    command = _ensure_command(sys_dir, "ensure-peer-cli", tool_id, force)
    if not isolated and not review:
        _drain_deferred_lazy(orch, sys_dir, skip_kind="peer", skip_name=tool_id)

    install = tool_entry.get("install", {})
    mechanism = install.get("mechanism")
    source = tool_entry.get("source", {})
    declared_version = tool_entry.get("version")
    if not declared_version:
        return {"status": "error", "detail": f"No version declared in tool-catalog.v1.json for {tool_id!r}"}

    if mechanism in ("exe_tool", "zip_tool", "sfx_exe"):
        digest = tool_entry.get("digest")
        tool_cfg = {
            "version": declared_version,
            "url": source.get("url"),
            "bin": install.get("bin"),
            "install_mechanism": mechanism,
            "canary": tool_entry.get("canary"),
            "extras": tool_entry.get("extras", []),
        }
        if digest and digest.get("algorithm") and digest.get("value"):
            tool_cfg[digest["algorithm"]] = digest["value"]
        dest_dir = native_install_dir(sys_dir, tool_id, "peer")
        manifest_path = dest_dir / ".install_manifest.json"
        bin_name = install.get("bin", f"{tool_id}.exe")
        if (not force and _already_current(dest_dir, manifest_path, tool_cfg, declared_version, bin_name)
                and _confirmed_current(sys_dir, dest_dir, tool_id, "peer", tool_cfg)):
            return {"status": "already_current", "detail": "Version matches manifest"}
        return _install_atomic(tool_id, tool_cfg, manifest_path, dest_dir.parent, sys_dir, force=force,
                               exact=exact, automatic=automatic, command=command, review=review, kind="peer")

    if mechanism == "npm_peer":
        from core.consumers import CONSUMERS

        pkg = npm_peer_package(tool_entry)
        if not pkg:
            return {"status": "error", "detail": f"Tool {tool_id!r} has mechanism=npm_peer but no discovery_id in source"}

        deferred_data = _load_deferred(sys_dir)
        retry_entry = deferred_data.get(f"peer:{tool_id}", {})
        env_dir = sys_dir / "env"
        node_exe = env_dir / "nodejs" / "node.exe"
        npm_global = npm_global_dir(sys_dir)
        bin_name = install.get("bin", f"{tool_id}.cmd")
        peer_cmd = npm_global / bin_name

        manifest_path = sys_dir / "tools" / tool_id / ".install_manifest.json"
        package_dir = npm_global / "node_modules" / pkg

        def usable():
            from core.apps_environments import READ_ERRORS, plain_absolute, shim_package

            try:
                return shim_package(npm_global, peer_cmd) == plain_absolute(package_dir)
            except READ_ERRORS:
                return False

        def check(preview=False):
            return _check_write(sys_dir, package_dir, declared_version, exact=exact,
                                kept_launcher=lambda: (peer_cmd if usable() else None, bin_name),
                                automatic=automatic and not (force or review), preview=preview, command=command)

        if (not review and not force and retry_entry.get("version") == declared_version
                and retry_entry.get("attempts", 0) >= MAX_NPM_INSTALL_RETRIES):
            return check(preview=True) or {"status": "error", "detail": f"npm_install_failed: exceeded {MAX_NPM_INSTALL_RETRIES} attempts for {declared_version}"}
        if not review and not node_exe.exists():
            return check(preview=True) or {"status": "error", "detail": "Node.js not installed; run provisioner deploy for nodejs first"}
        old_version = None
        is_update = manifest_path.exists()
        if is_update:
            try:
                manifest = read_install_receipt(manifest_path)
                old_version = manifest.get("declared_version")
                if (not force and old_version == declared_version
                        and manifest.get("source_config_hash") == _canon_hash(tool_entry)
                        and peer_cmd.exists() and (not (sys_dir / CONSUMERS).exists() or usable())):
                    return {"status": "already_current", "detail": "Version matches manifest"}
            except (OSError, ValueError):
                pass

        if blocked := check(preview=True):
            return blocked
        if review:
            return {"status": "pending"}
        if is_update and not force and _is_peer_leased(sys_dir, tool_id):
            _add_deferred(sys_dir, tool_id, "peer")
            return {"status": "in_use_deferred", "detail": f"Peer {tool_id} is currently leased."}

        # Invoke npm via "node.exe npm-cli.js" directly rather than npm.cmd.
        # npm.cmd (auto-generated by npm itself, not ours to edit) does its own
        # prefix-detection via a `for /f ('CALL "%NODE_EXE%" ...')` line -- the
        # same cmd.exe metacharacter-reparse hazard as any for/f command
        # substitution: an "&" anywhere in the portable root's path (a real
        # folder name hit 2026-09-04) breaks that line before npm ever runs.
        # Calling npm-cli.js straight through node.exe is a plain argv list
        # with no batch re-parsing, so it's immune regardless of path content.
        # Tradeoff: this always uses the bundled npm-cli.js, never a
        # self-updated global npm at a configured prefix -- fine here since
        # this npm install is entirely provisioner-managed, never user-updated.
        npm_cli_js = env_dir / "nodejs" / "node_modules" / "npm" / "bin" / "npm-cli.js"
        npm_argv = [str(node_exe), str(npm_cli_js)]
        try:
            res = subprocess.run(
                [*npm_argv, "view", f"{pkg}@{declared_version}", "dist.integrity", "--json"],
                capture_output=True, encoding="utf-8", errors="replace", check=True,
            )
            integrity = json.loads(res.stdout.strip())
        except Exception as e:
            return {"status": "error", "detail": f"Failed to fetch registry integrity: {e}"}

        if blocked := check():
            return blocked
        npm_global.mkdir(parents=True, exist_ok=True)
        npm_env = os.environ.copy()
        npm_env["NPM_CONFIG_PREFIX"] = str(npm_global)
        npm_env["NPM_CONFIG_CACHE"] = str(env_dir / "nodejs" / "npm-cache")
        npm_env["PATH"] = str(env_dir / "nodejs") + os.pathsep + npm_env.get("PATH", "")

        try:
            subprocess.run(
                [*npm_argv, "install", "-g", f"{pkg}@{declared_version}"],
                env=npm_env, check=True,
            )
        except subprocess.CalledProcessError as e:
            attempts = retry_entry.get("attempts", 0) + 1 if retry_entry.get("version") == declared_version else 1
            now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
            entry = {
                "kind": "peer",
                "name": tool_id,
                "version": declared_version,
                "attempts": attempts,
                "first_failed_at": retry_entry.get("first_failed_at") if retry_entry.get("version") == declared_version else now_iso,
                "last_failed_at": now_iso,
                "last_exit_code": e.returncode,
            }
            deferred_data[f"peer:{tool_id}"] = entry
            _save_deferred(sys_dir, deferred_data)
            if attempts >= MAX_NPM_INSTALL_RETRIES:
                return {"status": "npm_install_failed", "detail": f"npm install failed {attempts} times for {declared_version} (exit code {e.returncode})"}
            return {"status": "npm_install_retry_deferred", "detail": f"npm install failed (exit code {e.returncode}), attempt {attempts}/{MAX_NPM_INSTALL_RETRIES}"}

        canary = tool_entry.get("canary")
        ok, canary_output = _run_canary(npm_global, canary, env=npm_env)
        if not ok:
            if is_update and old_version and old_version != declared_version:
                try:
                    subprocess.run(
                        [*npm_argv, "install", "-g", f"{pkg}@{old_version}"],
                        env=npm_env, check=True,
                    )
                    rb_ok, _rb_out = _run_canary(npm_global, canary, env=npm_env)
                    if rb_ok:
                        return {"status": "error", "detail": f"Canary failed for {declared_version}, rolled back to {old_version}: {canary_output}"}
                except subprocess.CalledProcessError:
                    pass
            return {"status": "npm_canary_failed", "detail": f"Canary failed: {canary_output}"}

        manifest = {
            "tool": tool_id,
            "declared_version": declared_version,
            "url": f"npm:{pkg}",
            "checksum_algo": "npm_integrity",
            "checksum_value": integrity,
            "checksum_source": "registry_integrity",
            "checksum_verified": True,
            "canary_command": canary.get("argv", []) if canary else [],
            "canary_output": canary_output,
            "installed_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "source_config_hash": _canon_hash(tool_entry),
        }
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        _remove_deferred(sys_dir, tool_id, "peer")
        return {"status": "success", "detail": "Installed successfully"}

    return {"status": "error", "detail": f"Unknown install mechanism {mechanism!r} for {tool_id}"}


def self_update_peer(tool_id: str, sys_dir: Path | None = None, *, preview=False) -> dict:
    """Run declarative self-update command for a tool (e.g. 'agy update') without
    mutating tool-catalog.v1.json. Records observed version in .install_manifest.json."""
    sys_dir = sys_dir or _default_sys_dir()
    catalog = _load_tool_catalog(sys_dir)
    tool_entry = _resolve_tool_from_catalog(catalog, tool_id)
    if not tool_entry:
        return {"status": "error", "detail": f"Tool {tool_id!r} not found in catalog"}

    update_cfg = tool_entry.get("update", {})
    if update_cfg.get("mechanism") != "self_update":
        return {"status": "skipped", "detail": f"{tool_id} does not use self_update mechanism"}

    tool_id = tool_entry.get("tool_id", tool_id)
    if not preview and _is_component_in_use(sys_dir, tool_id):
        _add_deferred(sys_dir, tool_id, "tool")
        return {"status": "in_use_deferred", "detail": f"{tool_id} is currently running in this Engram environment"}

    dest_dir = native_install_dir(sys_dir, tool_id, "peer")
    manifest_path = dest_dir / ".install_manifest.json"
    bin_name = update_cfg.get("bin", tool_entry.get("install", {}).get("bin", f"{tool_id}.exe"))
    exe_path = dest_dir / bin_name
    if not exe_path.exists():
        npm_cmd = npm_global_dir(sys_dir) / f"{tool_id}.cmd"
        if npm_cmd.exists():
            exe_path = npm_cmd
        else:
            return {"status": "error", "detail": f"Executable not found: {dest_dir / bin_name}"}

    if blocked := _check_write(sys_dir, exe_path, None, lambda: True, preview=True):
        return dict(blocked, status="consumer_refused")
    if preview:
        return {"status": "success"}

    # Query before-version
    version_argv = update_cfg.get("version_argv", ["--version"])
    v_args = version_argv[1:] if len(version_argv) > 0 and version_argv[0] in (bin_name, tool_id) else version_argv
    try:
        res_v0 = subprocess.run([str(exe_path)] + list(v_args), capture_output=True, encoding="utf-8", errors="replace", timeout=5)
        v0_text = (res_v0.stdout or res_v0.stderr or "").strip()
        before_version = v0_text.splitlines()[0] if v0_text else "unknown"
    except Exception:
        before_version = "unknown"

    # Run self-update
    update_argv = update_cfg.get("argv", ["update"])
    u_args = update_argv[1:] if len(update_argv) > 0 and update_argv[0] in (bin_name, tool_id) else update_argv
    timeout_sec = update_cfg.get("timeout_sec", 60)
    if blocked := _check_write(sys_dir, exe_path, None, lambda: True):
        return dict(blocked, status="consumer_refused")
    try:
        res = subprocess.run(
            [str(exe_path)] + list(u_args),
            cwd=str(exe_path.parent),
            capture_output=True,
            encoding="utf-8", errors="replace",
            timeout=timeout_sec,
            shell=False,
        )
        update_out = (res.stdout + "\n" + res.stderr).strip()
    except subprocess.TimeoutExpired:
        return {"status": "warn", "detail": f"{tool_id} update timed out after {timeout_sec}s"}
    except Exception as e:
        return {"status": "warn", "detail": f"{tool_id} update execution error: {e}"}

    # Query after-version
    try:
        res_v1 = subprocess.run([str(exe_path)] + list(v_args), capture_output=True, encoding="utf-8", errors="replace", timeout=5)
        v1_text = (res_v1.stdout or res_v1.stderr or "").strip()
        after_version = v1_text.splitlines()[0] if v1_text else before_version
    except Exception:
        after_version = before_version

    # Record observed version in manifest without mutating catalog
    manifest = {}
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            pass
    manifest["observed_version"] = after_version
    manifest["last_self_update"] = {
        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "before": before_version,
        "after": after_version,
        "exit_code": res.returncode,
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    if res.returncode != 0:
        return {"status": "warn", "detail": f"update exited with code {res.returncode}: {update_out}"}

    if before_version and after_version and before_version != after_version:
        return {"status": "success", "detail": f"{before_version} -> {after_version}"}
    return {"status": "already_current", "detail": f"version {after_version or before_version}"}



_DEPLOY_SUCCESS_STATUSES = {"success", "already_current", "kept"}
_DEPLOY_DEFERRED_STATUSES = {
    "in_use_retry_at_session_boundary",
    "in_use_deferred",
    "npm_install_retry_deferred",
}


def runtime_programs(sys_dir: Path, name: str, cfg: dict) -> list[Path]:
    runtime_dir = native_install_dir(sys_dir, name, "runtime")
    expected = {
        "python": [portable_python_exe(sys_dir)],
        "nodejs": [runtime_dir / "node.exe"],
        "git": [runtime_dir / "cmd" / "git.exe", runtime_dir / "bin" / "git.exe"],
        "vscode": [vscode_exe(sys_dir)],
        "pwsh": [runtime_dir / "pwsh.exe"],
    }.get(name)
    if expected is None:
        bin_name = cfg.get("bin")
        expected = [runtime_dir / bin_name] if bin_name else [runtime_dir / ".install_manifest.json"]
    return expected


def _runtime_postcondition(sys_dir: Path, name: str, cfg: dict) -> bool:
    return any(path.exists() for path in runtime_programs(sys_dir, name, cfg))


def _tool_postcondition(sys_dir: Path, name: str, cfg: dict) -> bool:
    bin_name = cfg.get("bin", f"{name}.exe")
    root = sys_dir / "tools" / name
    return (root / bin_name).exists() and _required_paths_present(root, cfg)


def _peer_postcondition(sys_dir: Path, peer_id: str, cfg: dict) -> bool:
    install = cfg.get("install", {})
    mechanism = install.get("mechanism")
    if mechanism == "npm_peer":
        bin_name = install.get("bin", f"{peer_id}.cmd")
        return (npm_global_dir(sys_dir) / bin_name).exists()
    install_subdir = install.get("install_subdir", f"tools/{peer_id}")
    bin_name = install.get("bin", f"{peer_id}.exe")
    return (sys_dir / install_subdir / bin_name).exists()


def _record_deploy_outcome(
    component: str,
    result: dict,
    postcondition: Callable[[], bool],
    installed: list[str],
    deferred: list[dict],
    failed: list[dict],
) -> None:
    status = result.get("status", "error") if isinstance(result, dict) else "error"
    detail = result.get("detail", "missing result") if isinstance(result, dict) else "invalid result"
    postcondition_ok = status == "kept" or postcondition()
    if status in _DEPLOY_SUCCESS_STATUSES:
        if postcondition_ok:
            installed.append(component)
            print(f"  [OK] {component} ({status})")
        else:
            failure = {
                "component": component,
                "status": "postcondition_failed",
                "detail": "installer reported success but the expected installed path is absent",
            }
            failed.append(failure)
            print(f"  [!] {component} failed: {failure['detail']}")
    elif status in _DEPLOY_DEFERRED_STATUSES:
        deferred.append({"component": component, "status": status, "detail": detail})
        print(f"  [~] {component} deferred: {detail}")
    else:
        failed.append({"component": component, "status": status, "detail": detail})
        print(f"  [!] {component} failed: {detail}")


def ensure_virtualenv_module(spec: str = "virtualenv") -> None:
    """Install virtualenv into the embedded Python (sys.executable) only when it cannot be imported."""
    probe = subprocess.run([sys.executable, "-c", "import virtualenv"], capture_output=True)
    if probe.returncode == 0:
        return
    subprocess.run([sys.executable, "-m", "pip", "install", spec, "--quiet"], check=True)
    print("  [OK] virtualenv installed into the embedded Python")


def virtualenv_command(executable: Path | str, destination: Path, *, seed: bool = True) -> list[str]:
    options = [] if seed else ["--no-seed"]
    return [str(executable), "-m", "virtualenv", *options, str(destination)]


def deploy(ctx: dict) -> dict:
    """Install all runtimes, tools, and AI peer CLIs via ensure_runtime/
    ensure_tool/ensure_peer_cli - every entry in runtimes.json/tool-catalog.v1.json is
    manifest-tracked and update-aware (D11), not just install-if-missing."""
    from argparse import ArgumentParser

    args       = ctx["args"]
    parser = ArgumentParser(add_help=False)
    parser.add_argument("--exact", action="append", default=[])
    ctx.setdefault("exact", parser.parse_known_args(args)[0].exact)
    force      = "--force" in args
    sys_dir    = ctx["sys_dir"]

    print(f"\n>>> Starting Provisioner (force={force})")
    V, URLS, TOOLS = _load_runtimes(sys_dir)
    catalog = _load_tool_catalog(sys_dir)
    _check_python_version(V)

    only_filter = ctx.get("only")
    if only_filter is not None:
        only_filter = {str(x).lower() for x in only_filter}
    if only_filter is None and ctx.get("exclude"):
        only_filter = ({key.lower() for key in V} | set(TOOLS) | {"python", "venv"} |
                       {item["tool_id"] for item in catalog.get("tools", [])}) - set(ctx["exclude"])

    want_venv = only_filter is None or bool(only_filter & {"python", "venv"})
    if not want_venv:
        return _deploy(ctx, V, TOOLS, catalog, only_filter, want_venv)

    from contextlib import ExitStack
    from core import env_lock, env_ops, main_venv

    # The updater already owns the lifecycle lock while it reconciles declarations.
    held = ctx.get("environment_lock")
    with ExitStack() as lifecycle:
        try:
            if held is None:
                lifecycle.enter_context(env_lock.guard(sys_dir, env_ops.new_op_id("deploy"), settle_exchange=False))
            elif not held.owns(sys_dir):
                raise ValueError("Deploy does not own the environment writer lock.")
            main_venv.require_legacy(sys_dir)
            if held is None:
                env_lock.settle_writer(sys_dir)
            if active := env_ops.active_journal(sys_dir):
                raise ValueError(f"An environment operation is unfinished. Run {env_ops.recovery_command(active, sys_dir)}.")
        except (OSError, ValueError, env_lock.EnvLockBusy, env_ops.JournalError) as exc:
            failed = [{"component": "venv", "status": "error", "detail": str(exc)}]
            ctx["state"].update(installed=[], deferred=[], failed=failed)
            result = {"status": "failed", "installed": [], "deferred": [], "failed": failed, "detail": str(exc)}
            if isinstance(exc, env_lock.EnvLockBusy):
                result["exit_code"] = 11
            return result
        return _deploy(ctx, V, TOOLS, catalog, only_filter, want_venv)


def deploy_selected(args, only, name, cfg, kind):
    if kind == "peer":
        if not cfg.get("enabled", True) or "--skip-ai" in args or "--skip-claude" in args:
            return False
        names = [name, *cfg.get("aliases", ())]
    else:
        if (kind == "runtime" and name == "vscode" and "--skip-vscode" in args
                or kind == "tool" and cfg.get("install_mechanism") == "npm_peer"):
            return False
        names = [name]
    return only is None or any(value.lower() in only for value in names)


def review_deploy(ctx, runtimes, catalog, changed):
    errors = []
    for kind, rows, ensure in (("runtime", runtimes.get("runtimes", {}), ensure_runtime),
                              ("tool", runtimes.get("tools", {}), ensure_tool),
                              ("peer", {row["tool_id"]: row for row in catalog.get("tools", [])}, ensure_peer_cli)):
        for name, cfg in rows.items():
            if name in changed or name in ctx.get("exclude", ()) or (kind, name) == ("runtime", "python"):
                continue
            if deploy_selected(ctx["args"], ctx.get("only"), name, cfg, kind):
                result = ensure(name, sys_dir=ctx["sys_dir"], force="--force" in ctx["args"],
                                automatic=False, exact=ctx.get("exact", ()), review=True)
                if result["status"] == "error":
                    errors.append(result["detail"])
    return errors


def _deploy(ctx, V, TOOLS, catalog, only_filter, want_venv):
    global _ACTIVE_ONLY_FILTER
    args = ctx["args"]
    force = "--force" in args
    skip_ai = "--skip-ai" in args or "--skip-claude" in args
    sys_dir = ctx["sys_dir"]
    base_dir = ctx["base_dir"]
    env_dir = sys_dir / "env"
    pin_options = {"exact": ctx.get("exact", ()), "automatic": False}

    # Full setup prepares the portable layout. Scoped installers create their own paths.
    if only_filter is None:
        print("\n>>> Folder structure")
        dirs = [
            env_dir / "python", env_dir / "nodejs",
            env_dir / "git", env_dir / "vscode", env_dir / "pwsh",
            sys_dir / "tools" / "apps",
            sys_dir / "data" / "logs", sys_dir / "data" / "temp",
            sys_dir / "data" / "state", sys_dir / "data" / "generated",
            sys_dir / "data" / "setup-files",
            base_dir / "workspace",
            sys_dir / "common" / "scripts",
            sys_dir / "common" / "assets",
        ]
        for tool in catalog.get("tools", []):
            dirs.append(sys_dir / "tools" / tool["tool_id"])
        for d in dirs:
            d.mkdir(parents=True, exist_ok=True)
        print("  [OK] Folder structure ready")
    _ACTIVE_ONLY_FILTER = only_filter

    installed = []
    deferred = []
    failed = []

    # ── Base runtimes (python/nodejs/git/vscode/pwsh) ─────────────
    print("\n>>> Base runtimes")
    try:
        raw = json.loads(resolve_declared_config(sys_dir, "runtimes.json").read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"[Error] runtimes.json is not valid JSON: {exc}") from exc
    for rt_name in raw.get("runtimes", {}).keys():
        if not deploy_selected(args, only_filter, rt_name, raw["runtimes"][rt_name], "runtime"):
            continue
        res = ensure_runtime(rt_name, sys_dir=sys_dir, force=force, **pin_options)
        _record_deploy_outcome(
            rt_name,
            res,
            lambda: _runtime_postcondition(sys_dir, rt_name, raw["runtimes"][rt_name]),
            installed,
            deferred,
            failed,
        )

    # ── Python venv (not an immutable vendor binary - stays procedural) ──
    if want_venv:
        print("\n>>> Python venv")
        fresh_venv = not (env_dir / "venv").exists()
        pins = runtime_pins() if fresh_venv else {}
        venv_py = venv_python_exe(sys_dir)
        venv_creation_failed = False
        if force or not venv_py.exists():
            try:
                ensure_virtualenv_module(pins["virtualenv"] if fresh_venv else "virtualenv")
                subprocess.run(virtualenv_command(sys.executable, env_dir / "venv"), check=True)
                print("  [OK] venv created")
            except (subprocess.CalledProcessError, OSError) as exc:
                venv_creation_failed = True
                print(f"  [Fail] venv creation failed: {exc}")
                failed.append({
                    "component": "venv",
                    "status": "error",
                    "detail": f"venv creation failed: {exc}",
                })
        else:
            print("  [--] venv (already exists)")
            # Later `repair`/`relocate` venv rebuilds run `python -m virtualenv` on the embedded Python, so it
            # must be present even when the venv itself survived a Python re-extraction.
            try:
                ensure_virtualenv_module(pins["virtualenv"] if fresh_venv else "virtualenv")
            except (subprocess.CalledProcessError, OSError) as exc:
                print(f"  [Fail] virtualenv install failed: {exc}")
                failed.append({
                    "component": "virtualenv",
                    "status": "error",
                    "detail": f"pip install virtualenv failed: {exc}",
                })
        # Re-check on disk rather than trusting the exit code above: creation can
        # report success without actually leaving a working interpreter behind.
        if venv_py.exists():
            for pkg, _ in BASELINE_PACKAGES:
                try:
                    subprocess.run([str(venv_py), "-m", "pip", "install", pins[pkg] if fresh_venv else pkg, "--quiet"], check=True)
                    print(f"  [OK] {pkg} installed")
                except (subprocess.CalledProcessError, OSError) as exc:
                    print(f"  [Fail] {pkg} install failed: {exc}")
                    failed.append({
                        "component": pkg,
                        "status": "error",
                        "detail": f"pip install {pkg} failed: {exc}",
                    })
        if venv_py.exists():
            installed.append("venv")
        elif not venv_creation_failed:
            failed.append({
                "component": "venv",
                "status": "postcondition_failed",
                "detail": "virtualenv command completed but the venv interpreter is absent",
            })

    # ── CLI Tools ────────────────────────────────────────────────
    print("\n>>> CLI Tools")
    for tool_name, tool_cfg in TOOLS.items():
        if not deploy_selected(args, only_filter, tool_name, tool_cfg, "tool"):
            continue
        res = ensure_tool(tool_name, sys_dir=sys_dir, force=force, **pin_options)
        _record_deploy_outcome(
            tool_name,
            res,
            lambda: _tool_postcondition(sys_dir, tool_name, tool_cfg),
            installed,
            deferred,
            failed,
        )

    # ── AI Peer CLIs ─────────────────────────────────────────────
    if not skip_ai:
        print("\n>>> AI Peer CLIs")
        for tool in catalog.get("tools", []):
            tool_id = tool.get("tool_id")
            if not deploy_selected(args, only_filter, tool_id, tool, "peer"):
                continue
            res = ensure_peer_cli(tool_id, sys_dir=sys_dir, force=force, **pin_options)
            _record_deploy_outcome(
                tool_id,
                res,
                lambda: _peer_postcondition(sys_dir, tool_id, tool),
                installed,
                deferred,
                failed,
            )


    ctx["state"]["installed"] = installed
    ctx["state"]["deferred"] = deferred
    ctx["state"]["failed"] = failed
    print("\n======================================================")
    if failed:
        print(f"  Provisioner incomplete: {len(failed)} failed, {len(deferred)} deferred.")
    elif deferred:
        print(f"  Provisioner complete with {len(deferred)} deferred component(s).")
    else:
        print("  Provisioner complete.")
    print("======================================================")
    _ACTIVE_ONLY_FILTER = None
    return {
        "status": "failed" if failed else ("deferred" if deferred else "success"),
        "installed": installed,
        "deferred": deferred,
        "failed": failed,
    }


def _exit_code(res: dict) -> int:
    status = res.get("status")
    if status in _DEPLOY_SUCCESS_STATUSES or status == "deferred":
        return 0
    if status in ("in_use_retry_at_session_boundary", "in_use_deferred", "npm_install_retry_deferred"):
        return 3
    if "Checksum mismatch" in res.get("detail", ""):
        return 2
    return 1


def _cli_ensure_tool(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="provisioner.py ensure-tool")
    parser.add_argument("name", nargs="?", help="Name of the runtimes.json tools entry to ensure")
    parser.add_argument("--force", action="store_true", help="Bypass the already-current fast path")
    parser.add_argument("--retry-deferred", action="store_true", help="Drain the deferred-retry queue and exit")
    parser.add_argument("--exact", action="append", default=[], metavar="COPY=VERSION")
    args = parser.parse_args(argv)

    sys_dir = _default_sys_dir()
    if args.retry_deferred:
        global _LAZY_DRAINING
        _LAZY_DRAINING = False
        _drain_deferred_lazy(None, sys_dir)
        print(json.dumps({"status": "drained"}))
        return 0

    if not args.name:
        parser.error("name is required unless --retry-deferred is given")

    res = ensure_tool(args.name, sys_dir=sys_dir, force=args.force, exact=args.exact)
    print(json.dumps(res, indent=2))
    return _exit_code(res)


def _cli_ensure_runtime(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="provisioner.py ensure-runtime")
    parser.add_argument("name", help="Name of the runtimes.json runtimes entry to ensure")
    parser.add_argument("--exact", action="append", default=[], metavar="COPY=VERSION")
    parser.add_argument("--force", action="store_true", help="Bypass the already-current fast path")
    args = parser.parse_args(argv)

    sys_dir = _default_sys_dir()
    res = ensure_runtime(args.name, sys_dir=sys_dir, force=args.force, exact=args.exact)
    print(json.dumps(res, indent=2))
    return _exit_code(res)


def _cli_ensure_peer_cli(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="provisioner.py ensure-peer-cli")
    parser.add_argument("peer", help="tool_id or alias of the peer CLI to ensure")
    parser.add_argument("--exact", action="append", default=[], metavar="COPY=VERSION")
    parser.add_argument("--force", action="store_true", help="Bypass the already-current fast path")
    args = parser.parse_args(argv)

    sys_dir = _default_sys_dir()
    res = ensure_peer_cli(args.peer, sys_dir=sys_dir, force=args.force, exact=args.exact)
    print(json.dumps(res, indent=2))
    return _exit_code(res)


if __name__ == "__main__":
    import argparse
    import traceback

    _sys = _default_sys_dir()
    sys.path.insert(0, str(_sys))
    bootstrap_root_package(_sys)

    if len(sys.argv) > 1 and sys.argv[1] == "ensure-tool":
        sys.exit(_cli_ensure_tool(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "ensure-runtime":
        sys.exit(_cli_ensure_runtime(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "ensure-peer-cli":
        sys.exit(_cli_ensure_peer_cli(sys.argv[2:]))

    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--skip-vscode", action="store_true")
    parser.add_argument("--skip-ai", action="store_true")
    args, _ = parser.parse_known_args()

    # standalone run: build minimal ctx
    ctx = {
        "base_dir": _sys.parent,
        "sys_dir":  _sys,
        "paths":    {"state": _sys / "data" / "state", "generated": _sys / "data" / "generated"},
        "args":     sys.argv[1:],
        "state":    {},
    }
    try:
        result = deploy(ctx)
        sys.exit(_exit_code(result))
    except Exception as e:
        print(f"\n[FATAL] {e}")
        traceback.print_exc()
        sys.exit(1)
