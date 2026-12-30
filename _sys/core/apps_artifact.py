"""Bounded, digest-pinned file delivery. No catalog commands or installer execution."""

import hashlib
import os
import re
import shutil
import stat
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

from core.apps_plan import limit
from core.python_registry import _plain

ORIGINS = frozenset(
    {
        "github.com",
        "raw.githubusercontent.com",
        "gitlab.com",
        "huggingface.co",
        "download.documentfoundation.org",
        "www.voidtools.com",
    }
)
MIRRORS = frozenset(
    {
        "release-assets.githubusercontent.com",
        "objects.githubusercontent.com",
        "cdn-lfs.huggingface.co",
        "cas-bridge.xethub.hf.co",
        "storage.googleapis.com",
    }
)


def check_url(url, redirect=False):
    p = urlsplit(url)
    if (
        p.scheme != "https"
        or p.netloc not in (ORIGINS | MIRRORS if redirect else ORIGINS)
        or p.fragment
        or "\\" in url
    ):
        raise ValueError("Unapproved app download origin")


class _Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl, True)
        src, dst = urlsplit(req.full_url), urlsplit(newurl)
        mirrors = {
            "github.com": {
                "release-assets.githubusercontent.com": "/github-production-release-asset/",
                "objects.githubusercontent.com": "/github-production-release-asset/",
            },
            "huggingface.co": {
                "cdn-lfs.huggingface.co": "/",
                "cas-bridge.xethub.hf.co": "/xet-bridge-us/",
            },
            "gitlab.com": {"storage.googleapis.com": "/gitlab-"},
        }
        prefix = mirrors.get(src.netloc, {}).get(dst.netloc)
        if (src.netloc, src.path) != (dst.netloc, dst.path) and not (
            prefix and dst.path.startswith(prefix)
        ):
            raise ValueError("Redirect outside approved app path")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def hashed(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def sha(v):
    if not re.fullmatch("sha256:[a-f0-9]{64}", v["integrity"]):
        raise ValueError("A pinned SHA-256 is required")
    return v["integrity"][7:]


def cached_path(root, v):
    return _plain(root, "data/setup-files/apps/" + sha(v))


def verify(path, v):
    if not path.is_file() or path.stat().st_size > limit(v) or hashed(path) != sha(v):
        raise ValueError("Payload does not match its pinned digest or bounds")
    if v.get("exact_bytes") and path.stat().st_size != v["exact_bytes"]:
        raise ValueError("Payload byte count changed")


def acquire(root, v, offline=False, source=None):
    path = cached_path(root, v)
    if path.exists():
        verify(path, v)
        return path
    if offline and source is None:
        raise ValueError("Missing offline payload")
    check_url(v["origin"])
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / "payload"

        def incoming():
            if source is not None:
                return Path(source).open("rb")
            return urllib.request.build_opener(_Redirect()).open(
                v["origin"], timeout=30
            )

        with incoming() as stream, staged.open("xb") as out:
            while chunk := stream.read(1 << 20):
                if out.tell() + len(chunk) > limit(v):
                    raise ValueError("Transfer limit exceeded")
                out.write(chunk)
        verify(staged, v)
        os.replace(staged, path)
    return path


def parts(name):
    tokens = name.split("/")
    if len(tokens) > 40 or any(
        not t
        or t.endswith((" ", "."))
        or re.search(r'[\\:*?"<>|\x00-\x1f]', t)
        or re.match(r"(?i)^(con|aux|prn|nul|com[0-9]|lpt[0-9])($|\.)", t)
        for t in tokens
    ):
        raise ValueError("Invalid archive path")
    return tokens


def extract(path, folder, v):
    verify(path, v)
    if v["format"] in ("file", "exe"):
        target = folder.joinpath(*parts(v["bins"][0]))
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        return
    if v["format"] != "zip":
        raise ValueError("Manual handling required")
    with zipfile.ZipFile(path) as z:
        if len(z.infolist()) > 20000:
            raise ValueError("Too many archive entries")
        total, seen = 0, set()
        for m in z.infolist():
            name = m.filename.removesuffix("/")
            dest = folder.joinpath(*parts(name))
            total += m.file_size
            if (
                m.orig_filename != m.filename
                or total > limit(v) * 8
                or name.casefold() in seen
                or stat.S_IFMT(m.external_attr >> 16)
                not in (0, stat.S_IFREG, stat.S_IFDIR)
                or m.external_attr & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                raise ValueError("Invalid or oversized archive member")
            seen.add(name.casefold())
            if not m.is_dir():
                dest.parent.mkdir(parents=True, exist_ok=True)
                with z.open(m) as src, dest.open("xb") as out:
                    shutil.copyfileobj(src, out, 1 << 20)


def run_extractor(argv, *, timeout):
    import subprocess

    try:
        return subprocess.run(
            argv,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("7zr timed out") from exc


def unpack_7zip(archive, folder, v, exe, extractor):
    """Dedicated full 7-Zip SFX path. Only the pinned standalone 7zr may run."""
    if v["id"] != "7zip" or extractor["id"] != "7zr" or v["pin"] != extractor["pin"]:
        raise ValueError("Incorrect 7zr prerequisite")
    verify(archive, v)
    verify(exe, extractor)
    listing = run_extractor([str(exe), "l", "-slt", str(archive)], timeout=30)
    text = listing.stdout
    header = re.search(r"(?m)^-{10,}\r?$", text)
    if (
        listing.returncode
        or len(text) > 1048576
        or not header
        or "Type = 7z" not in text[: header.start()]
    ):
        raise ValueError("Unrecognized SFX")
    expected = {}
    count = 0
    for block in re.split(r"\r?\n\s*\r?\n", text[header.end() :].strip()):
        fields = [line.split(" = ", 1) for line in block.splitlines() if " = " in line]
        data = dict(fields)
        raw = data.get("Path", "")
        attr = data.get("Attributes", "")
        size = int(data.get("Size", "-1"))
        if (
            len(fields) != len(data)
            or not raw.isascii()
            or "L" in attr.upper()
            or not attr
            or data.get("Encrypted") != "-"
            or size < 0
            or set(data) & {"Symbolic Link", "Hard Link", "Reparse"}
        ):
            raise ValueError("Invalid 7-Zip entry")
        name = "/".join(parts(raw.replace(chr(92), "/"))).casefold()
        count += size
        if name in expected or len(expected) >= 512 or count > 64 * 1024**2:
            raise ValueError("7-Zip package exceeds bounds or repeats entries")
        expected[name] = None if "D" in attr.upper() else size
    files = {k: v for k, v in expected.items() if v is not None}
    if not {"7z.exe", "7z.dll", "7zfm.exe", "7zg.exe", "license.txt"} <= files.keys():
        raise ValueError("Incomplete 7-Zip package")
    verify(exe, extractor)
    verify(archive, v)
    result = run_extractor(
        [str(exe), "x", "-y", "-bd", "-o" + str(folder), str(archive)], timeout=60
    )
    if result.returncode:
        raise ValueError("7zr extraction failed")
    seen = {}
    for base, dirs, names in os.walk(folder, followlinks=False):
        for item in dirs + names:
            rel = (Path(base) / item).relative_to(folder).as_posix()
            target = _plain(folder, rel)
            if target.is_file():
                if rel.casefold() in seen:
                    raise ValueError("Duplicate output")
                seen[rel.casefold()] = target.stat().st_size
    if seen != files:
        raise ValueError("7zr output differs from manifest")


def verify_plugin(path):
    """Inspect the x64 DLL export names without loading vendor code."""
    import struct

    invalid = ValueError("Missing or incompatible x64 plugin DLL")
    if not path.is_file() or path.stat().st_size > 64 << 20:
        raise invalid
    data = path.read_bytes()

    def number(offset, size=4):
        if offset + size > len(data):
            raise invalid
        return int.from_bytes(data[offset : offset + size], "little")

    pe = number(60)
    if (
        data[:2] != b"MZ"
        or data[pe : pe + 6] != b"PE\0\0d\x86"
        or not number(pe + 22, 2) & 0x2000
        or number(pe + 24, 2) != 0x20B
        or number(pe + 20, 2) < 120
        or not number(pe + 132)
    ):
        raise invalid
    table = pe + 24 + number(pe + 20, 2)
    count = number(pe + 6, 2)
    if count > 96 or table + count * 40 > len(data):
        raise invalid
    sections = [
        struct.unpack_from("<III", data, table + i * 40 + 12) for i in range(count)
    ]

    def offset(rva, length):
        for start, size, pos in sections:
            if (
                start <= rva
                and rva + length <= start + size
                and pos + rva - start + length <= len(data)
            ):
                return pos + rva - start
        raise invalid

    export = offset(number(pe + 136), 40)
    count = number(export + 24)
    if not 6 <= count <= 4096:
        raise invalid
    names = offset(number(export + 32), 4 * count)
    required = {
        b"setInfo",
        b"getName",
        b"getFuncsArray",
        b"beNotified",
        b"messageProc",
        b"isUnicode",
    }
    for i in range(count):
        at = offset(number(names + 4 * i), 1)
        required.discard(data[at : at + 64].split(b"\0", 1)[0])
    if required:
        raise invalid


def _model_host(size):
    """Re-evaluate the destination host without starting the model service."""
    available = None
    if os.name == "nt":
        import ctypes

        class Memory(ctypes.Structure):
            _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
                        ("total", ctypes.c_uint64), ("available", ctypes.c_uint64),
                        ("remaining", ctypes.c_uint64 * 5)]

        info = Memory()
        info.length = ctypes.sizeof(info)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(info)):
            available = info.available
    elif hasattr(os, "sysconf"):
        try:
            available = os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
        except (ValueError, OSError):
            pass
    return {
        "logical_cpus": os.cpu_count(),
        "available_ram": available,
        "blob_bytes": size,
        "memory_review": "LOW" if available is not None and available < size else "REVIEW",
        "gpu_inference": "NOT_RUN",
    }


def verify_model(stack, folder, role):
    """Check an operator-pinned local Ollama model without contacting a server."""
    import json
    import tomllib

    from core.apps_catalog import valid_id

    with stack.open("rb") as stream:
        doc = tomllib.load(stream)
    if doc.get("schema") != 1 or role not in ("primary", "light"):
        raise ValueError("Choose primary or light from a schema 1 stack")
    models = doc["models"]
    name, tag = models[role].split(":")
    path = _plain(
        folder, f"manifests/registry.ollama.ai/library/{valid_id(name)}/{valid_id(tag)}"
    )
    with path.open("rb") as stream:
        raw = stream.read((1 << 20) + 1)
    if (
        len(raw) > 1 << 20
        or hashlib.sha256(raw).hexdigest() != models[role + "_digest"]
    ):
        raise ValueError("Model manifest differs from the selected pin")
    manifest = json.loads(raw)
    if (
        not isinstance(manifest, dict)
        or manifest.get("schemaVersion") != 2
        or not manifest.get("layers")
    ):
        raise ValueError("Expected a local model manifest with layers")
    entries = [manifest["config"], *manifest["layers"]]
    for item in entries:
        digest = sha({"integrity": item["digest"]})
        blob = _plain(folder, "blobs/sha256-" + digest)
        if (
            not blob.is_file()
            or blob.stat().st_size != item["size"]
            or hashed(blob) != digest
        ):
            raise ValueError(
                "Missing or changed model blob. Restore the pinned library before use."
            )
    return {
        "status": "FILES_VERIFIED",
        "blobs": len(entries),
        "hardware": _model_host(sum(item["size"] for item in entries)),
    }


def _npm_digest(item, variant, lock):
    import base64
    from core.apps_catalog import read

    package = variant.get("package")
    if item["owner"] != "peer" or variant["format"] != "npm_peer" or not package:
        raise ValueError("--lock is only for catalog npm peers")
    if not lock.is_file() or lock.stat().st_size > 16 << 20:
        raise ValueError("Expected a reviewed package-lock.json under 16 MiB")
    doc = read(lock)
    if not isinstance(doc, dict) or doc.get("lockfileVersion") not in (2, 3):
        raise ValueError("Use npm lockfile version 2 or 3")
    packages = doc.get("packages")
    entry = packages.get("node_modules/" + package) if isinstance(packages, dict) else None
    if (
        not isinstance(entry, dict) or entry.get("link")
        or entry.get("version") != variant["pin"]
        or entry.get("resolved") != variant["origin"]
        or not isinstance(entry.get("integrity"), str)
        or not entry["integrity"].startswith("sha512-")
    ):
        raise ValueError("Expected the pinned package, version, source and SHA-512 integrity")
    raw = base64.b64decode(entry["integrity"][7:], validate=True)
    digest = "sha512:" + raw.hex()
    if len(raw) != 64 or variant["integrity"] not in ("", digest):
        raise ValueError("Invalid or conflicting npm integrity")
    return digest


def check_owner_file(item, path, *, lock=None):
    """Read-only check against an existing owner's declared download digest."""
    variant = item["variants"][0]
    integrity = _npm_digest(item, variant, lock) if lock else variant["integrity"]
    if not integrity and variant["format"] == "npm_peer":
        raise ValueError("Supply --lock with a reviewed package-lock.json")
    algorithm, _, expected = integrity.partition(":")
    if (
        item["owner"] not in ("core", "peer")
        or algorithm not in ("sha256", "sha3_256", "sha512")
        or not re.fullmatch("[0-9a-f]+", expected)
        or len(expected) != 2 * hashlib.new(algorithm).digest_size
    ):
        raise ValueError("No supported owner digest. Review with engram update --check")
    if not path.is_file():
        raise ValueError("Expected a downloaded file")
    with path.open("rb") as stream:
        actual = hashlib.file_digest(stream, algorithm).hexdigest()
    return {
        "id": item["id"],
        "algorithm": algorithm,
        "status": "MATCH" if actual == expected else "MISMATCH",
    }
