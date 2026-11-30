# Portable install and Windows host requirements

The default deployment is a writable Engram folder on a Windows x64
host. The managed runtime and the separate application environments live
inside it. Preserve both package slots and their owned data when moving
the tree. A virtual environment can embed the original path. Use the
verified rebuild/recovery path after a move to a different path or volume.

## Program inventory and media support

This inventory follows the Engram integration branch and ContentFlow
[#11](https://github.com/greatgc-flow/ContentFlow/pull/11). Engram's
defaults are managed install declarations. Actual local versions depend
on the installation and its applied declarations.

| Owner | Programs or entry points | Media coverage |
| --- | --- | --- |
| Engram runtimes | CPython, Node.js, Git for Windows, Visual Studio Code, PowerShell (`pwsh`). | Shared runtime and editing environment. The Multi-Python manager preserves separate interpreter and venv bindings. |
| Engram search, text and terminal | ripgrep, bat, fd, delta, fzf, jq, yq, sd and Oh My Posh. | Local text and file search, previews, diffs, JSON and YAML processing, and text replacement. |
| Engram data and maintenance | GitHub CLI, SQLite, ExifTool, hyperfine, dust and ouch. | Queries, metadata, benchmarking, disk usage and archives. ExifTool inspects metadata for supported formats. |
| Engram managed AI CLIs | Claude Code, OpenAI Codex and Antigravity (`agy`). | Vendor development assistants. Their service access and authentication depend on the vendor. Antigravity uses the user profile for its state. |
| Engram media report | `engram media` | Reads local inventory and optional MarkItDown GC reports. Displays capabilities, limits and exceptions. |
| ContentFlow text and documents | `contentflow media ocr-plan` and `ocr-page` with Poppler and Tesseract. MarkItDown GC is a separate tool for the source PDF inspection and native document extraction. | Select one scanned or mixed PDF page for text recognition. English and Korean synthetic scans passed in Windows. Office/HWP layout, charts and shapes need external extraction and format-specific review. |
| ContentFlow audio | `contentflow media transcribe`, `synthesize` and `voice-digest`. Use separately staged whisper.cpp and eSpeak NG. | Local PCM WAV to timestamped text and local text to WAV. Native CPU execution passed for English/Korean. The synthetic Korean input still produced transcription errors. |
| ContentFlow video | Workflow plan and `tools/probe_cpu.py` with external FFmpeg and FFprobe. | A Linux CPU fixture rendered and decoded a 15-second 1080×1920 H.264 clip with AAC tone and captions. General editing/encoding/export CLI, Studio, Windows renderer admission and automated publishing are still open. |
| ContentFlow workflow and storage | `brief`, `workflow`, `assets`, `sources`, `outbox`, `workspace`. | Local brief/plan preview, asset and source tracking, and checkpoint/restore of review data. |
| Local AI pack | `engram-ai ollama list-models`, `generate`, and `hindsight check-dependencies`. | Text-only Ollama generation through an existing local server and reconstruction of pinned Windows Hindsight dependencies. Full agent, database and memory service deployment remains open. |

Engram's [runtime declaration](../../../_sys/defaults/runtimes.json),
[AI CLI catalog](../../../_sys/defaults/tool-catalog.v1.json) and
[ContentFlow CLI guide](https://github.com/greatgc-flow/ContentFlow/blob/cb4921cd856331ef8eece799687e45394289c84f/development/CLI_REFERENCE.md)
are the command and tool sources. PeerHub is a standalone integration.

## Components staged within the portable folder

| Component | Placement | Evidence and remaining checks |
| --- | --- | --- |
| Engram and managed Python | Engram portable ZIP and folder-local CPython and virtual environments. | Windows CI has verified local bootstrap and managed Python recovery across separate volumes. |
| ContentFlow and Local AI | Two independently installed wheels under `SYSTEM/ContentFlow` and `SYSTEM/AI` in managed mode. Each wheel also has a standalone CLI. | Installed-wheel tests and signed test recovery are available. Production one-command installation and patching are gated on approved release inputs and the deployment transaction. |
| CPU OCR and speech | Stage Poppler, Tesseract and language data, whisper.cpp and its models, and eSpeak NG and its voice data in local folders. | Windows Basic User tests ran staged binaries. The eSpeak NG MSI was extracted to an administrative image used as a source layout. The wheels do not contain these engines or models. |
| Local Ollama | Stage the standalone Windows CLI and relevant backend libraries together. Select a local model directory and run a loopback process when needed. | The Windows standalone ZIP is available upstream. Actual inference was verified on Linux CPU. Windows folder-local execution and GPU placement still require exact target evidence. See the [Ollama Windows guide](https://docs.ollama.com/windows). |
| Hindsight, PostgreSQL and additional AI providers | Keep application-provided wheels, tools, models and data inside their assigned pack/runtime roots when that provider has a verified portable profile. | Windows Hindsight dependency reconstruction passed. The complete Hindsight/database/agent service stack and other vendor installs need their own runtime and relocation proof. |

## Host or Windows-level changes

- **GPU acceleration** requires a compatible driver already installed on
  the host or installed separately. Backend files can accompany the
  portable workload. The GPU profile must be qualified on the actual
  adapter, driver and model. CPU profiles do not need a dedicated GPU
  driver. [Ollama hardware support](https://docs.ollama.com/gpu)
- **WSL2 and Windows Sandbox** change Windows optional features when
  enabled. They apply to selected isolation workflows. The base
  portable profile and the native CPU media proofs run directly on
  Windows. [Install WSL](https://learn.microsoft.com/en-us/windows/wsl/install)
  and [install Windows Sandbox](https://learn.microsoft.com/en-us/windows/security/application-security/application-isolation/windows-sandbox/windows-sandbox-install).
- **Missing vendor runtime DLLs or OS components** depend on the exact
  artifact and target Windows image. The tested portable Python archive
  includes its VC runtime DLLs. The media probes used hosted Windows
  images, so they cannot establish that every supported image already
  has every prerequisite. Record any installer or redistributable
  required by an exact bundle during clean-machine qualification.
- **WinGet, Explorer registration and Windows service registration**
  are optional host integrations. The folder-local workflow uses the
  portable ZIP and local processes. Leave integrations off when testing a
  portable-only footprint.

The Media and AI evidence and the exact release branches are linked in
[ContentFlow's integrated verification](https://github.com/greatgc-flow/ContentFlow/pull/11)
and the [Engram handoff](RESUME_HANDOFF.md).

## Native portable install receipt (2026-11-30)

[ContentFlow #12](https://github.com/greatgc-flow/ContentFlow/pull/12)
adds `tools/probe_portable_install.py`. It builds both wheels from the
#11 tree offline and installs each into its own venv under a root whose
path has a space and Korean characters. Each console script runs from
an unrelated folder with a minimal environment. Neither venv can import
the other package. The probe then moves the whole root.

| Interpreter | ContentFlow | Local AI pack |
| --- | --- | --- |
| CPython 3.12.14 | PASS, wheel `4863fc4d…bb53d` | PASS, wheel `97b45225…bfe36e` |
| CPython 3.13.17 | Refused by `requires-python <3.13` | PASS, same wheel digest |
| CPython 3.14.10 | Not applicable | PASS. The wheel digest differs because zlib-ng compresses identical members differently. |
| CPython 3.12.10, hosted `windows-latest` | PASS, same wheel digest ([run](https://github.com/greatgc-flow/ContentFlow/actions/runs/46399372974/job/141781527169)) | PASS, same wheel digest |

Installing both wheels into one venv also passed all four console
commands (`together: PASS`). On the Engram side, `test_ai_and_contentflow_update_together_and_independently`
patches AI and ContentFlow in one confirmed update and then updates AI
alone while ContentFlow stays byte-identical.

After a move, the pip console launchers fail because they embed the old
interpreter path. `python -I -m <module>` from the moved venv still
works. Rebuilding the venvs from the unchanged wheels passed for both
packages. Treat a moved portable root as **rebuild required**: keep the
wheels or signed program generations, and recreate the venvs through the
verified relocation path.

Observed Windows requirements on the Windows 11 build 26300 host
(standard user, ANSI code page 949):

- The Python archives ship `vcruntime140.dll` and `vcruntime140_1.dll`
  but not `msvcp140.dll`. The host had the VC++ 14.52 x64 redistributable.
  A clean image without it is not yet qualified.
- The longest installed path was 246 characters before the move and
  268 after it. Paths over 259 characters worked only because
  `LongPathsEnabled=1`. The public pack apply refuses paths of 260 or
  more, so keep the portable root short.
- No media or AI engine (FFmpeg, Tesseract, Poppler, whisper.cpp,
  eSpeak NG, Ollama) was on PATH. The packs rely on separately staged
  folder-local copies.
- The GPU was an NVIDIA RTX 3060. No GPU workload was qualified here.

Not yet verified: moving the base interpreter itself, the Basic User
token for this probe, a host with long paths disabled, and a host
without the VC++ redistributable.
