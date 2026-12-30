"""Download or import a pinned installer for manual review. Never run it."""

import os
import platform
import shutil
import tempfile
from time import monotonic as _clock
from pathlib import Path
from urllib.parse import urlsplit

from core import apps_artifact as artifact
from core import apps_catalog, env_lock, env_ops
from core.python_registry import _plain


def candidates(c):
    return {
        x["id"]: x["variants"][0]
        for x in c["items"].values()
        if x["owner"] == "handoff" and apps_catalog.installer_pin(x["variants"][0])
    }


def _installer_path(root, key, v):
    name = urlsplit(v["origin"]).path.split("/")[-1]
    if not name.lower().endswith((".exe", ".msi")) or len(artifact.parts(name)) != 1:
        raise ValueError("An exact installer file is required")
    rel = "/".join(
        ["data/setup-files/system", apps_catalog.valid_id(key), artifact.sha(v), name]
    )
    return _plain(root, rel)


def stage(root, key, v, *, offline=False, source=None):
    _plain(root, "data/state/env-op.lock")
    with env_lock.guard(root, env_ops.new_op_id("apps-handoff")):
        if env_ops.active_journal(root):
            raise ValueError("Repair pending")
        target = _installer_path(root, key, v)
        if target.exists():
            artifact.verify(target, v)
            return target
        if shutil.disk_usage(root).free < 2 * artifact.limit(v):
            raise ValueError("Insufficient installer staging space")
        cached = artifact.acquire(root, v, offline, source)
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            local = Path(tmp) / "stage"
            shutil.copyfile(cached, local)
            artifact.verify(local, v)
            os.replace(local, target)
        return target


def outcome(kind, code):
    if kind == "msi":
        return {
            0: "RECHECK",
            1602: "CANCELLED",
            3010: "REBOOT_PENDING",
            1641: "REBOOT_PENDING",
        }.get(code, "UNCONFIRMED")
    return "UNCONFIRMED"


def check_system(key, variant, path):
    """Run fixed checks only on the installed program explicitly selected by the user."""
    import re
    import subprocess

    name, product, feature = {
        "tesseract": ("tesseract.exe", r"tesseract v?", ["--list-langs"]),
        "espeak-ng": ("espeak-ng.exe", r"eSpeak NG text-to-speech: ", ["--voices"]),
        "libreoffice": ("soffice.com", r"LibreOffice ", ["--headless", "--help"]),
    }[key]
    report = {"id": key, "status": "UNCONFIRMED", "expected": variant["pin"]}
    path = path.absolute()
    if path.name.lower() != name or not path.is_file():
        return report | {"reason": f"Select the installed {name}"}

    with tempfile.TemporaryDirectory() as tmp:
        command = [str(path)]
        if key == "libreoffice":
            command.append("-env:UserInstallation=" + Path(tmp).as_uri())

        def probe(flags):
            result = subprocess.run(
                command + flags,
                timeout=15,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                cwd=tmp,
                check=True,
            )
            return result.stdout.decode("utf-8", errors="replace").strip()

        try:
            version = re.match(
                product + r"([0-9]+(?:\.[0-9]+)+)(?=\s|$)",
                probe(["--version"]),
                re.IGNORECASE,
            )
            pin = variant["pin"]
            if not version or not (
                version[1] == pin or version[1].startswith(pin + ".")
            ):
                return report | {"reason": "Missing or incompatible version"}
            report["version"] = version[1]
            output = probe(feature)
        except (OSError, subprocess.SubprocessError):
            return report | {"reason": "Installed program check failed"}

    if key == "tesseract":
        languages = [
            x
            for x in output.splitlines()
            if re.fullmatch(r"[a-z]{3}(?:_\w+)?", x) and x != "osd"
        ]
        report["languages"] = languages
        available = bool(languages)
    elif key == "espeak-ng":
        available = (path.parent / "espeak-ng-data").is_dir() and bool(
            re.search(r"^\s*\d+\s+\S+", output, re.MULTILINE)
        )
    else:
        available = "--convert-to" in output
    if not available:
        return report | {"reason": "Required feature unavailable"}
    return report | {"status": "EXTERNAL", "feature": feature[-1]}


class _ReviewTicket:
    """A process-local decision for exactly one operation and pinned artifact."""

    @staticmethod
    def _binding(root, key, variant, purpose):
        from core import apps_store
        from core.apps_plan import digest

        return digest([apps_store._root_id(root), platform.node(), os.getpid(),
                       key, variant, purpose])

    def __init__(self, root, key, variant, purpose):
        self.binding = self._binding(root, key, variant, purpose)
        self.deadline = _clock() + 600

    def consume(self, root, key, variant, purpose):
        from core import apps_store

        binding, self.binding = self.binding, None
        if binding is None:
            raise apps_store.Stale("Review already consumed")
        if self._binding(root, key, variant, purpose) != binding:
            raise apps_store.Stale("Review context changed")
        target = _installer_path(root, key, variant)
        artifact.verify(target, variant)
        if _clock() >= self.deadline:
            raise apps_store.Stale("Review expired. Start a new review.")
        return target


def system_result(root, key, *, code=None, source=None, detach=False, review=False):
    """Keep a local manual handoff observation, never an install authorization."""
    import json
    from core import apps_store
    from core.apps_plan import digest

    variant = candidates(apps_catalog.load(root)).get(key)
    if not variant:
        raise ValueError("Expected a pinned system product")
    path = _plain(root, f"data/state/apps/system/{key}.json")
    binding = digest([apps_store._root_id(root), platform.node(), variant])
    if review:
        target = _installer_path(root, key, variant)
        artifact.verify(target, variant)
        ticket = _ReviewTicket(root, key, variant, "reveal")
        approved = _confirm(
            f"{key} {variant['pin']} ({variant['exact_bytes']} bytes)\n"
            f"{target}\n{variant['origin']}\n{variant['integrity']}\n\n"
            "Open the folder only? Verify the publisher before manual installation. "
            "Installation may require administrator rights or a restart."
        )
        report = {"id": key, "status": "AWAITING_USER" if approved else "CANCELLED"}
    elif not detach and code is None and source is None:
        saved = apps_catalog.read(path) if path.is_file() else {}
        status = "UNCONFIRMED"
        if saved.get("binding") == binding and saved.get("status") in (
            "RECHECK", "CANCELLED", "REBOOT_PENDING", "AWAITING_USER"
        ):
            status = saved["status"]
        return {"id": key, "status": status}

    if source is not None:
        report = check_system(key, variant, source)
    elif not detach and not review:
        kind = urlsplit(variant["origin"]).path.lower().rsplit(".", 1)[-1]
        report = {"id": key, "status": outcome(kind, code), "reported_exit": code}

    _plain(root, "data/state/env-op.lock")
    with env_lock.guard(root, env_ops.new_op_id("apps-handoff")):
        if env_ops.active_journal(root):
            raise ValueError("Repair pending")
        if detach:
            path.unlink(missing_ok=True)
            return {"id": key, "status": "DETACHED"}
        if review:
            current = candidates(apps_catalog.load(root)).get(key)
            if digest([apps_store._root_id(root), platform.node(), current]) != binding:
                raise apps_store.Stale("Host, root or installer changed. Review again.")
            if approved:
                target = ticket.consume(root, key, current, "reveal")
        receipt = {"binding": binding, "status": report["status"]}
        if source is not None and report["status"] == "EXTERNAL":
            receipt.update(status="RECHECK", program=digest(str(source.absolute())))
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
            staged = Path(tmp) / "receipt"
            staged.write_text(json.dumps(receipt), encoding="utf-8")
            os.replace(staged, path)
    if review and approved:
        _reveal(target.parent)
    return report


OFFICE = {"word", "visio", "excel", "powerpoint"}


def office_registered(key):
    """A COM registration is a prerequisite only. Do not activate Office."""
    if os.name != "nt":
        return None
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, key + r".Application\CLSID") as k:
            return bool(winreg.QueryValueEx(k, None)[0])
    except FileNotFoundError:
        return False
    except OSError:
        return None


def _confirm(message):
    import ctypes

    if os.name != "nt":
        raise ValueError("Installer review requires Windows")
    # OK/Cancel with Cancel as the default. Only explicit OK can reveal a folder.
    answer = ctypes.windll.user32.MessageBoxW(None, message, "Engram installer review", 0x121)
    if not answer:
        raise ctypes.WinError()
    return answer == 1


def _reveal(directory):
    os.startfile(directory, "explore")
