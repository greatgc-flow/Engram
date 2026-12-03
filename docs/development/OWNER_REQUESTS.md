# Owner requests and backlog (Engram + ContentFlow)

Audited 2026-12-03. Source: the owner's own prompts in local Claude Code
sessions from 2026-11-30 to 2026-12-03, checked against both repositories,
GitHub (open issues, PRs and branches) and the handoffs. Requests made
before 2026-11-30 in other tools are outside that audit. The earlier Local
AI plan is recorded under [Remaining dependencies](local-ai/RESUME_HISTORY.md#remaining-dependencies).
Process-only instructions (language, pace, peer use, approvals) live in
assistant memory and are not listed.

## Request ledger

| ID | Date | Request | Status and evidence |
| --- | --- | --- | --- |
| OR-01 | 11-30 | Connect signed pack verify, apply and recovery to the default `engram update` | DONE. #182 merged (`626a85c`), shipped in v3.12.0. |
| OR-02 | 11-30 | Verify independent portable install of both packs and the Windows system requirements | CLOSED (2026-12-03). See [PORTABLE_HOST_REQUIREMENTS](local-ai/PORTABLE_HOST_REQUIREMENTS.md) and ContentFlow `development/PORTABLE_INSTALL.md` for evidence. Check remaining cases on demand under BL-04 (BL-02). |
| OR-03 | 11-30 | State where production signing and release need owner approval | DONE. [Approval table](optional-pack/E4_SIGNED_FIXTURE.md#public-pack-apply-and-recovery), [PACK_SIGNING](optional-pack/PACK_SIGNING.md). |
| OR-04 | 11-30 | Release Engram and ContentFlow | DONE. Engram v3.12.0 and v3.13.0; ContentFlow 0.1.0 and 0.2.0; AI 0.1.0. |
| OR-05 | 11-30 | Code review; clean up issues and branches | DONE. 0 open issues and PRs in both repos. Branches: `main`, plus Engram `test/local-ai-wp0-windows` kept because [WP0](local-ai/WP0.md) links to it. |
| OR-06 | 11-30 | Two-peer cross-review before merge; packs work alone and together | DONE. Batch `engram-cf-merge-review-20261130` AGREE; `together: PASS`. |
| OR-07 | 11-30 | pgvector and Hindsight move to ContentFlow | SUPERSEDED (2026-12-03). Hindsight and PostgreSQL/pgvector are user-installed, with guidance only. The Hindsight proof and lock remain in ContentFlow `packs/ai`. See BL-03. |
| OR-08 | 12-02 | Production pack signing (custody confirmed first), release archives, signed catalog, core first install and run | DONE. #187, #188, #190; keys generated; catalog sequence 2 in v3.13.0. |
| OR-09 | 12-02 | ContentFlow release and a use-case install guide, standalone and inside Engram | DONE. ContentFlow `docs/INSTALL.md` and [packs guide](../packs_guide.md); use-case audit 2026-12-03 (`2272d82`, ContentFlow `ae89682`). |
| OR-10 | 12-02 | Check that every content tool used in the private LK repository is covered by ContentFlow; guide users to report real use as issues | DONE. ContentFlow #15 (tool table, Field report form, `--version`) and #16 (tool catalog). Real-use reports pending, BL-04. |
| OR-11 | 12-02 | Keep signing keys in a workspace folder | DONE. `engram-keys` and a verified same-disk copy (outside Git). Off-disk copy in BL-01. |
| OR-12 | 12-02 | Add PeerHub to Engram | DROPPED (owner, 2026-12-03): pip packages that are hard to install and update, such as markitdown-gc and PeerHub, stay out of managed install and update. #191 stays closed. |
| OR-13 | 12-02 | Add markitdown-gc and every non-overlapping tool to ContentFlow; let users install and update tools selectively | DONE. 14 catalog entries; `tools install --all/--group`, `tools update`, `remove`. pip tools are guidance only (approved plan). |
| OR-14 | 12-02 | Minimize instructions and memory; move project context into the repositories | DONE. Two memory files; state in the handoffs. |
| OR-15 | 12-02 | MECE design to pre-TDD (ag.neon, cx.astra), top-tier final review, then complete | DONE. [TRAIN_v3.13.0_DESIGN](optional-pack/TRAIN_v3.13.0_DESIGN.md), shipped as v3.13.0. |
| OR-16 | 12-02 | Recursive review of the work loop; file improvements as repo issues or PRs | DONE. Filed in PeerHub (#551, #552, #557, #559, open there). |
| OR-17 | 12-03 | Close the v3.13.0 EDGE backlog | DONE. Guides updated; CF-1 timings recorded (`path` under 2 s). |
| OR-18 | 12-03 | Keep `engram update --offline` as a documented caveat, no code change | DONE. `143bdad`. |
| OR-19 | 12-03 | Update every component and dependency to the latest version, apply the recommendations, update README and install guides, push | DONE. Docs `2daec87`, ContentFlow `f0f08af`; dependencies #193 and ContentFlow #17; ContentFlow 0.2.1 (whisper.cpp 1.9.6 build b5907, tessdata) released; Engram v3.13.1 with signed catalog sequence 3 released (#195). Tesseract stays 5.5.3: newer releases have no Windows installer. |
| OR-20 | 12-03 | Give users commands to install and update unmanaged pip tools themselves | DONE. [Manage pip tools yourself](../packs_guide.md#manage-pip-tools-yourself) (`bb506f8`), linked from README and ContentFlow `docs/INSTALL.md` (`38f5cf1`). Command list, not a script, so the tools stay unmanaged. |
| OR-21 | 12-03 | Install the latest Python 3.12 to 3.15 in Engram and keep them updated | Install DONE locally: `engram python install 3.12 3.13 3.14 3.15` (3.12.16, 3.13.18, 3.14.10, 3.15.2). Default-update coverage is BL-07. |
| OR-22 | 12-03 | Analyse token and context bloat, file root causes and prevention, remove inefficiencies | DONE. greatgc-flow/workspace-env#6, peerhub#573; connectors off and Bash output cap in settings; handoffs slimmed (history in `RESUME_HISTORY.md`, ContentFlow `WORK_HISTORY.md`). |

## Backlog

Owner decision 2026-12-03: pip packages that are hard to install and update (markitdown-gc, PeerHub, faster-whisper, the Hindsight dependency closure and similar) are guidance only. Install and update them separately.

| ID | Item | Owner | Status and next step |
| --- | --- | --- | --- |
| BL-01 | Off-disk signing key backup with separately recoverable passphrases (REL-3) | Owner | OPEN. Copy both `.key.pem` files to external media; store each passphrase outside this Windows account. |
| BL-02 | Remaining Windows portability evidence for a Basic User token, hosts without long paths or the VC++ redistributable, and Windows folder-local Ollama and GPU placement | Agent | CLOSED (2026-12-03). Folded into BL-04. Verify the affected Windows setup on demand when a field report shows a failure. |
| BL-03 | Ownership of PostgreSQL/pgvector after the move to ContentFlow; Hindsight closure is not shipped | Owner decision | CLOSED (2026-12-03). Hindsight and PostgreSQL/pgvector are user-installed, with guidance only. Engram and the AI pack leave database service provisioning to the user. |
| BL-04 | Real-use validation of ContentFlow features (scanned OCR, Korean STT, Windows Ollama) through Field report issues | Owner | OPEN. Use the features, then file reports using ContentFlow `docs/INSTALL.md` under "Report what you tried". Verify Windows portability on demand when a report shows a failure. |
| BL-06 | Local AI Rev. 0.6 plan (WP0-WP10), including the Hermes footprint decision | Owner decision | CLOSED (2026-12-03). Superseded by the shipped Engram core and signed optional packs. |
| BL-07 | Plain `engram update` and `--check` also patch registered extra Python series (today only `--only python-versions` does), with a `--without-python-versions` opt-out | Agent | MERGED (#196, 2026-12-03); ships in v3.13.2 (#197). |
