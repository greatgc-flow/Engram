"""Local CPU speech adapters with reviewable, content-addressed results."""
from argparse import SUPPRESS
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import wave

from .domain import MAX_BYTES, _unique
from .media_io import local_file, local_path, pinned, pinned_executable, read, run_tool

_MAX_DURATION = 60
_WHISPER_WINDOW_MS = 30_000
_MAX_MODEL = 256 * 1024 * 1024
_MAX_VOICE = 64 * 1024 * 1024
_LANGUAGES = ("en", "ko")


def _wave_duration(data, rate, *, audible=False):
    try:
        with wave.open(io.BytesIO(data), "rb") as audio:
            if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, rate):
                raise ValueError(f"expected mono signed 16-bit PCM WAV at {rate} Hz")
            frames = audio.getnframes()
            samples = audio.readframes(frames)
    except (EOFError, wave.Error) as exc:
        raise ValueError("invalid PCM WAV file") from exc
    if not 0 < frames <= rate * _MAX_DURATION or len(samples) != frames * 2:
        raise ValueError(f"expected complete WAV audio of at most {_MAX_DURATION} seconds")
    if audible and not any(samples):
        raise ValueError("voice engine produced silent audio")
    return (1000 * frames + rate - 1) // rate


def _segments(report, language, duration):
    if not isinstance(report, dict) or not isinstance(report.get("result"), dict):
        raise ValueError("invalid Whisper result")
    rows = report.get("transcription")
    if report["result"].get("language") != language or not isinstance(rows, list) or len(rows) > 1000:
        raise ValueError("invalid Whisper result language or segment list")
    segments = []
    warnings = []
    previous = 0
    for row in rows:
        offsets = row.get("offsets") if isinstance(row, dict) else None
        if not isinstance(offsets, dict) or not isinstance(row.get("text"), str):
            raise ValueError("invalid Whisper segment")
        start, end = offsets.get("from"), offsets.get("to")
        if (type(start) is not int or type(end) is not int
                or not previous <= start < end or start >= duration):
            raise ValueError("invalid Whisper segment offsets")
        if end > duration + 40:
            # A short clip may receive a full padded window when Whisper has no finer boundary.
            if len(rows) != 1 or start != 0 or end != _WHISPER_WINDOW_MS:
                raise ValueError("invalid Whisper segment offsets")
            warnings.append("The padded Whisper window was clipped to the audio duration; review timing.")
        end = min(end, duration)
        previous = end
        if row["text"].strip():
            segments.append({"start_ms": start, "end_ms": end, "text": row["text"].strip()})
    return segments, warnings


def _source_hash(args):
    return args.sha256 if args.sha256 is not None else args.legacy_sha256


def _stt(args):
    source_sha256 = _source_hash(args)
    _, source = pinned((args.source, source_sha256), 16000 * 2 * _MAX_DURATION + 65536)
    duration = _wave_duration(source, 16000)
    engine = pinned_executable(args.engine)
    _, model = pinned(args.model, _MAX_MODEL)
    # whisper.cpp convert-pt-to-ggml.py writes 0x67676d6c before the model dimensions.
    if not model.startswith(b"lmgg"):
        raise ValueError("expected a Whisper GGML model for whisper.cpp")
    with TemporaryDirectory(prefix="contentflow-stt-") as scratch:
        root = Path(scratch)
        (root / "source.wav").write_bytes(source)
        (root / "model.bin").write_bytes(model)
        run_tool("Whisper transcription",
                 [str(engine), "--no-gpu", "--no-fallback", "--threads", "2", "--language", args.language,
                  "--model", "model.bin", "--file", "source.wav", "--output-json", "--output-file", "result"],
                 root)
        raw = read(local_file(root / "result.json"), MAX_BYTES)
    try:
        report = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except RecursionError as exc:
        raise ValueError("Whisper result exceeds depth limit") from exc
    segments, warnings = _segments(report, args.language, duration)
    return {"schema_version": 1, "status": "PENDING_REVIEW" if segments else "NO_SPEECH_DETECTED",
            "provider": "whisper.cpp", "language": args.language, "duration_ms": duration,
            "source_sha256": source_sha256, "engine_sha256": args.engine[1],
            "model_sha256": args.model[1], "segments": segments, "warnings": warnings}


def _voice_data(root, stage=None):
    root = local_path(root)
    if root.name != "espeak-ng-data" or not root.is_dir():
        raise ValueError("expected an espeak-ng-data directory")
    entries = []
    total = 0
    for index, path in enumerate(root.rglob("*")):
        if index >= 4096:
            raise ValueError("voice data exceeds file count limit")
        path = local_path(path)
        if path.is_dir():
            continue
        data = read(local_file(path), _MAX_VOICE - total)
        total += len(data)
        relative = path.relative_to(root)
        if stage is not None:
            target = stage / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        entries.append((relative.as_posix(), sha256(data).hexdigest()))
    if not entries:
        raise ValueError("expected nonempty voice data")
    manifest = json.dumps(sorted(entries), ensure_ascii=True, separators=(",", ":"))
    return sha256(manifest.encode("ascii")).hexdigest()


def _voice_digest(args):
    return {"schema_version": 1, "provider": "espeak-ng", "voice_data_sha256": _voice_data(args.directory)}


def _tts(args):
    output = local_path(args.output)
    if output.suffix.lower() != ".wav" or not output.parent.is_dir():
        raise ValueError("expected a new .wav in an existing local directory")
    if output.exists():
        raise ValueError("output already exists")
    text_sha256 = _source_hash(args)
    _, text = pinned((args.source, text_sha256), 16384)
    if not text.decode("utf-8").strip() or b"\0" in text:
        raise ValueError("expected nonempty UTF-8 narration text")
    engine = pinned_executable(args.engine)
    path, expected = args.voice_data
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("expected a lowercase voice data SHA-256 hash")
    with TemporaryDirectory(prefix=".cf-tts-", dir=output.parent) as scratch:
        root = Path(scratch)
        if _voice_data(path, stage=root / "espeak-ng-data") != expected:
            raise ValueError("voice data hash mismatch")
        run_tool("eSpeak NG synthesis",
                 [str(engine), "--path=" + str(root), "-v", args.language, "-s", "155",
                  "-b", "1", "-w", "result.wav", "--stdin"], root, input_bytes=text)
        candidate = local_file(root / "result.wav")
        data = read(candidate, 22050 * 2 * _MAX_DURATION + 65536)
        duration = _wave_duration(data, 22050, audible=True)
        if os.name == "nt":
            candidate.rename(output)
        else:
            os.link(candidate, output)
    return {"schema_version": 1, "status": "PENDING_REVIEW", "provider": "espeak-ng",
            "language": args.language, "duration_ms": duration, "audio_sha256": sha256(data).hexdigest(),
            "text_sha256": text_sha256, "engine_sha256": args.engine[1], "voice_data_sha256": expected}


def register(actions):
    transcribe = actions.add_parser("transcribe", aliases=["stt"],
                                    help="transcribe a local PCM WAV with whisper.cpp")
    synthesize = actions.add_parser("synthesize", aliases=["tts"],
                                    help="create a local narration preview with eSpeak NG")
    transcribe.add_argument("source", type=Path, metavar="WAV", help="mono 16-bit PCM WAV at 16 kHz")
    synthesize.add_argument("source", type=Path, metavar="TEXT", help="UTF-8 narration text file")
    for command in (transcribe, synthesize):
        hashes = command.add_mutually_exclusive_group(required=True)
        hashes.add_argument("legacy_sha256", nargs="?", help=SUPPRESS)
        hashes.add_argument("--sha256", help="expected source SHA-256 (required unless supplied after the input file)")
        command.add_argument("--engine", nargs=2, metavar=("FILE", "SHA256"), required=True,
                             help="local executable and its SHA-256")
        command.add_argument("--language", choices=_LANGUAGES, required=True, help="audio or narration language")
    transcribe.add_argument("--model", nargs=2, metavar=("FILE", "SHA256"), required=True,
                            help="local Whisper model and its SHA-256")
    transcribe.set_defaults(media_handler=_stt)
    synthesize.add_argument("--voice-data", nargs=2, metavar=("DIR", "SHA256"), required=True,
                            help="eSpeak NG data directory and its voice-digest result")
    synthesize.add_argument("--output", type=Path, metavar="WAV", required=True,
                            help="new .wav path for the review preview")
    synthesize.set_defaults(media_handler=_tts)
    digest = actions.add_parser("voice-digest", aliases=["tts-data-digest"],
                                help="fingerprint a local eSpeak NG data directory")
    digest.add_argument("directory", type=Path, metavar="DIR", help="local espeak-ng-data directory")
    digest.set_defaults(media_handler=_voice_digest)
