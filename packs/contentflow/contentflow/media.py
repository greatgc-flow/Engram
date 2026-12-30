"""Plan and run local OCR on one selected PDF page."""
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from . import speech
from .domain import MAX_BYTES, _unique
from .media_io import local_file, pinned, pinned_executable, read, run_tool

_MAX_PDF = 16 * 1024 * 1024
_MAX_PAGES = 1000
_RASTER_SIDE = 1800
_OCR_ROLES = {"ocr", "mixed"}
_ROLES = _OCR_ROLES | {"text", "blank", "undetermined"}


def load_ocr_plan(source, inspection, expected):
    """Tie page-level inspection to the source bytes chosen by the operator."""
    path, pdf = pinned((source, expected), _MAX_PDF)
    if path.suffix.lower() != ".pdf" or not pdf.startswith(b"%PDF-"):
        raise ValueError("expected a PDF source")
    raw = read(local_file(inspection), MAX_BYTES)
    try:
        report = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except RecursionError as exc:
        raise ValueError("inspection exceeds depth limit") from exc
    if not isinstance(report, dict):
        raise ValueError("invalid PDF inspection")
    total, pages = report.get("total_pages"), report.get("pages")
    if (type(report.get("schema_version")) is not int or report["schema_version"] != 1
            or report.get("complete") is not True or type(total) is not int
            or not 1 <= total <= _MAX_PAGES or type(report.get("inspected_pages")) is not int
            or report["inspected_pages"] != total or not isinstance(pages, list) or len(pages) != total):
        raise ValueError("expected a complete v1 PDF inspection")
    candidates = []
    for number, row in enumerate(pages, start=1):
        if (not isinstance(row, dict) or type(row.get("number")) is not int or row["number"] != number
                or not isinstance(row.get("role"), str) or row["role"] not in _ROLES):
            raise ValueError("invalid page in PDF inspection")
        if row["role"] in _OCR_ROLES:
            candidates.append({"page": number, "role": row["role"]})
    return pdf, {"schema_version": 1, "status": "PLANNED", "source_sha256": expected,
                 "inspection_sha256": sha256(raw).hexdigest(), "candidates": candidates}


def recognize_page(pdf, plan, page, renderer, engine, language_data):
    """Return an OCR evidence row for human review without modifying the source."""
    candidate = next((row for row in plan["candidates"] if row["page"] == page), None)
    if candidate is None:
        raise ValueError("select a page listed as an OCR candidate")
    renderer_path = pinned_executable(renderer)
    engine_path = pinned_executable(engine)
    model_path, model = pinned(language_data, 16 * 1024 * 1024)
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,31}\.traineddata", model_path.name):
        raise ValueError("expected one Tesseract language data file")
    language = model_path.stem
    with TemporaryDirectory(prefix="contentflow-ocr-") as scratch:
        root = Path(scratch)
        (root / "source.pdf").write_bytes(pdf)
        tessdata = root / "tessdata"
        tessdata.mkdir()
        (tessdata / model_path.name).write_bytes(model)
        run_tool("PDF rendering", [str(renderer_path), "-f", str(page), "-l", str(page),
                              "-scale-to", str(_RASTER_SIDE), "-png", "-singlefile", "source.pdf", "page"], root)
        image = read(root / "page.png", 32 * 1024 * 1024)
        run_tool("OCR", [str(engine_path), "page.png", "ocr", "--tessdata-dir", str(tessdata),
                     "--oem", "1", "--psm", "6", "-l", language], root)
        text = read(root / "ocr.txt", MAX_BYTES).decode("utf-8")
    return candidate | {"schema_version": 1, "status": "PENDING_REVIEW" if text.strip() else "NO_TEXT_DETECTED",
                        "source_sha256": plan["source_sha256"], "inspection_sha256": plan["inspection_sha256"],
                        "image_sha256": sha256(image).hexdigest(), "renderer_sha256": renderer[1],
                        "engine_sha256": engine[1], "language_data_sha256": language_data[1],
                        "raster_max_side": _RASTER_SIDE, "language": language, "text": text}


def register(parser):
    actions = parser.add_subparsers(dest="media_action", required=True, metavar="ACTION")
    summaries = {
        "ocr-plan": "list pages that need OCR based on a PDF inspection",
        "ocr-page": "recognize one eligible PDF page and return unreviewed text",
    }
    for action, summary in summaries.items():
        command = actions.add_parser(action, help=summary, description=summary[0].upper() + summary[1:] + ".")
        command.set_defaults(media_handler=_run_ocr)
        command.add_argument("source", type=Path, metavar="PDF", help="local PDF corresponding to the inspection")
        command.add_argument("--inspection", type=Path, required=True, metavar="JSON",
                             help="complete markitdown-gc PDF inspection report")
        command.add_argument("--sha256", required=True, help="expected SHA-256 of the PDF")
        if action == "ocr-page":
            command.add_argument("--page", type=int, required=True, help="one-based page number from the OCR plan")
            command.add_argument("--renderer", nargs=2, metavar=("FILE", "SHA256"), required=True,
                                 help="Poppler pdftoppm executable and its SHA-256")
            command.add_argument("--engine", nargs=2, metavar=("FILE", "SHA256"), required=True,
                                 help="Tesseract executable and its SHA-256")
            command.add_argument("--language-data", nargs=2, metavar=("FILE", "SHA256"), required=True,
                                 help="Tesseract language data and its SHA-256")
    speech.register(actions)


def _run_ocr(args):
    pdf, plan = load_ocr_plan(args.source, args.inspection, args.sha256)
    if args.media_action == "ocr-plan":
        return plan
    return recognize_page(pdf, plan, args.page, args.renderer, args.engine, args.language_data)


def run(args):
    return args.media_handler(args)
