"""Static contracts for bootstrap.bat's Python policy (design sections 4.1 P9 and 6.4).

- Bootstrap installs only the validated pin; discovery is notice-only.
- The Python zip cache is versioned and carries a recorded sha256, so an offline re-bootstrap
  can reuse a verified cache and never trusts an unverified file.
"""
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
BOOTSTRAP = REPO_ROOT / "_sys" / "core" / "bootstrap.bat"


@pytest.fixture(scope="module")
def text() -> str:
    return BOOTSTRAP.read_text(encoding="utf-8")


def _line_no(text: str, needle: str) -> int:
    for i, line in enumerate(text.splitlines()):
        if needle in line:
            return i
    raise AssertionError(f"{needle!r} not found in bootstrap.bat")


# ---- pin-only bootstrap ------------------------------------------------------------

def test_bootstrap_never_auto_bumps_or_rewrites_the_pin(text):
    assert "_FRESH_ROOT" not in text
    assert "_PY_BUMP" not in text
    assert "runtimes.python.version=" not in text
    assert "ConvertTo-Json -Depth 10" not in text


def test_bootstrap_points_to_managed_updates(text):
    assert "engram update --only python" in text
    assert "engram update --check" in text
    assert "remove !SYS_DIR!\\env\\python" not in text


def test_skip_update_skips_only_the_notice_check(text):
    assert '--skip-update' in text
    assert 'if "!_SKIP_UPDATE!"=="0" (' in text
    assert "skips only this notice check" in text


# ---- versioned, verified cache -------------------------------------------------------

def test_cache_name_is_versioned_not_a_fixed_file(text):
    assert "python-bootstrap.zip" not in text
    assert "python-!PY_VER!-embed-amd64.zip" in text


def test_cache_has_recorded_sha256(text):
    assert ".sha256" in text
    assert "ComputeHash" in text
    assert "SHA256" in text.upper()


def test_verified_cache_is_reused_before_downloading(text):
    reuse = _line_no(text, "_CACHE_OK")
    download = _line_no(text, "Downloading Python embeddable zip")
    assert reuse < download


def test_download_is_hashed_after_it_succeeds(text):
    lines = text.splitlines()
    dl = _line_no(text, 'curl -fL "!PY_URL!"')
    after = "\n".join(lines[dl:dl + 25])
    assert "ComputeHash" in after


def test_declared_hash_is_enforced_when_runtimes_json_provides_one(text):
    assert "PY_SHA256" in text


# ---- batch hygiene (CONVENTION section 2) ------------------------------------------------

def test_bootstrap_stays_ascii_english_without_bom(text):
    raw = BOOTSTRAP.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), "UTF-8 BOM breaks the first cmd.exe command"
    assert all(ord(ch) < 128 for ch in text), "non-ASCII characters are forbidden in .bat files"
    assert "chcp" not in text.lower().replace("chcp is prohibited", "")


def test_hash_commands_escape_single_quotes_in_the_path(text):
    # cross-review ag.deepthink: a quote in the path would end the PowerShell string
    assert "_ZIP_PS" in text
    assert "!ZIP_PATH:'=''!" in text
    assert "-LiteralPath '!ZIP_PATH!'" not in text


def test_full_setup_checks_pip_on_retry_before_dispatch(text):
    assert 'curl -L "!GET_PIP_URL!"' not in text
    check = text.index("bootstrap_pip.py")
    assert text.index("Python bootstrap postcondition failed") < check < text.index("Handing over")
    assert "if errorlevel 1 exit /b 1" in text[check:text.index("Handing over")]


@pytest.mark.parametrize("failure", ["download", "checksum", "install", "postcondition"])
def test_pip_bootstrap_preserves_cache_and_retries(tmp_path, monkeypatch, failure):
    import hashlib
    import subprocess
    from core import bootstrap_pip as bootstrap

    cache = tmp_path / "setup files" / "get-pip.py"
    cache.parent.mkdir()
    cache.write_bytes(b"previous copy")
    valid = b"reviewed bootstrap"
    monkeypatch.setattr(bootstrap, "GET_PIP_SHA256", hashlib.sha256(valid).hexdigest())
    installed = False
    runs = []

    def run(args, **kwargs):
        nonlocal installed
        if args[0] == "curl.exe":
            Path(args[-1]).write_bytes(b"incomplete" if failure in ("download", "checksum") else valid)
            if failure == "download":
                raise subprocess.CalledProcessError(22, args)
        elif "-m" in args:
            return subprocess.CompletedProcess(args, 0 if installed else 1)
        else:
            runs.append(Path(args[2]).read_bytes())
            if failure == "install":
                raise subprocess.CalledProcessError(1, args)
            installed = failure != "postcondition"
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises((RuntimeError, subprocess.CalledProcessError)):
        bootstrap.ensure_pip(cache, "https://bootstrap.pypa.io/get-pip.py")
    assert cache.read_bytes() == b"previous copy"
    assert runs == ([] if failure in ("download", "checksum") else [valid])
    assert list(cache.parent.iterdir()) == [cache]
    failure = None
    bootstrap.ensure_pip(cache, "https://bootstrap.pypa.io/get-pip.py")
    assert installed and cache.read_bytes() == valid
    count = len(runs)
    bootstrap.ensure_pip(cache, "https://bootstrap.pypa.io/get-pip.py")
    assert len(runs) == count


def test_pip_bootstrap_reuses_reviewed_cache(tmp_path, monkeypatch):
    import hashlib
    import subprocess
    from core import bootstrap_pip as bootstrap

    cache = tmp_path / "get-pip.py"
    cache.write_bytes(b"verified")
    monkeypatch.setattr(bootstrap, "GET_PIP_SHA256", hashlib.sha256(cache.read_bytes()).hexdigest())
    results = iter([False, True])
    monkeypatch.setattr(bootstrap, "_ready", lambda: next(results))
    commands = []
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: commands.append(args))
    bootstrap.ensure_pip(cache, "https://bootstrap.pypa.io/get-pip.py")
    assert len(commands) == 1 and Path(commands[0][2]) == cache


@pytest.mark.parametrize("mode", ["online", "offline", "bad-download", "verified"])
def test_update_uses_only_reviewed_bootstrap_without_overwriting_local_copy(tmp_path, monkeypatch, mode):
    import hashlib
    from core import python_manager

    script = tmp_path / "get-pip.py"
    reviewed = b"reviewed fixture"
    original = reviewed if mode == "verified" else b"incomplete or customized"
    script.write_bytes(original)
    monkeypatch.setattr(python_manager, "GET_PIP_SHA256", hashlib.sha256(reviewed).hexdigest())
    requests = []

    def download(url, path):
        requests.append(url)
        path.write_bytes(b"truncated" if mode == "bad-download" else reviewed)

    if mode in ("offline", "bad-download"):
        with pytest.raises(RuntimeError, match="Bootstrap checksum mismatch"):
            with python_manager._verified_bootstrap(script, mode == "offline", download):
                pytest.fail("Unverified script reached the runner")
    else:
        with python_manager._verified_bootstrap(script, mode == "verified", download) as selected:
            assert selected.read_bytes() == reviewed
            assert (selected == script) == (mode == "verified")
    assert requests == (["https://bootstrap.pypa.io/get-pip.py"] if mode in ("online", "bad-download") else [])
    assert script.read_bytes() == original
    assert list(tmp_path.iterdir()) == [script]


@pytest.mark.parametrize("damage", ["seed", "wheel", "extra", None])
def test_T099_disconnected_pip_uses_only_reviewed_media(tmp_path, monkeypatch, damage):
    import hashlib
    from core import bootstrap_pip as bootstrap

    seed = tmp_path / "get-pip.py"
    seed.write_bytes(b"seed")
    wheels = tmp_path / "wheelhouse"
    wheels.mkdir()
    wheel = wheels / "pip-1-py3-none-any.whl"
    wheel.write_bytes(b"wheel")
    lock = tmp_path / "reviewed.lock"
    lock.write_text("pip==1 --hash=sha256:" + hashlib.sha256(b"wheel").hexdigest() + "\n")
    monkeypatch.setattr(bootstrap, "GET_PIP_SHA256", hashlib.sha256(b"seed").hexdigest())
    monkeypatch.setattr(bootstrap, "WHEEL_LOCK", lock)
    calls = []
    monkeypatch.setattr(bootstrap.subprocess, "run", lambda args, **kw: calls.append((args, kw)))
    monkeypatch.setattr(bootstrap, "_ready", lambda: bool(calls))
    if damage:
        if damage == "seed":
            seed.write_bytes(b"incomplete")
        elif damage == "wheel":
            wheel.write_bytes(b"bad")
            # A matching lock supplied alongside a bad wheel cannot change policy.
            (tmp_path / "requirements.txt").write_text("pip==1 --hash=sha256:" + hashlib.sha256(b"bad").hexdigest())
        else:
            (wheels / "extra.whl").write_bytes(b"extra")
        with pytest.raises(ValueError):
            bootstrap.install_offline(tmp_path)
        assert not calls
        return
    monkeypatch.setenv("PIP_FIND_LINKS", "https://example.invalid")
    bootstrap.install_offline(tmp_path)
    assert len(calls) == 1
    command, options = calls[0]
    assert Path(command[2]) == seed and "--no-index" in command and "--no-cache-dir" in command
    assert Path(command[command.index("--find-links") + 1]) == wheels
    assert "PIP_FIND_LINKS" not in options["env"]
