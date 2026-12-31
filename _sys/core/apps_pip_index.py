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
import locale
import os
import re
import shutil
from urllib.parse import urlsplit
from pip._internal.configuration import CONFIG_BASENAME, get_configuration_files
from pip._internal.exceptions import InstallationError
from pip._internal.network.session import PipSession
from pip._internal.operations.prepare import RequirementPreparer
from pip._vendor.requests.exceptions import ConnectionError
from pip._vendor.requests.utils import get_environ_proxies

index, downloads, config_file, pip_site, *arguments = arguments
caller = Path(os.environ['ENGRAM_PIP_CWD'])
if config_file and os.path.normcase(config_file) != os.path.normcase(os.devnull):
    config_file = str(caller / config_file)
elif config_file:
    config_file = os.devnull
wheelhouse = Path(arguments[arguments.index('--find-links') + 1])
allowed = {(urlsplit(index).scheme, urlsplit(index).netloc)}
if index == 'https://pypi.org/simple/':
    allowed.add(('https', 'files.pythonhosted.org'))

def reject(message):
    print('ENGRAM_INDEX: ' + message)
    raise InstallationError(message)

network = {'global': {}, 'install': {}}
files = get_configuration_files()
site_files = [str(Path(pip_site) / CONFIG_BASENAME)] if pip_site else files['site']
paths = files['global'] + ([] if Path(config_file).is_file() else files['user']) + site_files
for path in [*paths, config_file] if config_file != os.devnull else []:
    if not path:
        continue
    config = configparser.ConfigParser(interpolation=None)
    config.optionxform = lambda name: name.lower().replace('_', '-')
    try:
        config.read(path, encoding='utf-8' if sys.flags.utf8_mode else locale.getencoding())
    except (OSError, ValueError, configparser.Error):
        reject('Pip index configuration could not be reviewed. Use an explicit wheel directory.')
    for section in ('global', 'install', 'download'):
        if section in config:
            settings = config[section]
            if settings.get('extra-index-url') or settings.get('index-url', index).rstrip('/') != index.rstrip('/'):
                reject("Custom, credentialed and extra indexes are blocked. Use pip's default HTTPS index.")
            if section in network:
                network[section].update({option: settings[option] for option in ('proxy', 'cert', 'client-cert')
                                         if option in settings})

def check_proxy(url):
    try:
        parsed = urlsplit(url if '://' in url else '//' + url)
    except ValueError:
        reject('Use a valid proxy URL without credentials.')
    if parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment:
        reject('Proxy URLs with credentials, queries or fragments are blocked. Configure an approved proxy.')

settings = network['global'] | network['install']
for option in ('proxy', 'cert', 'client-cert'):
    value = os.environ.get('ENGRAM_PIP_' + option.upper().replace('-', '_'), settings.get(option))
    if value:
        if option == 'proxy':
            check_proxy(value)
        else:
            value = str(caller / value)
        arguments[0:0] = ['--' + option, value]
for key, value in get_environ_proxies(index).items():
    if key != 'no':
        check_proxy(value)

def check_url(url):
    parsed = urlsplit(url)
    if ((parsed.scheme, parsed.netloc) not in allowed or parsed.query or parsed.username is not None
            or (parsed.fragment and not re.fullmatch(r'sha256=[a-f0-9]{64}', parsed.fragment))):
        reject('The package index attempted to use an unapproved or credentialed URL.')

send = PipSession.send
def restricted_send(self, request, **kwargs):
    check_url(request.url)
    if 'Authorization' in request.headers or 'Proxy-Authorization' in request.headers:
        reject('Credentialed indexes are blocked.')
    for key, proxy in (kwargs.get('proxies') or {}).items():
        if key != 'no' and proxy:
            check_proxy(proxy)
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
    self.auth = NoCredentials()
PipSession.__init__ = restricted_init
# requests uses netrc again when redirecting if trust_env is enabled.
PipSession.rebuild_auth = lambda self, request, response: request.headers.pop('Authorization', None)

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
