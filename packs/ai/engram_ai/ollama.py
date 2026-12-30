"""Text generation against an explicitly selected local Ollama service."""
import http.client
import json
from pathlib import Path
import re
import sys

_DIGEST = re.compile(r"[0-9a-f]{64}")
_MODEL = re.compile(r"(?:[A-Za-z0-9][A-Za-z0-9_.-]{0,79}/)?[A-Za-z0-9][A-Za-z0-9_.-]{0,79}:[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")
_PROMPT_LIMIT = 32 * 1024
_REPLY_LIMIT = 4 * 1024 * 1024


def _local_name(value):
    return (isinstance(value, str) and _MODEL.fullmatch(value) is not None
            and not value.casefold().endswith((":cloud", "-cloud")))


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Ollama response contains duplicate JSON fields")
        result[key] = value
    return result


def _request(args, path, body=None):
    connection = http.client.HTTPConnection("127.0.0.1", args.port, timeout=args.timeout)
    try:
        if body is None:
            connection.request("GET", path)
        else:
            connection.request("POST", path, json.dumps(body).encode("utf-8"),
                               {"Content-Type": "application/json"})
        with connection.getresponse() as response:
            if response.status != 200:
                raise ValueError(f"Ollama {path} returned HTTP {response.status}")
            raw = response.read(_REPLY_LIMIT + 1)
    except (OSError, http.client.HTTPException) as exc:
        raise ValueError(f"Local Ollama request failed at {path} ({type(exc).__name__})") from exc
    finally:
        connection.close()
    if len(raw) > _REPLY_LIMIT:
        raise ValueError("Ollama response exceeds byte limit")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("Ollama returned invalid JSON") from exc
    if not isinstance(data, dict):
        raise ValueError("Ollama response must be a JSON object")
    return data


def _models(args):
    rows = _request(args, "/api/tags").get("models")
    if not isinstance(rows, list):
        raise ValueError("Ollama did not return a model inventory")
    models = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Invalid Ollama model inventory record")
        name, digest, size = row.get("name"), row.get("digest"), row.get("size")
        if not _local_name(name) or row.get("remote_host") or row.get("remote_model"):
            continue
        if not isinstance(digest, str) or not _DIGEST.fullmatch(digest) or type(size) is not int or size < 0:
            raise ValueError("Invalid local model digest or size")
        if name in models:
            raise ValueError("Ollama returned a duplicate model name")
        models[name] = {"model": name, "digest": digest, "size": size}
    return models


def _list_models(args):
    models = _models(args)
    return {"schema_version": 1, "provider": "ollama", "models": [models[name] for name in sorted(models)]}


def _prompt(args):
    if args.stdin:
        data = sys.stdin.buffer.read(_PROMPT_LIMIT + 1)
    else:
        path = args.prompt_file
        if str(path).replace("\\", "/").startswith("//") or not path.is_file():
            raise ValueError("Expected a regular local prompt file")
        with path.open("rb") as source:
            data = source.read(_PROMPT_LIMIT + 1)
    if len(data) > _PROMPT_LIMIT:
        raise ValueError("Prompt exceeds 32 KiB")
    prompt = data.decode("utf-8")
    if not prompt.strip() or "\0" in prompt:
        raise ValueError("Expected nonempty UTF-8 prompt text without NUL")
    return prompt


def _check_model(args):
    if not _local_name(args.model) or not isinstance(args.model_digest, str) or not _DIGEST.fullmatch(args.model_digest):
        raise ValueError("Expected an explicit local model:tag and a lowercase model digest")
    try:
        cloud = _request(args, "/api/status").get("cloud")
    except ValueError as exc:
        raise ValueError("Unable to verify that the local Ollama server has cloud features disabled") from exc
    if not isinstance(cloud, dict) or cloud.get("disabled") is not True:
        raise ValueError("The local Ollama server must report that cloud features are disabled")
    model = _models(args).get(args.model)
    if model is None or model["digest"] != args.model_digest:
        raise ValueError("Expected model and digest are missing from the local Ollama inventory")

    return {"schema_version": 1, "provider": "ollama", "status": "LOCAL_MODEL_VERIFIED",
            "inference": "NOT_CHECKED", "placement": "NOT_CHECKED"}


def _check_inventory(args):
    if args.stack:
        import tomllib

        if not args.role or args.model_digest is not None:
            raise ValueError("Use --stack FILE with --role primary or light")
        with args.stack.open("rb") as stream:
            stack = tomllib.load(stream)
        models = stack.get("models")
        if stack.get("schema") != 1 or not isinstance(models, dict):
            raise ValueError("Expected schema 1 with a models table")
        args.model = models.get(args.role)
        args.model_digest = models.get(args.role + "_digest")
    elif args.role:
        raise ValueError("--role requires --stack")
    return _check_model(args)


def _generate(args):
    if not 1 <= args.max_tokens <= 4096:
        raise ValueError("--max-tokens must be between 1 and 4096")
    _check_model(args)
    prompt = _prompt(args)
    response = _request(args, "/api/generate", {"model": args.model, "prompt": prompt, "stream": False,
                                               "options": {"num_predict": args.max_tokens}})
    if (response.get("done") is not True or response.get("model") != args.model
            or not isinstance(response.get("response"), str)
            or response.get("remote_host") or response.get("remote_model") or "error" in response):
        raise ValueError("Ollama did not return a completed local response for the selected model")
    return {"schema_version": 1, "provider": "ollama", "model": args.model, "model_digest": args.model_digest,
            "response": response["response"]}


def register(parser):
    actions = parser.add_subparsers(required=True, metavar="ACTION")
    listing = actions.add_parser("list-models", help="show local model names, digests and sizes")
    listing.set_defaults(handler=_list_models)
    generate = actions.add_parser("generate", help="generate text with an exact installed model")
    generate.set_defaults(handler=_generate)
    check = actions.add_parser("check-model", help="verify local inventory without generation")
    check.set_defaults(handler=_check_inventory)
    source = check.add_mutually_exclusive_group(required=True)
    source.add_argument("--model", metavar="NAME:TAG")
    source.add_argument("--stack", type=Path, metavar="FILE")
    check.add_argument("--model-digest", metavar="SHA256")
    check.add_argument("--role", choices=("primary", "light"))
    for command in (listing, generate, check):
        command.add_argument("--port", type=int, default=11434, help="loopback service port (default: 11434)")
        command.add_argument("--timeout", type=int, default=90, help="socket timeout in seconds (default: 90)")
    generate.add_argument("--model", required=True, metavar="NAME:TAG", help="exact model name from list-models")
    generate.add_argument("--model-digest", required=True, metavar="SHA256", help="reviewed inventory digest")
    generate.add_argument("--max-tokens", type=int, default=256, help="generation token cap (default: 256)")
    prompt = generate.add_mutually_exclusive_group(required=True)
    prompt.add_argument("--stdin", action="store_true", help="read UTF-8 prompt from standard input")
    prompt.add_argument("--prompt-file", type=Path, metavar="FILE", help="read UTF-8 prompt from a local file")


def run(args):
    if not 1 <= args.port <= 65535 or not 1 <= args.timeout <= 300:
        raise ValueError("Expected a valid port and a timeout between 1 and 300 seconds")
    return args.handler(args)
