"""Exercise embedded Python and index preview without external services."""

from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from threading import Thread

import pytest

from apps_pip_fixture import apply, mutable_original, offline_pip, pip_source, preview, runtime_home, wheel
from apps_pip_fixture import receipt as environment_receipt
from core import apps_cli, apps_environment_ops, apps_store, doctor, env_ops


@pytest.fixture
def embedded(tmp_path):
    copied = os.environ.get("ENGRAM_TEST_EMBEDDED")
    if not copied:
        pytest.skip("Supply a disposable copy of the embedded runtime.")
    import shutil

    root = tmp_path / "_sys"
    home = root / "env/python"
    shutil.copytree(copied, home, ignore=shutil.ignore_patterns("__pycache__"))
    index = tmp_path / "index"
    index.mkdir()
    wheel(index, "greeting", "1.0", entry=True, startup=True)
    original = tmp_path / "original"
    exe = home / "python.exe"
    subprocess.run([str(exe), "-B", "-I", "-m", "virtualenv", "--no-seed",
                    "--app-data", str(tmp_path / "virtualenv"), str(original)],
                   check=True, capture_output=True)
    subprocess.run([str(exe), "-B", "-I", "-m", "pip", "--isolated", "install", "--no-index",
                    "--no-compile", "--prefix", str(original), "--find-links", str(index), "greeting"],
                   check=True, capture_output=True)
    return root, original, index


def _command_preview(project, plan, *action, scope="sample"):
    root, _, _ = project
    return apps_cli._main(root, ["environment", "preview", scope, *action, "--write-plan", str(plan)])


def _command_apply(root, plan):
    digest = json.loads(plan.read_text("utf-8"))["digest"]
    return apps_cli.run({"sys_dir": root, "args": ["apply", "--plan", str(plan),
                                                  "--approve", digest]})["exit_code"]


def test_takeover_ignores_uppercase_legacy_suffix(mutable_original, tmp_path):
    from core.apps_pip_runtime import _cfg, _site

    _, original, index = mutable_original
    (_site(original, _cfg(original)[1]) / "notes.EGG").write_text("ordinary file", encoding="utf-8")
    assert _command_preview(mutable_original, tmp_path / "takeover.json", "--takeover", str(original),
                            "--index", str(index), "--runtime", str(runtime_home(original))) == 0


def test_embedded_local_folders_survive_cleanup(embedded, tmp_path):
    root, original, index = embedded
    config = root / "env.json"
    config.write_text(json.dumps({"tool_env_vars": {
        "PIP_CACHE_DIR": {"base": "env", "sub": "python/downloads"},
        "PYTHONUSERBASE": {"base": "env", "sub": "python/user-files"},
    }}), encoding="utf-8")
    local = [root / "env/python" / name for name in ("downloads", "user-files")]
    for folder in local:
        folder.mkdir()
        (folder / "ordinary-use").touch()
    plan = tmp_path / "takeover.json"
    assert _command_preview(embedded, plan, "--takeover", str(original), "--index", str(index)) == 0
    assert _command_apply(root, plan) == 0
    for folder in local:
        (folder / "ordinary-use").unlink()
        (folder / "new-local-file").touch()
    assert apps_cli._main(root, ["run", "sample:hello"]) == 0
    assert not any("new-local-file" in row["detail"] for row in doctor.check_managed_pip(root))
    for target in ("original", "1"):
        plan = tmp_path / f"rollback-{target}.json"
        assert _command_preview(embedded, plan, "--rollback", target) == 0
        assert _command_apply(root, plan) == 0


@pytest.mark.timeout(180)
def test_preview_paths_use_caller(offline_pip, tmp_path, monkeypatch, capfd):
    root, original, index = offline_pip
    caller = tmp_path / "caller with spaces"
    caller.mkdir()
    monkeypatch.chdir(root)
    monkeypatch.setenv("ENGRAM_CALLER_CWD", str(caller))
    def relative(path):
        return os.path.relpath(path, caller)

    assert _command_preview(offline_pip, "takeover.json", "--takeover", relative(original),
                            "--runtime", relative(runtime_home(original)), "--index", relative(index),
                            "--wheel", relative(next(index.glob("helper-*.whl")))) == 0
    plan = caller / "takeover.json"
    assert plan.is_file()
    if os.name != "nt":
        assert _command_apply(root, plan) == 0
        return
    launcher = tmp_path / "launch.py"
    launcher.write_text(
        f"import sys\nsys.path.insert(0, {str(Path(__file__).resolve().parents[2])!r})\n"
        f"from pathlib import Path\nfrom core import apps_cli\n"
        f"raise SystemExit(apps_cli.run({{'sys_dir': Path({str(root)!r}), "
        "'args': sys.argv[2:]})['exit_code'])\n",
        encoding="utf-8",
    )
    (tmp_path / "engram.cmd").write_text(f'@"{sys.executable}" "{launcher}" %*\n', encoding="utf-8")
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    command = capfd.readouterr().out.splitlines()[-1]
    for shell in ("cmd.exe", "powershell.exe"):
        if shell == "cmd.exe":
            invocation = f'cmd.exe /d /s /c "{command}"'
        else:
            script = tmp_path / "apply.ps1"
            script.write_text(command + "\n", encoding="utf-8")
            invocation = [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)]
        result = subprocess.run(invocation, capture_output=True, text=True)
        assert result.returncode == 0, result.stdout + result.stderr
        if shell == "cmd.exe":
            assert _command_preview(offline_pip, "return.json", "--rollback", "1") == 0
            command = capfd.readouterr().out.splitlines()[-1]


@pytest.mark.timeout(180)
def test_preview_retains_manual_pip_changes(offline_pip, tmp_path, capfd, monkeypatch):
    from core.apps_pip_runtime import _env_python

    root, _, index = offline_pip
    apply(offline_pip)
    active = environment_receipt(root)["sample"]["generations"]["1"]
    folder = apps_environment_ops.generation_path(root, "sample", active)
    manual = wheel(index, "manual", "1.0")
    wheel(index, "helper", "2.0")
    wheel(index, "extra", "1.0")
    exe = _env_python(folder)

    def install(name):
        subprocess.run([str(exe), "-I", "-m", "pip", "--isolated", "install", "--no-index",
                        "--find-links", str(index), name], check=True, capture_output=True)

    install("manual")
    assert apps_cli._main(root, ["run", "sample:hello"]) == 0
    assert _command_preview(offline_pip, tmp_path / "found.json", "--add", "extra",
                            "--index", str(index)) == 0
    assert "manual" in capfd.readouterr().out
    manual.unlink()
    assert _command_preview(offline_pip, tmp_path / "missing.json", "--add", "extra",
                            "--index", str(index)) == 3
    blocked = capfd.readouterr().out
    command = blocked.split("`")[1].split()
    assert "manual==1.0" in blocked and command[:2] == ["engram", "apps"]
    assert environment_receipt(root)["sample"]["active"] == "1"
    assert _command_apply(root, tmp_path / "missing.json") != 0
    assert "repeat preview" in capfd.readouterr().err
    monkeypatch.setenv("PIP_YES", "1")
    assert apps_cli._main(root, command[2:]) == 0
    assert _command_preview(offline_pip, tmp_path / "retry.json", "--add", "extra",
                            "--index", str(index)) == 0
    wheel(index, "manual", "1.0")
    install("manual")
    install("helper==2.0")
    assert apps_cli.run({"sys_dir": root, "args": ["run", "sample:hello"]})["exit_code"] != 0
    failure = capfd.readouterr()
    assert all(item in failure.out + failure.err for item in ("helper", "--adopt", "--rollback"))
    assert "another installation" not in failure.err
    assert _command_preview(offline_pip, tmp_path / "undo.json", "--rollback", "1") == 0
    rollback = capfd.readouterr().out
    assert "helper 2.0 -> 1.0" in rollback and "manual (absent from rollback target 1)" in rollback
    plan = tmp_path / "adopt.json"
    assert _command_preview(offline_pip, plan, "--add", "extra", "--index", str(index)) == 0
    output = capfd.readouterr().out
    assert all(item in output for item in ("manual", "helper", "1.0", "2.0"))
    assert _command_apply(root, plan) == 0
    assert apps_cli._main(root, ["run", "sample:python", "--", "-c", "import manual, helper"]) == 0
    state = environment_receipt(root)["sample"]
    assert state["generations"][state["active"]]["packages"]["helper"]["version"] == "2.0"


def test_preview_approval_summary_and_sidecar(offline_pip, tmp_path, capfd):
    root, original, index = offline_pip
    plan = tmp_path / "take over.json"
    assert _command_preview(offline_pip, plan, "--takeover", str(original), "--runtime",
                            runtime_home(original), "--index", str(index)) == 0
    output = capfd.readouterr().out
    for label in ("Added", "Updated", "Removed", "Found by hand", "Requested", "Notes", "engram apps apply"):
        assert label in output
    envelope = json.loads(plan.read_text("utf-8"))
    reference = envelope["body"]["evidence"]
    assert len(reference["digest"]) == 64
    evidence = plan.parent / reference["file"]
    assert evidence.is_file()
    assert "files" not in envelope["body"]["target"]["runtime"]["seal"]
    data = evidence.read_text("utf-8")
    evidence.write_text("{}", encoding="utf-8")
    assert _command_apply(root, plan) != 0
    evidence.write_text(data, encoding="utf-8")
    assert _command_apply(root, plan) == 0


@pytest.mark.timeout(180)
def test_rollback_only_added_packages_and_adopt_removed_entry_point(offline_pip, tmp_path, capfd):
    from core.apps_pip_runtime import _env_python

    root, _, index = offline_pip
    apply(offline_pip)
    first = environment_receipt(root)["sample"]["generations"]["1"]
    folder = apps_environment_ops.generation_path(root, "sample", first)
    manual = wheel(index, "manual", "1.0")
    upgrade = wheel(index, "greeting", "2.0")

    def install(folder, source):
        subprocess.run([str(_env_python(folder)), "-I", "-m", "pip", "install", "--no-index",
                        "--no-deps", str(source)], check=True, capture_output=True)

    install(folder, manual)
    plan = tmp_path / "rollback.json"
    assert _command_preview(offline_pip, plan, "--rollback", "1") == 0
    assert "Removed: manual (absent from rollback target 1)" in capfd.readouterr().out
    install(folder, upgrade)
    assert _command_apply(root, plan) != 0
    assert "Installed Python packages in generation 1 changed" in capfd.readouterr().err
    install(folder, next(index.glob("greeting-1.0-*.whl")))
    replay = tmp_path / "replay.json"
    assert _command_preview(offline_pip, replay, "--rollback", "1") == 0
    assert _command_apply(root, replay) == 0
    restored = environment_receipt(root)["sample"]["generations"]["1"]
    rebuilt = apps_environment_ops.generation_path(root, "sample", restored)
    assert rebuilt != folder
    assert apps_cli._main(root, ["run", "sample:python", "--", "-c",
                                "import importlib.util; assert importlib.util.find_spec('manual') is None"]) == 0
    assert apps_cli._main(root, ["environment", "clean-leftovers", "sample"]) == 0
    cleaned = capfd.readouterr()
    assert folder.is_dir() and str(folder) in cleaned.err and "manual==1.0" in cleaned.err
    assert "deleted by hand" in cleaned.err

    install(rebuilt, upgrade)
    adopt = tmp_path / "adopt-entry.json"
    assert _command_preview(offline_pip, adopt, "--adopt", "--index", str(index)) == 0
    assert "Removed: greeting: hello (entry point removed)" in capfd.readouterr().out
    approved = json.loads(adopt.read_text("utf-8"))
    with pytest.raises(env_ops.SimulatedCrash):
        apps_store.apply(root, approved, approved["digest"], plan_path=adopt, crash_after="environment-switch")
    published = environment_receipt(root)["sample"]
    adopted = apps_environment_ops.generation_path(root, "sample", published["generations"]["2"])
    install(adopted, manual)
    assert apps_cli._main(root, ["recover", "rollback"]) == 13
    assert "Generation 2 has unreviewed packages: manual" in capfd.readouterr().out
    assert environment_receipt(root)["sample"] == published
    subprocess.run([str(_env_python(adopted)), "-I", "-m", "pip", "uninstall", "-y", "manual"],
                   check=True, capture_output=True)
    assert apps_cli._main(root, ["recover", "rollback"]) == 0
    adopt_again = tmp_path / "adopt-entry-again.json"
    assert _command_preview(offline_pip, adopt_again, "--adopt", "--index", str(index)) == 0
    assert _command_apply(root, adopt_again) == 0
    assert apps_cli._main(root, ["run", "sample:python", "--", "-c", "import greeting"]) == 0
    assert apps_cli.run({"sys_dir": root, "args": ["run", "sample:hello"]})["exit_code"] != 0


@pytest.mark.timeout(180)
def test_day_of_use(mutable_original, monkeypatch, capfd):
    from core import apps_environment_cli, apps_environment_ops as environments
    from core.apps_pip_runtime import _env_python

    root, original, index = mutable_original
    wheel(index, 'optional', '1.0')
    wheel(index, 'feature', '1.0', ('optional; extra == "fancy"',), extras=['fancy'])
    subprocess.run([str(_env_python(original)), '-I', '-B', '-m', 'pip', '--isolated', 'install',
                    '--no-index', '--no-compile', '--find-links', str(index), 'feature[fancy]'],
                   check=True, capture_output=True)
    approved = preview(mutable_original, direct=['greeting', 'feature[fancy]'])
    assert approved['body']['status'] == 'READY', approved['body']
    monkeypatch.delenv('PYTHONDONTWRITEBYTECODE', raising=False)
    subprocess.run([str(_env_python(original)), '-I', '-c', 'import greeting, venv'], check=True)
    apps_store.apply(root, approved, approved['digest'])
    first = environment_receipt(root)['sample']['generations']['1']
    folder = environments.generation_path(root, 'sample', first)
    python = _env_python(folder)
    subprocess.run([str(python), '-I', '-c', 'import helper, venv'], check=True)
    launcher, _ = environments.resolve_entry_point(root, 'sample', 'hello', launcher_only=True)
    subprocess.run([str(launcher)], check=True)
    assert list(folder.rglob('greeting*.pyc'))
    (folder / 'user.txt').touch()
    assert any('added: user.txt' in row['detail'] for row in doctor.check_managed_pip(root))
    assert apps_environment_cli.launch(root, 'sample:hello', [], folder) == 0
    assert apps_environment_cli.launch(root, 'sample:python', ['-c',
        'import os, sys; from pathlib import Path; '
        'assert Path(os.environ["VIRTUAL_ENV"]) == Path(sys.prefix); '
        'assert Path(os.environ["PATH"].split(os.pathsep)[0]) == Path(sys.executable).parent'], folder) == 0
    wheel(index, 'extra', '1.0')
    apply(mutable_original, operation='add', requirements=['extra'])
    wheel(index, 'greeting', '2.0', entry=True, extras=['sample-extra'])
    apply(mutable_original, operation='update', requirements=['greeting', 'feature'])
    generations = environment_receipt(root)['sample']['generations']
    assert generations['3']['packages']['helper']['version'] == '1.0'
    assert generations['3']['packages']['optional']['version'] == '1.0'
    assert generations['3']['direct']['feature'] == 'feature[fancy]'
    assert {row['runtime']['retained'] for row in generations.values()} == {first['runtime']['retained']}
    apply(mutable_original, operation='rollback', generation='1')
    apply(mutable_original, operation='rollback', generation='original')
    retained_home = Path(runtime_home(folder))
    (folder / 'pyvenv.cfg').unlink()
    (retained_home / 'Lib' / 'os.py' if os.name == 'nt' else retained_home / 'python3').unlink()
    (original / 'pyvenv.cfg').unlink()
    assert (folder / 'user.txt').exists()
    apply(mutable_original, operation='rollback', generation='1')
    assert apps_environment_cli.launch(root, 'sample:hello', [], root) == 0
    assert 'hello 1.0' in capfd.readouterr().out


@pytest.mark.timeout(180)
def test_previews_are_listed_and_discarded(offline_pip, tmp_path, capsys):
    from core import apps_environment_cli
    import json

    root, original, index = offline_pip
    arguments = ['preview', 'sample', '--takeover', str(original), '--runtime', runtime_home(original),
                 '--index', str(index), '--write-plan', str(tmp_path / 'blocked.json'), '--direct', 'missing']
    assert apps_environment_cli.run(root, arguments) == 3
    approved = preview(offline_pip)
    assert approved['body']['status'] == 'READY'
    capsys.readouterr()
    assert apps_environment_cli.run(root, ['list', 'sample']) == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 2 and all(row['status'] == 'preview' and row['bytes'] > 0 for row in rows)
    for row in rows:
        assert apps_environment_cli.run(root, ['discard-preview', 'sample', row['folder']]) == 0
    assert apps_environment_ops.managed_inventory(root, 'sample') == []
    with pytest.raises(ValueError, match="approved preview folder is missing"):
        apps_store.apply(root, approved, approved["digest"])
    assert environment_receipt(root) == {}


def test_cleanup_only_removes_unreferenced_managed_folders(offline_pip, capsys):
    root, _, _ = offline_pip
    apply(offline_pip)
    first = environment_receipt(root)["sample"]["generations"]["1"]
    folder = apps_environment_ops.generation_path(root, "sample", first)
    leftovers = ["g2-" + "a" * 32, "inputs-" + "b" * 32, "v-abcdefgh"]
    preserved = ["other", "retired-g2-" + "d" * 32 + "-" + "c" * 32]
    for name in leftovers + preserved:
        (folder.parent / name).mkdir()
    capsys.readouterr()
    assert apps_cli._main(root, ["environment", "list", "sample"]) == 0
    listing = json.loads(capsys.readouterr().out)
    assert set(leftovers) <= {row["folder"] for row in listing if row["status"] == "unbound"}
    assert all((folder.parent / name).exists() for name in leftovers)
    assert apps_cli._main(root, ["environment", "clean-leftovers", "sample"]) == 0
    assert set(json.loads(capsys.readouterr().out)) == set(leftovers)
    assert all((folder.parent / name).exists() for name in preserved)
    assert folder.exists() and (root / first["inputs"]).exists()


def test_fast_seal_hashes_only_files_with_changed_metadata(tmp_path, monkeypatch):
    from core import apps_artifact

    stable = tmp_path / 'stable.py'
    modified = tmp_path / 'modified.py'
    stable.write_text('before', encoding='utf-8')
    modified.write_text('before', encoding='utf-8')
    seal = apps_environment_ops.generation_digests(tmp_path)
    hashed = apps_artifact.hashed
    checked = []

    def count(path):
        checked.append(path.name)
        return hashed(path)

    monkeypatch.setattr(apps_artifact, 'hashed', count)
    (tmp_path / 'added.py').touch()
    apps_environment_ops.verify_seal(tmp_path, seal, fast=True)
    assert not checked
    modified.write_text('after', encoding='utf-8')
    with pytest.raises(ValueError, match='modified.py'):
        apps_environment_ops.verify_seal(tmp_path, seal, fast=True)
    assert checked == ['modified.py']


def test_main_venv_stays_with_provisioner(tmp_path):
    from core.apps_pip_runtime import check_ownership

    with pytest.raises(ValueError, match="provisioner"):
        check_ownership(tmp_path, tmp_path / "env/venv")


@pytest.mark.timeout(180)
@pytest.mark.parametrize("simple_index", ["responses"], indirect=True)
@pytest.mark.parametrize("rollback_missing_wheel", [False, True])
def test_embedded_takeover_and_runtime_drift(embedded, simple_index, monkeypatch, tmp_path, capfd,
                                             rollback_missing_wheel):
    root, _, index = embedded
    site, requests = simple_index
    monkeypatch.setenv("PIP_CONFIG_FILE", os.devnull)
    marker = tmp_path / "started"
    monkeypatch.setenv("TEST_PACKAGE_STARTUP", str(marker))
    changed = root / "env/python/changed.txt"
    changed.write_text("reviewed", encoding="utf-8")
    plan = preview(embedded, runtime=None)
    assert plan["body"]["status"] == "READY", plan["body"]["notes"]
    changed.write_text("replacement", encoding="utf-8")
    with pytest.raises(ValueError, match="changed.txt"):
        apps_store.apply(root, plan, plan["digest"])
    changed.write_text("reviewed", encoding="utf-8")
    apps_store.apply(root, plan, plan["digest"])
    assert not marker.exists()
    assert apps_cli._main(root, ["run", "sample:hello"]) == 0
    assert "hello 1.0" in capfd.readouterr().out
    assert marker.exists()
    wheel(index, "extra", "1.0")
    apply(embedded, operation="add", requirements=["extra"])
    wheel(index, "greeting", "2.0", entry=True, startup=True)
    update = preview(embedded, operation="update", requirements=["greeting"])
    assert update["body"]["status"] == "READY", update["body"]["notes"]
    with pytest.raises(env_ops.SimulatedCrash):
        apps_store.apply(root, update, update["digest"], crash_after="environment-switch")
    with pytest.raises(ValueError, match="unfinished"):
        apps_environment_ops.resolve_entry_point(root, "sample", "hello")
    assert apps_cli._main(root, ["recover", "resume"]) == 0
    assert apps_cli._main(root, ["run", "sample:hello"]) == 0
    assert "hello 2.0" in capfd.readouterr().out
    manual = wheel(index, "manual", "1.0")
    index.rename(index.with_name("offline"))
    apply(embedded, operation="rollback", generation="1")
    assert apps_cli._main(root, ["run", "sample:hello"]) == 0
    assert "hello 1.0" in capfd.readouterr().out
    apply(embedded, operation="rollback", generation="3")
    before = environment_receipt(root)["sample"]
    folder = apps_environment_ops.generation_path(root, "sample", before["generations"]["3"])
    first = apps_environment_ops.generation_path(root, "sample", before["generations"]["1"])
    for destination, filename in ((first, "extra-1.0-py3-none-any.whl"), (folder, manual.name)):
        subprocess.run([str(root / "env/python/python.exe"), "-I", "-m", "pip", "install", "--no-index",
                        "--prefix", str(destination), str(index.with_name("offline") / filename)],
                       check=True, capture_output=True)
    changed.write_text("replacement", encoding="utf-8")
    with pytest.raises(ValueError, match="changed.txt"):
        apps_environment_ops.resolve_entry_point(root, "sample", "hello")
    findings = doctor.check_managed_pip(root)
    commands = [finding["detail"].split("Run ")[-1] for finding in findings if "Run " in finding["detail"]]
    assert len(commands) == 1 and commands[0].startswith("engram apps environment rebuild sample")
    reviewed = tmp_path / "reviewed"
    reviewed.mkdir()
    for action in (("--add", "another"), ("--adopt",)):
        assert _command_preview(embedded, tmp_path / f"{action[0]}.json", *action, "--index", str(reviewed)) == 3
        assert "engram apps environment rebuild sample" in capfd.readouterr().out
    page = site / "simple/manual"
    page.mkdir(parents=True)
    (page / "index.html").write_text('<a href="manual-1.0.tar.gz">source only</a>', encoding="utf-8")
    assert apps_cli._main(root, [*commands[0].split()[2:], "--write-plan",
                                 str(tmp_path / "blocked-rebuild.json")]) == 3
    blocked = capfd.readouterr().out
    command = blocked.split("`")[1].split()
    assert "manual==1.0" in blocked and command[:7] == [
        "engram", "apps", "environment", "preview", "sample", "--rollback", "3",
    ]
    assert environment_receipt(root)["sample"] == before
    assert "/simple/manual/" in requests.read_text("utf-8")
    if rollback_missing_wheel:
        monkeypatch.setenv("ENGRAM_CALLER_CWD", str(tmp_path))
        assert apps_cli._main(root, command[2:]) == 0
        assert "Removed: manual" in capfd.readouterr().out
        assert _command_apply(root, tmp_path / command[-1]) == 0
        assert apps_cli._main(root, [*commands[0].split()[2:], "--write-plan", "retry.json"]) == 0
        return
    (page / manual.name).write_bytes((index.with_name("offline") / manual.name).read_bytes())
    (page / "index.html").write_text(f'<a href="{manual.name}">wheel</a>', encoding="utf-8")
    rebuild = tmp_path / "rebuild.json"
    assert apps_cli._main(root, [*commands[0].split()[2:], "--write-plan", str(rebuild)]) == 0
    summary = capfd.readouterr().out
    assert "manual 1.0 (added by hand)" in summary and "extra 1.0 (added by hand)" in summary
    assert environment_receipt(root)["sample"]["generations"]["3"]["path"] == folder.name
    fetched = requests.read_text("utf-8")
    assert "/simple/manual/" + manual.name in fetched and "/simple/extra/" not in fetched
    assert _command_apply(root, rebuild) == 0
    assert requests.read_text("utf-8") == fetched
    assert apps_cli._main(root, ["run", "sample:python", "--", "-c", "import manual"]) == 0
    state = environment_receipt(root)["sample"]
    assert state["active"] == "3"
    assert len({row["runtime"]["seal"]["digest"] for row in state["generations"].values()}) == 1
    assert apps_cli._main(root, ["run", "sample:hello"]) == 0
    assert "hello 2.0" in capfd.readouterr().out
    apply(embedded, operation="rollback", generation="1")
    assert apps_cli._main(root, ["run", "sample:python", "--", "-c", "import extra"]) == 0
    exe, args = apps_environment_ops.resolve_entry_point(root, "sample", "hello")
    assert subprocess.run([str(exe), *args], check=True, capture_output=True, text=True).stdout.strip() == "hello 1.0"


@pytest.fixture(params=["responses", "loopback"])
def simple_index(tmp_path, monkeypatch, request):
    from core import apps_pip, apps_pip_index

    requests = tmp_path / "requests.log"
    requests.touch()

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            with requests.open("a", encoding="utf-8") as stream:
                stream.write(self.path + "\n")
            super().do_GET()

        def log_message(self, *args):
            pass

    site = tmp_path / "site"
    site.mkdir()
    if request.param == "responses":
        index = "http://127.0.0.1:48025/simple/"
        monkeypatch.setattr(apps_pip_index, "DEFAULT_URL", index)
        real_run = apps_pip._run
        # Exercise pip's real preparation, resolver and report with local HTTP responses.
        response_code = f"""
from io import BytesIO
from pip._internal.network.session import PipSession
from pip._vendor.requests import Response
from pip._vendor.urllib3.response import HTTPResponse
from urllib.parse import urlsplit
def local_response(self, request, **kwargs):
    expected_proxy = os.environ.get('TEST_PIP_PROXY')
    if expected_proxy:
        assert kwargs['proxies']['https'] == expected_proxy
        assert kwargs['verify'] == os.environ['TEST_PIP_CA']
    path = urlsplit(request.url).path
    with Path({str(requests)!r}).open('a', encoding='utf-8') as stream:
        stream.write(path + '\\n')
    file = Path({str(site)!r}) / path.lstrip('/')
    if path.endswith('/'):
        file = file / 'index.html'
    exists = file.is_file()
    data = file.read_bytes() if exists else b''
    headers = {{'Content-Type': 'text/html' if path.endswith('/') else 'application/octet-stream',
                'Content-Length': str(len(data))}}
    response = Response()
    response.status_code = 200 if exists else 404
    response.raw = HTTPResponse(body=BytesIO(data), headers=headers, preload_content=False)
    response.headers.update(headers)
    response.url = request.url
    response.request = request
    return response
PipSession.send = local_response
"""

        def run(exe, arguments, **kwargs):
            if kwargs.get("private_errors"):
                arguments = list(arguments)
                arguments[1] = arguments[1].replace(apps_pip_index.SCRIPT, response_code + apps_pip_index.SCRIPT)
            return real_run(exe, arguments, **kwargs)

        monkeypatch.setattr(apps_pip, "_run", run)
        yield site, requests
        return
    handler = partial(Handler, directory=str(site))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        try:
            with socket.create_connection(server.server_address, timeout=2):
                pass
        except PermissionError as error:
            pytest.skip(f"The sandbox denied TCP loopback ({error.winerror}).")
        index = f"http://127.0.0.1:{server.server_port}/simple/"
        monkeypatch.setattr(apps_pip_index, "DEFAULT_URL", index)
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield site, requests
        finally:
            server.shutdown()
            thread.join()


def test_default_index_pins_and_replays_offline(mutable_original, simple_index, monkeypatch, request):
    root, original, index = mutable_original
    site, requests = simple_index
    if request.node.callspec.params["simple_index"] == "responses":
        proxy = "http://proxy.invalid:8080"
        certificate = str(site / "example-ca.pem")
        monkeypatch.setenv("PIP_PROXY", proxy)
        monkeypatch.delenv("PIP_CERT", raising=False)
        monkeypatch.delenv("PIP_CONFIG_FILE", raising=False)
        monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)
        monkeypatch.delenv("CURL_CA_BUNDLE", raising=False)
        config = original / ("pip.ini" if os.name == "nt" else "pip.conf")
        config.write_text(f"[install]\ncert={certificate}\n", encoding="utf-8")
        monkeypatch.setenv("TEST_PIP_PROXY", proxy)
        monkeypatch.setenv("TEST_PIP_CA", certificate)
    for name in ("greeting", "helper"):
        page = site / "simple" / name
        page.mkdir(parents=True)
        source = next(index.glob(f"{name}-*.whl"))
        (page / source.name).write_bytes(source.read_bytes())
        (page / "index.html").write_text(f'<a href="{source.name}">{source.name}</a>', encoding="utf-8")
    plan = preview(mutable_original, index=None)
    assert plan["body"]["status"] == "READY", plan["body"]["notes"]
    artifact = plan["body"]["target"]["artifacts"]["greeting"]
    assert artifact["origin"].startswith("http://127.0.0.1:")
    assert len(artifact["sha256"]) == 64
    before = requests.read_text("utf-8")
    apps_store.apply(root, plan, plan["digest"])
    assert requests.read_text("utf-8") == before


def test_index_cannot_introduce_direct_dependency(offline_pip, simple_index):
    site, requests = simple_index
    page = site / "simple/greeting"
    page.mkdir(parents=True)
    source = wheel(page, "greeting", "1.0", ("helper @ https://example.invalid/private.whl",))
    (page / "index.html").write_text(f'<a href="{source.name}">{source.name}</a>', encoding="utf-8")
    plan = preview(offline_pip, index=None)
    assert plan["body"]["status"] == "BLOCKED"
    assert any("Source references are blocked" in note for note in plan["body"]["notes"])
    assert "/simple/greeting/" in requests.read_text("utf-8")


def test_index_configuration_blocks_credentials_before_requests(offline_pip, monkeypatch, tmp_path):
    from core import apps_pip_index

    config = tmp_path / "pip.ini"
    config.write_text("[install]\nextra_index_url=https://demo:invented-secret@example.invalid/simple/\n",
                      encoding="utf-8")
    monkeypatch.setenv("PIP_CONFIG_FILE", str(config))
    monkeypatch.setattr(apps_pip_index, "DEFAULT_URL", "http://127.0.0.1:48025/simple/")
    plan = preview(offline_pip, index=None)
    assert plan["body"]["status"] == "BLOCKED"
    assert "extra indexes are blocked" in str(plan)
    assert "invented-secret" not in str(plan)


def test_proxy_credentials_blocked_before_requests(offline_pip, monkeypatch, tmp_path, capfd):
    root, original, _ = offline_pip
    monkeypatch.setenv("PIP_PROXY", "https://demo:invented-secret@proxy.invalid")
    plan = tmp_path / "takeover.json"
    assert _command_preview(offline_pip, plan, "--takeover", str(original), "--runtime",
                            runtime_home(original)) == 3
    output = capfd.readouterr().out
    assert "Proxy URLs with credentials" in output
    assert "invented-secret" not in output + plan.read_text("utf-8")
