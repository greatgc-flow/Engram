# Local media capability and resource preview

The Engram command in this document remains the local inventory and exception
report for existing installations. The [ContentFlow component draft](https://github.com/greatgc-flow/ContentFlow/pull/4)
owns media execution and its review receipts. It includes the standalone
selected-page OCR, CPU transcription and rule-based speech synthesis commands.
The host supplies shared runtime and device evidence. Each workload owner
qualifies its tool and model before execution.

Engram owns portable runtime evidence, shared resource checks and package lifecycle. ContentFlow owns media workflows, authoritative originals, derived artifacts and editorial review. markitdown-gc remains an independent local extraction adapter. ContentFlow can use its own approved local tools without an Engram import. Use the same status and evidence fields in a future portal, command line or exported report.

## Capability review

Each row distinguishes an input family, an operation and the evidence needed for its result. Text, machine-readable objects, rendered pages and inferred text are different deliverables. Preserve the input hash, media type and a page, slide, cell, object, frame or time locator. A mixed document may have both a completed native extraction and individual objects awaiting review.

| Family | Local mechanical path | Optional or exception path | Evidence |
| --- | --- | --- | --- |
| Markdown, text, CSV, saved HTML | Read native text and tables. Retain heading, line and row provenance. Use markitdown-gc only on approved local input. | Encoding, malformed markup and external references need explicit findings. Preserve remote links as text. Report missing local assets. | Fixture checks exact rows, relative assets, and no network. |
| DOCX, PPTX, XLSX, legacy Office | Extract native text, tables and available Open XML chart series, labels, shapes and embedded media. Open XML package data can supplement Markdown output. LibreOffice headless is a separate derived rendering or legacy-conversion lane. | Externally linked series, scatter/combo charts, unsupported drawing objects, formula caches and font substitution need object-level findings. Preserve the original and extract or render supported objects independently. | Compare chart values and locators, table spans, shape text and images. Compare rendered pages/slides separately and record fonts. Block macros and external link refresh. |
| PDF | pypdf or markitdown-gc for embedded text. Poppler for page pixels. | Scanned, blank, text-under-image or mixed pages require per-page coverage. OCR only with explicit local Tesseract and reviewed language data. A page image does not supply verified text. | Distinguish embedded text, rendering, image-only and unresolved pages. Verify page count and orientation. |
| HWP5 and HWPX | Reuse markitdown-gc's local parser for supported text, tables, notes and media. pyhwp is a candidate HWP5 reader. Hancom's OWPML model is a candidate HWPX reference. | Encrypted, distribution-protected, pre-HWP5, unsupported layout, charts, headers and grouped drawings need separate findings. Preserve the original and permit a reviewed local PDF rendition. | Verify per-object structure, Korean text, assets and explicit omissions. Legacy LibreOffice coverage depends on the exact input and is derived. |
| Images | Pillow for bounded raster operations, resvg for local SVG rendering, ExifTool for metadata. Preserve ICC, alpha, orientation and frame properties when required. | Unavailable HEIC/RAW/animated decoder, external SVG resource, image meaning and visual similarity require separate evidence. Pixel text is separately opted-in OCR. | Exact dimensions, frames, expected pixels and metadata. Bound decompressed pixels and deny external delegates and URL resources. |
| Audio | FFmpeg for codec, sample rate, channel conversion and loudness. eSpeak NG is a candidate rule-based TTS adapter for independently checked voices. | faster-whisper or whisper.cpp with locally verified assets for STT. Piper with a separately licensed local voice, or MeloTTS as an explicit Korean TTS candidate. Missing language, voice, timing or quality evidence remains visible. | Decode, offsets, loudness and sample properties. Test intelligibility, Korean names, punctuation and timestamp error separately. |
| Video | FFprobe for container/stream inventory. FFmpeg for bounded local transcode, thumbnail, crop and subtitle mux. Reuse standalone ContentFlow CPU proof. | Missing codec, HDR/alpha/subtitle/font fidelity or hardware limits block the relevant operation. STT is a separate audio capability. Live URLs and YouTube go to local input review. | Inspect streams, then decode full fixture and validate frame count, audio, subtitle timing and artifact hashes. |
| Archives and live input | List ZIP entries using Python or Ouch, within explicit depth and size limits. Parse saved files independently. | Password, reparse entry, nested expansion, traversal, unsupported format or a URL without a local file gets an exception. | Assert member inventory and resource ceilings. Never make archive listing an implicit extraction request. |

Reviewed [markitdown-gc at `74d76fb`](https://github.com/greatgc-flow/markitdown-gc/tree/74d76fb2e15c755a6a5237bac54b42511fc936fc). Its PPTX converter emits chart data for supported chart types and `[unsupported chart]` otherwise. Its HWP extraction and OCR report expose bounded kinds of content. Its README documents cases where Markdown conversion can return an empty derivative for scans. Treat `[unsupported chart]`, image placeholders, empty text and partial coverage as findings. Inspect output coverage even when the conversion exits successfully. Keep cloud OCR and network-backed transcribers outside this local profile.

## Resource profiles and portal presentation

| Profile | Evidence and behavior |
| --- | --- |
| Mechanical CPU | Default planning mode. Report exact available operations. Use bounded per-operation CPU, scratch, RAM and wall-time limits. Heavy render jobs can stay pending while interactive work is active. |
| Optional local inference | Explicitly enable each of `ocr-text`, `speech-transcribe` and `speech-synthesis`. Supply exact local model or voice identity and a workload receipt. Start with a CPU canary when available. Use a local model directory and download-disabled configuration for faster-whisper. |
| Optional acceleration | Require an explicitly preferred, measured device and backend pair with verified local support and free device resources. A fitting CPU receipt is a valid fallback. Before execution acquire the existing shared resource lease and recheck availability. A single GPU model is not a platform requirement. |

Show the requested capability, status, exact artifact/canary, limiting dimensions and actionable next step. The preview distinguishes `NEEDS_LOCAL_PROOF`, `NEEDS_LOCAL_MODEL`, `OPT_IN`, `ACCELERATOR_OPT_IN`, `RESOURCE_LIMIT`, `MANUAL_INPUT`, `CPU_CANDIDATE` and `ACCELERATOR_CANDIDATE`. The local dashboard shows imported exceptions with source, location, digest and next action. For mixed inputs, record complete results independently and keep the incomplete parts visible.

Supply measured free/available RAM and scratch after headroom, granted CPU threads and the wall-time limit for a single job. Accelerator entries identify an observed device and backend and usable device memory. A receipt records measured peak RAM, maximum scratch, granted CPU threads and rounded wall seconds for one exact canary. Receipts carry artifact, canary and optional model digests. Canary identity needs to cover the format subtype, asset size, codec, resolution, duration and settings that drive the measured envelope. There is no fixed workstation RAM or VRAM recommendation based on the tool name alone. Concurrent jobs need aggregate admission and fresh resource evidence before dispatch.

## Run the preview

From an Engram source checkout, create a reviewed local JSON file using the following illustrative budget. An empty receipt list shows the unmet evidence without reading any input documents.

```json
{
  "schema_version": 1,
  "budget": {"ram_mib": 4096, "scratch_mib": 8192, "cpu_threads": 4, "seconds": 180},
  "accelerators": [],
  "receipts": []
}
```

```sh
python -I -B tools/feasibility/local_media_plan.py host.json
python -I -B tools/feasibility/local_media_plan.py host.json --enable speech-transcribe
python -I -B tools/feasibility/local_media_plan.py host.json --prefer-accelerator --canary video-transcode=REVIEWED_SHA256
```

Each receipt accepts `capability`, `provider`, `artifact_sha256`, `canary_sha256`, `model_sha256`, `ram_mib`, `scratch_mib`, `cpu_threads`, `seconds`, `accelerator`, `backend` and `vram_mib`. Use `null`, `cpu` and zero device MiB for a CPU receipt. Use `null` for a mechanical operation's model digest. Omit the target canary to get an inventory overview. Pin it to see whether that exact workload fits. Output is read-only JSON and `preview_only` is always true. Digests identify the reviewed evidence supplied by the caller. Independent artifact verification, a fresh resource snapshot, execution isolation and the production trust gate still apply before dispatch.

## Open the local dashboard

Generate the example from an Engram source checkout, then open `local-media.html` directly in a browser. The checked-in files contain synthetic values and findings.

```sh
python -I -B tools/feasibility/local_media_portal.py _sys/tests/fixtures/optional-pack/media-portal/inventory.json --findings _sys/tests/fixtures/optional-pack/media-portal/findings.json --output local-media.html
```

From an initialized Engram installation, the same dashboard is available as `engram media host.json --output local-media.html`. The packaged command includes its runtime HTML, CSS and script. Its inputs remain the reviewed local inventory and optional converter report.

Replace the sample inventory with your reviewed `host.json`. The dashboard accepts the same capability opt-ins and canary options as the JSON preview. `--findings` is optional. A missing report and an empty report are displayed distinctly. The snapshot refuses to replace an existing output file. It embeds its styles and filtering script under a restrictive content security policy and requires no server, browser extension or network assets. Native expandable details remain available with scripting disabled.

An exception report has `schema_version: 1` and a `findings` array. Each row carries a workspace-relative `source`, lowercase `source_sha256`, `capability`, `locator`, `reason` and a short `detail`. Use `fidelity-review`, `missing-asset`, `needs-ocr`, `unsupported`, `protected-input`, `resource-limit` or `conversion-error`. For example, a valid capability candidate can still have a fidelity exception on `Slide 3 / Chart 2`. Import producers should emit findings per region or object and keep their original receipts. The dashboard displays the supplied references and digests without opening or scanning originals. Regenerate the snapshot from new receipts to update the queue. Exported HTML contains any paths and notes supplied in the reports, so keep real snapshots within the approved local workspace.

## Connect markitdown-gc local-only conversion

The portal accepts the native v1 `results.json` from [markitdown-gc's local-only batch](https://github.com/greatgc-flow/markitdown-gc/tree/1abf60d314f5d55793d6e2506207d366a7246a62#local-only-batch-conversion). Run the approved converter separately and use the actual `Report:` directory printed by that command.

```sh
markitdown-gc --local-only ./inbox -o ./markdown
python -I -B tools/feasibility/local_media_portal.py host.json --markitdown-report ./markdown/Reports/RUN_ID/results.json --output local-media.html
```

The same option accepts a `--dry-run` JSON report and labels its results as eligible rather than converted. The snapshot compares source statuses with report counts before showing them. Every review or error contributes a finding, including exclusions from a successful process exit. ZIP member findings use their reported member paths. The queue retains the converter's reason and follow-up, shows unavailable source digests explicitly and omits the optional absolute `source_path` field. It accepts one report per snapshot and shows the original counts separately from exception detail rows. Keep the original report for full text and evidence. The importer accepts up to 2 MiB, 2,000 source rows and 1,000 distinct exceptions. It rejects inconsistent or oversized reports. It reads reported evidence without launching a converter or opening the source or derivative files.

Open **Conversion results** to review eligible, saved and reused sources by relative path, reported Markdown path or SHA-256. The current producer includes a Markdown SHA-256 on saved and reused rows. Older v1 reports may omit it and the view shows it as unavailable. The hashes describe the report's evidence. Verify the actual files separately if you need to move or archive originals.

In a network-isolated verification of markitdown-gc `1abf60d`, one synthetic Markdown original converted and four sources needed review. The review set included a blank text file, a page-mixed PDF, a standalone image and a ZIP. The portal showed the two ZIP member exceptions individually and omitted absolute source paths even though the converter produced them. The dry-run evidence reported one eligible source and the same four review sources.

## Watch published reports on the local machine

Run the batch once to create its `Reports` directory. Start the following command in a foreground terminal and open the printed `127.0.0.1` URL in your browser. Stop with Ctrl+C.

```sh
engram media host.json --watch-reports ./markdown/Reports
```

The live view checks for the most recently written `results.json` inside a published run directory. It ignores the converter's temporary staging directories and linked entries. After the file and its batch counts validate, the open view updates the exceptions and conversion results. Both sections retain searches, filters and expanded rows that still exist. A missing, changing or malformed latest report leaves the last validated view in place and shows a status. If there has been no validated report yet, the page says so. Older results do not replace a removed latest report during the same session.

This option binds only to `127.0.0.1` on a temporary port. The view uses an unguessable per-process URL, accepts matching local requests, disables caching and framing, and exposes only the rendered dashboard. Keep that URL private. Check the URL before entering it in a browser and close the foreground process when you finish. The tool reads the inventory supplied at startup and checks reports about every two seconds while the view is open. It neither schedules conversion nor rereads originals. The file-based snapshot remains available through `--output`.

## Tool admission and verification

### Korean OCR on a Linux CPU

Tesseract 5.5.0 with the Korean model from [tessdata_fast 4.1.0](https://github.com/tesseract-ocr/tessdata_fast/blob/65727574dfcd264acbb0c3e07860e4e9e9b22185/kor.traineddata) matched three synthetic Korean lines after Unicode NFC and whitespace normalization. A Linux syscall filter denied socket creation in a positive control. Tesseract returned identical text under that filter. An empty model directory returned exit 1 and no text. The 300 × 70 derivative produced one substitution, `결과` to `절과`.

Recreate the input with Pillow 13.0.0 in grayscale at 1800 × 420 with white background and foreground value 15. Draw the lines below at `(60, 40 + 100 * index)` with a 60-pixel font using face 1 of `NotoSansCJK-Regular.ttc`, then save a PNG at 300 DPI. Create the low-resolution derivative with bilinear resampling at 300 × 70 and save at 50 DPI.

```text
한글 문서를 바르게 읽습니다.
회의 자료에는 표와 그림이 있습니다.
인식 결과를 원본과 비교합니다.
```

```sh
OMP_THREAD_LIMIT=1 tesseract korean-clean.png stdout --tessdata-dir ./tessdata --oem 1 --psm 6 -l kor
```

| Observed input | SHA-256 |
| --- | --- |
| Tesseract executable | `74b76a5b994adcc18be362bf64ed5118082b2401d5d9a35242e92fc4c62e2b4b` |
| `kor.traineddata` | `6b85e11d9bbf07863b97b3523b1b112844c43e713df8b66418a081fd1060b3b2` |
| Noto Sans CJK font collection | `b76b0433203017ca80401b2ee0dd69350349871c4b19d504c34dbdd80541690a` |
| Clean PNG | `9d2fdffca6a9c9ecf326696be736b79fbb36a2f7dc5f7ea471b6c91189c5d430` |
| Low-resolution PNG | `fd25e6dc03444e7903e37131bfe12577470f26b83c8b07f08736f459a8fb9f25` |

Three runs measured 29 MiB rounded peak child RSS and 192–215 ms wall time. An illustrative receipt used one CPU thread, one rounded wall second and stdout. The planner returned `OPT_IN` by default, `CPU_CANDIDATE` for the enabled exact clean hash, `NEEDS_LOCAL_PROOF` for the low-resolution hash and `RESOURCE_LIMIT` at 28 MiB. The observation covers the named Linux executable and two samples. Windows packaging, the complete dependency closure, real scanned pages and OCR dispatch require separate verification.

### Korean rule-based speech on a Linux CPU

The Debian [eSpeak NG 1.52.0 packages](https://packages.debian.org/trixie/espeak-ng) and companion libraries were verified against Debian's SHA-256 values and extracted into a disposable directory. With socket creation denied, the `ko` voice read two synthetic Korean sentences from UTF-8 stdin into separate 22,050 Hz, 16-bit mono WAV files. Each repeated run produced the same bytes as its first output. FFmpeg decoded both files to completion. Selecting an absent voice returned exit 1. Six isolated repeats took 21–46 ms each, including the process launcher.

```sh
printf '%s' '안녕하세요. 한국어 음성 검증입니다.' | espeak-ng -v ko -s 155 -b 1 --stdin -w korean.wav
```

The existing `rule-speech` planner selected the supplied exact CPU canary and refused it below the supplied RAM budget. This records deterministic audio generation and format integrity. Korean intelligibility, pronunciation, Windows packaging and production dispatch still need qualification.

### Other tools and acceptance

- Reuse ContentFlow's verified CPU fixture before onboarding native Windows codecs. FFmpeg options determine the actual redistribution terms. Pin executable and companion tools, build configuration, notices and font identity. Prefer bounded local input/protocol allowlists.
- Pin and test document engines in their own app environments. Keep the core package-free. Use local temporary profiles, suppress macros and external assets, and bound parser resources before opting in. Record original and derived file hashes, missing objects and fidelity.
- Treat engines, models, voices and codecs as independent artifacts. Piper's engine and voice licensing are separate. MeloTTS requires a reviewed closure of checkpoint and language assets and a denied-network startup canary. Approve the supplied voice's usage rights and Korean quality before offering it. GPU and camera/voice collection require their own evidence and permissions.
- The preview tests use synthetic receipts. The network-isolated ContentFlow FFmpeg full decode and corruption test passed. An independent local python-pptx 1.0.2 fixture reopened an authored rectangular shape with Korean text and an authored chart with series values 100 and 75. This covers structural access. A Pillow 13.0.0 fixture resized a constant 640 × 360 RGBA raster to 320 × 180. Nearest-neighbor preserved `(31, 67, 113, 127)` exactly. Lanczos yielded `(30, 66, 112, 127)` on the same input, so resampling and alpha fidelity need explicit acceptance. Runtime installation, other converter-specific findings, Korean OCR, STT/TTS models and GPU workloads have their own acceptance gates.

## Upstream references

- [LibreOffice command-line options](https://help.libreoffice.org/latest/en-US/text/shared/guide/start_parameters.html), [pypdf extraction limits](https://pypdf.readthedocs.io/en/stable/user/extract-text.html), [Hancom OWPML reference implementation](https://github.com/hancom-io/hwpx-owpml-model), [pyhwp](https://github.com/mete0r/pyhwp).
- [Pillow image handling](https://pillow.readthedocs.io/en/stable/reference/Image.html), [resvg](https://github.com/linebender/resvg), [ExifTool](https://exiftool.org/), [Tesseract language data](https://tesseract-ocr.github.io/tessdoc/Data-Files-in-different-versions.html).
- [faster-whisper](https://github.com/SYSTRAN/faster-whisper), [whisper.cpp](https://github.com/ggml-org/whisper.cpp), [Piper licensing](https://github.com/OHF-Voice/piper1-gpl/blob/main/docs/LICENSING.md), [MeloTTS](https://github.com/myshell-ai/MeloTTS), [eSpeak NG languages](https://github.com/espeak-ng/espeak-ng/blob/master/docs/languages.md).
- [FFmpeg license and build conditions](https://www.ffmpeg.org/legal.html), [FFmpeg protocol options](https://www.ffmpeg.org/ffmpeg-protocols.html).
