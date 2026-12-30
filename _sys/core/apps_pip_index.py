"""HTTP and file admission for pip's default index during preview."""

from hashlib import sha256
import os
from urllib.parse import unquote

from core import apps_artifact, python_registry


DEFAULT_URL = "https://pypi.org/simple/"


def checked_environment():
    if (os.environ.get("PIP_EXTRA_INDEX_URL") or
            os.environ.get("PIP_INDEX_URL", DEFAULT_URL).rstrip("/") != DEFAULT_URL.rstrip("/")):
        raise ValueError("Custom, credentialed and extra indexes are blocked. Use pip's default HTTPS index.")


def acquired_wheel(downloads, url):
    filename = unquote(url.path.rsplit("/", 1)[-1])
    if (downloads is None or len(apps_artifact.parts(filename)) != 1
            or not filename.endswith(".whl") or url.query or url.username is not None):
        raise ValueError("Pip selected an unapproved index source.")
    address = url._replace(fragment="").geturl()
    acquired = python_registry._plain(downloads, sha256(address.encode()).hexdigest())
    path = python_registry._plain(downloads, filename)
    acquired.rename(path)
    return path, address


SCRIPT = """
import configparser
import hashlib
import re
import shutil
from urllib.parse import urlsplit
from pip._internal.configuration import get_configuration_files
from pip._internal.exceptions import InstallationError
from pip._internal.network.session import PipSession
from pip._internal.operations.prepare import RequirementPreparer
from pip._vendor.requests.exceptions import ConnectionError

index, downloads, config_file, *arguments = arguments
wheelhouse = Path(arguments[arguments.index('--find-links') + 1])
allowed = {(urlsplit(index).scheme, urlsplit(index).netloc)}
if index == 'https://pypi.org/simple/':
    allowed.add(('https', 'files.pythonhosted.org'))

def reject(message):
    print('ENGRAM_INDEX: ' + message)
    raise InstallationError(message)

for path in [file for files in get_configuration_files().values() for file in files] + [config_file]:
    if not path:
        continue
    config = configparser.ConfigParser(interpolation=None)
    try:
        config.read(path, encoding='utf-8')
    except (OSError, ValueError, configparser.Error):
        reject('Pip index configuration could not be reviewed. Use an explicit wheel directory.')
    for section in ('global', 'install', 'download'):
        if section in config:
            settings = config[section]
            if settings.get('extra-index-url') or settings.get('index-url', index).rstrip('/') != index.rstrip('/'):
                reject("Custom, credentialed and extra indexes are blocked. Use pip's default HTTPS index.")

def check_url(url):
    parsed = urlsplit(url)
    if (parsed.scheme, parsed.netloc) not in allowed or parsed.query or parsed.username is not None:
        reject('The package index attempted to use an unapproved or credentialed URL.')

send = PipSession.send
def restricted_send(self, request, **kwargs):
    check_url(request.url)
    if 'Authorization' in request.headers or 'Proxy-Authorization' in request.headers:
        reject('Credentialed indexes are blocked.')
    try:
        return send(self, request, **kwargs)
    except ConnectionError:
        reject('The default package index could not be reached. Check access or use a reviewed wheel directory.')
PipSession.send = restricted_send
init = PipSession.__init__
class NoCredentials:
    def __call__(self, request):
        return request

def restricted_init(self, *args, **kwargs):
    init(self, *args, **kwargs)
    self.trust_env = False
    self.auth = NoCredentials()
PipSession.__init__ = restricted_init

prepare = RequirementPreparer.prepare_linked_requirement
RequirementPreparer._fetch_metadata_only = lambda self, req: None
def restricted_prepare(self, req, *args, **kwargs):
    link = req.link
    if not link or not link.is_wheel or req.req.url is not None:
        reject('Resolution requires compatible wheels. Source references are blocked.')
    if link.is_file:
        if Path(link.file_path).parent != wheelhouse:
            reject('The package index linked to a file outside the reviewed wheelhouse.')
    else:
        check_url(link.url_without_fragment)
    dist = prepare(self, req, *args, **kwargs)
    for value in dist.metadata.get_all('Requires-Dist', []):
        if Requirement(value).url is not None:
            name = str(dist.canonical_name)
            parent = name if re.fullmatch(r'[a-z0-9-]+', name) else 'An index package'
            reject(f'{parent} requires a direct dependency. Source references are blocked.')
    if not link.is_file:
        identity = hashlib.sha256(link.url_without_fragment.encode()).hexdigest()
        output = Path(downloads) / identity
        if not output.exists():
            shutil.copyfile(req.local_file_path, output)
    return dist
RequirementPreparer.prepare_linked_requirement = restricted_prepare
"""
