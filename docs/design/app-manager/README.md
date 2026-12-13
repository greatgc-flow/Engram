# App Manager pilot

Use this branch in a configured, disposable Windows x64 Engram folder. Production releases and retirement of source repositories are on hold. Track Windows host qualification in [draft PR 199](https://github.com/greatgc-flow/Engram/pull/199). The design score measures preparation for TDD only.

## Try the pilot

Start with `engram apps --help`. Help works before setup. The normal launcher requires the existing Engram bootstrap, which can install the full tool set. A minimal bootstrap is still pending. The following steps start with previews.

```bat
engram apps list
engram apps why notepad++
engram apps plan --add @editor --choose editor=notepad++
engram apps plan --feature ocr-ko --portable-only
engram apps plan --add pk.portable-productivity
engram apps plan --add pandoc --write-plan pandoc.json
```

Use `engram apps` for the keyboard menu or `engram apps --update` for a pin change. Enter a number to toggle an item, `/text` to filter, `n` or `p` to page, `?2` to inspect the second row and `?` to show task names. Toggle a task with `:ocr-ko`, a kit with `:pk.nw` or an alternative group with `:@editor`. Enter previews the plan. Cancel with `q` at selection or decline the confirmation. If a mixed selection cannot run, type `FILES` to request a second preview of independent, directly selected files. No blocked parent implicitly promotes its prerequisites. Type `APPLY` only after reviewing the resulting scope.

For scripted changes, inspect the exported JSON and use `engram apps apply --plan pandoc.json --approve DIGEST`, replacing DIGEST with the reviewed SHA-256. Any change to inputs, host binding, root or registry requires a fresh preview. Query `engram apps path pandoc` and `engram apps check --add pandoc`. Preview `--update`, `--rollback` or `--remove` with `plan --add pandoc` and a new output filename. Update uses the selected **catalog pin**. Existing Engram tools continue to use their own update command.

| Route | Behavior in this branch |
|---|---|
| P, D | File-owned programs and data use a digest cache, per-generation files under `_sys/data/apps/programs`, and a journaled pointer in `_sys/data/state/apps/active.json`. Detach retains files. Changed program files and unknown extra files stop a switch for review. The Notepad++ policy below handles its settings and plugins. A hash match does not certify runtime portability. |
| S | `engram apps stage-system tesseract` downloads into a separate installer area. For a reviewed local input use `engram apps stage-system espeak-ng --offline --from espeak-ng.msi`. Exact byte length and SHA-256 are required. Check the publisher and version in Windows before running the file manually. Unknown mirrors require explicit local import. No launch or elevation by Engram. |
| C, H, I, M | Check host requirements, operator steps and optional capabilities. Conditional file owners and add-ons stay review-only. For Python and Node projects see the [manual guide](OPERATOR.md#human-managed-package-guide). |
| Existing owners | Use the command printed in the preview for core tools, peer CLIs, managed Python and signed packs. Explicit pack checks and update previews consult the shipped verifier when a pack registry exists. A current registered runtime still needs package-specific validation. |

Offline plans report missing file payloads. Reuse only verified caches. Avoid running legacy online commands when offline. An interrupted file swap requires the existing repair flow. Preserve any changed user files and both generations until recovery has been checked. For local-only additions, `engram apps list --overlay FILE --json` reads a schema 1 design catalog. New entries are restricted to guidance. Keep overlays and their exports outside tracked paths.

## Moving selections and preserving state

Use `engram apps plan --add @editor --choose editor=notepad++ --save-profile editor.json` and then `engram apps plan --profile editor.json --offline` at the destination. A selection carries requested IDs, features, choices and portable/offline switches. Unknown fields, operator overlays and destructive actions are rejected. Rebuild and approve a plan on the destination.

Close Notepad++ before changing versions. Updates and rollbacks copy current config.xml, session.xml and shortcuts.xml into a fresh program directory. Extra plugin files stay in the previous directory for manual compatibility review. The destination receives only vendor plugins. Rolling back reconstructs the prior program files and carries the latest settings. The existing launcher does not close programs or guarantee live-write consistency. Keep old directories until reviewed.

For interrupted file operations use the original machine and root. Use `engram repair --resume` or `engram repair --rollback` according to the recovery prompt. Recovery checks the root and machine name hash on new transactions. Older file transactions still roll back. A renamed machine or moved folder can prevent recovery. This binding is a drift check, not a unique machine identity.

## Traceability

The [requirements](requirements.csv), [design](DESIGN.md), [operator target](OPERATOR.md), [acceptance cases](acceptance.csv) and [cutover plan](DELIVERY.md) define the destination. The table below records narrower implementation evidence. A test function's T number groups related checks. The acceptance matrix records 38 scoped PASS cases verified by local tests or the mirror download. NOT_RUN means the full scenario has no qualifying result yet, including cases with partial unit coverage. These results do not certify Windows behavior.

| Work | Implemented and exercised | Still required before the corresponding claim |
|---|---|---|
| W0 | 61 public source rows → 52 app IDs, 9 overlaps, 18 kit names, 3 multi-variant IDs. See `test_apps_inventory.py`. | Complete deployed override comparison, adoption of old trees and full alias compatibility. |
| W1 | Deterministic dependency expansion, exact hosts, cycles, choice groups, managed Python presence, offline blockers. See `test_apps_plan.py`. | Per-consumer compatibility, persisted defaults and reverse-dependency protection across owners. |
| W2 | Numbered selector, mixed selection review, CLI JSON, stale approval and explicit export. See `test_apps_cli.py`. | Native terminal width, accessibility, per-item progress and receipt export. |
| W3 | Cache and file checks, install, update, detach, rollback, simulated interruption and moved root. See `test_apps_store.py`. | Full 7-Zip on Windows, native add-on ABI and broader settings preservation, interrupted phases on real volumes, selective bootstrap. |
| W4 | Three standalone installer pins, offline import, status interpretation without launch. See `test_apps_handoff.py`. | Publisher qualification, controlled UI handoff, version reprobe and restart on Windows. |
| W5 | Standalone builds, existing Lite owner diagnostics, tool parity and offline pair probe. See `test_apps_sources.py` and `packs/contentflow/tests`. | Signed publication, single-writer adoption, native media, Office and local inference checks. |
| W6 | Old and new release paths, verified Aegis mirror, historical release inventory check. See `test_apps_bridge.py` and `packs/verify_archive.py`. | Source-independent restore drill, retained issue and branch history, client upgrade path and owner approval. |

## Reproduce the checks

Use the repository development requirements and CPython 3.12 for the standalone builds. From the repository root run the following separately. For the archive check supply an export with one subfolder per tag and the five unchanged release assets in each.

```text
python -m pytest -q _sys/tests/unit/test_apps*.py -p no:cacheprovider
python -I -B packs/probe_pair.py
python -I -B packs/verify_archive.py EXPORT
python -B packs/contentflow/tools/verify_pack_release.py EXPORT/contentflow-v0.2.1
python -B packs/contentflow/tools/verify_pack_release.py EXPORT/ai-v0.1.0
```

For Windows shells without glob expansion use `python -m pytest _sys/tests/unit -k test_apps -p no:cacheprovider`. Run the standalone tests from `packs/contentflow` with `python -m pytest tests -p no:cacheprovider` and both that directory and its parent on PYTHONPATH.

### Local evidence from 2026-12-13

- 111 app tests passed on Linux with synthetic fixtures, including interrupted switches, offline subset approval, settings and plugin preservation, malformed installer metadata and profile round trips. The Windows-specific host suite is tracked separately in PR 199. The standalone suite had 121 passes and two skips for a pinned Linux FFmpeg binary and a Windows process tree.
- The file rehearsal used vendor bytes downloaded outside the manager, checked against the catalog and imported into a temporary cache. Offline apply verified paths in a Korean-named directory for 7zr, Notepad++, grepWin, Miller, dasel, Pandoc, Poppler, whisper.cpp, FFmpeg, Graphviz, English and Korean trained data and the base speech model. The initial grepWin entry failed until corrected to the actual x64 filename. No target executable was launched.
- Offline installer staging verified eSpeak NG (12,765,862 bytes), Tesseract (26,573,224) and LibreOffice (376,311,808). The catalog records the WinGet manifest blob IDs. Native signer checks, online redirect behavior and desktop installation remain unqualified.
- ContentFlow source at `01bd1395c32529c1ceef7d566d4a0d65c9ebe5a3` supplied both MIT packages, validation tools and tests. Project-relative development paths were adjusted for sibling build roots. Legacy documentation-only tests and workflows remain at source. The two local Linux builds passed offline verification but differed from published wheel bytes. Never substitute those outputs for a signed release.
- All 20 original assets matched [the release inventory](../../../packs/releases.json) by size and digest. All four original release directories passed the standalone release verifier and wheel smoke. This records verification of a scratch export. A separate durable restore is required.
- PortaKit at `3597bbc21ff354253712fcf4f8d6d70754400873` supplied the tool records and Aegis. Its builder reproduced the 230,552-byte ZIP. The [Engram mirror](../../../packs/aegis/Aegis-4.1.0-ps2.zip) matched SHA-256 `26f955a833ebbb6b0e32c685deb35355c293e0b3fb0c68ffbfd8d11bbc77e2dc` on download, including six verified entries plus the checksum index. Keep mirror commit `2df999bd95ceb51be400212e7624a6b80fa861e1` reachable or repin before release.

The public starting point is Engram `1df915acb4d474470f7626ab48586b2671c8e592`. The shipped metadata and source inventory have separate roles. Historical reference hashes never authorize installation.
