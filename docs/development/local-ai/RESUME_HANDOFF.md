# Engram implementation handoff

Current state: Engram v3.13.1 is released and v3.13.2 is in progress; ContentFlow 0.2.1 is the latest release. The Rev. 0.6 implementation plan is closed. See [RESUME_HISTORY.md](RESUME_HISTORY.md) for receipts and prior decisions.

## Open items

- BL-01 and BL-04 remain open; see [OWNER_REQUESTS.md](../OWNER_REQUESTS.md) in Engram.
- v3.13.2 (owner approved merge and release on 2026-12-03): PR #197 bumps the version and ships #196 (default `engram update` patches registered extra Python series, BL-07). Next: when CI passes, squash-merge #197, tag `v3.13.2` on main, watch `sandbox-gate` until publish, then `engram update -y` on the local install. Script: `_sys/data/temp/wt2/ship3132.sh`.
- Token economy: see greatgc-flow/workspace-env#6 and peerhub#573. One session per deliverable; read handoffs and docs with limits.

## Standing rules

- Never put signing keys or passphrases in Git or CI. Use the owner-approved DPAPI signing procedure in [PACK_SIGNING.md](../optional-pack/PACK_SIGNING.md); the owner runs signing (auto mode blocks agent-run signing). The keys and `.pass.dpapi` files are in the workspace `engram-keys` folder, not the `%LOCALAPPDATA%\EngramSigning` example path.
- Green CI does not grant review, merge or release approval.
- Keep local test evidence scoped. The uv-created venv may lack `distlib` for `test_venv_repair.py::test_regenerate_console_scripts`; embedded host Python lacks `venv`, so use a uv CPython 3.14 scratch venv with `requirements-dev.txt`. ContentFlow packaged archive digest checks require LF sources.
