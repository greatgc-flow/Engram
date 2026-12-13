"""Qualify an installed AI pack against an existing cloud-disabled Ollama service."""
import argparse
import http.client
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

_PROMPT = b"Finish this short sentence: Two plus two equals"


def read_service(port, path):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        connection.request("GET", path)
        with connection.getresponse() as response:
            if response.status != 200:
                raise RuntimeError(f"Ollama {path} returned HTTP {response.status}")
            data = response.read(1_048_577)
    finally:
        connection.close()
    if len(data) > 1_048_576:
        raise RuntimeError(f"Ollama {path} response exceeded the probe limit")
    result = json.loads(data)
    if not isinstance(result, dict):
        raise RuntimeError(f"Ollama {path} did not return an object")
    return result


def prove(root, args):
    if Path(sys.prefix) == Path(sys.base_prefix):
        raise RuntimeError("Use a venv with the installed Local AI wheel")

    def invoke(*argv, prompt=None):
        command = [sys.executable, "-I", "-B", "-m", "engram_ai", "ollama", *argv,
                   "--port", str(args.port)]
        process = subprocess.run(command, input=prompt, cwd=root, capture_output=True, timeout=150)
        if process.returncode:
            raise RuntimeError(process.stderr.decode("utf-8", errors="replace").strip())
        return json.loads(process.stdout)

    inventory = invoke("list-models")
    matching = [model for model in inventory["models"]
                if model["model"] == args.model and model["digest"] == args.model_digest]
    if len(matching) != 1:
        raise RuntimeError("Expected one exact local model in the installed AI pack inventory")
    receipt = invoke("generate", "--model", args.model, "--model-digest", args.model_digest,
                     "--max-tokens", "16", "--stdin", prompt=_PROMPT)
    if (receipt["model"] != args.model or receipt["model_digest"] != args.model_digest
            or not receipt["response"].strip()):
        raise RuntimeError("The installed AI pack did not return text for the selected model")
    models = read_service(args.port, "/api/ps").get("models")
    if not isinstance(models, list):
        raise RuntimeError("Ollama did not report running models")
    active = [row for row in models if isinstance(row, dict) and row.get("name") == args.model
              and row.get("digest") == args.model_digest]
    if len(active) != 1:
        raise RuntimeError("Expected one matching running model")
    vram, size = active[0].get("size_vram"), active[0].get("size")
    if type(vram) is not int or type(size) is not int or not 0 <= vram <= size or size <= 0:
        raise RuntimeError("Invalid Ollama running-model resource observation")
    if (vram > 0) != (args.processor == "gpu"):
        raise RuntimeError(f"Expected {args.processor} allocation, observed {vram} VRAM bytes")
    return {"status": "PASS", "ollama_version": read_service(args.port, "/api/version")["version"],
            "model": args.model, "model_digest": args.model_digest, "model_size_bytes": size,
            "observed_vram_bytes": vram, "expected_processor": args.processor,
            "response": receipt["response"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=11434)
    parser.add_argument("--model", required=True)
    parser.add_argument("--model-digest", required=True)
    parser.add_argument("--processor", choices=("cpu", "gpu"), required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="engram-native-ollama-") as temp:
        print(json.dumps(prove(Path(temp), args), sort_keys=True))


if __name__ == "__main__":
    main()
