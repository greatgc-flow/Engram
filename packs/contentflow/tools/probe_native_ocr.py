"""Check the installed ContentFlow OCR CLI with explicit native binaries."""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import unicodedata
from tempfile import TemporaryDirectory
import zlib

_ENGLISH_SCAN = "PORTABLE OCR CHECK 4217"
_KOREAN_SCAN = "한글 문서 변환 검증 4217"
_KOREAN_FIXTURE = Path(__file__).with_name("fixtures") / "native-ocr-korean.pdf"
_TEXT = "SELECTABLE CONTROL ONLY"
_PAGE = b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 540 220] "


def pdf(objects):
    data = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f"{number} 0 obj\n".encode() + body + b"\nendobj\n")
    index = len(data)
    data.extend(f"xref\n0 {len(offsets) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        data.extend(f"{offset:010d} 00000 n \n".encode())
    data.extend(f"trailer\n<< /Size {len(offsets) + 1} /Root 1 0 R >>\nstartxref\n{index}\n%%EOF\n".encode())
    return bytes(data)


def stream(content, fields=b""):
    return b"<< " + fields + f"/Length {len(content)} >>\nstream\n".encode() + content + b"\nendstream"


def text_line(value):
    return stream(f"BT /F1 31 Tf 30 91 Td ({value}) Tj ET".encode("ascii"))


def input_pdf(root, renderer, env):
    catalog = b"<< /Type /Catalog /Pages 2 0 R >>"
    font = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>"
    text_page = _PAGE + b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>"
    seed = root / "seed.pdf"
    seed.write_bytes(pdf([catalog, b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                          text_page, text_line(_ENGLISH_SCAN), font]))
    subprocess.run([str(renderer), "-r", "144", "-singlefile", str(seed), str(root / "seed")],
                   cwd=root, env=env, capture_output=True, check=True, timeout=30)
    magic, dimensions, depth, pixels = (root / "seed.ppm").read_bytes().split(b"\n", 3)
    width, height = map(int, dimensions.split())
    if magic != b"P6" or depth != b"255" or len(pixels) != 3 * width * height:
        raise ValueError("Expected an 8-bit RGB raster")
    return scanned_pdf(width, height, pixels)


def scanned_pdf(width, height, pixels):
    catalog = b"<< /Type /Catalog /Pages 2 0 R >>"
    font = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>"
    text_page = _PAGE + b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>"
    image_fields = (f"/Type /XObject /Subtype /Image /Width {width} /Height {height} "
                    "/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode ").encode()
    image_page = _PAGE + b"/Resources << /XObject << /Scan 8 0 R >> >> /Contents 7 0 R >>"
    return pdf([catalog, b"<< /Type /Pages /Kids [3 0 R 6 0 R] /Count 2 >>",
                text_page, text_line(_TEXT), font, image_page,
                stream(b"q 540 0 0 220 0 0 cm /Scan Do Q"), stream(zlib.compress(pixels), image_fields)])


def sha(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def prove(root, args):
    if os.name == "nt" and ctypes.windll.shell32.IsUserAnAdmin():
        raise RuntimeError("Windows qualification requires the Basic User token")
    env = os.environ.copy()
    if os.name == "nt":
        windows = Path(os.environ["SYSTEMROOT"])
        env["PATH"] = os.pathsep.join(map(str, (windows / "System32", windows)))
    if (Path(sys.prefix) == Path(sys.base_prefix)):
        raise RuntimeError("Use a venv with the installed ContentFlow wheel")
    language = args.language_data.stem
    if language == "eng":
        expected_text = _ENGLISH_SCAN
        data = input_pdf(root, args.renderer, env)
    elif language == "kor":
        expected_text = _KOREAN_SCAN
        data = _KOREAN_FIXTURE.read_bytes()
    else:
        raise ValueError("The native fixture supports eng.traineddata or kor.traineddata")
    source = root / "review 한글.pdf"
    source.write_bytes(data)
    source_sha = sha(source)
    report = root / "inspection.json"
    report.write_text(json.dumps({"schema_version": 1, "complete": True,
                                  "total_pages": 2, "inspected_pages": 2,
                                  "pages": [{"number": 1, "role": "text"}, {"number": 2, "role": "ocr"}]}),
                      encoding="utf-8")
    common = [str(source), "--inspection", str(report), "--sha256", source_sha]
    tools = {"renderer": args.renderer, "engine": args.engine, "language-data": args.language_data}
    pins = {name.replace("-", "_") + "_sha256": sha(path) for name, path in tools.items()}
    options = [argument for name, path in tools.items()
               for argument in ("--" + name, str(path), pins[name.replace("-", "_") + "_sha256"])]

    def invoke(action, *extra, code=0):
        command = [sys.executable, "-I", "-B", "-m", "contentflow", "media", action, *common, *extra]
        child = subprocess.run(command, cwd=root, env=env, capture_output=True, encoding="utf-8", timeout=75)
        if child.returncode != code:
            raise RuntimeError(f"Unexpected {action} exit {child.returncode}: {child.stderr}")
        return json.loads(child.stdout if code == 0 else child.stderr)

    planned = invoke("ocr-plan")
    if planned["candidates"] != [{"page": 2, "role": "ocr"}]:
        raise RuntimeError("OCR plan did not select only the scanned page")
    result = invoke("ocr-page", "--page", "2", *options)
    recognized = " ".join(unicodedata.normalize("NFC", result["text"]).split())
    if (result["status"] != "PENDING_REVIEW" or result["page"] != 2 or result["language"] != language
            or recognized != expected_text
            or {key: result[key] for key in pins} != pins
            or result["source_sha256"] != source_sha or result["inspection_sha256"] != sha(report)):
        raise RuntimeError(f"Unexpected OCR receipt: {result}")
    denied = invoke("ocr-page", "--page", "1", *options, code=2)
    if "OCR candidate" not in denied["reason"] or sha(source) != source_sha:
        raise RuntimeError("Readable page was accepted or source bytes changed")
    return {"status": "PASS", "platform": os.name, "effective_admin": False if os.name == "nt" else None,
            "page": result["page"], "role": result["role"], "language": language, "text": recognized,
            "review_status": result["status"], "image_sha256": result["image_sha256"],
            "source_sha256": source_sha, "source_unchanged": True, "text_page_refused": True, **pins}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("renderer", "engine", "language-data"):
        parser.add_argument("--" + name, type=lambda path: Path(path).resolve(strict=True), required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="cf-native-ocr-") as temp:
        print(json.dumps(prove(Path(temp), args), sort_keys=True))


if __name__ == "__main__":
    main()
