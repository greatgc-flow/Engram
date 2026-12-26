import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
from threading import Thread
import unittest

AI = Path(__file__).resolve().parents[2] / "ai"
MODEL = "fixture:latest"
DIGEST = "a" * 64


class OllamaCliTests(unittest.TestCase):
    def setUp(self):
        model = {"name": MODEL, "model": MODEL, "digest": DIGEST, "size": 10}
        self.responses = {
            "/api/status": (200, {"cloud": {"disabled": True, "source": "env"}}),
            "/api/tags": (200, {"models": [model, model | {"name": "remote:latest",
                                                            "remote_host": "https://example.invalid"}]}),
            "/api/generate": (200, {"model": MODEL, "done": True, "response": "지역 응답",
                                    "done_reason": "stop", "thinking": "private trace"}),
        }
        self.calls = []

        fixture = self
        class Handler(BaseHTTPRequestHandler):
            def respond(self):
                data = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                fixture.calls.append((self.command, self.path, json.loads(data) if data else None))
                status, body = fixture.responses.get(self.path, (404, {}))
                encoded = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(encoded)))
                if status == 302:
                    self.send_header("Location", "/api/generate")
                self.end_headers()
                self.wfile.write(encoded)

            do_GET = do_POST = respond

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.shutdown)
        thread.start()

    def invoke(self, action, *extra, prompt=None):
        command = [sys.executable, "-B", "-m", "engram_ai", "ollama", action,
                   "--port", str(self.server.server_port), *extra]
        env = os.environ | {"PYTHONPATH": "", "HTTP_PROXY": "http://127.0.0.1:1",
                            "NO_PROXY": "", "OLLAMA_HOST": "http://127.0.0.1:1"}
        return subprocess.run(command, cwd=AI, input=prompt, capture_output=True, encoding="utf-8",
                              env=env, timeout=6)

    def generate(self, digest=DIGEST, model=MODEL, prompt="한글 입력"):
        return self.invoke("generate", "--model", model, "--model-digest", digest, "--stdin", prompt=prompt)

    def test_list_model_metadata_then_generate_reviewed_text(self):
        listed = self.invoke("list-models")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual(json.loads(listed.stdout)["models"], [{"model": MODEL, "digest": DIGEST, "size": 10}])
        self.calls.clear()
        generated = self.generate()
        self.assertEqual(generated.returncode, 0, generated.stderr)
        result = json.loads(generated.stdout)
        self.assertEqual((result["response"], result["model_digest"]), ("지역 응답", DIGEST))
        self.assertNotIn("thinking", result)
        self.assertEqual([call[:2] for call in self.calls],
                         [("GET", "/api/status"), ("GET", "/api/tags"), ("POST", "/api/generate")])
        sent = self.calls[-1][2]
        self.assertEqual((sent["model"], sent["prompt"], sent["stream"], sent["options"]["num_predict"]),
                         (MODEL, "한글 입력", False, 256))

    def test_refuses_absent_cloud_signal_or_redirect_before_prompt(self):
        for status, body in ((200, {"cloud": {"disabled": False}}), (200, {"cloud": {"disabled": 1}}),
                             (404, {}), (302, {})):
            with self.subTest(status=status, body=body):
                self.responses["/api/status"] = (status, body)
                self.calls.clear()
                child = self.generate()
                self.assertEqual(child.returncode, 2, child.stderr)
                self.assertIn("cloud", child.stderr)
                self.assertEqual(self.calls, [("GET", "/api/status", None)])
                self.assertEqual(child.stdout, "")

    def test_refuses_changed_or_remote_model_before_prompt(self):
        for model, digest in ((MODEL, "b" * 64), ("remote:latest", DIGEST), ("fixture:cloud", DIGEST)):
            with self.subTest(model=model, digest=digest):
                self.calls.clear()
                child = self.generate(digest, model)
                self.assertEqual(child.returncode, 2, child.stderr)
                self.assertFalse(any(call[0] == "POST" for call in self.calls))
                self.assertNotIn("한글 입력", child.stderr)

    def test_rejects_invalid_input_and_incomplete_or_remote_response(self):
        self.assertEqual(self.generate(prompt="   ").returncode, 2)
        self.assertEqual([c[0] for c in self.calls], ["GET", "GET"])
        for extra in ({"done": False}, {"model": "other:latest"}, {"remote_host": "https://example.invalid"}):
            original = {"done": True, "model": MODEL, "response": "discard this"}
            self.responses["/api/generate"] = (200, original | extra)
            child = self.generate()
            self.assertEqual(child.returncode, 2, child.stderr)
            self.assertEqual(child.stdout, "")
            self.assertNotIn("discard this", child.stderr)

    def test_T079_verify_before_opening_prompt(self):
        child = self.invoke("generate", "--model", MODEL, "--model-digest", "b"*64,
                            "--prompt-file", "missing-file.txt")
        self.assertIn("inventory", child.stderr)
        self.assertEqual([c[1] for c in self.calls], ["/api/status", "/api/tags"])

    def test_T080_check_only(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            stack = Path(folder) / "stack.toml"
            stack.write_text(f'schema=1\n[models]\nprimary="{MODEL}"\nprimary_digest="{DIGEST}"\n', encoding="utf-8")
            child = self.invoke("check-model", "--stack", str(stack), "--role", "primary")
            self.assertEqual(child.returncode, 0, child.stderr)
            self.assertEqual(json.loads(child.stdout)["status"], "LOCAL_MODEL_VERIFIED")
            self.assertEqual(self.calls, [("GET", "/api/status", None), ("GET", "/api/tags", None)])
        self.calls.clear()
        self.responses["/api/status"] = (200, {"service": "unrelated"})
        child = self.invoke("check-model", "--model", MODEL, "--model-digest", DIGEST)
        self.assertEqual(child.returncode, 2)
        self.assertEqual(self.calls, [("GET", "/api/status", None)])
