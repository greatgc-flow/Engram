"""Exercise embedded Python and index preview without external services."""

from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import socket
import subprocess
from threading import Thread

import pytest

from apps_pip_fixture import apply, mutable_original, offline_pip, pip_source, preview, runtime_home, wheel
from core import apps_cli, apps_environment_ops, apps_store, doctor, env_ops


@pytest.fixture
def embedded(tmp_path):
    copied = os.environ.get("ENGRAM_TEST_EMBEDDED")
    if not copied:
        pytest.skip("Supply a disposable copy of the embedded runtime.")
    import shutil

    root = tmp_path / "_sys"
    home = root / "env/python"
    shutil.copytree(copied, home, ignore=shutil.ignore_patterns("pip-cache", "__pycache__"))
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
    first = environments.receipt(root)['sample']['generations']['1']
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
    generations = environments.receipt(root)['sample']['generations']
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
    assert preview(offline_pip)['body']['status'] == 'READY'
    capsys.readouterr()
    assert apps_environment_cli.run(root, ['list', 'sample']) == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 2 and all(row['status'] == 'preview' and row['bytes'] > 0 for row in rows)
    for row in rows:
        assert apps_environment_cli.run(root, ['discard-preview', 'sample', row['folder']]) == 0
    assert apps_environment_ops.managed_inventory(root, 'sample') == []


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
def test_embedded_takeover_and_runtime_drift(embedded, monkeypatch, tmp_path, capfd):
    root, _, index = embedded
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
    index.rename(index.with_name("offline"))
    apply(embedded, operation="rollback", generation="1")
    assert apps_cli._main(root, ["run", "sample:hello"]) == 0
    assert "hello 1.0" in capfd.readouterr().out
    changed.write_text("replacement", encoding="utf-8")
    with pytest.raises(ValueError, match="changed.txt"):
        apps_environment_ops.resolve_entry_point(root, "sample", "hello")
    findings = doctor.check_managed_pip(root)
    assert any("preview sample --rollback 1" in finding["detail"] for finding in findings)
    rebuild = preview(embedded, operation="rollback", generation="1")
    assert rebuild["body"]["status"] == "READY", rebuild["body"]["notes"]
    apps_store.apply(root, rebuild, rebuild["digest"])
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


def test_default_index_pins_and_replays_offline(offline_pip, simple_index):
    root, _, index = offline_pip
    site, requests = simple_index
    for name in ("greeting", "helper"):
        page = site / "simple" / name
        page.mkdir(parents=True)
        source = next(index.glob(f"{name}-*.whl"))
        (page / source.name).write_bytes(source.read_bytes())
        (page / "index.html").write_text(f'<a href="{source.name}">{source.name}</a>', encoding="utf-8")
    plan = preview(offline_pip, index=None)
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
    config.write_text("[install]\nextra-index-url=https://demo:invented-secret@example.invalid/simple/\n",
                      encoding="utf-8")
    monkeypatch.setenv("PIP_CONFIG_FILE", str(config))
    monkeypatch.setattr(apps_pip_index, "DEFAULT_URL", "http://127.0.0.1:48025/simple/")
    plan = preview(offline_pip, index=None)
    assert plan["body"]["status"] == "BLOCKED"
    assert "extra indexes are blocked" in str(plan)
    assert "invented-secret" not in str(plan)
