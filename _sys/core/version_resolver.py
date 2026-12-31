"""Measured latest-version discovery for portable runtime/tool entries.

This module reports discovery results only. It never installs, updates, or
rewrites runtimes.json.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

_SYS_DIR = Path(__file__).resolve().parents[1]
_PORTABLE_ROOT = _SYS_DIR.parent

sys.path.insert(0, str(_SYS_DIR / "core"))
from root import bootstrap_root_package  # noqa: E402
bootstrap_root_package(_SYS_DIR)

from _sys.core import provisioner, state_paths
_DEFAULT_CACHE = state_paths.discovery_cache(_SYS_DIR)

DEFAULT_CACHE_TTL_SECONDS = int(os.environ.get("ENGRAM_DISCOVERY_TTL_SECONDS", "14400"))

_GH_AUTH_STATUS: bool | None = None


# WIRING-EXEMPT: EXPORTED_API reason="Test fixture helper to reset memoized GitHub auth status between test runs."
def _reset_gh_auth_cache() -> None:
    global _GH_AUTH_STATUS
    _GH_AUTH_STATUS = None


def _is_cache_fresh(cached_entry: dict[str, Any], ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS) -> bool:
    if ttl_seconds <= 0:
        return False
    ts_str = cached_entry.get("last_checked_at")
    if not ts_str or not cached_entry.get("cached_latest_version"):
        return False
    try:
        dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - dt).total_seconds() < ttl_seconds
    except (ValueError, TypeError):
        return False


def _now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_cache(cache_path: Path) -> dict[str, Any]:
    data = provisioner.load_json_with_fallback(cache_path, exceptions=(OSError, json.JSONDecodeError))
    return data if isinstance(data, dict) else {}


def _save_cache(cache_path: Path, cache: dict[str, Any]) -> None:
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps(cache, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    except OSError:
        return


def _cache_get(cache: dict[str, Any], provider: str, discovery_id: str) -> dict[str, Any]:
    provider_cache = cache.get(provider, {})
    if not isinstance(provider_cache, dict):
        provider_cache = {}
    entry = provider_cache.get(discovery_id, {})
    return entry if isinstance(entry, dict) else {}


def _cache_put(
    cache_path: Path | None,
    cache: dict[str, Any],
    provider: str,
    discovery_id: str,
    values: dict[str, Any],
) -> None:
    if cache_path is None:
        return
    provider_cache = cache.setdefault(provider, {})
    if not isinstance(provider_cache, dict):
        provider_cache = {}
        cache[provider] = provider_cache
    current = provider_cache.get(discovery_id, {})
    if not isinstance(current, dict):
        current = {}
    current.update(values)
    current["last_checked_at"] = _now_utc()
    provider_cache[discovery_id] = current
    _save_cache(cache_path, cache)


def _response_body(response, bounded):
    raw = response.read(2_000_001) if bounded else response.read()
    if bounded and len(raw) > 2_000_000:
        raise OSError("Version response exceeds size limit")
    return raw


def _normalize_version(version: str) -> str:
    version = str(version).strip()
    return version[1:] if version.startswith("v") and len(version) > 1 else version


def _result(
    *,
    status: str,
    provider: str,
    discovery_id: str,
    latest_version: str | None = None,
    url: str | None = None,
    checksum_algo: str | None = None,
    checksum_value: str | None = None,
    checksum_source: str | None = None,
    source: str | None = None,
    checked_at: str | None = None,
    detail: str | None = None,
    error_type: str | None = None,
) -> dict[str, Any]:
    out = {
        "status": status,
        "provider": provider,
        "discovery_id": discovery_id,
    }
    if latest_version is not None:
        out["latest_version"] = latest_version
    if url is not None:
        out["url"] = url
    if checksum_algo is not None:
        out["checksum_algo"] = checksum_algo
    if checksum_value is not None:
        out["checksum_value"] = checksum_value
    if checksum_source is not None:
        out["checksum_source"] = checksum_source
    if source is not None:
        out["source"] = source
    if checked_at is not None:
        out["checked_at"] = checked_at
    if detail is not None:
        out["detail"] = detail
    if error_type is not None:
        out["error_type"] = error_type
    return out


def _header_get(headers: Any, key: str) -> str | None:
    if not headers:
        return None
    try:
        value = headers.get(key)
    except AttributeError:
        value = None
    if value is None:
        try:
            value = headers.get(key.lower())
        except AttributeError:
            value = None
    return str(value) if value is not None else None


def _split_gh_include(stdout: str) -> tuple[int | None, dict[str, str], str]:
    parts = re.split(r"\r?\n\r?\n", stdout, maxsplit=1)
    header_text = parts[0] if parts else ""
    body = parts[1] if len(parts) > 1 else ""
    lines = header_text.splitlines()
    status_code = None
    headers: dict[str, str] = {}
    if lines:
        match = re.search(r"\s(\d{3})\s", lines[0])
        if match:
            status_code = int(match.group(1))
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip()] = v.strip()
    return status_code, headers, body


def _gh_api_latest(discovery_id: str, etag: str | None) -> tuple[int, dict[str, str], str] | None:
    global _GH_AUTH_STATUS
    if not shutil.which("gh"):
        return None
    if _GH_AUTH_STATUS is None:
        try:
            auth = subprocess.run(
                ["gh", "auth", "status"],
                capture_output=True,
                encoding="utf-8", errors="replace",
                timeout=10,
            )
            _GH_AUTH_STATUS = (auth.returncode == 0)
        except (OSError, subprocess.TimeoutExpired):
            _GH_AUTH_STATUS = False
    if not _GH_AUTH_STATUS:
        return None

    args = ["gh", "api", "--include", f"repos/{discovery_id}/releases/latest"]
    if etag:
        args.extend(["-H", f"If-None-Match: {etag}"])
    try:
        cp = subprocess.run(args, capture_output=True, encoding="utf-8", errors="replace", timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None

    status_code, headers, body = _split_gh_include(cp.stdout)
    if status_code is None:
        return None
    return status_code, headers, body


# Order matters: "x86_64"/"amd64"/"x64" must be checked before the generic
# "x86" marker, since "x86" is a substring of "x86_64" (a false match there
# would misclassify a 64-bit asset as 32-bit).
_ARM_ASSET_MARKERS = ("aarch64", "arm64", "armv7", "armhf")
_X64_ASSET_MARKERS = ("x86_64", "x86-64", "amd64", "x64")
_X86_ASSET_MARKERS = ("i686", "i386", "x86")
_CHECKSUM_ASSET_MARKERS = ("sha256", "sha512", "checksums", ".sig", ".asc", ".sbom")


def _classify_windows_asset_arch(name: str) -> str:
    if any(marker in name for marker in _ARM_ASSET_MARKERS):
        return "arm"
    if any(marker in name for marker in _X64_ASSET_MARKERS):
        return "x64"
    if any(marker in name for marker in _X86_ASSET_MARKERS):
        return "x86"
    return "unknown"


def _pick_windows_asset(release: dict[str, Any]) -> str | None:
    """Deterministic asset selection: filter to real Windows archives/binaries,
    hard-exclude ARM builds and checksum/signature files, then prefer an
    explicit 64-bit x86 build. Previously this ranked assets by a substring
    score that missed "aarch64" (only checked "arm64") and missed "x86_64"
    (only checked "x64"/"amd64"), so a real x86_64 build and a real aarch64
    build could tie -- picking whichever GitHub happened to list first in
    that release's asset order (confirmed live: an aarch64 ripgrep build was
    proposed for an x86_64 machine, see runtimes.json history)."""
    assets = release.get("assets", [])
    if not isinstance(assets, list):
        return None
    candidates: list[tuple[str, str]] = []
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name", "")).lower()
        url = asset.get("browser_download_url")
        if not url:
            continue
        if not ("win" in name or "windows" in name):
            continue
        if any(marker in name for marker in _CHECKSUM_ASSET_MARKERS):
            continue
        if not name.endswith((".zip", ".exe", ".7z")):
            continue
        arch = _classify_windows_asset_arch(name)
        if arch == "arm":
            continue
        candidates.append((arch, str(url)))
    for wanted in ("x64", "x86", "unknown"):
        for arch, url in candidates:
            if arch == wanted:
                return url
    return None


def _github_from_http_result(
    *,
    discovery_id: str,
    status_code: int,
    headers: Any,
    body: str,
    cached: dict[str, Any],
    cache: dict[str, Any],
    cache_path: Path | None,
    asset_pattern: str | None = None,
) -> dict[str, Any]:
    provider = "github_releases"

    if status_code == 304:
        cached_version = cached.get("cached_latest_version")
        if cached_version:
            _cache_put(cache_path, cache, provider, discovery_id, {})
            return _result(
                status="ok",
                provider=provider,
                discovery_id=discovery_id,
                latest_version=str(cached_version),
                url=cached.get("cached_url"),
                checksum_algo=cached.get("checksum_algo"),
                checksum_value=cached.get("checksum_value"),
                checksum_source=cached.get("checksum_source"),
                source="cache_304",
            )
        return _result(
            status="error",
            provider=provider,
            discovery_id=discovery_id,
            detail="GitHub returned 304 but no cached_latest_version exists",
            error_type="cache_miss",
        )

    if status_code == 403:
        cached_version = cached.get("cached_latest_version")
        if cached_version:
            print(f"  [Warning] GitHub API rate limited for {discovery_id}; falling back to cached version {cached_version}")
            return _result(
                status="ok",
                provider=provider,
                discovery_id=discovery_id,
                latest_version=str(cached_version),
                url=cached.get("cached_url"),
                checksum_algo=cached.get("checksum_algo"),
                checksum_value=cached.get("checksum_value"),
                checksum_source=cached.get("checksum_source"),
                source="stale_cache_403",
                detail="GitHub rate limited; used stale cache",
            )
        return _result(
            status="discovery_unavailable",
            provider=provider,
            discovery_id=discovery_id,
            detail="GitHub discovery unavailable or rate limited",
            error_type="rate_limited",
        )

    if status_code != 200:
        return _result(
            status="error",
            provider=provider,
            discovery_id=discovery_id,
            detail=f"GitHub returned HTTP {status_code}",
            error_type="http_error",
        )

    try:
        release = json.loads(body)
    except json.JSONDecodeError as exc:
        return _result(
            status="error",
            provider=provider,
            discovery_id=discovery_id,
            detail=f"invalid GitHub JSON: {exc.msg}",
            error_type="parse_error",
        )

    tag = release.get("tag_name") or release.get("name")
    if not tag:
        return _result(
            status="error",
            provider=provider,
            discovery_id=discovery_id,
            detail="GitHub release has no tag_name",
            error_type="missing_version",
        )

    latest_version = _normalize_version(str(tag))
    checksum_algo = None
    checksum_value = None
    checksum_source = None

    if asset_pattern:
        pat = re.compile(asset_pattern, re.IGNORECASE)
        target_asset = None
        for a in release.get("assets", []):
            m = pat.search(a.get("name", ""))
            if m:
                target_asset = a
                if m.groups():
                    latest_version = _normalize_version(m.group(1))
                break
        if not target_asset:
            return _result(
                status="error",
                provider=provider,
                discovery_id=discovery_id,
                detail=f"no asset matching {asset_pattern}",
                error_type="missing_asset",
            )
        url = target_asset.get("browser_download_url")
        digest = target_asset.get("digest")
        if digest and str(digest).startswith("sha256:"):
            checksum_algo = "sha256"
            checksum_value = str(digest)[7:]
            checksum_source = "github_api_digest"
    else:
        url = _pick_windows_asset(release) or release.get("html_url")

    etag = _header_get(headers, "ETag")
    cache_values = {
        "cached_latest_version": latest_version,
        "cached_url": url,
        "checksum_algo": checksum_algo,
        "checksum_value": checksum_value,
        "checksum_source": checksum_source,
    }
    if etag:
        cache_values["etag"] = etag
    _cache_put(cache_path, cache, provider, discovery_id, cache_values)

    return _result(
        status="ok",
        provider=provider,
        discovery_id=discovery_id,
        latest_version=latest_version,
        url=url,
        checksum_algo=checksum_algo,
        checksum_value=checksum_value,
        checksum_source=checksum_source,
        source="github_api",
    )


def _resolve_github(
    discovery_id: str,
    cache_path: Path | None = None,
    asset_pattern: str | None = None,
    force_refresh: bool = False,
    ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS,
    *,
    observe_timeout: float | None = None,
) -> dict[str, Any]:
    cache_path = (cache_path or _DEFAULT_CACHE) if observe_timeout is None else None
    provider = "github_releases"
    cache = _load_cache(cache_path) if cache_path else {}
    cached = _cache_get(cache, provider, discovery_id)

    if not force_refresh and _is_cache_fresh(cached, ttl_seconds):
        return _result(
            status="ok",
            provider=provider,
            discovery_id=discovery_id,
            latest_version=str(cached.get("cached_latest_version")),
            url=cached.get("cached_url"),
            checksum_algo=cached.get("checksum_algo"),
            checksum_value=cached.get("checksum_value"),
            checksum_source=cached.get("checksum_source"),
            source="cache_ttl",
        )

    etag = cached.get("etag")

    gh_result = _gh_api_latest(discovery_id, str(etag) if etag else None) if observe_timeout is None else None
    if gh_result is not None:
        status_code, headers, body = gh_result
        return _github_from_http_result(
            discovery_id=discovery_id,
            status_code=status_code,
            headers=headers,
            body=body,
            cached=cached,
            cache=cache,
            cache_path=cache_path,
            asset_pattern=asset_pattern,
        )

    url = f"https://api.github.com/repos/{discovery_id}/releases/latest"
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "portable-dev-version-resolver"}
    if etag:
        headers["If-None-Match"] = str(etag)
    req = urllib.request.Request(url, headers=headers)

    try:
        with urllib.request.urlopen(req, timeout=observe_timeout or 30) as resp:
            body = _response_body(resp, observe_timeout is not None).decode("utf-8", errors="replace")
            return _github_from_http_result(
                discovery_id=discovery_id,
                status_code=int(resp.getcode()),
                headers=resp.headers,
                body=body,
                cached=cached,
                cache=cache,
                cache_path=cache_path,
                asset_pattern=asset_pattern,
            )
    except urllib.error.HTTPError as exc:
        body_bytes = exc.read() if observe_timeout is None and hasattr(exc, "read") else b""
        body = body_bytes.decode("utf-8", errors="replace") if isinstance(body_bytes, bytes) else str(body_bytes)
        return _github_from_http_result(
            discovery_id=discovery_id,
            status_code=int(exc.code),
            headers=exc.headers,
            body=body,
            cached=cached,
            cache=cache,
            cache_path=cache_path,
            asset_pattern=asset_pattern,
        )
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return _result(
            status="error",
            provider=provider,
            discovery_id=discovery_id,
            detail=str(exc),
            error_type="network_error",
        )


def _resolve_npm(package: str, *, timeout: float | None = None) -> dict[str, Any]:
    provider = "npm"
    encoded = urllib.parse.quote(package, safe="")
    req = urllib.request.Request(
        f"https://registry.npmjs.org/{encoded}/latest",
        headers={"User-Agent": "portable-dev-version-resolver"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout if timeout is not None else 30) as resp:
            if int(resp.getcode()) != 200:
                return _result(
                    status="error",
                    provider=provider,
                    discovery_id=package,
                    detail=f"npm returned HTTP {resp.getcode()}",
                    error_type="http_error",
                )
            data = json.loads(_response_body(resp, timeout is not None).decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        return _result(
            status="error",
            provider=provider,
            discovery_id=package,
            detail=f"npm returned HTTP {exc.code}",
            error_type="http_error",
        )
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return _result(
            status="error",
            provider=provider,
            discovery_id=package,
            detail=str(exc),
            error_type="network_error",
        )
    except json.JSONDecodeError as exc:
        return _result(
            status="error",
            provider=provider,
            discovery_id=package,
            detail=f"invalid npm JSON: {exc.msg}",
            error_type="parse_error",
        )

    version = data.get("version")
    if not version:
        return _result(
            status="error",
            provider=provider,
            discovery_id=package,
            detail="npm latest response has no version",
            error_type="missing_version",
        )
    dist = data.get("dist", {}) if isinstance(data.get("dist"), dict) else {}
    integrity = dist.get("integrity")
    return _result(
        status="ok",
        provider=provider,
        discovery_id=package,
        latest_version=str(version),
        url=dist.get("tarball"),
        checksum_algo="integrity" if integrity else None,
        checksum_value=str(integrity) if integrity else None,
        checksum_source="registry_integrity" if integrity else None,
        source="npm_registry",
    )


def _sqlite_rows_from_html(html: str) -> list[list[str]]:
    # sqlite.org's own data rows use a LITERAL "PRODUCT" constant in column 1
    # (documented on the page: "for convenient regular expression matching"),
    # so only the very first line (the true header) can be skipped by
    # content - every subsequent row also starts with "PRODUCT".
    rows: list[list[str]] = []
    for comment in re.findall(r"<!--(.*?)-->", html, flags=re.DOTALL):
        if "PRODUCT,VERSION,RELATIVE-URL,SIZE-IN-BYTES,SHA3-HASH" not in comment:
            continue
        reader = csv.reader(io.StringIO(comment.strip()))
        for i, row in enumerate(reader):
            if i == 0 or not row:
                continue
            if len(row) >= 5:
                rows.append([cell.strip() for cell in row[:5]])
    return rows


def _resolve_sqlite(discovery_id: str = "sqlite-tools-win-x64", *, timeout: float | None = None) -> dict[str, Any]:
    provider = "sqlite_org_page"
    req = urllib.request.Request(
        "https://www.sqlite.org/download.html",
        headers={"User-Agent": "portable-dev-version-resolver"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout if timeout is not None else 30) as resp:
            if int(resp.getcode()) != 200:
                return _result(
                    status="error",
                    provider=provider,
                    discovery_id=discovery_id,
                    detail=f"sqlite.org returned HTTP {resp.getcode()}",
                    error_type="http_error",
                )
            html = _response_body(resp, timeout is not None).decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return _result(
            status="error",
            provider=provider,
            discovery_id=discovery_id,
            detail=f"sqlite.org returned HTTP {exc.code}",
            error_type="http_error",
        )
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return _result(
            status="error",
            provider=provider,
            discovery_id=discovery_id,
            detail=str(exc),
            error_type="network_error",
        )

    for _product, version, rel_url, _size, sha3_hash in _sqlite_rows_from_html(html):
        # The CSV's PRODUCT column is a literal constant "PRODUCT" (per
        # sqlite.org's own page text) - the artifact is identified by its
        # filename in RELATIVE-URL instead, e.g. "sqlite-tools-win-x64".
        if discovery_id in rel_url:
            return _result(
                status="ok",
                provider=provider,
                discovery_id=discovery_id,
                latest_version=str(version),
                url=urllib.parse.urljoin("https://www.sqlite.org/", rel_url),
                checksum_algo="sha3_256",
                checksum_value=sha3_hash,
                checksum_source="sqlite_org_csv",
                source="sqlite_org_download_page",
            )

    return _result(
        status="error",
        provider=provider,
        discovery_id=discovery_id,
        detail=f"sqlite.org CSV has no row for {discovery_id}",
        error_type="not_found",
    )


def _feed_date(value: Any) -> date | None:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _support_phase(boundaries: set[tuple], today: date) -> str:
    if len(boundaries) != 1:
        return "UNKNOWN"
    released, support_end, eol = next(iter(boundaries))
    if support_end is None or eol is None or not released <= support_end <= eol:
        return "UNKNOWN"
    if today >= eol:
        return "EOL"
    if today >= support_end:
        return "SECURITY_ONLY"
    return "BUGFIX"


def _python_source_catalog(entries: list[dict], today: date) -> dict:
    """Describe dated CPython 3 releases. Only a separate artifact probe can confirm a binary."""
    releases = {}
    incomplete = False
    incomplete_series = set()
    for row in entries:
        version = str(row["latest"])
        if not re.fullmatch(r"3\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)", version):
            continue
        cycle, patch = version.rsplit(".", 1)
        released = _feed_date(row.get("releaseDate"))
        patched = _feed_date(row.get("latestReleaseDate"))
        if released is None or patched is None or patched < released:
            incomplete = True
            incomplete_series.add(cycle)
            continue
        if patched <= today:
            dates = released, _feed_date(row.get("support")), _feed_date(row.get("eol"))
            releases.setdefault(cycle, {}).setdefault(int(patch), set()).add(dates)

    series = {}
    for cycle in sorted(releases, key=lambda c: int(c.split(".")[1]), reverse=True):
        latest = max(releases[cycle])
        phase = _support_phase(releases[cycle][latest], today)
        if phase == "UNKNOWN":
            incomplete = True
            incomplete_series.add(cycle)
        series[cycle] = {
            "source_version": f"{cycle}.{latest}", "support_phase": phase,
            "windows_binary": None, "compatible_candidate": None,
        }

    return {
        "observed_on": today.isoformat(),
        "coverage": "PARTIAL" if incomplete or not series else "MEASURED",
        "series": series,
        **({"incomplete_series": sorted(incomplete_series)} if incomplete else {}),
    }


def _resolve_python(
    cache_path: Path | None = None, *, force_refresh: bool = False,
    ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS,
    timeout: float | None = None,
) -> dict[str, Any]:
    provider = "endoflife_python"
    cache = _load_cache(cache_path) if cache_path else {}
    cached = _cache_get(cache, provider, "python")
    today = datetime.now(timezone.utc).date()
    if not force_refresh and _is_cache_fresh(cached, ttl_seconds) and cached.get("result"):
        result = dict(cached["result"])
        catalog = result.get("source_catalog")
        if not isinstance(catalog, dict) or not _feed_date(catalog.get("observed_on")):
            result["source_catalog"] = {"observed_on": None, "coverage": "UNKNOWN", "series": {}}
        elif catalog["observed_on"] != today.isoformat():
            result["source_catalog"] = {**catalog, "coverage": "STALE"}
        return result
    req = urllib.request.Request(
        "https://endoflife.date/api/python.json",
        headers={"User-Agent": "portable-dev-version-resolver"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout if timeout is not None else 30) as resp:
            if int(resp.getcode()) != 200:
                return _result(
                    status="error",
                    provider=provider,
                    discovery_id="python",
                    detail=f"endoflife.date returned HTTP {resp.getcode()}",
                    error_type="http_error",
                )
            data = json.loads(_response_body(resp, timeout is not None).decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        return _result(
            status="error",
            provider=provider,
            discovery_id="python",
            detail=f"endoflife.date returned HTTP {exc.code}",
            error_type="http_error",
        )
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return _result(
            status="error",
            provider=provider,
            discovery_id="python",
            detail=str(exc),
            error_type="network_error",
        )
    except json.JSONDecodeError as exc:
        return _result(
            status="error",
            provider=provider,
            discovery_id="python",
            detail=f"invalid endoflife.date JSON: {exc.msg}",
            error_type="parse_error",
        )

    now_str = today.isoformat()
    releases = []
    patches = {}
    if not isinstance(data, list):
        data = []
    for entry in data:
        if not isinstance(entry, dict):
            continue
        cycle = str(entry.get("cycle", ""))
        version = str(entry.get("latest", ""))
        if (re.fullmatch(r"\d+\.\d+", cycle)
                and re.fullmatch(r"\d+\.\d+\.\d+", version)
                and version.startswith(cycle + ".")
                and str(entry.get("releaseDate", "")) <= now_str):
            releases.append(entry)
            previous = patches.get(cycle)
            if previous is None or tuple(map(int, version.split("."))) > tuple(map(int, previous.split("."))):
                patches[cycle] = version
    cycles = sorted(patches, key=lambda cycle: tuple(map(int, cycle.split("."))), reverse=True)
    latest = patches[cycles[0]] if cycles else None

    if not latest:
        return _result(
            status="error",
            provider=provider,
            discovery_id="python",
            detail="no active python version found",
            error_type="missing_version",
        )
    
    result = _result(
        status="ok",
        provider=provider,
        discovery_id="python",
        latest_version=latest,
        source="endoflife.date",
        detail="notice_only",
    )
    result["source_catalog"] = _python_source_catalog(releases, today)
    result["latest_minor_cycle"] = cycles[0]
    result["latest_patch_by_cycle"] = {cycle: patches[cycle] for cycle in cycles}
    if cache_path:
        _cache_put(cache_path, cache, provider, "python",
                   {"cached_latest_version": latest, "result": result})
    return result


def _resolve_vscode(discovery_id: str, cache_path: Path | None = None, *, timeout: float | None = None) -> dict[str, Any]:
    provider = "vscode_official"
    target = discovery_id or "win32-x64-archive"
    url = f"https://update.code.visualstudio.com/api/update/{target}/stable/latest"
    req = urllib.request.Request(url, headers={"User-Agent": "portable-dev-version-resolver"})
    try:
        with urllib.request.urlopen(req, timeout=timeout if timeout is not None else 30) as resp:
            code = int(resp.getcode())
            if code == 204:
                return _result(status="ok", provider=provider, discovery_id=discovery_id, detail="already current")
            if code != 200:
                return _result(status="error", provider=provider, discovery_id=discovery_id, detail=f"HTTP {code}", error_type="http_error")
            data = json.loads(_response_body(resp, timeout is not None).decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        return _result(status="error", provider=provider, discovery_id=discovery_id, detail=f"HTTP {exc.code}", error_type="http_error")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return _result(status="error", provider=provider, discovery_id=discovery_id, detail=str(exc), error_type="network_error")
    except json.JSONDecodeError as exc:
        return _result(status="error", provider=provider, discovery_id=discovery_id, detail=f"invalid JSON: {exc.msg}", error_type="parse_error")

    latest_version = data.get("name") or data.get("productVersion")
    download_url = data.get("url")
    sha256 = data.get("sha256hash")
    if not latest_version or not download_url:
        return _result(status="error", provider=provider, discovery_id=discovery_id, detail="missing name or url in update payload", error_type="missing_fields")

    return _result(
        status="ok",
        provider=provider,
        discovery_id=discovery_id,
        latest_version=_normalize_version(str(latest_version)),
        url=str(download_url),
        checksum_algo="sha256" if sha256 else None,
        checksum_value=str(sha256) if sha256 else None,
        checksum_source="vscode_update_api",
        source="vscode_official",
    )


def _resolve_nodejs_lts(
    discovery_id: str, cache_path: Path | None = None, *, observe_timeout: float | None = None,
) -> dict[str, Any]:
    provider = "nodejs_lts"
    url = "https://nodejs.org/dist/index.json"
    req = urllib.request.Request(url, headers={"User-Agent": "portable-dev-version-resolver"})
    try:
        with urllib.request.urlopen(req, timeout=observe_timeout or 30) as resp:
            if int(resp.getcode()) != 200:
                return _result(status="error", provider=provider, discovery_id=discovery_id, detail=f"HTTP {resp.getcode()}", error_type="http_error")
            data = json.loads(_response_body(resp, observe_timeout is not None).decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        return _result(status="error", provider=provider, discovery_id=discovery_id, detail=f"HTTP {exc.code}", error_type="http_error")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return _result(status="error", provider=provider, discovery_id=discovery_id, detail=str(exc), error_type="network_error")
    except json.JSONDecodeError as exc:
        return _result(status="error", provider=provider, discovery_id=discovery_id, detail=f"invalid JSON: {exc.msg}", error_type="parse_error")

    selected = None
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict) and item.get("lts") and "win-x64-zip" in item.get("files", []):
                selected = item
                break

    if not selected:
        return _result(status="error", provider=provider, discovery_id=discovery_id, detail="no active Node.js LTS found with win-x64-zip", error_type="missing_version")

    raw_ver = selected.get("version", "")
    latest_version = _normalize_version(raw_ver)
    dl_url = f"https://nodejs.org/dist/{raw_ver}/node-{raw_ver}-win-x64.zip"
    if observe_timeout is not None:
        return _result(status="ok", provider=provider, discovery_id=discovery_id, latest_version=latest_version)

    checksum_value = None
    try:
        shasums_url = f"https://nodejs.org/dist/{raw_ver}/SHASUMS256.txt"
        shasums_req = urllib.request.Request(shasums_url, headers={"User-Agent": "portable-dev-version-resolver"})
        with urllib.request.urlopen(shasums_req, timeout=15) as s_resp:
            text = s_resp.read().decode("utf-8", errors="replace")
            zip_name = f"node-{raw_ver}-win-x64.zip"
            for line in text.splitlines():
                if zip_name in line:
                    parts = line.split()
                    if parts:
                        checksum_value = parts[0].strip()
                    break
    except Exception:
        pass

    return _result(
        status="ok",
        provider=provider,
        discovery_id=discovery_id,
        latest_version=latest_version,
        url=dl_url,
        checksum_algo="sha256" if checksum_value else None,
        checksum_value=checksum_value,
        checksum_source="nodejs_shasums256",
        source="nodejs_org",
    )


def _resolve_engram_release(
    discovery_id: str,
    cache_path: Path | None = None,
    force_refresh: bool = False,
    ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS,
) -> dict[str, Any]:
    provider = "engram_release"
    candidate_zip = os.environ.get("ENGRAM_UPDATE_CANDIDATE_ZIP")
    if candidate_zip and candidate_zip.strip():
        cand_path = Path(candidate_zip.strip()).resolve()
        if not cand_path.is_file():
            return _result(
                status="error",
                provider=provider,
                discovery_id=discovery_id,
                detail=f"candidate zip not found: {cand_path}",
                error_type="missing_candidate_zip",
            )

        candidate_version = os.environ.get("ENGRAM_UPDATE_CANDIDATE_VERSION")
        if not candidate_version or not candidate_version.strip():
            import zipfile
            try:
                with zipfile.ZipFile(cand_path, "r") as zf:
                    for name in zf.namelist():
                        norm = name.replace("\\", "/")
                        if norm.endswith("_sys/core/version.json"):
                            vdata = json.loads(zf.read(name).decode("utf-8"))
                            candidate_version = vdata.get("version")
                            break
            except Exception as exc:
                return _result(
                    status="error",
                    provider=provider,
                    discovery_id=discovery_id,
                    detail=f"failed to read version from candidate zip: {exc}",
                    error_type="invalid_candidate_zip",
                )

        if not candidate_version:
            return _result(
                status="error",
                provider=provider,
                discovery_id=discovery_id,
                detail="candidate zip missing _sys/core/version.json and ENGRAM_UPDATE_CANDIDATE_VERSION unset",
                error_type="missing_candidate_version",
            )

        latest_version = _normalize_version(str(candidate_version))

        candidate_sha = os.environ.get("ENGRAM_UPDATE_CANDIDATE_SHA256", "").strip()
        if not re.fullmatch(r"[0-9a-fA-F]{64}", candidate_sha):
            return _result(
                status="error", provider=provider, discovery_id=discovery_id,
                detail="ENGRAM_UPDATE_CANDIDATE_SHA256 must contain an external SHA-256 digest",
                error_type="invalid_candidate_sha256",
            )
        if not isinstance(candidate_version, str) or not re.fullmatch(
            r"v?[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?(?:\+[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?",
            candidate_version,
        ):
            return _result(
                status="error", provider=provider, discovery_id=discovery_id,
                detail="candidate version must be a safe release version",
                error_type="invalid_candidate_version",
            )
        latest_version = _normalize_version(candidate_version)
        checksum_value = candidate_sha
        checksum_source = "candidate_env"

        return _result(
            status="ok",
            provider=provider,
            discovery_id=discovery_id,
            latest_version=latest_version,
            url=cand_path.as_uri(),
            checksum_algo="sha256",
            checksum_value=checksum_value,
            checksum_source=checksum_source,
            source="candidate_local",
        )

    cache_path = cache_path or _DEFAULT_CACHE
    cache = _load_cache(cache_path)
    cached = _cache_get(cache, provider, discovery_id)

    if not force_refresh and _is_cache_fresh(cached, ttl_seconds):
        return _result(
            status="ok",
            provider=provider,
            discovery_id=discovery_id,
            latest_version=str(cached.get("cached_latest_version")),
            url=cached.get("cached_url"),
            checksum_algo=cached.get("checksum_algo"),
            checksum_value=cached.get("checksum_value"),
            checksum_source=cached.get("checksum_source"),
            source="cache_ttl",
            checked_at=cached.get("last_checked_at"),
        )

    etag = cached.get("etag")

    gh_result = _gh_api_latest(discovery_id, str(etag) if etag else None)
    if gh_result is not None:
        status_code, headers, body = gh_result
    else:
        url = f"https://api.github.com/repos/{discovery_id}/releases/latest"
        req_headers = {"Accept": "application/vnd.github+json", "User-Agent": "portable-dev-version-resolver"}
        if etag:
            req_headers["If-None-Match"] = str(etag)
        req = urllib.request.Request(url, headers=req_headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                status_code = int(resp.getcode())
                headers = resp.headers
                body = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            status_code = int(exc.code)
            headers = exc.headers
            body_bytes = exc.read() if hasattr(exc, "read") else b""
            body = body_bytes.decode("utf-8", errors="replace") if isinstance(body_bytes, bytes) else str(body_bytes)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return _result(
                status="error",
                provider=provider,
                discovery_id=discovery_id,
                detail=str(exc),
                error_type="network_error",
            )

    if status_code == 304:
        cached_version = cached.get("cached_latest_version")
        if cached_version:
            _cache_put(cache_path, cache, provider, discovery_id, {})
            return _result(
                status="ok",
                provider=provider,
                discovery_id=discovery_id,
                latest_version=str(cached_version),
                url=cached.get("cached_url"),
                checksum_algo=cached.get("checksum_algo"),
                checksum_value=cached.get("checksum_value"),
                checksum_source=cached.get("checksum_source"),
                source="cache_304",
            )
        return _result(
            status="error",
            provider=provider,
            discovery_id=discovery_id,
            detail="GitHub returned 304 but no cached_latest_version exists",
            error_type="cache_miss",
        )

    if status_code == 403:
        cached_version = cached.get("cached_latest_version")
        if cached_version:
            print(f"  [Warning] GitHub API rate limited for {discovery_id}; falling back to cached version {cached_version}")
            return _result(
                status="ok",
                provider=provider,
                discovery_id=discovery_id,
                latest_version=str(cached_version),
                url=cached.get("cached_url"),
                checksum_algo=cached.get("checksum_algo"),
                checksum_value=cached.get("checksum_value"),
                checksum_source=cached.get("checksum_source"),
                source="stale_cache_403",
                detail="GitHub rate limited; used stale cache",
            )
        return _result(
            status="discovery_unavailable",
            provider=provider,
            discovery_id=discovery_id,
            detail="GitHub discovery unavailable or rate limited",
            error_type="rate_limited",
        )

    if status_code != 200:
        return _result(
            status="error",
            provider=provider,
            discovery_id=discovery_id,
            detail=f"GitHub returned HTTP {status_code}",
            error_type="http_error",
        )

    try:
        release = json.loads(body)
    except json.JSONDecodeError as exc:
        return _result(
            status="error",
            provider=provider,
            discovery_id=discovery_id,
            detail=f"invalid GitHub JSON: {exc.msg}",
            error_type="parse_error",
        )

    tag = release.get("tag_name") or release.get("name")
    if not tag:
        return _result(
            status="error",
            provider=provider,
            discovery_id=discovery_id,
            detail="GitHub release has no tag_name",
            error_type="missing_version",
        )

    latest_version = _normalize_version(str(tag))
    target_asset_name = f"Engram-v{latest_version}-portable-x64.zip"
    
    assets = release.get("assets", [])
    target_asset = None
    if isinstance(assets, list):
        for asset in assets:
            if isinstance(asset, dict) and str(asset.get("name")) == target_asset_name:
                target_asset = asset
                break

    if not target_asset:
        return _result(
            status="error",
            provider=provider,
            discovery_id=discovery_id,
            detail=f"no asset named {target_asset_name}",
            error_type="missing_asset",
        )
        
    url = target_asset.get("browser_download_url")
    if not url:
        return _result(
            status="error",
            provider=provider,
            discovery_id=discovery_id,
            detail="target asset has no browser_download_url",
            error_type="missing_url",
        )

    digest = target_asset.get("digest")
    if not digest or not str(digest).startswith("sha256:"):
        return _result(
            status="error",
            provider=provider,
            discovery_id=discovery_id,
            detail="release has no digest; refusing",
            error_type="missing_digest",
        )
        
    checksum_algo = "sha256"
    checksum_value = str(digest)[7:]

    etag_header = _header_get(headers, "ETag")
    cache_values = {
        "cached_latest_version": latest_version,
        "cached_url": str(url),
        "checksum_algo": checksum_algo,
        "checksum_value": checksum_value,
        "checksum_source": "github_api_digest"
    }
    if etag_header:
        cache_values["etag"] = etag_header
    _cache_put(cache_path, cache, provider, discovery_id, cache_values)

    return _result(
        status="ok",
        provider=provider,
        discovery_id=discovery_id,
        latest_version=latest_version,
        url=str(url),
        checksum_algo=checksum_algo,
        checksum_value=checksum_value,
        checksum_source="github_api_digest",
        source="github_api",
    )


def _installed_python_series(root):
    from core import python_registry
    try:
        inventory = python_registry.inventory(root)
    except (OSError, python_registry.RegistryError) as exc:
        return {"coverage": "UNKNOWN", "detail": str(exc)}
    registry = inventory["registry"]
    series = {}
    if registry:
        for minor, settings in registry["series"].items():
            active = settings["active_build"]
            series[minor] = {"active_build": active, "version": registry["builds"][active]["version"],
                             "sha256": registry["builds"][active]["sha256"]}
    return {"coverage": "MEASURED", "revision": inventory["revision"], "legacy": inventory["legacy"],
            "series": series}


def resolve_python_candidates(cache_path=None, *, force_refresh=False, ttl_seconds=DEFAULT_CACHE_TTL_SECONDS,
                              consumer_locks=None, receipts=(), registry_root=None):
    """Explicit provider check. Legacy Python discovery keeps its original network budget."""
    from core import python_provider
    source = _resolve_python(cache_path, force_refresh=force_refresh, ttl_seconds=ttl_seconds)
    if registry_root is not None:
        installed = _installed_python_series(Path(registry_root))
        source = {**source, "installed": installed}
        if installed["coverage"] != "MEASURED":
            consumer_locks = {}
    if source.get("status") != "ok":
        return source
    try:
        release = python_provider.fetch_release()
        detail = None
    except python_provider.ProviderError as exc:
        release, detail = None, str(exc)
    catalog = python_provider.assess(source["source_catalog"], release, consumer_locks or {}, receipts)
    if detail:
        catalog["binary_detail"] = detail
    return {**source, "source_catalog": catalog}


def resolve_latest(
    tool_name: str,
    provider: str,
    current_version: str,
    discovery_id: str,
    cache_path: Path | None = None,
    asset_pattern: str | None = None,
    force_refresh: bool = False,
    ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS,
    *,
    observe_timeout: float | None = None,
) -> dict[str, Any]:
    observe = {} if observe_timeout is None else {"observe_timeout": observe_timeout}
    request = {} if observe_timeout is None else {"timeout": observe_timeout}
    if observe_timeout is not None:
        cache_path = None
        if provider in {"engram_python_candidates", "engram_release"}:
            return _result(status="manual", provider=provider, discovery_id=discovery_id)
    if provider in ("github_releases", "github_releases_exact"):
        result = _resolve_github(
            discovery_id,
            cache_path,
            asset_pattern=asset_pattern,
            force_refresh=force_refresh,
            ttl_seconds=ttl_seconds,
            **observe,
        )
    elif provider == "vscode_official":
        result = _resolve_vscode(discovery_id, cache_path, **request)
    elif provider == "nodejs_lts":
        result = _resolve_nodejs_lts(discovery_id, cache_path, **observe)
    elif provider == "npm":
        result = _resolve_npm(discovery_id, **request)
    elif provider == "sqlite_org_page":
        result = _resolve_sqlite(discovery_id, **request)
    elif provider == "engram_python_candidates":
        result = resolve_python_candidates(cache_path, force_refresh=force_refresh, ttl_seconds=ttl_seconds,
                                           registry_root=_SYS_DIR)
        result = {**result, "provider": provider}
    elif provider == "endoflife_python":
        result = _resolve_python(cache_path, force_refresh=force_refresh, ttl_seconds=ttl_seconds, **request)
    elif provider == "engram_release":
        result = _resolve_engram_release(
            discovery_id,
            cache_path,
            force_refresh=force_refresh,
            ttl_seconds=ttl_seconds,
        )
    elif provider == "manual":
        result = _result(status="manual", provider=provider, discovery_id=discovery_id)
    else:
        result = _result(
            status="error",
            provider=provider,
            discovery_id=discovery_id,
            detail=f"unsupported discovery_provider: {provider}",
            error_type="unsupported_provider",
        )

    result["tool"] = tool_name
    result["current_version"] = current_version
    return result
