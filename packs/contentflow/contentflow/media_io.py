"""Bounded local file and process helpers for ContentFlow media adapters."""
from hashlib import file_digest, sha256
import os
from pathlib import Path
import re
import subprocess


def local_path(value):
    path = Path(value).absolute()
    if str(path).replace("\\", "/").startswith("//"):
        raise ValueError("expected a local file")
    for part in (*reversed(path.parents), path):
        if part.is_symlink() or part.is_junction():
            raise ValueError("linked input paths are unsupported")
    return path


def local_file(value):
    path = local_path(value)
    if not path.is_file():
        raise ValueError("expected a regular file")
    return path


def file_sha256(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def read(path, limit):
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("file exceeds byte limit")
    return data


def pinned(value, limit):
    filename, expected = value
    if not re.fullmatch(r"[a-f0-9]{64}", expected):
        raise ValueError("expected a lowercase SHA-256 hash")
    path = local_file(filename)
    data = read(path, limit)
    if sha256(data).hexdigest() != expected:
        raise ValueError(f"file hash mismatch for {path.name}")
    return path, data


def run_tool(stage, argv, cwd, *, input_bytes=None):
    options = {"stdin": subprocess.DEVNULL} if input_bytes is None else {"input": input_bytes}
    try:
        subprocess.run(argv, cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       check=True, timeout=30, env=os.environ | {"OMP_THREAD_LIMIT": "1"}, **options)
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"{stage} timed out") from exc
    except subprocess.CalledProcessError as exc:
        raise ValueError(f"{stage} failed with exit {exc.returncode}") from exc


def pinned_executable(value):
    path, _ = pinned(value, 32 * 1024 * 1024)
    if os.name == "nt" and path.suffix.lower() != ".exe":
        raise ValueError("expected a native Windows executable")
    return path
