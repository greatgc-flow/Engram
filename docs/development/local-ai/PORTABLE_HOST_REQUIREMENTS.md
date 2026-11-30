# Portable install and Windows host requirements

The default deployment is a writable Engram folder on a Windows x64
host. The managed runtime and the separate application environments live
inside it. Preserve both package slots and their owned data when moving
the tree. A virtual environment can embed the original path. Use the
verified rebuild/recovery path after a move to a different path or volume.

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
