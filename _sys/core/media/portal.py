"""Create a self-contained local media dashboard from inventory and exception JSON."""
import argparse
from base64 import b64encode
from collections import Counter
from hashlib import sha256
from html import escape
from pathlib import Path, PurePosixPath
import re
from string import Template
import unicodedata

from core import cli_help
from core.media.plan import CATALOG, add_plan_options, plan, plan_options, read_local_json

ASSETS = Path(__file__).resolve().parent / "assets"
CAPABILITIES = {entry.id: entry.family for entry in CATALOG}
FAMILIES = {key: label for key, label in (
    ("document", "Documents"), ("image", "Images"), ("audio", "Audio"),
    ("video", "Video"), ("web", "Web files"), ("archive", "Archives"))}
DIMENSIONS = {"ram_mib": ("RAM", "MiB"), "scratch_mib": ("Scratch space", "MiB"),
              "cpu_threads": ("CPU threads", ""), "seconds": ("Time limit", "s"),
              "vram_mib": ("Device memory", "MiB"), "accelerator": ("Device / backend", "")}
STATUS = {
    "CPU_CANDIDATE": ("CPU candidate", "ready"),
    "ACCELERATOR_CANDIDATE": ("Accelerator candidate", "ready"),
    "NEEDS_LOCAL_PROOF": ("Needs evidence", "attention"),
    "NEEDS_LOCAL_MODEL": ("Needs local model", "attention"),
    "RESOURCE_LIMIT": ("Over budget", "attention"),
    "OPT_IN": ("Model opt-in", "optional"),
    "ACCELERATOR_OPT_IN": ("Accelerator opt-in", "optional"),
    "MANUAL_INPUT": ("Manual review", "manual"),
}
REASONS = {
    "fidelity-review": ("Fidelity review", "Compare this object with the original or an approved local rendering."),
    "missing-asset": ("Missing asset", "Locate the referenced asset locally and rerun the original operation."),
    "needs-ocr": ("OCR required", "Keep the source image and use separately approved local OCR for this region."),
    "unsupported": ("Unsupported input", "Keep the original and provide a supported local derivative for review."),
    "protected-input": ("Protected input", "Ask the owner for an authorized local copy or approved rendition."),
    "resource-limit": ("Resource limit", "Review the workload size and local resource budget before retrying."),
    "conversion-error": ("Conversion error", "Inspect the local conversion receipt and rerun after resolving the reported error."),
}
FINDING_FIELDS = {"source", "source_sha256", "capability", "locator", "reason", "detail"}
RESERVED = re.compile(r"(?:CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³])", re.IGNORECASE)
DIGEST = re.compile(r"[a-f0-9]{64}")
BATCH_STATUSES = ("eligible", "saved", "reused", "review", "error")
OUTCOME_STATUSES = {"eligible": "Eligible", "saved": "Saved", "reused": "Reused"}
BATCH_REASONS = {
    "ocr_required": "needs-ocr", "protected": "protected-input", "inspection_limit": "resource-limit",
    "unsupported": "unsupported", "legacy_or_unverified": "unsupported", "format_mismatch": "unsupported",
    "invalid_or_unverified_format": "unsupported", "symlink_or_junction": "unsupported",
    "not_regular_file": "unsupported", "io_error": "conversion-error", "conversion_error": "conversion-error",
}
BATCH_CAPABILITIES = {extension: capability for capability, extensions in (
    ("plain-text", "txt text md markdown log csv tsv json jsonl xml rss atom yaml yml toml ini rst adoc srt vtt"),
    ("office-structure", "doc docx ppt pptx xls xlsx rtf"), ("hwp5-text", "hwp"), ("hwpx-structure", "hwpx"),
    ("pdf-text", "pdf"), ("saved-html", "html htm"), ("archive-inventory", "zip"),
    ("image-raster", "png jpg jpeg gif bmp tif tiff webp heic avif ico"), ("image-vector", "svg"),
    ("audio-transform", "wav mp3 m4a flac ogg opus"), ("video-inspect", "mp4 mov avi mkv webm"),
) for extension in extensions.split()}


def _text(value, limit):
    return (type(value) is str and 0 < len(value) <= limit and value == value.strip()
            and not any(unicodedata.category(ch) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for ch in value))


def _relative_source(value):
    return (_text(value, 512) and not any(ch in value for ch in '\\:<>"|?*')
            and all(part and not part.endswith((" ", ".")) and not RESERVED.fullmatch(part.split(".", 1)[0])
                    for part in value.split("/")))


def _findings(document, *, native=False):
    if (type(document) is not dict or document.keys() != {"schema_version", "findings"}
            or type(document["schema_version"]) is not int or document["schema_version"] != 1
            or type(document["findings"]) is not list or len(document["findings"]) > 1000):
        raise ValueError("invalid media exception report")
    rendered, sources, seen = [], {}, set()
    for row in document["findings"]:
        if (type(row) is not dict or row.keys() != FINDING_FIELDS or not _relative_source(row["source"])
                or not _text(row["locator"], 160) or not _text(row["detail"], 500)
                or not ((native and row["source_sha256"] is None) or _digest(row["source_sha256"]))
                or not ((native and row["capability"] is None)
                        or (_text(row["capability"], 64) and row["capability"] in CAPABILITIES))
                or not _text(row["reason"], 64) or row["reason"] not in REASONS):
            raise ValueError("invalid media exception row")
        path, digest = row["source"], row["source_sha256"]
        identity = path if native else unicodedata.normalize("NFC", path).casefold()
        if sources.setdefault(identity, (path, digest)) != (path, digest):
            raise ValueError("conflicting media source identity")
        key = identity, row["capability"], row["locator"], row["reason"]
        if key in seen:
            raise ValueError("duplicate media exception")
        seen.add(key)
        label, action = REASONS[row["reason"]]
        rendered.append(row | {"label": label, "next_action": action})
    return sorted(rendered, key=lambda row: (row["source"].casefold(), row["locator"], row["reason"]))


def _digest(value):
    return type(value) is str and DIGEST.fullmatch(value) is not None


def _bounded_report_text(value, limit):
    value = ''.join(' ' if unicodedata.category(ch) in {"Cc", "Cf", "Cs", "Zl", "Zp"} else ch
                    for ch in value).strip()
    if len(value) <= limit:
        return value
    suffix = " … [" + sha256(value.encode("utf-8")).hexdigest()[:12] + "]"
    return value[:limit - len(suffix)].rstrip() + suffix


def _batch_finding(row, item):
    code = item.get("reason")
    fields = [item.get(key) for key in ("member", "detail", "next_action")]
    if (type(code) is not str or not re.fullmatch(r"[a-z][a-z0-9_]{0,95}", code)
            or code == "complete" or any(value is not None and type(value) is not str for value in fields)):
        raise ValueError("invalid converter exception")
    member, detail, advice = (_bounded_report_text(value or "", 340) for value in fields)
    locator = member or detail or "Whole file"
    extension = PurePosixPath(member or row["source"]).suffix.lower().removeprefix(".")
    reason = BATCH_REASONS.get(code, "conversion-error" if row["status"] == "error" else "fidelity-review")
    description = " ".join(piece for piece in (code.replace("_", " ") + ".", detail, advice) if piece)
    return {"source": row["source"], "source_sha256": row["sha256"],
            "capability": "ocr-text" if reason == "needs-ocr" else BATCH_CAPABILITIES.get(extension),
            "locator": _bounded_report_text(locator, 160), "reason": reason,
            "detail": _bounded_report_text(description, 500)}


def _batch_report(document):
    if (type(document) is not dict or document.keys() != {"schema", "mode", "counts", "files"}
            or type(document["schema"]) is not int or document["schema"] != 1
            or document["mode"] not in ("preview", "convert")
            or type(document["counts"]) is not dict or document["counts"].keys() != set(BATCH_STATUSES)
            or any(type(count) is not int or count < 0 for count in document["counts"].values())
            or type(document["files"]) is not list or len(document["files"]) > 2000):
        raise ValueError("invalid markitdown-gc batch report")

    success = ("eligible",) if document["mode"] == "preview" else ("saved", "reused")
    counts, findings, outcomes, seen = Counter(), {}, [], set()
    for row in document["files"]:
        if (type(row) is not dict or not {"source", "status", "reason", "sha256", "output"} <= row.keys()
                or not _relative_source(row["source"]) or row["source"] in seen
                or row["status"] not in (*success, "review", "error")
                or (row["sha256"] is not None and not _digest(row["sha256"]))):
            raise ValueError("invalid markitdown-gc source row")
        seen.add(row["source"])
        status = row["status"]
        counts[status] += 1
        output_hash = row.get("output_sha256")
        if output_hash is not None and (status not in ("saved", "reused") or not _digest(output_hash)):
            raise ValueError("invalid markitdown-gc output hash")
        if status in success:
            output_ok = row["output"] is None if status == "eligible" else _relative_source(row["output"])
            if row["reason"] != "complete" or not _digest(row["sha256"]) or not output_ok or "members" in row:
                raise ValueError("invalid markitdown-gc completion evidence")
            outcomes.append({"source": row["source"], "status": status, "source_sha256": row["sha256"],
                             "output": row["output"], "output_sha256": output_hash})
            continue
        if row["output"] is not None:
            raise ValueError("markitdown-gc exception refers to a completed output")
        members = row.get("members", [row])
        if type(members) is not list or not 0 < len(members) <= 1000:
            raise ValueError("invalid converter archive findings")
        for member in members:
            if type(member) is not dict:
                raise ValueError("invalid converter archive member")
            finding = _batch_finding(row, member)
            key = tuple(finding[field] for field in ("source", "capability", "locator", "reason"))
            existing = findings.setdefault(key, finding)
            if existing != finding and finding["detail"] not in existing["detail"]:
                existing["detail"] = _bounded_report_text(existing["detail"] + " " + finding["detail"], 500)
            if len(findings) > 1000:
                raise ValueError("markitdown-gc report contains too many portal exceptions")
    if any(counts[status] != document["counts"][status] for status in BATCH_STATUSES):
        raise ValueError("markitdown-gc counts do not match the source rows")
    normalized = {"schema_version": 1, "findings": list(findings.values())}
    outcomes.sort(key=lambda row: (row["source"].casefold(), row["source"]))
    return _findings(normalized, native=True), dict(document["counts"], mode=document["mode"]), outcomes


def snapshot(host, findings=None, *, markitdown_report=None, **options):
    capabilities = plan(host, **options)
    if findings is not None and markitdown_report is not None:
        raise ValueError("choose one exception report")
    if markitdown_report is not None:
        rows, batch, outcomes = _batch_report(markitdown_report)
    else:
        rows = [] if findings is None else _findings(findings)
        batch, outcomes = None, []
    return {"budget": dict(host["budget"]), "accelerators": list(host["accelerators"]),
            "capabilities": capabilities, "report_supplied": findings is not None or batch is not None,
            "findings": rows, "batch": batch, "outcomes": outcomes}


def _name(identifier):
    acronyms = {"hwp5": "HWP5", "hwpx": "HWPX", "pdf": "PDF", "ocr": "OCR", "html": "HTML", "url": "URL"}
    return " ".join(acronyms.get(word, word.capitalize()) for word in identifier.split("-"))


def _options(pairs):
    return "".join(f'<option value="{escape(key)}">{escape(label)}</option>' for key, label in pairs)


def _capability(row):
    label, group = STATUS[row["status"]]
    providers = ", ".join(row["providers"]) or "Local review"
    if row["blockers"]:
        constraint = ", ".join(DIMENSIONS[field][0] for field in row["blockers"])
        detail = f'<p><strong>Limits:</strong> {escape(constraint)}</p>'
    else:
        detail = ""
    selected = row["selection"]
    if selected:
        device = selected["accelerator"] or "CPU"
        detail += f'<p><strong>Selected:</strong> {escape(selected["provider"])} · {escape(device)}</p>'
        detail += ''.join(f'<p><strong>{"Duration" if field == "seconds" else label}:</strong> {selected[field]:,} {unit}</p>'
                          for field, (label, unit) in DIMENSIONS.items() if field != "accelerator")
        evidence = [("Artifact", selected["artifact_sha256"]), ("Canary", selected["canary_sha256"]),
                    ("Model", selected["model_sha256"])]
        detail += ''.join(f'<p><strong>{title}:</strong> <code>{escape(digest)}</code></p>'
                          for title, digest in evidence if digest)
    elif row["target_canary_sha256"]:
        detail += f'<p><strong>Requested canary:</strong> <code>{escape(row["target_canary_sha256"])}</code></p>'
    return f'''<details class="row" data-family="{row['family']}" data-status="{group}">
      <summary><span><strong>{escape(_name(row['capability']))}</strong><span class="sub">{escape(providers)}</span></span>
      <span class="pill {group}">{label}</span></summary>
      <div class="details"><p>{escape(row['next_action'])}</p>{detail}</div></details>'''


def _finding(row):
    title = _name(row["capability"]) if row["capability"] else "Unclassified"
    digest = (f'<p><strong>SHA-256:</strong> <code>{escape(row["source_sha256"])}</code></p>' if row["source_sha256"]
              else '<p>Source hash unavailable.</p>')
    key = sha256("\0".join(row[field] or "" for field in ("source", "capability", "locator", "reason")).encode()).hexdigest()
    return f'''<details class="row" data-reason="{row['reason']}" data-key="{key}">
      <summary><span><strong>{escape(row['source'].rsplit('/', 1)[-1])}</strong>
      <span class="sub">{escape(row['locator'])}</span></span><span class="pill attention">{row['label']}</span></summary>
      <div class="details"><p>{escape(row['detail'])}</p><p>{escape(row['next_action'])}</p>
      <p><strong>Capability:</strong> {escape(title)}</p>
      <p><strong>Source:</strong> <code>{escape(row['source'])}</code></p>
      {digest}</div></details>'''


def _outcome(row):
    status = row["status"]
    source = escape(row["source"])
    key = sha256(row["source"].encode("utf-8")).hexdigest()
    output = row["output"]
    markdown = ""
    if output is not None:
        digest = row["output_sha256"]
        markdown = (f'<p><strong>Markdown SHA-256:</strong> <code>{digest}</code></p>' if digest
                    else '<p>Markdown hash unavailable in this report.</p>')
    destination = f'<span class="sub">{escape(output)}</span>' if output is not None else ""
    return f'''<details class="row" data-status="{status}" data-key="{key}">
      <summary><span><strong>{source}</strong>{destination}</span>
      <span class="pill ready">{OUTCOME_STATUSES[status]}</span></summary>
      <div class="details"><p><strong>Source SHA-256:</strong> <code>{row['source_sha256']}</code></p>
      {markdown}</div></details>'''


def _hash_source(text):
    return "'sha256-" + b64encode(sha256(text.encode("utf-8")).digest()).decode("ascii") + "'"


def render(model, *, watch_status=None):
    css = (ASSETS / "portal.css").read_text(encoding="utf-8")
    script = (ASSETS / "portal.js").read_text(encoding="utf-8")
    template = Template((ASSETS / "portal.html").read_text(encoding="utf-8"))
    candidates = sum(STATUS[row["status"]][1] == "ready" for row in model["capabilities"])
    budget = model["budget"]
    resources = ''.join(f'<div><dt>{label}</dt><dd>{budget[field]:,} <span>{unit}</span></dd></div>'
                        for field, (label, unit) in DIMENSIONS.items() if field in budget)
    devices = ', '.join(f'{row["id"]} · {row["backend"]} · {row["vram_mib"]:,} MiB'
                        for row in model["accelerators"])
    batch = model["batch"]
    summary = "Imported local findings" if model["report_supplied"] else "No exception report supplied"
    if batch:
        completed = (f'{batch["eligible"]} eligible' if batch["mode"] == "preview" else
                     f'{batch["saved"]} saved · {batch["reused"]} reused')
        summary = (f'markitdown-gc {batch["mode"]} · {sum(batch[key] for key in BATCH_STATUSES)} sources · '
                   f'{completed} · {batch["review"]} review · {batch["error"]} error')
    watch_message = {None: "", "waiting": "Waiting for a complete report.",
                     "invalid": "The latest report is unavailable. Waiting for a valid report.",
                     "current": "Showing the latest validated report.",
                     "stale": "Showing the last validated report. The latest report is unavailable or invalid."}[watch_status]
    empty_message = "No exceptions in this report."
    if not model["report_supplied"]:
        empty_message = ("No report available yet." if watch_status is not None else
                         "Generate a snapshot with a local exception report to review findings here.")
    return template.substitute(css=css, script=script, css_hash=_hash_source(css), script_hash=_hash_source(script),
        connect_src="'none'" if watch_status is None else "'self'", live_marker="" if watch_status is None else "data-live",
        view_label="Offline snapshot" if watch_status is None else "Live local view", watch_message=escape(watch_message),
        watch_hidden="hidden" if watch_status is None else "",
        candidate_count=candidates, capability_count=len(model["capabilities"]), resources=resources,
        device_summary=escape(devices or "No accelerator evidence supplied"),
        finding_count=len(model["findings"]) if model["report_supplied"] else "—",
        family_options=_options(FAMILIES.items()), reason_options=_options((key, data[0]) for key, data in REASONS.items()),
        capability_rows=''.join(_capability(row) for row in model["capabilities"]),
        finding_rows=''.join(_finding(row) for row in model["findings"]),
        finding_summary=escape(summary),
        findings_hidden="hidden" if model["findings"] else "",
        finding_empty=empty_message,
        outcomes_hidden="" if batch is not None else "hidden",
        outcomes_summary=("Dry-run eligibility" if batch and batch["mode"] == "preview"
                          else "Sources and Markdown files reported by the converter"),
        outcomes_empty_hidden="hidden" if model["outcomes"] else "",
        outcomes_options=_options(OUTCOME_STATUSES.items()),
        outcome_rows=''.join(_outcome(row) for row in model["outcomes"]))


def watch_reports(root, host, options):
    from functools import lru_cache
    from core.media.watch import ReportWatch, server

    initial = snapshot(host, **options)

    def accept(batch):
        if batch is None:
            raise ValueError("invalid markitdown-gc batch report")
        return snapshot(host, markitdown_report=batch, **options)

    watch = ReportWatch(root, accept)

    @lru_cache(maxsize=1)
    def compiled(revision):
        model = watch.model if watch.model is not None else initial
        return f'"report-{revision}"', render(model, watch_status=watch.status).encode("utf-8")

    def content():
        watch.refresh()
        return compiled(watch.revision)

    with server(content) as httpd:
        print(f"http://127.0.0.1:{httpd.server_port}{httpd.portal_path}", flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass


def main(parser=None, argv=None):
    parser = parser or argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inventory", nargs="?", type=Path, help="reviewed local inventory JSON")
    reports = parser.add_mutually_exclusive_group()
    reports.add_argument("--findings", type=Path, help="local exception report JSON")
    reports.add_argument("--markitdown-report", type=Path, help="markitdown-gc local-only results JSON")
    reports.add_argument("--watch-reports", type=Path, help="view published runs in a local Reports directory")
    parser.add_argument("--output", type=Path, help="path for a new HTML file")
    add_plan_options(parser)
    args = parser.parse_args(argv)
    try:
        if args.inventory is None:
            raise ValueError("provide a local inventory JSON file")
        host = read_local_json(args.inventory)
        options = plan_options(args)
        if args.watch_reports is not None:
            if args.output is not None:
                raise ValueError("--watch-reports serves a live view without --output")
            watch_reports(args.watch_reports, host, options)
            return
        if args.output is None:
            raise ValueError("choose --output or --watch-reports")
        if str(args.output).replace("\\", "/").startswith("//") or args.output.suffix.lower() != ".html":
            raise ValueError("output must be a local .html path")
        findings = read_local_json(args.findings, 512 * 1024) if args.findings is not None else None
        if args.markitdown_report is not None:
            batch = read_local_json(args.markitdown_report, 2 * 1024 * 1024)
            if batch is None:
                raise ValueError("invalid markitdown-gc batch report")
        else:
            batch = None
        html = render(snapshot(host, findings, markitdown_report=batch, **options))
        with args.output.open("xb") as stream:
            stream.write(html.encode("utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        parser.error(str(exc))


def run(ctx):
    main(cli_help.CliParser("media"), ctx["args"])
