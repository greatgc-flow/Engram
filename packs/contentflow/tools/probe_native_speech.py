"""Exercise the installed ContentFlow speech commands with synthetic inputs."""
import argparse
from array import array
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unicodedata
from tempfile import TemporaryDirectory
import wave

_SCRIPT = {"ko": "한글 음성 합성 검증입니다.", "en": "The quick brown fox jumps over the lazy dog."}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def resample_for_whisper(source, destination):
    """Convert the short test output to the CLI's required PCM input rate."""
    with wave.open(str(source), "rb") as audio:
        if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, 22050):
            raise RuntimeError("Unexpected synthesis WAV format")
        samples = array("h")
        samples.frombytes(audio.readframes(audio.getnframes()))
    if sys.byteorder != "little":
        samples.byteswap()
    projected = array("h", (samples[index * 22050 // 16000]
                            for index in range(len(samples) * 16000 // 22050)))
    if sys.byteorder != "little":
        projected.byteswap()
    with wave.open(str(destination), "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        audio.writeframes(projected.tobytes())


def word_distance(reference, observed):
    previous = list(range(len(observed) + 1))
    for row, expected in enumerate(reference, 1):
        current = [row]
        for column, actual in enumerate(observed, 1):
            current.append(min(current[-1] + 1, previous[column] + 1,
                               previous[column - 1] + (expected != actual)))
        previous = current
    return previous[-1]


def prove(root, args):
    if os.name == "nt" and ctypes.windll.shell32.IsUserAnAdmin():
        raise RuntimeError("Windows qualification requires the Basic User token")
    if Path(sys.prefix) == Path(sys.base_prefix):
        raise RuntimeError("Use a venv with the installed ContentFlow wheel")
    env = os.environ.copy()
    env.pop("ESPEAK_DATA_PATH", None)
    if os.name == "nt":
        windows = Path(os.environ["SYSTEMROOT"])
        env["PATH"] = os.pathsep.join(map(str, (windows / "System32", windows)))

    def invoke(*arguments, code=0):
        command = [sys.executable, "-I", "-B", "-m", "contentflow", "media", *map(str, arguments)]
        child = subprocess.run(command, cwd=root, env=env, capture_output=True, encoding="utf-8", timeout=80)
        if child.returncode != code:
            raise RuntimeError(f"Unexpected {arguments[0]} exit {child.returncode}: {child.stderr}")
        return json.loads(child.stdout if code == 0 else child.stderr)

    def pinned(path):
        return str(path), digest(path)

    voice_pin = invoke("voice-digest", args.voice_data)["voice_data_sha256"]
    speech_engine = pinned(args.espeak)
    synthesized = {}
    for language, sentence in _SCRIPT.items():
        source = root / f"narration {language} 한글.txt"
        output = root / f"audio {language} 한글.wav"
        source.write_bytes(sentence.encode("utf-8"))
        source_sha = digest(source)
        call = ("synthesize", source, "--sha256", source_sha, "--engine", *speech_engine,
                "--voice-data", args.voice_data, voice_pin, "--language", language, "--output")
        result = invoke(*call, output)
        if (result["status"] != "PENDING_REVIEW" or result["language"] != language
                or not 0 < result["duration_ms"] <= 60_000 or result["audio_sha256"] != digest(output)
                or result["engine_sha256"] != speech_engine[1] or result["voice_data_sha256"] != voice_pin
                or result["text_sha256"] != source_sha):
            raise RuntimeError(f"Invalid synthesis receipt: {result}")
        if language == "ko":
            diagnostic = invoke(*call, output, code=2)
            second = root / "repeat 한글.wav"
            repeated = invoke(*call, second)
            if ("output already exists" not in diagnostic["reason"]
                    or digest(output) != result["audio_sha256"]
                    or digest(second) != result["audio_sha256"] or repeated["audio_sha256"] != digest(second)):
                raise RuntimeError("Korean output was overwritten or is not repeatable")
        if digest(source) != source_sha:
            raise RuntimeError("Synthesis modified the original text")
        synthesized[language] = {"duration_ms": result["duration_ms"], "sha256": result["audio_sha256"],
                                 "status": result["status"]}
    if synthesized["en"]["sha256"] == synthesized["ko"]["sha256"]:
        raise RuntimeError("Distinct language inputs yielded the same audio")

    whisper_engine = pinned(args.whisper)
    transcribed = {}
    checks = (("en", "en", args.model), ("ko", "ko", args.korean_model),
              ("ko-small", "ko", args.korean_alternative_model))
    for label, language, model_path in checks:
        sample = root / f"review {label} 음성.wav"
        resample_for_whisper(root / f"audio {language} 한글.wav", sample)
        input_sha = digest(sample)
        model = pinned(model_path)
        recognized = invoke("transcribe", sample, "--sha256", input_sha, "--language", language,
                            "--engine", *whisper_engine, "--model", *model)
        words = " ".join(part["text"] for part in recognized["segments"])
        observed = re.findall(r"[^\W_]+", unicodedata.normalize("NFC", words.lower()))
        expected = re.findall(r"[^\W_]+", _SCRIPT[language].lower())
        edits = word_distance(expected, observed)
        if (recognized["status"] != "PENDING_REVIEW" or recognized["language"] != language
                or not observed or recognized["source_sha256"] != input_sha or digest(sample) != input_sha
                or recognized["engine_sha256"] != whisper_engine[1] or recognized["model_sha256"] != model[1]):
            raise RuntimeError(f"Unexpected transcription receipt: {recognized}")
        if language == "en" and edits > 2:
            raise RuntimeError(f"English canary exceeded two word edits: {words}")
        if not all(0 <= segment["start_ms"] < segment["end_ms"] <= recognized["duration_ms"]
                   for segment in recognized["segments"]):
            raise RuntimeError("Transcription offsets are outside the recording")
        transcribed[label] = {**recognized, "reference_words": len(expected), "word_edits": edits}
    return {"platform": os.name, "effective_admin": False if os.name == "nt" else None, "status": "PASS",
            "tts": synthesized, "tts_engine_sha256": speech_engine[1], "voice_data_sha256": voice_pin,
            "stt": transcribed, "source_unchanged": True, "korean_no_overwrite_and_repeat": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("espeak", "voice-data", "whisper", "model", "korean-model", "korean-alternative-model"):
        parser.add_argument("--" + name, type=lambda path: Path(path).resolve(strict=True), required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="cf-native-speech-") as temp:
        print(json.dumps(prove(Path(temp), args), sort_keys=True))


if __name__ == "__main__":
    main()
