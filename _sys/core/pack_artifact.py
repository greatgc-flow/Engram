"""Acquire a verified pack archive before starting a lifecycle transaction."""
import http.client
import os
from pathlib import Path
import urllib.request

from core import env_lock
from core.network_download import TransferSizeError, copy_exact, download_exact
from core.pack_installed import ARTIFACT_CACHE, ARTIFACT_DIRS, _archive_members, cached_artifact
from core.pack_update_catalog import _ordinary, _require, read_metadata, validate_source_url
from core.python_registry import _plain


class _PackRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_source_url(newurl, redirect=True)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def validate_artifact_source(root, source):
    if source is None:
        return None
    supplied = Path(os.path.abspath(source))
    resolved = Path(source).resolve()
    for folder in ARTIFACT_DIRS:
        artifact_dir = Path(os.path.abspath(root / folder))
        _require(not supplied.is_relative_to(artifact_dir) and not resolved.is_relative_to(artifact_dir.resolve()),
                 "--from must point outside Engram's pack artifact directories")
    return resolved


def ensure_artifact(root, release, *, source=None, offline=False):
    """Reuse a local archive, copy an explicit ZIP, or download the signed catalog URL."""
    source = validate_artifact_source(root, source)
    try:
        path, _ = cached_artifact(root, release)
    except (OSError, ValueError) as exc:
        if source is None and (offline or release.source_url is None):
            raise ValueError(f"{exc} (use --from PATH to supply the approved ZIP).") from exc
    else:
        return path

    if source is None:
        validate_source_url(release.source_url)
    digest, size = release.artifact
    relative = f"{ARTIFACT_CACHE}/{digest}.zip"
    # Protect the partial through verification and publication, including after the stream closes.
    lock_path = _plain(root, relative + ".lock")
    try:
        _require(_ordinary(lock_path), "pack archive lock is occupied by a non-file")
    except FileNotFoundError:
        pass
    try:
        lock = env_lock.acquire(root, "pack-download", path=lock_path)
    except env_lock.EnvLockBusy as exc:
        raise ValueError("another pack download is in progress") from exc
    with lock:
        try:
            return cached_artifact(root, release)[0]
        except (OSError, ValueError):
            return _transfer(root, release, source, relative, size)


def _transfer(root, release, source, relative, size):
    target = _plain(root, relative)
    try:
        _require(_ordinary(target), "pack archive cache is occupied by a non-file")
    except FileNotFoundError:
        pass
    partial = _plain(root, relative + ".partial")
    try:
        partial.unlink(missing_ok=True)
        stream = partial.open("xb")
    except (PermissionError, FileExistsError) as exc:
        raise ValueError("another pack download is in progress") from exc
    try:
        with stream:
            if source is None:
                download_exact(release.source_url, stream, size, redirects=_PackRedirect(), user_agent="Engram-Pack")
            else:
                with source.open("rb") as local:
                    copy_exact(local, stream, size)
            stream.flush()
            os.fsync(stream.fileno())
        _archive_members(read_metadata(root, relative + ".partial", size), release)
        partial.replace(target)
    except BaseException as exc:
        partial.unlink(missing_ok=True)
        if isinstance(exc, TransferSizeError):
            raise ValueError(f"Pack archive {exc}.") from exc
        if source is None and isinstance(exc, (OSError, http.client.HTTPException)):
            raise ValueError(f"Pack download failed ({type(exc).__name__}).") from exc
        raise
    return target
