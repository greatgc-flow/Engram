# Engram implementation handoff

Current state: Engram v3.13.2 is released (2026-12-03); ContentFlow 0.2.1 is the latest release. The Rev. 0.6 implementation plan is closed. See [RESUME_HISTORY.md](RESUME_HISTORY.md) for receipts and prior decisions.

## Open items

- BL-01 and BL-04 remain open; see [OWNER_REQUESTS.md](../OWNER_REQUESTS.md) in Engram.
- Release pipeline speed (owner request 2026-12-03): branch `perf/release-pipeline`, `docs/development/RELEASE_PIPELINE_SPEED.md`. Design reviewed by cx.astra (fixes applied); section 9 is the pre-TDD spec (slices A1-A4 and B) plus workspace items (workspace-env #6 connectors still load, MarkItDown-Flow #14 dry-run, owner questions). Next: cx.astra delta review of section 9, then A1-A4 (peer) and B (lead) in parallel. Local xdist is unsafe until A1-A2 land; use the serial suite.

## Standing rules

- Never put signing keys or passphrases in Git or CI. Use the owner-approved DPAPI signing procedure in [PACK_SIGNING.md](../optional-pack/PACK_SIGNING.md); the owner runs signing (auto mode blocks agent-run signing). The keys and `.pass.dpapi` files are in the workspace `engram-keys` folder (same-disk copy `engram-keys-backup-20261203`), not the `%LOCALAPPDATA%\EngramSigning` example path.
- Green CI does not grant review, merge or release approval.
- Keep local test evidence scoped. The uv-created venv may lack `distlib` for `test_venv_repair.py::test_regenerate_console_scripts`; embedded host Python lacks `venv`, so use a uv CPython 3.14 scratch venv with `requirements-dev.txt`. ContentFlow packaged archive digest checks require LF sources.
- Windows test runs: set `TMP`/`TEMP` to a short folder under `D:\Engram2\_sys\data\temp\<run>`.
