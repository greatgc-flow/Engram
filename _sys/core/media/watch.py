"""Read published markitdown-gc reports and serve only a private loopback view."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
from pathlib import Path
import re
from secrets import token_urlsafe
import stat
from time import monotonic

from core.media.plan import read_local_json

_RUN = re.compile(r"[a-f0-9]{32}")
_REPARSE = stat.FILE_ATTRIBUTE_REPARSE_POINT


def _plain(info, kind):
    return kind(info.st_mode) and not getattr(info, "st_file_attributes", 0) & _REPARSE


def _directory(path):
    if not _plain(path.lstat(), stat.S_ISDIR):
        raise ValueError("Reports must be in an ordinary local directory")


def _signature(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _latest(root):
    newest = None
    with os.scandir(root) as entries:
        for index, entry in enumerate(entries, start=1):
            if index > 4096:
                raise ValueError("Reports directory has too many entries")
            if not _RUN.fullmatch(entry.name) or not _plain(entry.stat(follow_symlinks=False), stat.S_ISDIR):
                continue
            path = Path(entry.path) / "results.json"
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if _plain(info, stat.S_ISREG):
                key = info.st_mtime_ns, entry.name
                if newest is None or key > newest[0]:
                    newest = key, path, _signature(info)
    return newest


class ReportWatch:
    def __init__(self, root, accept, *, interval=2):
        if str(root).replace("\\", "/").startswith("//"):
            raise ValueError("network paths are unsupported")
        self.root = root.absolute()
        self.accept = accept
        self.interval = interval
        self.revision = 0
        self.model = None
        self.status = "waiting"
        self._checked_at = float("-inf")
        self._accepted = None
        self._attempted = None
        self._validate_root()

    def _validate_root(self):
        for folder in (*reversed(self.root.parents), self.root):
            _directory(folder)

    def _status(self, value):
        if value != self.status:
            self.status = value
            self.revision += 1

    def refresh(self):
        now = monotonic()
        if now - self._checked_at < self.interval:
            return
        self._checked_at = now
        try:
            self._validate_root()
            candidate = _latest(self.root)
            if candidate is None or (self._accepted is not None and candidate[0] < self._accepted[0]):
                self._status("waiting" if self.model is None else "stale")
                return
            if candidate == self._accepted:
                self._status("current")
                return
            if candidate == self._attempted:
                self._status("invalid" if self.model is None else "stale")
                return
            _, path, signature = candidate
            _directory(path.parent)
            document = read_local_json(path, 2 * 1024 * 1024)
            _directory(path.parent)
            if _signature(path.lstat()) != signature:
                raise ValueError("report changed during reading")
            self._attempted = candidate
            model = self.accept(document)
        except (OSError, ValueError, RecursionError):
            self._status("invalid" if self.model is None else "stale")
            return
        self._accepted = candidate
        self.model = model
        self.status = "current"
        self.revision += 1


def server(content):
    path = "/" + token_urlsafe(32) + "/"

    class Handler(BaseHTTPRequestHandler):
        timeout = 4

        def log_message(self, *args):
            pass  # The private URL and report contents do not belong in request logs.

        def _respond(self, status, body=b"", tag=None):
            self.send_response(status)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            if status == 200:
                self.send_header("Content-Type", "text/html; charset=utf-8")
            if status == 405:
                self.send_header("Allow", "GET")
            if tag is not None:
                self.send_header("ETag", tag)
            if status != 304:
                self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if body:
                self.wfile.write(body)

        def do_GET(self):
            host = f"127.0.0.1:{self.server.server_port}"
            origins = self.headers.get_all("Origin", [])
            if (self.headers.get_all("Host", []) != [host]
                    or origins not in ([], [f"http://{host}"])
                    or self.headers.get("Sec-Fetch-Site") == "cross-site"):
                self._respond(403)
            elif self.path != path:
                self._respond(404)
            else:
                tag, body = content()
                if self.headers.get("If-None-Match") == tag:
                    self._respond(304, tag=tag)
                else:
                    self._respond(200, body, tag)

        def do_POST(self):
            self._respond(405)

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    httpd.portal_path = path
    return httpd
