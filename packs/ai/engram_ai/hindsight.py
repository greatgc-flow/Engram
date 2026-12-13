"""Qualify the exact native imports and help entry point of Hindsight slim."""
from contextlib import redirect_stdout
import importlib
import importlib.metadata
import io
import os
from pathlib import Path
import sys
import sysconfig

_VERSION = "1.3.0"
_NATIVE = ("asyncpg.protocol.protocol", "psycopg2._psycopg", "toktok._toktok",
           "numpy._core._multiarray_umath")
_LOCAL_SETTINGS = {
    "HF_HUB_OFFLINE": "1",
    "HF_HUB_DISABLE_TELEMETRY": "1",
    "HINDSIGHT_API_DATABASE_URL": "postgresql://wp0@127.0.0.1:1/wp0",
    "HINDSIGHT_API_LLM_PROVIDER": "ollama",
    "HINDSIGHT_API_LLM_BASE_URL": "http://127.0.0.1:1/v1",
    "HINDSIGHT_API_LLM_MODEL": "fixture-only",
    "HINDSIGHT_API_EMBEDDINGS_PROVIDER": "tei",
    "HINDSIGHT_API_EMBEDDINGS_TEI_URL": "http://127.0.0.1:1",
    "HINDSIGHT_API_RERANKER_PROVIDER": "none",
    "HINDSIGHT_API_KB_EMBEDDINGS_PROVIDER": "text",
}


def _deny_effect(event, _):
    if (event.startswith("socket.") and event != "socket.gethostname"
            or event in ("subprocess.Popen", "os.system", "os.startfile")):
        raise RuntimeError(f"Unexpected side effect during dependency smoke: {event}")


def check_dependencies(base, venv):
    if (sys.version_info[:3] != (3, 14, 10) or sysconfig.get_platform() != "win-amd64"
            or Path(sys.base_prefix).resolve() != base.resolve()
            or Path(sys.prefix).resolve() != venv.resolve()
            or base.resolve() == venv.resolve()):
        raise RuntimeError("Expected the pinned Windows x64 CPython 3.14.10 and its separate venv.")
    sys.addaudithook(_deny_effect)
    for name in tuple(os.environ):
        if name.startswith("HINDSIGHT_"):
            del os.environ[name]
    os.environ.update(_LOCAL_SETTINGS)

    env = venv.resolve()
    package = importlib.metadata.distribution("hindsight-api-slim")
    if package.version != _VERSION or not Path(package.locate_file("")).resolve().is_relative_to(env):
        raise RuntimeError("Unexpected Hindsight distribution version or location.")
    for name in _NATIVE:
        origin = Path(importlib.import_module(name).__file__).resolve()
        if origin.suffix.lower() != ".pyd" or not origin.is_relative_to(env):
            raise RuntimeError(f"Native module resolved outside the expected venv: {name}")

    entrypoint = importlib.import_module("hindsight_api.main")
    if not Path(entrypoint.__file__).resolve().is_relative_to(env):
        raise RuntimeError("Hindsight entrypoint resolved outside the expected venv.")
    sys.argv = ["hindsight-api", "--help"]
    output = io.StringIO()
    try:
        with redirect_stdout(output):
            entrypoint.main()
    except SystemExit as signal:
        if signal.code != 0:
            raise RuntimeError(f"Hindsight help exited with {signal.code}.") from signal
    else:
        raise RuntimeError("The Hindsight help command did not exit before startup.")
    if "usage: hindsight-api" not in output.getvalue():
        raise RuntimeError("Hindsight did not print the expected usage.")
    return {"status": "PASS", "native_extensions": _NATIVE, "python": "3.14.10",
            "hindsight": _VERSION, "help_entrypoint": "PASS"}
