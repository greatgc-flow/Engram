# Engram v3.13.0 / ContentFlow 0.2.0 train: merged pre-TDD design

Status: final-reviewed by cc.fable on 2026-12-03 (AGREE-WITH-AMENDMENTS); amendments applied. Merged from the independent cx.astra and ag.neon designs by cx.deepthink.

Engram main `df4e7a8` contains the signed sequence-1 catalog from #190. ContentFlow main is `58a9f1b` and PR #16 is open at `248022f`, with the version already set to `0.2.0`. File references below were checked at those revisions. The 106 passing tests and Windows smoke reported in the packet are baseline evidence. Candidate tests and host checks are pending.

Engram activates packs only through a verified signed catalog. ContentFlow activates managed tools only after verifying the pinned payload and passing its canary. Interruption must leave a safe retry or rollback path. Removal must preserve user data.

## ContentFlow

### CF-1 — Verify the managed payload before activation and use · M

- **Goal and behaviour.** A managed version becomes selectable after the canary passes and one completion receipt is published with the tree. `check` verifies before executing and `path` verifies before returning a location. `list` reports receipt presence as inventory. `markitdown-gc` and `faster-whisper` remain manual guidance by ID and are reported as skipped by bulk selectors.
- **Files.** `contentflow/tools_cli.py`, `tests/test_tool_catalog.py`, `docs/INSTALL.md`.
- **Design.** Derive file hashes from the verified ZIP during extraction and record them in the existing receipt with the tool ID, version, artifact digest and declared bins. Use the catalog digest directly for single-file tools. Raise the receipt read bound to fit the inventory (fixed cap, e.g. 16 MiB). Before the publish rename, re-read the staged receipt through `read_receipt` and require it to be eligible. Validate the receipt and safe paths, including the current catalog digest for the current version. Share payload verification across explicit and implicit selection. Reject changed or missing managed files and unexpected loadable files in the managed search directories. Recheck the staged payload after the canary, then publish the receipt and tree together by same-volume rename. Install, update and remove hold the existing per-tool lock. `list`, `check` and `path` stay lock-free and fail closed if the tree changes or disappears during verification. Document that manual pip setup resolves unpinned transitive dependencies from PyPI.
- **Definitions.** Eligible = valid receipt, every inventoried file present with matching SHA-256, and no non-inventory entry named `*.dll`, `*.exe`, `*.com`, `*.manifest` or `*.local` in a directory that holds a declared bin. Other extra files are ignored and never touched. Selection is by receipt identity (ID, version): the catalog version if receipted, else the newest receipted version. If the selected version is ineligible, `check` and `path` fail and print `contentflow tools install ID`. They never fall back to another version. `remove` and repair select by receipt identity, not eligibility. A bin-only receipt is simply ineligible; add no schema-version or migration code.
- **Acceptance.** Bad downloads, incomplete receipts, modified DLLs and failed canaries cannot expose a new tree or run a managed binary. Older eligible versions stay usable when a new install fails. A legacy bin-only receipt is repairable through CF-2. A truncated entry fails independently and the batch continues.
- **Failing first.** `test_changed_or_extra_dll_blocks_check_and_path`: install a ZIP with `bin/fake.exe` and `bin/support.dll`. (a) Rewrite `support.dll`; (b) restore it and add `bin/evil.dll`. In each case `check fake` exits 1 and `path fake` exits 2, the `run_canary` spy has zero calls, and `evil.dll` is byte-identical afterwards. Adding `bin/notes.txt` passes. `test_ineligible_receipt_blocks_every_route`: for receipts that are (a) bin-only, (b) missing an inventory entry, (c) carrying a `sha256` different from the catalog entry of the same version: `check`, `check fake` and `path fake` all fail with zero canary calls, with an eligible 0.9 also present and never returned. `test_canary_mutation_blocks_publication`: the canary stub rewrites `staged/bin/support.dll` and returns success. Install exits 2, `fake/1.0` is absent, and `path fake` returns the eligible 0.9. `test_large_inventory_receipt_round_trips`: a 2,000-member ZIP installs with exit 0, then `path fake` exits 0. Retain `test_batch_reports_truncated_download_and_continues` and cover both manual pip tools across ID, group and all with zero managed installs.
- **Risk.** Whole-payload hashing adds I/O. Record Windows timings for `list`, `check` and `path`. Receipts trust the local managed store against coordinated rewriting of both receipt and payload.

Resolved: a ZIP-derived receipt inventory over bin-only rehashing or a second manifest because extraction already follows artifact verification and `check` can execute after checking only the declared bins. `ContentFlow-wt-tools/contentflow/tools_cli.py:251–289,396–405,518–524`

### CF-2 — Retire intact trees and repair broken versions · M

- **Goal and behaviour.** Upgrades keep previous versions. Explicit `remove` moves selected trees intact to `.retired` and prints their locations. `install` and `update` repair a current version with missing or changed payload or a legacy receipt. Users can retry an interrupted repair with `tools install ID`.
- **Files.** `contentflow/tools_cli.py`, `tests/test_tool_catalog.py`, recovery instructions in `docs/INSTALL.md`.
- **Design.** Keep one non-overwriting same-volume rename per retired version under the per-tool lock. Stage and verify a replacement before retiring the broken tree. Repair triggers on any current-version tree with a matching receipt identity that is ineligible, including a receipt whose artifact digest differs from the catalog. Restore the original on publication failure when possible. If interrupted between renames, the original remains intact in `.retired`, staging stays outside discovery, and an explicit install can finish from fresh verified inputs. Report retry instructions and preserve an unrecognized destination for the user to move aside. A partial multi-version removal resumes with the remaining live versions.
- **Acceptance.** No update, repair or removal deletes or overwrites a previous tree. Rename failure leaves the live tree intact or reports the preserved retired tree. A repeated `remove` keeps today's exit 2 and says the version is already absent.
- **Failing first.** `test_install_and_update_repair_corrupt_or_legacy_receipt` asserts verified replacement and a byte-identical retired sentinel. `test_remove_collision_or_sharing_failure_preserves_trees` asserts both trees survive and patches `time_ns` for the collision case. `test_repair_interrupted_between_renames_can_be_retried`: make the publish rename raise `KeyboardInterrupt` after retirement. Assert `fake/1.0` is absent, exactly one `.retired/fake-1.0-*` holds a byte-identical `user.txt`, and `path fake` exits 2. Pre-create `fake/.staging-dead/staged` with a complete receipt and assert `list`, `check`, `path` and `remove` ignore it and leave it in place. Then `install fake --from ZIP` exits 0 and the retired tree is unchanged. `test_remove_retry_retires_only_remaining_versions` asserts one intact retired tree per version.
- **Risk.** A Windows sharing violation can delay repair or rollback. Preserve the tree and report its location and next command.

Resolved: rename-only retirement over a durable journal because each removal already has one live-to-retired rename and repair keeps the previous tree across its separate publication rename. `ContentFlow-wt-tools/contentflow/tools_cli.py:287–295,409–431`

### CF-3 — Bound canary output and prove Windows timeout cleanup · M

- **Goal and behaviour.** A noisy or hung canary fails within the timeout and cleanup budget. A timed-out tool remains inactive.
- **Files.** `contentflow/tools_cli.py`, `tests/test_tool_catalog.py`.
- **Design.** Keep the native Windows tree kill and POSIX process-group kill. Keep file-backed capture and the 64 KiB read cap; add no pipe or reader thread. Bound the post-kill `process.wait()` (10 s) and treat its expiry as canary failure. Run the existing native child and grandchild test through the production runner on the release candidate.
- **Acceptance.** The Windows fixture starts both descendants and observes both exit. Output past the retention limit cannot stall the deadline or grow captured memory. A timed-out candidate never publishes a receipt.
- **Failing first.** `test_noisy_canary_…` becomes: the child writes 1 MiB then sleeps; the runner returns within timeout + 10 s with at most 64 KiB retained. `test_timed_out_canary_never_publishes` asserts the candidate is invisible. Retain `test_canary_timeout_kills_child_and_grandchild`, which requires both PID files and asserts neither PID is alive after timeout.
- **Risk.** Disk use during a noisy canary is bounded by the timeout and the temporary file is removed on close. Exercise cleanup on native Windows in the normal CI job environment and hold #16 if the candidate fails.

Resolved: the existing tree kill with bounded capture over a Job Object or unchanged temporary-file capture because the native test already checks both descendants and the 64 KiB cap currently applies only when reading the file. `ContentFlow-wt-tools/tests/test_tool_catalog.py:293–324`, `ContentFlow-wt-tools/contentflow/tools_cli.py:298–323`

### CF-4 — Correct the README install entry point · S

- **Goal and behaviour.** The README leads with shipped Lite capabilities and valid Engram and standalone setup. It links to the install guide and identifies design snapshots as historical.
- **Files and design.** `README.md`. Use `engram pack install contentflow` and reuse the standalone and tools instructions in `docs/INSTALL.md`.
- **Acceptance and failing first.** `check_readme_lite_install_commands` asserts the README and guide show the same supported command, the packaged CLI parses it, and the README removes the draft status and `--profile lite`.
- **Risk.** Describe manually installed tools as optional prerequisites for the features that need them.

### CF-5 — Show the current source revision · S

- **Goal and behaviour.** `contentflow sources show DIR --workspace-id UUID SOURCE_ID` returns JSON with `FOUND` and the active record, or `NOT_FOUND` for an absent or retired source. Init help directs users to `assets init` first.
- **Files and design.** `contentflow/sources_cli.py`, `contentflow/sources.py`, `development/CLI_REFERENCE.md`, `tests/test_source_recovery.py`. Reuse owner validation and `SourceLedger.latest()` through a read-only connection. Preserve the existing schema and writer behaviour.
- **Acceptance and failing first.** `test_sources_show_returns_current_revision_without_writing` asserts the revision works as the next `--expected`, changes after a guarded write, and reports `NOT_FOUND` after retirement. A missing store fails without creating anything. `test_sources_init_help_mentions_asset_store` asserts the prerequisite is visible.
- **Risk.** Preserve workspace identity checks on the read path.

### CF-6 — Name the step and missing workflow input · S

- **Goal and behaviour.** `workflow plan` identifies the affected step and missing dependency or input by name.
- **Files and design.** `contentflow/workflow.py`, `tests/test_c1.py`. Add identifiers to current diagnostics while preserving validation order and error status.
- **Acceptance and failing first.** `test_workflow_errors_name_step_and_missing_dependency_or_input` asserts each diagnostic contains both identifiers, omits input values and starts no execution.
- **Risk.** Preserve the existing error prefixes for callers that match them.

### CF-7 — Clarify fixture outbox help · S

- **Goal and behaviour.** Help describes fixture checkpoint and review commands and names the existing input each needs.
- **Files and design.** `contentflow/outbox_cli.py`, `development/CLI_REFERENCE.md`, `tests/test_outbox_recovery.py`. Name the existing database for checkpoint and restore-review, and the existing review file for inspect-review.
- **Acceptance and failing first.** `test_outbox_help_names_fixture_scope_and_existing_inputs` asserts the root and verb help identify their scope and inputs and create no database.
- **Risk.** Keep the help distinct from commands that send messages or operate a live queue.

## Engram

### ENG-1 — Show Python prerequisites before pack acquisition · S

- **Goal and behaviour.** Install preview reports the selected managed Python or the pinned offline archive it would use. Preview and confirmed install give an actionable prerequisite and fail before acquiring the pack ZIP when neither route is available.
- **Files.** `_sys/core/pack_install.py`, `_sys/tests/unit/test_pack_first_install.py`.
- **Design.** Share a read-only prerequisite check using managed runtime discovery and the offline Python plan. Verify a candidate cache file with the existing pinned artifact verifier before calling it ready. Keep actual provisioning after pack acquisition and keep the installed runtime check under the lifecycle lock. Run the prerequisite check after the already-installed shortcut so that case still exits 0.
- **Acceptance and failing first.** `test_missing_or_corrupt_python_prerequisite_skips_pack_acquisition` asserts exit 1, the prerequisite command and zero acquisition calls. `test_install_preview_reports_managed_or_verified_cached_python` asserts both ready cases show the selected runtime without provisioning or writing. Retain the successful offline install case.
- **Risk.** Preview checks availability and pinned bytes. Provisioning still runs the existing runtime probe before use.

### ENG-2 — Verify the new ZIP before minor-version migration · M

- **Goal and behaviour.** Update preview and install agree on `MIGRATION_REQUIRED` for 0.1.0 to 0.2.0. Same-minor compatible patches still direct users to `engram update`.
- **Files.** `_sys/core/pack_cli.py`, `_sys/core/pack_install.py`, `_sys/core/pack_installed.py`, `_sys/core/help/pack.txt`, `docs/packs_guide.md`, `_sys/tests/unit/test_pack_first_install.py`, `_sys/tests/unit/test_default_pack_update.py`.
- **Design.** Share the existing compatibility predicate. Keep the status token and give the user this sequence using the candidate from the signed catalog.
  1. Download the candidate ZIP from the URL printed in the message (the signed catalog `source_url`, with size and SHA-256) to a user-chosen location. Run `engram pack install contentflow --verify-only --from PATH` while 0.1.0 is still installed.
  2. After verification succeeds, close ContentFlow and run `engram pack remove contentflow`.
  3. Run `engram pack install contentflow --from PATH` using the retained ZIP.
- **Acceptance.** `--verify-only` requires an explicit ZIP and checks its signed manifest binding, bytes and Lite archive structure before the already-installed shortcut. `--verify-only` without `--from` is a usage error; success exits 0, failure exits 1. It performs no download, provisioning, cache or registry write. Reinstall verifies the bytes it stages and retains workspace data.
- **Failing first.** `test_install_and_update_distinguish_patch_from_migration` asserts agreement and ordered commands. `test_verify_only_checks_supplied_zip_while_old_pack_is_active` asserts a valid ZIP succeeds, a damaged ZIP fails even with a valid cache entry, and both leave the old pack and registry intact. `test_seq1_to_seq2_offline_migration_retains_user_data` uses fixture keys and asserts 0.2.0 installs offline and the sentinel is byte-identical.
- **Risk.** The ZIP or catalog can change after preflight. Existing install verification under the lifecycle lock must still reject stale or modified inputs.

Resolved: explicit local ZIP verification over guidance alone because the public parser exposes no verify action and the installed-version guard runs before archive verification. `Engram/_sys/core/pack_cli.py:57–68`, `Engram/_sys/core/pack_install.py:220–259`

### ENG-3 — Ship sequence 2 with historical manifest continuity · M

- **Goal and behaviour.** The catalog offers ContentFlow Lite `0.2.0` and AI Lite `0.1.0`. Sequence-1 installations still resolve ContentFlow `0.1.0` as an installed identity.
- **Files.** `_sys/defaults/packages/update-{trust,catalog}.json`, `_sys/defaults/packages/update-catalog.sig`, `_sys/defaults/packages/manifests/`, `_sys/tests/unit/test_pack_catalog_tool.py`.
- **Design.** Reuse the production catalog builder and verifier. Set `minimum_sequence` to `2` and propose expiry `2027-12-01T00:00:00Z` within existing key validity. Add the exact ContentFlow 0.1.0 manifest to `installed_manifests` and keep its digest-named JSON. Keep the existing AI row and manifest. Bind the new row to the public bytes verified in REL-2. Exercise the layout with fixture keys until REL-4. The `installed_manifests` row has exactly `package_id`, `profile`, `publisher_key_id` and `manifest_sha256` (no `source_url`). The edit to `test_verify_repository_shipped_catalog` lands only in the step-4 release PR; step 2 lands fixture-key tests only.
- **Acceptance and failing first.** Update `test_verify_repository_shipped_catalog` to assert sequence 2, floor 2, exactly the two current rows and the historical ContentFlow identity. `test_seq2_rejects_bad_signature_expiry_or_sequence` asserts verification fails for each. `check_packaged_catalog_manifest_inventory` asserts every referenced JSON is shipped and matches its digest.
- **Risk.** A missing historical manifest blocks migration for existing users. A candidate built from draft bytes could point to different public bytes.

Resolved: an explicit floor of 2 over inheriting the sequence-1 floor because the builder validates the configured floor without raising it and the shipped verifier enforces it. `Engram/tools/release/pack_catalog.py:82–118`, `Engram/_sys/core/pack_update_catalog.py:206`, `Engram/_sys/defaults/packages/update-trust.json:16`

### ENG-4 — Record the core release identity · S

- **Goal and behaviour.** `engram --version` reports `3.13.0` and the release notes describe the shipped pack functionality.
- **Files and design.** `_sys/core/version.json`, `CHANGELOG.md`. Cover #187 production signing, #188 first install, #190 the production trust and verifier foundation, and the sequence-2 migration and prerequisite changes.
- **Acceptance and failing first.** `check_engram_release_identity_and_notes` asserts that source, packaged CLI and release heading agree and the notes match the reviewed catalog and CLI.
- **Risk.** The current unreleased notes describe sequence 1. Update the shipped-candidate wording when promoting them.

## Release and approval gates

Release checks below are failing-first evidence gates. Missing evidence holds the transition. Each check binds to the exact candidate SHA or artifact digest.

### REL-1 — Close and merge ContentFlow #16 · S

- **Goal and behaviour.** Land the qualified tools feature and release-facing fixes before tagging.
- **Files and design.** PR #16, its changed files and CI receipts. Choose one bounded closure pass on `248022f` and integrate the current main before qualification. Record the three objection dispositions in the PR. Disjoint documentation and CLI polish may land in a companion PR.
- **Acceptance and first check.** `check_cf_merge_head` requires CF-1 through CF-7 on the eventual release commit, applicable suites and native proof, and two independent agreements for each exact merge head. **Owner gates each merge.**
- **Risk.** The earlier cc agreement applies to its reviewed head. Requalify after changes to the candidate.

Resolved: one bounded pass before merge over merging `248022f` as-is because the current runner executes managed ZIP tools after bin-only verification and a changed binary can still make install report `current`. `ContentFlow-wt-tools/contentflow/tools_cli.py:228–239,396–405`

### REL-2 — Tag, verify and publish ContentFlow 0.2.0 · M

- **Goal and behaviour.** Publish the Windows x64 Lite release and verify the public ZIP used by Engram.
- **Files and design.** ContentFlow `.github/workflows/pack-release.yml`, `development/PACK_RELEASE.md`, `tools/build_pack_release.py`, `tools/verify_pack_release.py`. Use the existing tag workflow and rebuild from a fresh checkout of the exact tag with the same pinned build inputs.
- **Acceptance and first checks.** **Owner gates `contentflow-v0.2.0`.** `check_cf_draft_against_fresh_tag` requires exactly five assets and byte-for-byte matches for the ZIP, manifest, SBOM, licenses and `SHA256SUMS`. **Owner gates publication after the match.** `check_cf_public_zip_empty_cache` fetches the public URL with an empty cache and requires the approved ZIP size and SHA-256. Record the URL, manifest digest and ZIP digest for ENG-3.
- **Risk.** Any draft or public mismatch holds catalog finalization.

### REL-3 — Confirm offline key recovery · S

- **Goal and behaviour.** Recoverable production signing material exists before the catalog is signed. This has no CLI effect.
- **Files and design.** Owner-controlled encrypted key and passphrase recovery material in `D:\Engram2\workspace\engram-keys`. The owner makes and checks the offline backup.
- **Acceptance and first check.** `check_recoverable_offline_backup` requires owner confirmation that the backup can recover the signing key with its passphrase. **Owner gate before REL-4.**
- **Risk.** A backed-up encrypted key alone cannot be recovered without its passphrase.

### REL-4 — Approve and sign the exact catalog once · S

- **Goal and behaviour.** Produce the production signature for Engram's reviewed sequence-2 catalog.
- **Files and design.** `tools/release/pack_catalog.py`, prepared catalog and trust inputs, digest-named manifests and the detached signature. The owner approves catalog bytes, rows, manifest and ZIP digests, URLs, expiry and historical trust, then authorizes one `sign --passin-env` invocation.
- **Acceptance and first checks.** `check_signing_input_identity` requires REL-2 and REL-3 receipts and matches the exact approved inputs. `check_signed_catalog_uses_shipped_verifier` requires verification with the packaged production verifier. **Owner gates signing.**
- **Risk.** Any byte change after approval holds signing or promotion for renewed owner direction. Test fixtures use fixture keys.

### REL-5 — Qualify the packaged Engram candidate and gate merge · M

- **Goal and behaviour.** A real sequence-1 installation migrates safely and a fresh installation can use both packs and the ContentFlow tools batch.
- **Files and design.** Packaged Engram CLI, release candidate and Windows host receipts. The lead tests a real signed sequence-1 installation and the sequence-2 candidate using short run-owned `TMP` and `TEMP` and pip-seeded managed Python. Record command, exit status, candidate identity and before/after sentinel hashes.
- **Acceptance and first checks.** `check_packaged_seq1_to_seq2_migration` requires installed 0.1.0 to resolve under sequence 2, reports `MIGRATION_REQUIRED`, and verifies, removes and reinstalls offline with a byte-identical sentinel. `check_packaged_lifecycle_and_recovery` installs both packs, runs the tools batch with manual entries skipped, and qualifies these cases: (a) Kill `engram pack install ai --yes` once its venv directory appears. The next `engram pack list` requires or performs recovery, and the final state is fully installed or absent with the registry consistent. (b) Kill `contentflow tools install ffmpeg` during download or extraction. `tools list` reports not installed, `tools path ffmpeg` exits 2, and a rerun installs. (c) After pack remove and reinstall, a managed tool under `_sys/ContentFlow/tools` and the user sentinel are byte-identical. Require green CI and matching evidence for the candidate.
- **Risk.** Source-tree tests do not exercise the packaged verifier and installed layout. `cc.fable` reviews the integrated candidate and evidence before the **owner merge gate**.

### REL-6 — Tag and publish Engram v3.13.0 · S

- **Goal and behaviour.** Publish the qualified core through the existing tag workflow.
- **Files and design.** Engram `.github/workflows/sandbox-gate.yml`, release policy and tag-run evidence. Confirm the merged candidate matches REL-5 before requesting tag approval.
- **Acceptance and first check.** `check_engram_tag_promotion_same_attempt` binds `v3.13.0` to the merged candidate and requires same-attempt clean-room, previous-updater and WinGet smoke passes. Verify published artifact identities against the promoted candidate. **Owner gates the tag and its automatic publication.**
- **Risk.** Stale evidence cannot qualify a new run attempt. Any failed mandatory gate holds publication.

## Ordered plan and routing

`cx.effort` implements each slice and prepares release inputs. `ag.effort` and `cc.effort` independently review every implementation and release-preparation head. Both are different families from the writer. The lead runs suites and host checks only.

| Order | Lane and dependency |
| --- | --- |
| 1 | Commit this design through the owner gate. `cc.fable` performs the final pre-TDD design review before implementation starts. |
| 2 | In parallel, run the ContentFlow tools lane `CF-1 → CF-2 → CF-3`, the ContentFlow docs and CLI lane `CF-4 → CF-5 → CF-6 → CF-7`, and the Engram CLI lane `ENG-1 → ENG-2`. Serialize edits to shared source, tests and docs within each lane. The Engram lane is disjoint. The ContentFlow docs and CLI lane branches from the #16 head. Its edits to `docs/INSTALL.md` and `development/CLI_REFERENCE.md`, and all of CF-4, run after CF-3. The owner directed implementation of CF-1 to CF-7 on 2026-12-03; CF-4 also updates ContentFlow AGENTS.md so it no longer forbids RED/GREEN or describes the repo as design-only. Stage ENG-3 fixture coverage in its separate catalog test module and prepare ENG-4 in the release metadata files. The owner can complete REL-3 in parallel. |
| 3 | `REL-1 → REL-2` after both ContentFlow lanes and exact-head review. The public digest from REL-2 unblocks production ENG-3 inputs. |
| 4 | Finalize ENG-3 inputs, then run REL-4 after REL-2 and REL-3. Assemble the Engram release PR from ENG-1 through ENG-4 and the verified signature. |
| 5 | Run REL-5 on the exact release candidate, obtain `cc.fable` integrated sign-off, and pass the owner merge gate. Check the merged candidate before REL-6. |

## Open owner questions

1. **Approve the bounded #16 closure pass?** Recommend yes. Require the focused verification and recovery evidence before the owner merge gate.
2. **If #16 or ContentFlow asset verification slips, switch to the approved sequence-1 fallback?** Recommend one bounded fix cycle first. Switch only by explicit owner decision, with notes and candidate evidence qualified for the sequence-1 release.

## Out of scope

- A separately maintained DLL manifest, a retirement journal and Windows Job Object integration. CF-1 through CF-3 address the required outcomes with the existing artifact, rename and process primitives.
- Multi-bin link presence parity and automatic Windows rename retries. Link status is advisory and rename failures preserve a safe manual retry path.
- Managed pip and wheel curation for `markitdown-gc` or `faster-whisper`, including live MarkItDown and `--inspect-pdf` qualification. The owner chose guidance only.
- Engram #191, PeerHub baseline pins and offline baseline restore or repair qualification. The owner closed #191.
- Running-pack detection, generation and cache reclamation, key rotation rehearsal, short-temp and distlib infrastructure changes, and CI routing redesign. The owner dropped the deferred work.
- OCR and speech pin requalification, installer extraction, field reports, Windows Ollama and Ollama recovery text, GPU and Korean STT evidence, and Hindsight qualification. This train carries forward the existing payloads and evidence.
- Pack-test fixture acceleration, CLI startup tuning, batched baseline pip, duplicate venv diagnostics, Windows CI input caching and verified-input reuse. These do not qualify the release and several change established verification paths.
- Unused batch help labels, feasibility module retirement, asset restore hashing changes and CLI alias deprecations. These require separate contract or compatibility work. Generated pack shim text also stays outside scope because removal checks exact installed bytes. `Engram/_sys/core/pack_remove.py:32–39`
- WinGet upstream submission and closure-tracking reactivation, backlog issue creation, and a separate reproducibility project. The owner dropped them. This train retains the tag smoke and fresh-checkout asset proof.

Resolved: existing speech model verification over streaming changes because inference already uses a digest-checked private copy within the existing size bound. `ContentFlow/contentflow/speech.py:17,71–83`, `ContentFlow/contentflow/media_io.py:31–47`

Resolved: existing test reporting over CI duration and runner-comment changes because the current Engram job already emits the JUnit evidence consumed by the gate. `Engram/.github/workflows/ci.yml:55–59`, `Engram/_sys/tests/run-tests.bat:9–13`

## Review focus

- Managed activation and execution, especially DLL coverage, legacy receipts and explicit-ID dispatch.
- Same-version repair across both renames, including preservation of foreign files and interruption after retirement.
- Native Windows canary timeout, descendant exit and bounded capture under noisy output.
- Signed sequence-2 continuity for installed 0.1.0, including the exact historical manifest and verification before removal.
- End-to-end binding from the public ContentFlow ZIP to the owner-approved signature, packaged host evidence and same-attempt Engram promotion.

## Backlog (EDGE, not in this train)

- A hard-killed install leaks `.staging-*` (up to 8× `max_bytes`); document it as safe to delete and never auto-delete.
- After `pack remove`, a failed 0.2.0 install cannot return to 0.1.0 from the CLI; programs stay in quarantine (`pack_remove.py:42-43`) and data is kept. Document it.
- CF-1 timings have no threshold; record them and decide only if `path` exceeds about 2 s.
- `tools check` runs unpinned link binaries from PATH (`:349-352`); this is by design, so say so in `INSTALL.md`.
