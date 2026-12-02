"""Native selective installation proof for a disposable bootstrapped Windows checkout."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
SYSTEM = ROOT / "_sys"

PROBE = """
import json, sys, ssl, sqlite3
print(json.dumps({"version": sys.version.split()[0], "exe": sys.executable,
                  "prefix": sys.prefix, "base_prefix": sys.base_prefix}))
"""


def command(*argv, code=0, parse=True, cwd=ROOT, text_input=None):
    entry = ROOT / "engram.cmd"
    args = subprocess.list2cmdline(["python", *argv])
    line = f'cmd.exe /d /s /c ""{entry}" {args}"'
    result = subprocess.run(line, cwd=cwd, input=text_input, capture_output=True, encoding="utf-8", errors="replace", timeout=300)
    if result.returncode != code:
        raise RuntimeError(f"{argv[:3]} returned {result.returncode}: {result.stdout} {result.stderr}")
    return json.loads(result.stdout) if parse else result.stdout


def verify_online_install():
    sys.path.insert(0, str(SYSTEM))
    from core import env_manifest, python_cli

    # A fresh registry forces discovery, and an empty cache forces download.
    with tempfile.TemporaryDirectory(prefix="engram-online-") as temp:
        base = Path(temp)
        system = base / "_sys"
        cache = base / "cache"
        cache.mkdir()
        env_manifest.write_manifest(system, {"schema_version": env_manifest.SCHEMA_VERSION,
                                             "install_id": env_manifest.new_install_id(),
                                             "root": {"physical": temp, "logical": temp}})
        with redirect_stdout(StringIO()):
            online = python_cli.run({"sys_dir": system, "args": ["install", "3.12", "--cache-dir",
                                                                str(cache), "--yes", "--json"]})
            assert online["exit_code"] == 0, online
            inventory = python_cli.run({"sys_dir": system, "args": ["list", "--json"]})
        selected, = online["plan"]
        assert selected["series"] == "3.12" and selected["status"] == "INSTALLED"
        assert inventory["exit_code"] == 0, inventory
        assert online["revision"] == inventory["revision"] == 1
        installed = inventory["series"]["3.12"]
        executable = system / installed["executable_rel"]
        version = subprocess.check_output([executable, "-I", "-B", "--version"],
                                          cwd=base, text=True, timeout=30).strip()
        assert installed["version"] == selected["version"]
        assert version == f"Python {selected['version']}"
        return selected["version"]


def main(cache):
    if os.name != "nt" or not (SYSTEM / "env/python/python.exe").is_file():
        raise RuntimeError("Expected a disposable, bootstrapped Windows checkout.")
    default = command("where", "--json")["executable"]
    old = command("list", "--json")
    assert old["series"] == {}
    with tempfile.TemporaryDirectory(prefix="engram-install-") as empty:
        result = command("install", "3.14", "--offline", "--cache-dir", empty, "--yes", "--json", code=1)
        assert result["plan"][0]["status"] == "MISSING_CACHE"
    supported = ("3.12", "3.13", "3.14")
    args = ("--offline", "--cache-dir", str(cache), "--yes", "--json")
    preview = command("install", "--all-supported", "--dry-run", *args)
    assert {r["series"]: r["status"] for r in preview["plan"]} == dict.fromkeys(supported, "READY")
    assert command("list", "--json") == old
    first = command("install", "3.14", *args)
    assert first["revision"] == old["revision"] + 1
    current = command("list", "--json")
    assert set(current["series"]) == {"3.14"}
    added = command("install", "3.14", "3.13", *args)
    assert added["revision"] == first["revision"] + 1
    applied = command("install", "--all-supported", *args)
    assert applied["revision"] == added["revision"] + 1
    assert {r["series"]: r["status"] for r in applied["plan"]} == dict.fromkeys(supported, "INSTALLED")
    assert command("install", "--all-supported", *args)["revision"] == applied["revision"]
    assert command("where", "--json")["executable"] == default
    versions = {r["series"]: r["version"] for r in applied["plan"]}
    actual = {}
    for series in supported:
        # The probe lives outside the installation and its source contains no test-only launcher code.
        with tempfile.TemporaryDirectory(prefix="engram-probe-") as temp:
            script = Path(temp) / "probe.py"
            script.write_text(PROBE, encoding="ascii")
            result = command("run", series, "--", str(script))
        selected = Path(command("where", series, "--json")["executable"])
        assert selected.samefile(result["exe"]) and selected.parent.samefile(result["prefix"])
        assert selected.parent.samefile(result["base_prefix"])
        assert result["version"] == versions[series]
        actual[series] = result["version"]
    with tempfile.TemporaryDirectory(prefix="engram-isolated-") as temp:
        environments = {series: Path(temp) / ("isolated " + series) for series in actual}
        with ThreadPoolExecutor(max_workers=2) as executor:
            jobs = [executor.submit(command, "run", series, "--", "-I", "-B", "-m", "venv",
                                    "--copies", str(path), parse=False)
                    for series, path in environments.items()]
            for job in jobs:
                job.result()
        for series, path in environments.items():
            selected = Path(command("where", series, "--json")["executable"])
            probe = ("import json,sys,pip; print(json.dumps([sys.version.split()[0],sys.prefix,"
                     "sys.base_prefix,pip.__file__]))")
            output = subprocess.check_output([path / "Scripts/python.exe", "-I", "-B", "-c", probe],
                                             cwd=path, timeout=30)
            version, prefix, base, pip = json.loads(output)
            assert version == actual[series]
            assert Path(prefix).samefile(path) and Path(base).samefile(selected.parent)
            assert Path(pip).resolve().is_relative_to(path.resolve())
    with tempfile.TemporaryDirectory(prefix="engram-project-") as temp:
        project = Path(temp) / "project 한글"
        (project / ".git").mkdir(parents=True)
        child = project / "nested dir"
        child.mkdir()
        pin = command("pin", "3.13", "--json", cwd=child)
        assert pin["changed"] and Path(pin["pin"]).parent.samefile(project)
        executable = command("where", "3.13", "--json")["executable"]
        assert Path(command("where", "--json", cwd=child)["executable"]).samefile(executable)
        command("run", "3.14", "--", "--version", cwd=child, code=1, parse=False)
        version = command("run", "--", "--version", cwd=child, parse=False)
        assert version.strip() == f"Python {actual['3.13']}"
        (child / "python.cmd").write_text("@exit /b 66\n", encoding="ascii")
        before_use = os.environ.copy()
        shell = command("use", cwd=child, code=47, parse=False,
                        text_input="python --version\nexit 47\n")
        assert f"Python {actual['3.13']}" in shell
        assert os.environ == before_use
        command("use", "3.14", cwd=child, code=1, parse=False)
        assert command("unpin", "--json", cwd=child)["changed"]
        assert command("where", "--json", cwd=child)["executable"] == default

    online_version = verify_online_install()
    assert command("where", "--json")["executable"] == default
    print(json.dumps({"selective_install": "PASS", "installed": actual, "revision": applied["revision"],
                      "parallel_project_venvs": True, "exact_project_pin": True, "child_shell": True,
                      "online_installed": online_version,
                      "offline": True, "legacy_default_preserved": True}))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
