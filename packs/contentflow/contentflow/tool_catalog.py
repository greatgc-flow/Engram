"""Bundled tool metadata and bounded HTTPS artifact transfer."""
from hashlib import sha256
from importlib.resources import files
import json
import re
from urllib.parse import urlsplit
from urllib.request import HTTPSHandler, HTTPRedirectHandler, build_opener

GROUPS = ("ocr", "speech", "media", "docs")


def catalog():
    entries = json.loads(files("contentflow").joinpath("tools.json").read_text(encoding="utf-8"))
    by_id = {}
    for entry in entries:
        tool_id, version = entry["id"], entry["version"]
        if (not re.fullmatch(r"[a-z][a-z0-9-]*", tool_id) or tool_id in by_id
                or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", version) or version.endswith(".")):
            raise ValueError("invalid tool ID or version in catalog")
        if entry.get("group") not in GROUPS:
            raise ValueError(f"invalid group in catalog for {tool_id}")
        by_id[tool_id] = entry
    return by_id


def require_https(url):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None:
        raise ValueError("tool downloads require HTTPS URLs without credentials")


class HTTPSRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        require_https(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def copy_artifact(source, limit, target=None):
    digest = sha256()
    size = 0
    while chunk := source.read(min(1024 * 1024, limit - size + 1)):
        size += len(chunk)
        if size > limit:
            raise ValueError("tool artifact exceeds max_bytes")
        digest.update(chunk)
        if target is not None:
            target.write(chunk)
    return digest.hexdigest(), size


def download(url, limit, target=None):
    require_https(url)
    opener = build_opener(HTTPSHandler(), HTTPSRedirects())
    with opener.open(url, timeout=30) as response:
        require_https(response.geturl())
        return copy_artifact(response, limit, target)
