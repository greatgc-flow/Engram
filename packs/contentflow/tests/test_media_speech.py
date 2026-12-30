from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import wave

from contentflow.__main__ import main


def wav(path, rate=16000, sample=b"\x01\x00"):
    with wave.open(str(path), "wb") as audio:
        audio.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        audio.writeframes(sample * rate)


class MediaSpeechTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.source = self.root / "sample.wav"
        wav(self.source)
        self.text = self.root / "text.txt"
        self.text.write_bytes("한국어 시험".encode())
        self.model = self.root / "model.bin"
        self.model.write_bytes(b"lmgg" + bytes(64))
        self.engine = self.root / ("engine.exe" if os.name == "nt" else "engine")
        self.engine.write_bytes(b"engine")
        self.voices = self.root / "espeak-ng-data"
        self.voices.mkdir()
        (self.voices / "ko_dict").write_bytes(b"fake voice")
        self.out = self.root / "result.wav"

    def pinned(self, path):
        return [str(path), sha256(path.read_bytes()).hexdigest()]

    def cli(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                code = main(["media", *args])
            except SystemExit as exc:
                code = exc.code
        output = stdout.getvalue()
        return code, json.loads(output) if output else None, stderr.getvalue()

    def stt(self):
        return self.cli("stt", *self.pinned(self.source), "--engine", *self.pinned(self.engine),
                        "--model", *self.pinned(self.model), "--language", "ko")

    def tts(self, digest):
        return self.cli("tts", *self.pinned(self.text), "--engine", *self.pinned(self.engine),
                        "--voice-data", str(self.voices), digest, "--language", "ko", "--output", str(self.out))

    def test_stt_preserves_review_timing_and_binds_exact_audio(self):
        def recognize(argv, *, cwd, **options):
            self.assertIn("--no-gpu", argv)
            self.assertEqual((cwd / "source.wav").read_bytes(), self.source.read_bytes())
            self.assertEqual((cwd / "model.bin").read_bytes(), self.model.read_bytes())
            self.assertFalse(options.get("shell", False))
            result = {"result": {"language": "ko"}, "transcription": [
                {"offsets": {"from": 0, "to": 980}, "text": " 한국어 시험 "}]}
            (cwd / "result.json").write_bytes(json.dumps(result, ensure_ascii=False).encode())
        with patch("subprocess.run", recognize):
            code, result, _ = self.stt()
            source, digest = self.pinned(self.source)
            canonical_code, canonical, _ = self.cli(
                "transcribe", source, "--sha256", digest, "--engine", *self.pinned(self.engine),
                "--model", *self.pinned(self.model), "--language", "ko")
            ambiguous_code, _, _ = self.cli(
                "transcribe", source, digest, "--sha256", digest, "--engine", *self.pinned(self.engine),
                "--model", *self.pinned(self.model), "--language", "ko")
        self.assertEqual((code, canonical_code, ambiguous_code), (0, 0, 2))
        self.assertEqual({k: v for k, v in result.items() if k != "request_id"},
                         {k: v for k, v in canonical.items() if k != "request_id"})
        self.assertEqual(result["status"], "PENDING_REVIEW")
        self.assertEqual(result["segments"], [{"start_ms": 0, "end_ms": 980, "text": "한국어 시험"}])
        self.assertEqual(result["source_sha256"], self.pinned(self.source)[1])

    def test_empty_named_hash_is_an_input_error(self):
        code, receipt, error = self.cli(
            "transcribe", str(self.source), "--sha256", "", "--engine", *self.pinned(self.engine),
            "--model", *self.pinned(self.model), "--language", "ko")
        self.assertEqual((code, receipt), (2, None))
        self.assertIn("SHA-256", error)

    def test_stt_marks_the_native_padded_window_for_review(self):
        def recognize(_argv, *, cwd, **_options):
            result = {"result": {"language": "ko"}, "transcription": [
                {"offsets": {"from": 0, "to": 30000}, "text": "한국어 시험"}]}
            (cwd / "result.json").write_bytes(json.dumps(result).encode())
        with patch("subprocess.run", recognize):
            code, result, _ = self.stt()
        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "PENDING_REVIEW")
        self.assertEqual(result["segments"], [{"start_ms": 0, "end_ms": 1000, "text": "한국어 시험"}])
        self.assertIn("padded Whisper window", result["warnings"][0])

    def test_stt_rejects_bad_timestamps_and_nonconforming_audio(self):
        def recognize(_argv, *, cwd, **_options):
            result = {"result": {"language": "ko"}, "transcription": [
                {"offsets": {"from": 0, "to": 2000}, "text": "Invalid timing"}]}
            (cwd / "result.json").write_text(json.dumps(result))
        with patch("subprocess.run", recognize):
            code, result, error = self.stt()
        self.assertEqual((code, result), (2, None))
        self.assertIn("offsets", error)
        wav(self.source, rate=8000)
        with patch("subprocess.run") as engine:
            code, result, error = self.stt()
            engine.assert_not_called()
        self.assertEqual((code, result), (2, None))
        self.assertIn("16000", error)

    def test_stt_reports_a_deep_vendor_result_as_invalid_input(self):
        def recognize(_argv, *, cwd, **_options):
            (cwd / "result.json").write_bytes(b"[" * 50000 + b"]" * 50000)
        with patch("subprocess.run", recognize):
            code, result, error = self.stt()
        self.assertEqual((code, result), (2, None))
        self.assertIn("Whisper result exceeds depth limit", error)

    def test_tts_binds_voice_and_writes_once_without_touching_text(self):
        code, voice, _ = self.cli("tts-data-digest", str(self.voices))
        self.assertEqual(code, 0)
        digest = voice["voice_data_sha256"]
        self.assertEqual(self.cli("voice-digest", str(self.voices))[1]["voice_data_sha256"], digest)
        def speak(argv, *, cwd, **options):
            self.assertEqual(options["input"], self.text.read_bytes())
            self.assertEqual((cwd / "espeak-ng-data/ko_dict").read_bytes(), b"fake voice")
            self.assertIn("--path=" + str(cwd), argv)
            wav(cwd / "result.wav", rate=22050)
        with patch("subprocess.run", speak):
            code, result, _ = self.tts(digest)
        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "PENDING_REVIEW")
        self.assertEqual(result["audio_sha256"], self.pinned(self.out)[1])
        self.assertEqual(result["voice_data_sha256"], digest)
        original = self.out.read_bytes()
        with patch("subprocess.run") as engine:
            code, result, _ = self.tts(digest)
            engine.assert_not_called()
        self.assertEqual((code, result), (2, None))
        self.assertEqual(self.out.read_bytes(), original)
        self.out.unlink()
        source, text_sha = self.pinned(self.text)
        with patch("subprocess.run", speak):
            code, canonical, _ = self.cli(
                "synthesize", source, "--sha256", text_sha, "--engine", *self.pinned(self.engine),
                "--voice-data", str(self.voices), digest, "--language", "ko", "--output", str(self.out))
        self.assertEqual(code, 0)
        result_sha = sha256(original).hexdigest()
        self.assertEqual(canonical["audio_sha256"], result_sha)
        self.assertEqual(sha256(self.out.read_bytes()).hexdigest(), result_sha)
        self.out.unlink()
        (self.voices / "ko_dict").write_bytes(b"changed")
        with patch("subprocess.run") as engine:
            code, result, error = self.tts(digest)
            engine.assert_not_called()
        self.assertEqual((code, result), (2, None))
        self.assertIn("voice data hash mismatch", error)
        self.assertFalse(self.out.exists())

    def test_T075_reject_missing_voice_directory(self):
        import shutil

        shutil.rmtree(self.voices)
        with patch("subprocess.run") as engine:
            code, result, _ = self.tts("a" * 64)
            engine.assert_not_called()
        self.assertEqual((code, result), (2, None))

    def test_T076_reject_wrong_model_before_engine(self):
        self.model.write_bytes(b"GGUF" + bytes(64))
        with patch("subprocess.run") as engine:
            code, result, error = self.stt()
            engine.assert_not_called()
        self.assertEqual((code, result), (2, None))
        self.assertIn("Whisper GGML", error)
